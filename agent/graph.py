"""Grafo LangGraph do turno: roteamento → pipelines → resposta → finalização.

Os módulos em `pipelines/` continuam sendo a unidade de trabalho: cada nó apenas
liga o estado do grafo ao pipeline correspondente e repassa seus eventos internos
para o stream `custom` do LangGraph. Assim a máquina de estados sai de
`orchestrator.py`, mas a lógica de busca/try-on/a opinião permanece onde já estava.
"""
from __future__ import annotations

import time
from typing import Any, AsyncIterator, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from models import TurnContext
from pipelines import look_review, search as search_pipeline, smalltalk, tryon as tryon_pipeline
from sse import Progress


class GraphState(TypedDict):
    """Estado compartilhado pelos nós do grafo.

    `ctx` é o mesmo `TurnContext` de antes; os pipelines continuam mutando-o.
    Os demais campos substituem as variáveis locais da antiga máquina de estados.
    """

    ctx: TurnContext
    intent: str
    timings: dict[str, int]
    streamed: bool
    outcome: str
    progress: Progress


def _ms(started: float) -> int:
    """Duração da etapa em milissegundos, no mesmo formato usado nos logs."""
    return int((time.monotonic() - started) * 1000)


async def _forward(events: AsyncIterator[dict[str, Any]], writer: Any) -> None:
    """Repassa eventos de um pipeline para o canal `custom` do LangGraph."""
    async for event in events:
        writer(event)


class TurnGraph:
    """Grafo compilado uma vez por runtime e reutilizado em todos os turnos."""

    def __init__(self, runtime: Any) -> None:
        # `runtime` é o AgentRuntime; o tipo é Any para evitar import circular.
        self.runtime = runtime
        self.compiled: CompiledStateGraph = self._build()

    def _build(self) -> CompiledStateGraph:
        """Declara nós e arestas condicionais que substituem o `if/else` antigo."""
        builder = StateGraph(GraphState)
        builder.add_node("route", self._route)
        builder.add_node("search", self._search)
        builder.add_node("tryon", self._tryon)
        builder.add_node("review", self._review)
        builder.add_node("small_talk", self._small_talk)
        builder.add_node("answer", self._answer)
        builder.add_node("finalize", self._finalize)

        builder.add_edge(START, "route")
        builder.add_conditional_edges(
            "route", self._route_next,
            {"search": "search", "review": "review", "small_talk": "small_talk"},
        )
        builder.add_conditional_edges(
            "search", self._search_next, {"tryon": "tryon", "finalize": "finalize"},
        )
        builder.add_edge("tryon", "answer")
        builder.add_edge("answer", "finalize")
        builder.add_edge("review", "finalize")
        builder.add_edge("small_talk", "finalize")
        builder.add_edge("finalize", END)
        return builder.compile()

    # ── nós ──────────────────────────────────────────────────────────────────
    async def _route(self, state: GraphState) -> dict[str, Any]:
        """Roteia a intenção e persiste preferências descobertas no pedido."""
        ctx = state["ctx"]
        progress = state["progress"]
        writer = get_stream_writer()
        started = time.monotonic()
        writer(progress.start("route", "Entendendo seu pedido…"))
        ctx.route = await self.runtime._route(ctx)
        state["timings"]["route_ms"] = _ms(started)
        writer(progress.update("route", "Entendido"))
        if ctx.route.preferences:
            self.runtime.store.save_preferences(ctx.request.user, ctx.route.preferences)
            ctx.preferences.update({k: v for k, v in ctx.route.preferences.items() if v})
        return {"intent": ctx.route.intent}

    async def _small_talk(self, state: GraphState) -> dict[str, Any]:
        """Nó fino sobre `pipelines/smalltalk.py`."""
        started = time.monotonic()
        answer = await smalltalk.run(self.runtime.llm, self.runtime.settings, state["ctx"])
        state["ctx"].answer_parts.append(answer)
        state["timings"]["answer_ms"] = _ms(started)
        return {}

    async def _review(self, state: GraphState) -> dict[str, Any]:
        """Nó sobre `pipelines/look_review.py`; eventos de card também são repassados."""
        started = time.monotonic()
        ctx = state["ctx"]
        await _forward(
            look_review.run(self.runtime.llm, self.runtime.tools,
                            self.runtime.settings, ctx, state["progress"]),
            get_stream_writer(),
        )
        state["timings"]["review_ms"] = _ms(started)
        return {}

    async def _search(self, state: GraphState) -> dict[str, Any]:
        """Resolve referências ou delega a busca ao `pipelines/search.py`."""
        started = time.monotonic()
        ctx = state["ctx"]
        progress = state["progress"]
        writer = get_stream_writer()
        previous = self.runtime.store.get_state(ctx.request.conversation_id).get("products") or []
        resolved = (self.runtime._resolve_reference(ctx.request.message.text, previous)
                    if ctx.route and ctx.route.uses_context else None)
        if resolved:
            ctx.products = [resolved]
            writer(progress.start("search", "Usando a peça que mostrei antes…"))
            writer(progress.update("search", "Peça localizada"))
        else:
            await _forward(
                search_pipeline.run(self.runtime.llm, self.runtime.tools,
                                    self.runtime.settings, ctx, progress),
                writer,
            )
        state["timings"]["search_ms"] = _ms(started)

        if not ctx.products:
            # RF-14: não sobrescreve a explicação específica de uma falha em pipeline.
            if not ctx.answer_parts:
                ctx.answer_parts.append(
                    "Não encontrei peças com essas características no catálogo. "
                    "Posso tentar uma busca mais ampla se você quiser.")
        elif not resolved:
            self.runtime.store.save_state(ctx.request.conversation_id, {"products": ctx.products})
        return {}

    async def _tryon(self, state: GraphState) -> dict[str, Any]:
        """Nó sobre `pipelines/tryon.py` (garment, cards e try-on único)."""
        started = time.monotonic()
        await _forward(
            tryon_pipeline.run(self.runtime.tools, state["ctx"], state["progress"]),
            get_stream_writer(),
        )
        state["timings"]["tryon_ms"] = _ms(started)
        return {}

    async def _answer(self, state: GraphState) -> dict[str, Any]:
        """Transmite a resposta final; o fallback determinístico continua no runtime."""
        ctx = state["ctx"]
        if not ctx.products:
            # Falha de garment/try-on limpou os produtos: a explicação já está em answer_parts.
            return {}
        started = time.monotonic()
        streamed = state["streamed"]
        writer = get_stream_writer()
        async for piece in self.runtime._final_answer(ctx):
            streamed = True
            writer({"type": "text", "delta": piece})
        state["timings"]["answer_ms"] = _ms(started)
        return {"streamed": streamed}

    async def _finalize(self, state: GraphState) -> dict[str, Any]:
        """Fecha o turno no grafo; a persistência do log continua no transporte."""
        return {"outcome": "done"}

    # ── roteamento condicional ───────────────────────────────────────────────
    @staticmethod
    def _route_next(state: GraphState) -> str:
        intent = state["ctx"].route.intent if state["ctx"].route else "small_talk"
        if intent == "recommend":
            return "search"
        if intent == "look_review":
            return "review"
        return "small_talk"

    @staticmethod
    def _search_next(state: GraphState) -> str:
        # Sem produtos não há try-on: a mensagem amigável já foi escrita no nó de busca.
        return "tryon" if state["ctx"].products else "finalize"


def build_turn_graph(runtime: Any) -> TurnGraph:
    """Fábrica usada pelo AgentRuntime para expor o grafo já compilado."""
    return TurnGraph(runtime)
