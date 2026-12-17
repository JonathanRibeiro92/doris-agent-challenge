"""Item 3: avaliar o que vale guardar, com critérios e decisão auditável."""
from __future__ import annotations

import logging
from typing import Any, Sequence

import pytest

from config import Settings
from core.memory import (LLMEvaluator, MemoryCandidate, MemoryDecision,
                         RuleBasedEvaluator, Turn)
from fakes import FakeLLM, FakeTools, route
from models import ChatRequest, IncomingMessage
from orchestrator import AgentRuntime


class StubCompleter:
    def __init__(self, result: dict[str, Any] | None = None,
                 error: Exception | None = None) -> None:
        self.result = result or {}
        self.error = error
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    async def json(self, system: str, user: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((system, user, kwargs))
        if self.error:
            raise self.error
        return self.result


@pytest.mark.asyncio
async def test_llm_evaluator_applies_threshold_and_keeps_reasons():
    completer = StubCompleter({
        "save": [
            {"kind": "preference", "key": "disliked_colors", "value": ["amarelo"],
             "reason": "aversão declarada", "score": 0.9},
            {"kind": "fact", "key": "boato", "value": "talvez",
             "reason": "incierto", "score": 0.2},
        ],
        "discard": [{"text": "oi", "reason": "saudação passageira"}],
    })
    evaluator = LLMEvaluator(completer, call_kwargs={"model": "small-m"}, min_score=0.5)

    decision = await evaluator.evaluate([Turn("user", "odeio amarelo")])

    assert [c.key for c in decision.saved] == ["disliked_colors"]
    assert decision.saved[0].reason == "aversão declarada"
    assert any("0.20" in d["reason"] for d in decision.discarded)
    assert any(d["text"] == "oi" for d in decision.discarded)
    assert completer.calls[0][2]["model"] == "small-m"
    assert "avaliador de memória" in completer.calls[0][0]


@pytest.mark.asyncio
async def test_llm_evaluator_falls_back_to_rules_on_error():
    evaluator = LLMEvaluator(StubCompleter(error=RuntimeError("429")),
                             fallback=RuleBasedEvaluator())

    decision = await evaluator.evaluate([Turn("user", "Odeio amarelo e visto M")])

    keys = {c.key for c in decision.saved}
    assert {"disliked_colors", "size"} <= keys


@pytest.mark.asyncio
async def test_rule_evaluator_separates_durable_facts_from_noise():
    decision = await RuleBasedEvaluator().evaluate([
        Turn("user", "Vou viajar pra Tóquio"),
        Turn("user", "Odeio amarelo, visto M e curto estilo minimalista"),
        Turn("user", "oi"),
        Turn("user", "Qual a capital da França?"),
        Turn("assistant", "Paris é a capital da França."),
    ])

    saved = {(c.kind, c.key): c.value for c in decision.saved}
    assert saved[("fact", "plano_viagem")] == "Tóquio"
    assert saved[("preference", "disliked_colors")] == ["amarelo"]
    assert saved[("preference", "size")] == "M"
    assert saved[("preference", "style")] == "minimalista"
    reasons = " ".join(str(d["reason"]) for d in decision.discarded)
    assert "saudação" in reasons and "pergunta pontual" in reasons


class ModelRecordingLLM(FakeLLM):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.memory_models: list[str] = []

    async def json(self, system: str, user: Any, **kwargs: Any) -> dict[str, Any]:
        if "avaliador de memória" in system:
            self.memory_models.append(str(kwargs.get("model")))
        return await super().json(system, user, **kwargs)


@pytest.mark.asyncio
async def test_turn_audits_saved_and_discarded_decisions(tmp_path, caplog):
    llm = ModelRecordingLLM(routes=[route("small_talk", reply="Legal!"),
                                    route("small_talk", reply="Oi!")])
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="large-m", router_model="small-m", small_model="small-m", large_model="large-m",
        memory_model="small-m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=2, llm_timeout_s=2, max_turn_s=10, max_retries=0,
    )
    runtime = AgentRuntime(settings, llm=llm, tools=FakeTools())

    def request(text: str) -> ChatRequest:
        return ChatRequest(user="u_ana", conversation_id="audit-1", profile={"name": "Ana"},
                           message=IncomingMessage(text=text))

    with caplog.at_level(logging.INFO, logger="doris.orchestrator"):
        for text in ("Vou viajar pra Tóquio", "oi"):
            events = [event async for event in runtime.handle(request(text))]
            await runtime.memory.wait_idle()
            assert "error" not in [event["type"] for event in events]

    assert llm.memory_models == ["small-m", "small-m"]
    facts = runtime.store.get_memories("u_ana")
    assert any(f["key"] == "plano_viagem" and f["value"] == "Tóquio" for f in facts)

    audit = runtime.store.memory_log("audit-1")
    assert any(e["action"] == "save" and e["key"] == "plano_viagem"
               and "plano" in e["reason"] for e in audit)
    assert any(e["action"] == "discard" and "saudação" in e["reason"] for e in audit)
    assert "action=save" in caplog.text and "action=discard" in caplog.text
