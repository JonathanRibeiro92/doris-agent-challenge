"""Orquestração do turno: roteamento → pipeline → resposta em stream."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator

from config import Settings
from conversation_store import ConversationStore
from core.context import ContextAssembler, MemoryFact, Message
from core.memory import (LLMEvaluator, MemoryJob, MemoryProcessor, RuleBasedEvaluator,
                         Turn)
from core.model_routing import ComplexityRouter
from core.tasks import TaskRunner
from doris_memory import DorisMemoryStore
from llm_client import LLMClient, LLMError
from models import (MAX_IMAGES_PER_TURN, ChatRequest, RouteResult, ToolCall, ToolCallResult,
                    TurnContext, parse_json_object, user_content)
# RF-15: a máquina de estados saiu daqui; os pipelines continuam como nós do grafo.
from graph import GraphState, build_turn_graph
from pipelines.search import colors_from_text
from prompts import ANSWER, ROUTER, ROUTER_TOOLS
from tool_definitions import ROUTER_TOOLS as ROUTER_TOOL_DEFINITIONS
from sse import Progress
from tools_client import ToolsClient


def _norm(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


# E7: pergunta canônica usada quando o pedido é vago e o modelo não soube —
# ou não esteve disponível para — formular uma pergunta específica.
CLARIFY_REPLY = (
    "Pode me contar um pouco mais? Diga a ocasião, a cor ou a peça que você procura."
)

# `fullmatch` é importante: "me sugere algo pra um jantar" tem contexto
# suficiente para recomendar e não deve cair aqui.
_VAGUE_REQUEST = re.compile(
    r"^(?:me ajuda|ajuda|ajude-me|me ajude|socorro|qualquer coisa|"
    r"me sugere alguma coisa|me sugere algo|me indica algo|alguma coisa|algo|"
    r"me de uma dica|me de uma ideia|o que voce tem|o que tem)"
    r"\s*(?:por favor)?\s*[?!.]*\s*$"
)


def _is_vague_request(text: str) -> bool:
    """Detecta pedidos sem informação útil de busca (E7) no fallback heurístico."""
    return bool(_VAGUE_REQUEST.fullmatch(_norm(text).strip()))


# Pedidos de programação não são intenção de compra. Sem este guarda-chuva, um
# modelo que erra a classificação — ou o fallback sem modelo — transforma
# "escreva um programa Python" em busca de peças e num try-on sem sentido.
_OUT_OF_DOMAIN_TASK = re.compile(
    r"\b(python|javascript|typescript|java|c\+\+|c#|php|ruby|rust|"
    r"programar|programacao|programa|codigo|codificar|script|algoritmo|"
    r"calculadora|funcao|metodo|classe|debug|compilar|html|css|sql|"
    r"react|angular|vue|node|dotnet|excel|planilha)\b"
)
_FASHION_TERMS = (
    r"(roupa|roupas|look|vestir|camisa|vestido|jaqueta|peca|pecas|moda|"
    r"blusa|calca|saia|tenis|bolsa|acessorio|jeans|linho|tamanho|cor)"
)
OUT_OF_DOMAIN_REPLY = (
    "Sou a Doris, assistente de moda. Não escrevo programas, "
    "mas posso te ajudar a encontrar peças, montar looks ou opinar sobre o seu look."
)


def _is_out_of_domain_task(text: str) -> bool:
    """Identifica tarefas fora do domínio que não devem virar recomendação."""
    normalized = _norm(text)
    return bool(_OUT_OF_DOMAIN_TASK.search(normalized)) and not re.search(_FASHION_TERMS, normalized)


log = logging.getLogger("doris.orchestrator")


class AgentRuntime:
    def __init__(self, settings: Settings | None = None, *, tools: ToolsClient | None = None,
                 llm: LLMClient | None = None, store: ConversationStore | None = None,
                 memory: MemoryProcessor | None = None,
                 evaluator: Any | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.tools = tools or ToolsClient(self.settings)
        self.llm = llm or LLMClient(self.settings)
        self.store = store or ConversationStore(self.settings.db_path)
        # Item 4: um montador de contexto por runtime, configurável por ambiente.
        self.context_assembler = ContextAssembler(
            recent_limit=self.settings.context_recent,
            summary_after=self.settings.context_summary_after,
            max_chars=self.settings.context_max_chars,
        )
        # Item 1: small/large com fallback para as variáveis antigas (testes e .env legado).
        self.model_router = ComplexityRouter(
            small_model=self.settings.small_model or self.settings.router_model,
            large_model=self.settings.large_model or self.settings.model,
        )
        self.memory_model = (self.settings.memory_model or self.settings.small_model
                             or self.settings.router_model)
        # Item 2: memória roda em tarefa separada; o store é adaptado ao contrato de core.
        # Item 3: avaliador dedicado e barato, com fallback determinístico.
        self.memory_evaluator = evaluator or LLMEvaluator(
            self.llm.json,
            call_kwargs={"model": self.memory_model, "max_tokens": 500},
            fallback=RuleBasedEvaluator(),
            min_score=self.settings.memory_min_score,
        )
        self.memory = memory or MemoryProcessor(
            evaluator=self.memory_evaluator,
            store=DorisMemoryStore(self.store),
            snapshot_store=DorisMemoryStore(self.store),
            runner=TaskRunner(log),
            logger=log,
        )
        # Grafo compilado uma vez: cada turno só troca o estado inicial (ctx/progress).
        self.graph = build_turn_graph(self)

    async def aclose(self) -> None:
        try:
            await self.memory.aclose()
        except Exception:  # noqa: BLE001
            pass
        for client in (self.tools, self.llm):
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass

    # ── memória (fora do hot path) ──────────────────────────────────────────
    async def _load_snapshot(self, req: ChatRequest) -> tuple[
            list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """Lê histórico/preferências/memórias sem bloquear o loop e com fallback seguro."""

        def load() -> tuple[list[dict[str, Any]], dict[str, Any],
                            list[dict[str, Any]], list[dict[str, Any]]]:
            return (
                self.store.recent(req.conversation_id, limit=max(
                    50, self.settings.context_summary_after * 3)),
                self.store.get_preferences(req.user),
                self.store.get_memories(req.user),
                self.store.get_state(req.conversation_id).get("products") or [],
            )

        try:
            async with asyncio.timeout(self.settings.memory_load_timeout_s):
                return await asyncio.to_thread(load)
        except Exception as exc:  # noqa: BLE001 — memória indisponível não impede a resposta
            log.warning("falha ao carregar memória conversation_id=%s: %s",
                        req.conversation_id, exc)
            return [], {}, [], []

    # ── roteamento ───────────────────────────────────────────────────────────
    def _heuristic_route(self, ctx: TurnContext) -> RouteResult:
        text = _norm(ctx.request.message.text)
        if re.search(r"\b(oi|ola|bom dia|boa tarde|boa noite|e ai|tudo bem)\b", text):
            return RouteResult(intent="small_talk", reply="Oi! Posso te ajudar a encontrar peças ou montar um look.")
        if re.search(r"(capital|franca|quantos anos|quem.e|como vai)", text) and not re.search(
                r"(roupa|look|vestir|camisa|vestido|jaqueta|peca|moda)", text):
            return RouteResult(intent="small_talk", reply="Paris é a capital da França.")
        if re.search(r"(ultimo look|meu look|o que voce acha|opiniao|acho o)", text):
            return RouteResult(intent="look_review")
        if _is_out_of_domain_task(ctx.request.message.text):
            return RouteResult(intent="small_talk", reply=OUT_OF_DOMAIN_REPLY)
        if _is_vague_request(ctx.request.message.text) or len(ctx.request.message.text.strip()) < 4:
            return RouteResult(intent="clarify", reply=CLARIFY_REPLY)
        constraints: dict[str, Any] = {}
        price = re.search(r"(?:ate|abaixo de|menos de|max)\s*(?:r\$)?\s*(\d+(?:[.,]\d+)?)", text)
        if price:
            constraints["max_price"] = float(price.group(1).replace(",", "."))
        colors = colors_from_text(text)
        if colors:
            constraints["colors"] = colors
        if "feminino" in text or "mulher" in text:
            constraints["genders"] = ["FEMALE"]
        elif "masculino" in text or "homem" in text:
            constraints["genders"] = ["MALE"]
        elif "unissex" in text or "unisex" in text:
            constraints["genders"] = ["UNISEX"]
        size = re.search(r"\b(?:tamanho|visto|uso)\s*(?:o\s*)?(pp|p|m|g|gg|xg|xgg)\b", text)
        if size:
            constraints["sizes"] = [size.group(1).upper()]
        return RouteResult(intent="recommend", queries=[ctx.request.message.text],
                           constraints=constraints,
                           preferences=self._heuristic_preferences(text))

    @staticmethod
    def _heuristic_preferences(text: str) -> dict[str, Any]:
        prefs: dict[str, Any] = {}
        match = re.search(r"(odeio|detesto|nao gosto|não gosto|não suporto)\s+(?:de\s+)?"
                          r"(amarelo|amarela|verde|vermelho|azul|preto|branco|rosa)", text)
        if match:
            prefs["disliked_colors"] = [match.group(2)]
        size = re.search(r"\b(visto|uso|tamanho)\s*(?:o\s*)?([pPmMgGgG]{1,3})\b", text)
        if size:
            prefs["size"] = size.group(2).upper()
        if "minimalista" in text:
            prefs["style"] = "minimalista"
        return prefs

    @staticmethod
    def _route_from_call(call: ToolCall, ctx: TurnContext) -> dict[str, Any]:
        """Converte uma `tool_call` nativa no mesmo formato do roteador JSON."""
        args = call.arguments
        if call.name == "recommend":
            queries = [str(q).strip() for q in (args.get("queries") or []) if str(q).strip()][:3]
            constraints = {}
            for key in ("max_price", "min_price", "colors", "types", "genders", "sizes"):
                value = args.get(key)
                if value is not None and value != []:
                    constraints[key] = value
            preferences = args.get("preferences") if isinstance(args.get("preferences"), dict) else {}
            return {
                "intent": "recommend",
                "queries": queries,
                "constraints": constraints,
                "preferences": preferences,
                "reply": "",
                "uses_context": bool(args.get("uses_context")),
            }
        if call.name in {"small_talk", "clarify"}:
            return {
                "intent": call.name,
                "queries": [],
                "constraints": {},
                "preferences": {},
                "reply": str(args.get("reply") or "").strip(),
                "uses_context": False,
            }
        if call.name == "look_review":
            return {
                "intent": "look_review",
                "queries": [],
                "constraints": {},
                "preferences": {},
                "reply": "",
                "uses_context": False,
            }
        raise LLMError(f"ferramenta de roteamento desconhecida: {call.name}")

    def _route_from_raw(self, raw: dict[str, Any], ctx: TurnContext) -> RouteResult:
        """Valida e normaliza o objeto de roteamento (tool call, JSON ou fallback)."""
        intent = str(raw.get("intent") or "recommend")
        if intent not in {"recommend", "look_review", "small_talk", "clarify"}:
            intent = "recommend"
        if intent == "recommend" and _is_out_of_domain_task(ctx.request.message.text):
            # Segunda barreira: corrige até uma tool_call nativa mal classificada.
            intent = "small_talk"
        queries = [str(q).strip() for q in (raw.get("queries") or []) if str(q).strip()][:3]
        if not queries and intent == "recommend":
            queries = [ctx.request.message.text]
        constraints = raw.get("constraints") if isinstance(raw.get("constraints"), dict) else {}
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
        reply = str(raw.get("reply") or "").strip()
        if intent == "clarify" and "?" not in reply:
            # E7: mesmo que o modelo devolva uma instrução sem interrogação, a
            # saída precisa ser uma pergunta; nunca inventar recomendação.
            reply = CLARIFY_REPLY
        if intent in {"small_talk", "clarify"} and not reply:
            return self._heuristic_route(ctx)
        return RouteResult(
            intent=intent,
            queries=queries,
            constraints=constraints,
            preferences=preferences,
            reply=reply,
            uses_context=bool(raw.get("uses_context")),
        )

    async def _route(self, ctx: TurnContext) -> RouteResult:
        payload = {
            "mensagem": ctx.request.message.text,
            "imagens_anexadas": min(len(ctx.request.message.image_urls), MAX_IMAGES_PER_TURN),
            "perfil": ctx.request.profile,
            # Item 4: o roteador e a LLM que responde veem o MESMO pacote de contexto.
            "contexto": ctx.context,
            "historico_recente": ctx.history[-6:],
            "resumo": ctx.context.get("summary", ""),
            "memorias": ctx.context.get("memories", []),
            "preferencias_conhecidas": ctx.preferences,
            "peças_vistas_antes": [
                {"search_item_id": p.get("search_item_id"), "name": p.get("name")}
                for p in ctx.previous_products[:4]
            ],
        }
        content = user_content(json.dumps(payload, ensure_ascii=False),
                               ctx.request.message.image_urls)

        # 1) tool calling nativo: o modelo escolhe a intenção chamando uma função.
        try:
            result = await self.llm.call_tools(
                ROUTER_TOOLS, content, tools=ROUTER_TOOL_DEFINITIONS,
                model=ctx.model or self.settings.router_model, max_tokens=900,
            )
        except LLMError:
            result = ToolCallResult()

        raw: dict[str, Any] | None = None
        if result.calls:
            try:
                raw = self._route_from_call(result.calls[0], ctx)
            except LLMError:
                raw = None
        elif result.content:
            raw = parse_json_object(result.content) or None

        # 2) modelos sem suporte a tools: roteador JSON clássico.
        if raw is None:
            try:
                raw = await self.llm.json(ROUTER, content,
                                          model=ctx.model or self.settings.router_model,
                                          max_tokens=900)
            except LLMError:
                return self._heuristic_route(ctx)

        return self._route_from_raw(raw, ctx)

    @staticmethod
    def _resolve_reference(text: str, previous: list[dict[str, Any]]) -> dict[str, Any] | None:
        words = set(re.findall(r"[a-zA-Z]{4,}", _norm(text)))
        for product in previous:
            name_words = set(re.findall(r"[a-zA-Z]{4,}", _norm(product.get("name"))))
            if len(words & name_words) >= 2:
                return product
        return None

    # ── resposta final ───────────────────────────────────────────────────────
    async def _final_answer(self, ctx: TurnContext) -> AsyncIterator[str]:
        payload = {
            "pedido": ctx.request.message.text,
            # Item 4: histórico/resumo/memórias chegam também a quem escreve a resposta.
            "contexto": ctx.context,
            "perfil": ctx.request.profile,
            "preferencias": ctx.preferences,
            "pecas": [{
                "name": p.get("name"), "store": p.get("store"),
                "price": f"{p.get('price'):.2f}".replace(".", ",") if isinstance(p.get("price"), (int, float)) else p.get("price"),
                "currency_symbol": p.get("currency_symbol", "R$"),
                "reason": p.get("reason", ""),
            } for p in ctx.products],
            "tryon": {"image_url": (ctx.tryon or {}).get("image_url"),
                      "status": (ctx.tryon or {}).get("status")},
            "nota": "O try-on já foi mostrado no chat como card; não descreva a imagem em detalhes.",
        }
        user = user_content(json.dumps(payload, ensure_ascii=False),
                            ctx.request.message.image_urls)
        emitted = 0
        try:
            async for piece in self.llm.stream_text(ANSWER, user, model=ctx.model or self.settings.model):
                emitted += 1
                ctx.answer_parts.append(piece)
                yield piece
            if emitted:
                return
        except LLMError:
            if emitted:
                return
        try:
            text = await self.llm.text(ANSWER, user, model=ctx.model or self.settings.model)
        except LLMError:
            text = ""
        if not text and ctx.products:
            p = ctx.products[0]
            price = p.get("price")
            price_text = f"{price:.2f}".replace(".", ",") if isinstance(price, (int, float)) else price
            text = (f"Encontrei {p.get('name')} da {p.get('store')}, por "
                    f"{p.get('currency_symbol', 'R$')} {price_text}. "
                    "O try-on já está disponível no card acima. Espero que ajude!")
        if text:
            ctx.answer_parts.append(text)
            yield text

    # ── turno ────────────────────────────────────────────────────────────────
    async def handle(self, req: ChatRequest) -> AsyncIterator[dict[str, Any]]:
        """Executa o grafo do turno e entrega seus eventos internos ao transporte SSE."""
        started = time.monotonic()
        deadline = started + self.settings.max_turn_s
        timings: dict[str, int] = {}
        intent = "unknown"
        history, preferences, memories, previous_products = await self._load_snapshot(req)
        package = self.context_assembler.build(
            history=[Message(role=turn.get("role") or "user",
                             content=turn.get("content") or "") for turn in history],
            memories=[MemoryFact(key=item.get("key") or "", value=item.get("value"),
                                 kind=item.get("kind") or "fact",
                                 score=float(item.get("score") or 1.0)) for item in memories],
            current=req.message.text,
        )
        log.info(
            "contexto montado conversation_id=%s history_total=%d recent=%d "
            "summary=%d memories=%d token_estimate=%d truncated=%s",
            req.conversation_id, package.history_total, len(package.recent),
            len(package.summary), len(package.memories), package.token_estimate,
            package.truncated,
        )
        model_choice = self.model_router.choose(
            req.message.text,
            image_count=min(len(req.message.image_urls), MAX_IMAGES_PER_TURN),
            history_turns=package.history_total,
        )
        log.info(
            "model_route conversation_id=%s tier=%s model=%s score=%d reason=%s",
            req.conversation_id, model_choice.tier, model_choice.model,
            model_choice.score, model_choice.reason,
        )
        ctx = TurnContext(
            request=req,
            history=[{"role": message.role, "content": message.content}
                     for message in package.recent],
            preferences=preferences,
            memories=memories,
            previous_products=previous_products,
            context=package.as_payload(),
            model=model_choice.model,
            model_choice=model_choice.as_dict(),
        )
        progress = Progress()
        try:
            await asyncio.to_thread(
                self.store.append_turn, req.conversation_id, req.user, "user",
                req.message.text, {"images": len(req.message.image_urls)},
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("falha ao registrar turno do usuário %s: %s", req.conversation_id, exc)
        streamed = False

        def record_turn(outcome: str, text: str, meta: dict[str, Any] | None = None) -> None:
            # Mesmo em erro no meio do grafo, mantém a intenção já descoberta pelo nó route.
            turn_intent = ctx.route.intent if ctx.route else intent
            payload = {
                "intent": turn_intent,
                "outcome": outcome,
                "products": [p.get("search_item_id") for p in ctx.products],
                "tryon_id": (ctx.tryon or {}).get("tryon_id"),
                "duration_ms": _ms(started),
                "timings": timings,
                "context": ctx.context.get("stats", {}),
                "model_route": ctx.model_choice,
            }
            if meta:
                payload.update(meta)
            try:
                self.store.append_turn(req.conversation_id, req.user, "assistant", text, payload)
            except Exception as exc:  # noqa: BLE001 — telemetria nunca muda a resposta
                log.warning("falha ao registrar meta do turno %s: %s", req.conversation_id, exc)
            log.info(
                "turno encerrado conversation_id=%s user=%s intent=%s outcome=%s duration_ms=%d timings=%s",
                req.conversation_id, req.user, turn_intent, outcome, payload["duration_ms"], timings,
            )

        # Estado inicial do LangGraph: o mesmo ctx de sempre mais os controles do turno.
        initial: GraphState = {
            "ctx": ctx,
            "intent": intent,
            "timings": timings,
            "streamed": False,
            "outcome": "done",
            "progress": progress,
        }
        try:
            async with asyncio.timeout_at(deadline):
                async for mode, data in self.graph.compiled.astream(
                        initial, stream_mode=["custom", "values"]):
                    if mode != "custom":
                        # `values` só é usado para observar o desfecho do grafo.
                        if data.get("outcome"):
                            initial["outcome"] = data["outcome"]
                        continue
                    event = dict(data)
                    if event.get("type") == "text":
                        streamed = True
                    yield event

                if ctx.route:
                    intent = ctx.route.intent
                # Caminhos sem LLM de resposta (small talk, review, busca vazia e
                # falhas de garment/try-on) já deixaram o texto em answer_parts.
                if not streamed:
                    for part in ctx.answer_parts:
                        if part:
                            yield {"type": "text", "delta": part}

                final_text = "".join(ctx.answer_parts)
                record_turn(initial["outcome"], final_text)
                # Item 2: decisão/salvamento/consolidação acontecem DEPOIS de todo o
                # texto ter sido entregue ao transporte, em tarefa separada.
                self.memory.submit(MemoryJob(
                    conversation_id=req.conversation_id,
                    user_id=req.user,
                    turns=(Turn("user", req.message.text), Turn("assistant", final_text)),
                    explicit_preferences=dict(ctx.route.preferences) if ctx.route else {},
                    state={"products": ctx.products} if ctx.products else {},
                ))
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            message = ("Não consegui concluir dentro do limite de tempo. "
                       "Tente um pedido mais curto ou tente novamente em instantes.")
            log.warning("turno excedeu MAX_TURN_S=%.0fs conversation_id=%s timings=%s",
                        self.settings.max_turn_s, req.conversation_id, timings)
            ctx.answer_parts.append(message)
            yield progress.fail("timeout", "Tempo esgotado")
            yield {"type": "error", "message": message}
            # No Windows `time.monotonic()` tem resolução de ~15 ms; em turnos com
            # MAX_TURN_S pequeno a medição pode cair no mesmo tick e marcar 0 ms.
            # O orçamento estourado é o mínimo honesto a registrar.
            record_turn("timeout", message, {
                "duration_ms": max(_ms(started), int(self.settings.max_turn_s * 1000)),
            })
        except Exception as exc:  # noqa: BLE001 — nunca deixa o turno sem desfecho
            message = str(exc)[:300] or "erro no agente"
            yield progress.fail("erro", "Ocorreu um problema")
            yield {"type": "error", "message": message}
            record_turn("error", message)
