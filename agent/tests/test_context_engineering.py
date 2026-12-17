"""Item 4: a LLM que responde precisa ver o histórico, não só o roteador."""
from __future__ import annotations

import json
from typing import Any

import pytest

from config import Settings
from core.context import ContextAssembler, MemoryFact, Message
from fakes import FakeLLM, FakeTools, route, selected
from models import ChatRequest, IncomingMessage
from orchestrator import AgentRuntime


def text_part(user: Any) -> str:
    if isinstance(user, list):
        return next((str(part.get("text", "")) for part in user
                     if isinstance(part, dict) and part.get("type") == "text"), "")
    return str(user)


class ContextAwareLLM(FakeLLM):
    """Responde usando o fato 'Tóquio' apenas se ele chegou no contexto."""

    async def stream_text(self, system: str, user: Any, **kwargs: Any):
        self.system_prompts.append(system)
        self.llm_inputs.append(("stream", system, user))
        payload = json.loads(text_part(user))
        blob = json.dumps(payload, ensure_ascii=False)
        answer = ("Para Tóquio, escolhi peças leves e confortáveis para a viagem."
                  if "Tóquio" in blob else "Não sei de qual viagem você está falando.")
        for word in answer.split():
            yield word + " "


def make_runtime(tmp_path, llm: FakeLLM) -> AgentRuntime:
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=2, llm_timeout_s=2, max_turn_s=10, max_retries=0,
    )
    return AgentRuntime(settings, llm=llm, tools=FakeTools())


def make_request(text: str, cid: str) -> ChatRequest:
    return ChatRequest(
        user="u_ana", conversation_id=cid,
        profile={"name": "Ana", "gender": "FEMALE", "city": "São Paulo"},
        message=IncomingMessage(text=text),
    )


async def collect(runtime: AgentRuntime, request: ChatRequest) -> list[dict[str, Any]]:
    events = [event async for event in runtime.handle(request)]
    await runtime.memory.wait_idle()
    return events


def final_text(events: list[dict[str, Any]]) -> str:
    return " ".join(" ".join(str(e.get("delta", "")) for e in events
                            if e["type"] == "text").split())


def answer_payload(llm: FakeLLM) -> dict[str, Any]:
    payloads = [json.loads(text_part(user)) for _kind, system, user in llm.llm_inputs
                if "resposta final" in system]
    assert payloads, "a resposta final não foi chamada"
    return payloads[-1]


def test_assembler_summarizes_older_turns_and_respects_budget():
    assembler = ContextAssembler(recent_limit=4, summary_after=8, max_chars=1000)
    history = [Message("user", f"Fato antigo número {i} sobre viagem") for i in range(12)]
    history += [Message("assistant", "Anotado")]
    package = assembler.build(
        history=history,
        memories=[MemoryFact("tamanho", "M", "preference", 1.0)],
        current="Me arruma roupas pra essa viagem",
    )

    assert "Fato antigo número 0" in package.summary
    assert package.history_total == 13
    assert len(package.recent) <= 4
    assert package.current == "Me arruma roupas pra essa viagem"
    assert package.memories[0].value == "M"
    assert package.truncated is True
    assert package.token_estimate <= 1000 / 4 + 2


@pytest.mark.asyncio
async def test_indirect_reference_reaches_final_answer(tmp_path):
    llm = ContextAwareLLM(
        routes=[route("small_talk", reply="Que legal!"),
                route(queries=["camisa de linho branca"])],
        selections=[selected("p01")],
    )
    runtime = make_runtime(tmp_path, llm)

    first = await collect(runtime, make_request("Vou viajar pra Tóquio", "viagem-tokio"))
    assert "Que legal!" in "".join(e.get("delta", "") for e in first if e["type"] == "text")

    second = await collect(runtime, make_request("Me arruma umas roupas pra essa viagem",
                                                 "viagem-tokio"))
    text = final_text(second)
    assert "Tóquio" in text, f"resposta sem contexto: {text}"

    payload = answer_payload(llm)
    blob = json.dumps(payload["contexto"], ensure_ascii=False)
    assert "Vou viajar pra Tóquio" in blob
    assert payload["contexto"]["stats"]["history_total"] >= 2


@pytest.mark.asyncio
async def test_same_message_without_history_does_not_invent_the_fact(tmp_path):
    llm = ContextAwareLLM(routes=[route(queries=["camisa de linho branca"])],
                          selections=[selected("p01")])
    runtime = make_runtime(tmp_path, llm)

    events = await collect(runtime, make_request("Me arruma umas roupas pra essa viagem",
                                                 "sem-historico"))
    text = final_text(events)
    assert "Não sei de qual viagem" in text
