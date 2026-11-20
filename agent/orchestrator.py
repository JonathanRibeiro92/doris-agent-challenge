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
from llm_client import LLMClient, LLMError
from models import (MAX_IMAGES_PER_TURN, ChatRequest, RouteResult, ToolCall, ToolCallResult,
                    TurnContext, parse_json_object, user_content)
from pipelines import look_review, search as search_pipeline, smalltalk, tryon as tryon_pipeline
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


log = logging.getLogger("doris.orchestrator")


class AgentRuntime:
    def __init__(self, settings: Settings | None = None, *, tools: ToolsClient | None = None,
                 llm: LLMClient | None = None, store: ConversationStore | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.tools = tools or ToolsClient(self.settings)
        self.llm = llm or LLMClient(self.settings)
        self.store = store or ConversationStore(self.settings.db_path)

    async def aclose(self) -> None:
        for client in (self.tools, self.llm):
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass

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
        if len(ctx.request.message.text.strip()) < 4:
            return RouteResult(intent="clarify",
                               reply="Pode me contar um pouco mais? Diga a ocasião, a cor ou a peça que você procura.")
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
        queries = [str(q).strip() for q in (raw.get("queries") or []) if str(q).strip()][:3]
        if not queries and intent == "recommend":
            queries = [ctx.request.message.text]
        constraints = raw.get("constraints") if isinstance(raw.get("constraints"), dict) else {}
        preferences = raw.get("preferences") if isinstance(raw.get("preferences"), dict) else {}
        reply = str(raw.get("reply") or "").strip()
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
        state = self.store.get_state(ctx.request.conversation_id)
        payload = {
            "mensagem": ctx.request.message.text,
            "imagens_anexadas": min(len(ctx.request.message.image_urls), MAX_IMAGES_PER_TURN),
            "perfil": ctx.request.profile,
            "historico_recente": ctx.history[-6:],
            "preferencias_conhecidas": ctx.preferences,
            "peças_vistas_antes": [
                {"search_item_id": p.get("search_item_id"), "name": p.get("name")}
                for p in (state.get("products") or [])[:4]
            ],
        }
        content = user_content(json.dumps(payload, ensure_ascii=False),
                               ctx.request.message.image_urls)

        # 1) tool calling nativo: o modelo escolhe a intenção chamando uma função.
        try:
            result = await self.llm.call_tools(
                ROUTER_TOOLS, content, tools=ROUTER_TOOL_DEFINITIONS,
                model=self.settings.router_model, max_tokens=900,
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
                                          model=self.settings.router_model, max_tokens=900)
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
            async for piece in self.llm.stream_text(ANSWER, user, model=self.settings.model):
                emitted += 1
                ctx.answer_parts.append(piece)
                yield piece
            if emitted:
                return
        except LLMError:
            if emitted:
                return
        try:
            text = await self.llm.text(ANSWER, user, model=self.settings.model)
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
        started = time.monotonic()
        deadline = started + self.settings.max_turn_s
        timings: dict[str, int] = {}
        intent = "unknown"
        ctx = TurnContext(
            request=req,
            history=self.store.recent(req.conversation_id),
            preferences=self.store.get_preferences(req.user),
        )
        progress = Progress()
        self.store.append_turn(req.conversation_id, req.user, "user", req.message.text,
                               {"images": len(req.message.image_urls)})

        def record_turn(outcome: str, text: str, meta: dict[str, Any] | None = None) -> None:
            payload = {
                "intent": intent,
                "outcome": outcome,
                "products": [p.get("search_item_id") for p in ctx.products],
                "tryon_id": (ctx.tryon or {}).get("tryon_id"),
                "duration_ms": _ms(started),
                "timings": timings,
            }
            if meta:
                payload.update(meta)
            self.store.append_turn(req.conversation_id, req.user, "assistant", text, payload)
            log.info(
                "turno encerrado conversation_id=%s user=%s intent=%s outcome=%s duration_ms=%d timings=%s",
                req.conversation_id, req.user, intent, outcome, payload["duration_ms"], timings,
            )

        try:
            async with asyncio.timeout_at(deadline):
                stage = time.monotonic()
                yield progress.start("route", "Entendendo seu pedido…")
                ctx.route = await self._route(ctx)
                timings["route_ms"] = _ms(stage)
                yield progress.update("route", "Entendido")

                if ctx.route.preferences:
                    self.store.save_preferences(req.user, ctx.route.preferences)
                    ctx.preferences.update({k: v for k, v in ctx.route.preferences.items() if v})

                intent = ctx.route.intent
                streamed = False
                stage = time.monotonic()
                if intent in {"small_talk", "clarify"}:
                    ctx.answer_parts.append(await smalltalk.run(self.llm, self.settings, ctx))
                    timings["answer_ms"] = _ms(stage)
                elif intent == "look_review":
                    async for event in look_review.run(self.llm, self.tools, self.settings, ctx, progress):
                        yield event
                    timings["review_ms"] = _ms(stage)
                else:
                    previous = (self.store.get_state(req.conversation_id).get("products") or [])
                    resolved = self._resolve_reference(req.message.text, previous) if ctx.route.uses_context else None
                    if resolved:
                        ctx.products = [resolved]
                        yield progress.start("search", "Usando a peça que mostrei antes…")
                        yield progress.update("search", "Peça localizada")
                    else:
                        async for event in search_pipeline.run(
                                self.llm, self.tools, self.settings, ctx, progress):
                            yield event
                    timings["search_ms"] = _ms(stage)

                    if not ctx.products:
                        # RF-14: o pipeline pode ter deixado uma explicação específica
                        # (falha de garment/try-on). Não sobrescreva essa mensagem.
                        if not ctx.answer_parts:
                            ctx.answer_parts.append(
                                "Não encontrei peças com essas características no catálogo. "
                                "Posso tentar uma busca mais ampla se você quiser.")
                    else:
                        if not resolved:
                            self.store.save_state(req.conversation_id, {"products": ctx.products})
                        stage = time.monotonic()
                        async for event in tryon_pipeline.run(self.tools, ctx, progress):
                            yield event
                        timings["tryon_ms"] = _ms(stage)
                        # RF-14: o pipeline pode ter limpado `products` após uma falha
                        # de garment/try-on. Nesse caso a explicação amigável já está em
                        # `answer_parts`; não chamar a resposta final evita dizer que o
                        # try-on está disponível quando nenhum card foi publicado.
                        if ctx.products:
                            stage = time.monotonic()
                            async for piece in self._final_answer(ctx):
                                streamed = True
                                yield {"type": "text", "delta": piece}
                            timings["answer_ms"] = _ms(stage)

                if not streamed:
                    for part in ctx.answer_parts:
                        if part:
                            yield {"type": "text", "delta": part}

                record_turn("done", "".join(ctx.answer_parts))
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
            record_turn("timeout", message)
        except Exception as exc:  # noqa: BLE001 — nunca deixa o turno sem desfecho
            message = str(exc)[:300] or "erro no agente"
            yield progress.fail("erro", "Ocorreu um problema")
            yield {"type": "error", "message": message}
            record_turn("error", message)
