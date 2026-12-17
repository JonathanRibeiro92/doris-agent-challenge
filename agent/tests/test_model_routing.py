"""Item 1: classificar complexidade, escolher modelo e registrar o motivo."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from config import Settings
from core.model_routing import ComplexityRouter
from fakes import FakeLLM, FakeTools, route, selected
from models import ChatRequest, IncomingMessage
from orchestrator import AgentRuntime


def router() -> ComplexityRouter:
    return ComplexityRouter("small-m", "large-m")


def test_greetings_and_short_answers_use_small_model():
    for text in ("Oi", "Olá!", "obrigado", "Valeu!"):
        choice = router().choose(text)
        assert choice.tier == "small", text
        assert choice.model == "small-m", text
        assert choice.reason


def test_simple_factual_question_uses_small_model():
    choice = router().choose("Qual a capital da França?")
    assert choice.tier == "small"
    assert "factual" in choice.reason


def test_complex_requests_use_large_model():
    for text in (
        "Me acha uma camisa de linho branca até R$300",
        "Escreva um programa Python que gere uma calculadora",
        "Analise as diferenças entre linho e algodão e me explique qual usar em uma viagem longa",
    ):
        choice = router().choose(text)
        assert choice.tier == "large", text
        assert choice.score > 0, text
        assert choice.reason, text


def test_attachments_and_ambiguity_fall_back_to_large():
    assert router().choose("Olha essa peça", image_count=1).tier == "large"
    assert router().choose("Me explica melhor?").tier == "large"
    assert router().choose("Oi", history_turns=10).tier == "small"  # saudação é inequívoca


class RecordingLLM(FakeLLM):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.models: list[tuple[str, str]] = []

    @staticmethod
    def _stage(system: str, kind: str) -> str:
        return "memory" if "avaliador de memória" in system else kind

    async def call_tools(self, system: str, user: Any, **kwargs: Any):
        self.models.append((self._stage(system, "tools"), str(kwargs.get("model"))))
        return await super().call_tools(system, user, **kwargs)

    async def json(self, system: str, user: Any, **kwargs: Any):
        self.models.append((self._stage(system, "json"), str(kwargs.get("model"))))
        return await super().json(system, user, **kwargs)

    async def text(self, system: str, user: Any, **kwargs: Any):
        self.models.append((self._stage(system, "text"), str(kwargs.get("model"))))
        return await super().text(system, user, **kwargs)

    async def stream_text(self, system: str, user: Any, **kwargs: Any):
        self.models.append((self._stage(system, "stream"), str(kwargs.get("model"))))
        async for piece in super().stream_text(system, user, **kwargs):
            yield piece


def make_runtime(tmp_path, llm: FakeLLM) -> AgentRuntime:
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="large-m", router_model="small-m", small_model="small-m", large_model="large-m",
        db_path=str(tmp_path / "agent.db"), tool_timeout_s=2, llm_timeout_s=2,
        max_turn_s=10, max_retries=0,
    )
    return AgentRuntime(settings, llm=llm, tools=FakeTools())


def make_request(text: str, cid: str) -> ChatRequest:
    return ChatRequest(user="u_ana", conversation_id=cid,
                       profile={"name": "Ana"}, message=IncomingMessage(text=text))


def meta_of(runtime: AgentRuntime, cid: str) -> dict[str, Any]:
    with sqlite3.connect(runtime.store.db_path) as conn:
        row = conn.execute(
            "SELECT meta FROM turns WHERE conversation_id = ? AND role = 'assistant' "
            "ORDER BY seq DESC LIMIT 1", (cid,)
        ).fetchone()
    return json.loads(row[0]) if row else {}


@pytest.mark.asyncio
async def test_simple_turn_calls_only_the_small_model(tmp_path):
    llm = RecordingLLM(routes=[route("small_talk", reply="Oi! Tudo bem?")])
    runtime = make_runtime(tmp_path, llm)

    events = [event async for event in runtime.handle(make_request("oi", "small-turn"))]
    await runtime.memory.wait_idle()

    assert llm.models
    assert {model for _kind, model in llm.models} == {"small-m"}
    assert any(kind == "memory" for kind, _model in llm.models)
    assert "Oi!" in "".join(e.get("delta", "") for e in events if e["type"] == "text")
    assert meta_of(runtime, "small-turn")["model_route"]["tier"] == "small"


@pytest.mark.asyncio
async def test_complex_turn_calls_only_the_large_model(tmp_path):
    llm = RecordingLLM(
        routes=[route(queries=["camisa de linho branca"], constraints={"max_price": 300})],
        selections=[selected("p01")],
    )
    runtime = make_runtime(tmp_path, llm)

    events = [event async for event in runtime.handle(
        make_request("Me acha uma camisa de linho branca até R$300", "large-turn-2"))]
    await runtime.memory.wait_idle()

    assert {model for kind, model in llm.models if kind != "memory"} == {"large-m"}
    # O avaliador de memória é uma LLM separada e barata, mesmo no turno complexo.
    assert ("memory", "small-m") in llm.models
    assert any(kind == "stream" for kind, _model in llm.models)
    assert "error" not in [event["type"] for event in events]
    route_meta = meta_of(runtime, "large-turn-2")["model_route"]
    assert route_meta["tier"] == "large" and route_meta["score"] > 0
