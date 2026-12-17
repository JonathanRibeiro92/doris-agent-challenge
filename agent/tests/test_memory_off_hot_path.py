"""Item 2: memória não atrasa nem derruba a resposta ao usuário."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Sequence

import pytest

from config import Settings
from core.memory import (MemoryCandidate, MemoryDecision, MemoryJob, MemoryProcessor,
                         MemoryStore, RuleBasedEvaluator, Turn)
from core.tasks import TaskRunner
from doris_memory import DorisMemoryStore
from fakes import FakeLLM, FakeTools, route, selected
from models import ChatRequest, IncomingMessage
from orchestrator import AgentRuntime

log = __import__("logging").getLogger("test.memory")


class BlockingEvaluator:
    """Só termina quando o teste liberar — expõe qualquer espera no hot path."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def evaluate(self, turns: Sequence[Turn],
                       context: dict[str, Any] | None = None) -> MemoryDecision:
        self.started.set()
        await self.release.wait()
        return MemoryDecision(saved=(MemoryCandidate(
            "fact", "plano_viagem", "Tóquio", "declarado pelo avaliador", 0.8),),
            discarded=({"text": "oi", "reason": "saudação"},))


class BrokenStore(MemoryStore):
    def save(self, user_id: str, candidates: Sequence[MemoryCandidate]) -> None:
        raise RuntimeError(" SQLite indisponível ")

    def log_decisions(self, conversation_id: str, user_id: str,
                      decision: MemoryDecision) -> None:
        raise RuntimeError(" auditoria indisponível ")


class BrokenEvaluator:
    async def evaluate(self, turns: Sequence[Turn],
                       context: dict[str, Any] | None = None) -> MemoryDecision:
        raise RuntimeError(" LLM de memória indisponível ")


class BrokenSnapshot:
    def save_snapshot(self, conversation_id: str, user_id: str,
                      preferences: dict[str, Any], state: dict[str, Any]) -> None:
        raise RuntimeError(" snapshot indisponível ")


def make_runtime(tmp_path, *, evaluator: Any = None, store: Any = None,
                 snapshot: Any = None) -> AgentRuntime:
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=2, llm_timeout_s=2, max_turn_s=10, max_retries=0,
    )
    runtime = AgentRuntime(settings, llm=FakeLLM(
        routes=[route("small_talk", reply="Oi!")]), tools=FakeTools())
    if evaluator is not None or store is not None or snapshot is not None:
        runtime.memory = MemoryProcessor(
            evaluator=evaluator or RuleBasedEvaluator(),
            store=store or DorisMemoryStore(runtime.store),
            snapshot_store=snapshot,
            runner=TaskRunner(log), logger=log,
        )
    return runtime


def make_request(cid: str = "async-memory") -> ChatRequest:
    return ChatRequest(user="u_ana", conversation_id=cid, profile={"name": "Ana"},
                       message=IncomingMessage(text="oi"))


@pytest.mark.asyncio
async def test_answer_is_delivered_while_memory_is_still_processing(tmp_path):
    evaluator = BlockingEvaluator()
    runtime = make_runtime(tmp_path, evaluator=evaluator)

    started = time.monotonic()

    async def collect() -> list[dict[str, Any]]:
        return [event async for event in runtime.handle(make_request())]

    events = await asyncio.wait_for(collect(), timeout=1.0)
    await asyncio.sleep(0)  # deixa o task recém-criado iniciar (sem esperar sua conclusão)
    elapsed = time.monotonic() - started

    assert any(e["type"] == "text" and "Oi!" in e.get("delta", "") for e in events)
    assert "error" not in [e["type"] for e in events]
    assert evaluator.started.is_set(), "o job de memória deveria ter sido agendado"
    assert not evaluator.release.is_set()
    assert runtime.memory.runner.pending == 1
    assert elapsed < 0.15, f"a resposta esperou a memória: {elapsed:.3f}s"

    evaluator.release.set()
    assert await runtime.memory.wait_idle(1.0)
    assert any(item["key"] == "plano_viagem" for item in runtime.store.get_memories("u_ana"))
    log_entries = runtime.store.memory_log("async-memory")
    assert any(e["action"] == "save" for e in log_entries)
    assert any(e["action"] == "discard" and "saudação" in e["reason"] for e in log_entries)


@pytest.mark.asyncio
async def test_memory_failures_never_change_the_answer(tmp_path):
    runtime = make_runtime(tmp_path, evaluator=BrokenEvaluator(), store=BrokenStore(),
                           snapshot=BrokenSnapshot())

    events = await asyncio.wait_for(
        collect_events(runtime), timeout=1.0)
    await runtime.memory.wait_idle(1.0)

    assert any(e["type"] == "text" and "Oi!" in e.get("delta", "") for e in events)
    assert "error" not in [e["type"] for e in events]


async def collect_events(runtime: AgentRuntime) -> list[dict[str, Any]]:
    return [event async for event in runtime.handle(make_request("broken-memory"))]
