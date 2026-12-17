"""Item 5: as peças de `core/` funcionam em um domínio completamente diferente."""
from __future__ import annotations

import json
import logging
from typing import Any, Sequence

import pytest

from core import (ComplexityRouter, ContextAssembler, LLMEvaluator, MemoryCandidate,
                  MemoryDecision, MemoryFact, MemoryJob, MemoryProcessor, Message,
                  RuleBasedEvaluator, TaskRunner, Turn)


def test_context_and_routing_work_for_automotive_diagnosis():
    assembler = ContextAssembler(recent_limit=4, summary_after=8, max_chars=2000)
    package = assembler.build(
        history=[
            Message("user", "Meu carro é um Golf 1.6 TDI, ano 2019"),
            Message("assistant", "Anotado. Vou usar esse veículo como referência."),
        ],
        memories=[MemoryFact("veiculo", "Golf 1.6 TDI", "fact", 1.0)],
        current="Ele acendeu a luz de falha; analise os códigos P0420 e P0300",
    )

    blob = json.dumps(package.as_payload(), ensure_ascii=False)
    assert "Golf 1.6 TDI" in blob
    assert "P0420" in blob
    assert package.memories[0].value == "Golf 1.6 TDI"

    router = ComplexityRouter("small-m", "large-m")
    assert router.choose("oi").tier == "small"
    assert router.choose("Obrigado!").tier == "small"
    assert router.choose(
        "Analise os códigos P0420 e P0300 e explique a relação com a sonda lambda"
    ).tier == "large"


class InMemoryStore:
    def __init__(self) -> None:
        self.saved: list[MemoryCandidate] = []
        self.audits: list[MemoryDecision] = []
        self.snapshots: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []

    def save(self, user_id: str, candidates: Sequence[MemoryCandidate]) -> None:
        self.saved.extend(candidates)

    def log_decisions(self, conversation_id: str, user_id: str,
                      decision: MemoryDecision) -> None:
        self.audits.append(decision)

    def save_snapshot(self, conversation_id: str, user_id: str,
                      preferences: dict[str, Any], state: dict[str, Any]) -> None:
        self.snapshots.append((conversation_id, user_id, preferences, state))


class DiagnosticCompleter:
    SYSTEM_HINT = "avaliador de diagnóstico automotivo"

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any, dict[str, Any]]] = []

    async def json(self, system: str, user: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((system, user, kwargs))
        payload = json.loads(user)
        assert "Golf" in json.dumps(payload, ensure_ascii=False)
        return {
            "save": [{"kind": "fact", "key": "codigo_p0420", "value": "P0420",
                      "reason": "falta de eficiência do catalisador", "score": 0.9}],
            "discard": [{"text": "oi", "reason": "saudação do técnico"}],
        }


@pytest.mark.asyncio
async def test_memory_processor_runs_in_an_automotive_agent():
    store = InMemoryStore()
    completer = DiagnosticCompleter()
    evaluator = LLMEvaluator(
        completer, call_kwargs={"model": "small-m"},
        fallback=RuleBasedEvaluator(),
        system="Você é um avaliador de diagnóstico automotivo. Guarde fatos duráveis do veículo.",
    )
    memory = MemoryProcessor(evaluator, store, snapshot_store=store,
                             runner=TaskRunner(), logger=logging.getLogger("test.reuse"))

    memory.submit(MemoryJob(
        conversation_id="os-123", user_id="mecanico-1",
        turns=(Turn("user", "Meu Golf está com P0420"),
               Turn("assistant", "Vou verificar a sonda lambda.")),
        explicit_preferences={"oficina": "preferida"},
        state={"ultimo_codigo": "P0420"},
    ))
    assert await memory.wait_idle(timeout=1.0)

    assert [c.key for c in store.saved] == ["codigo_p0420"]
    assert store.audits[0].discarded[0]["reason"] == "saudação do técnico"
    assert store.snapshots[0][0] == "os-123"
    assert completer.calls[0][2]["model"] == "small-m"
    assert DiagnosticCompleter.SYSTEM_HINT in completer.calls[0][0]
