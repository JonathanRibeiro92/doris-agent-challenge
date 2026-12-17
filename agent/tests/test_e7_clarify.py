"""E7: pedido vago deve gerar pergunta de esclarecimento, nunca recomendação inventada.

Cobre as três rotas de decisão do roteador: heurística offline, roteador JSON e
`tool_calls` nativos. Em todas elas o turno precisa terminar sem chamar tools.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from config import Settings
from fakes import FakeLLM, FakeTools, route
from llm_client import LLMError
from models import ChatRequest, IncomingMessage, ToolCall, ToolCallResult
from orchestrator import AgentRuntime, CLARIFY_REPLY


class OfflineRouterLLM(FakeLLM):
    """Sem OpenRouter: o roteador cai na heurística, mas a seletora ainda responde."""

    async def json(self, system: str, user: Any, **kwargs: Any) -> dict[str, Any]:
        if "roteador" in system:
            raise LLMError("roteador indisponível")
        return await super().json(system, user, **kwargs)


def _settings(tmp_path: Any) -> Settings:
    return Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=2, llm_timeout_s=2, max_turn_s=90, max_retries=0,
    )


async def _turn(tmp_path: Any, llm: FakeLLM, text: str, cid: str = "e7"):
    tools = FakeTools()
    runtime = AgentRuntime(_settings(tmp_path), llm=llm, tools=tools)
    request = ChatRequest(
        user="u_vago", conversation_id=cid, profile={"name": "Visitante"},
        message=IncomingMessage(text=text),
    )
    events = [event async for event in runtime.handle(request)]
    await runtime.memory.wait_idle()
    final = " ".join(" ".join(str(e.get("delta", "")) for e in events
                              if e.get("type") == "text").split())
    return runtime, tools, events, final


def _last_meta(runtime: AgentRuntime, cid: str = "e7") -> dict[str, Any]:
    with sqlite3.connect(runtime.store.db_path) as conn:
        row = conn.execute(
            "SELECT meta FROM turns WHERE conversation_id = ? AND role = 'assistant' "
            "ORDER BY seq DESC LIMIT 1", (cid,),
        ).fetchone()
    return json.loads(row[0]) if row else {}


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "me ajuda",
    "Me ajuda por favor",
    "qualquer coisa",
    "socorro",
    "me indica algo",
    "Alguma coisa?",
    "o que voce tem",
])
async def test_e7_vague_request_offline_asks_question_without_tools(tmp_path, text):
    # Sem modelo, a heurística precisa reconhecer o pedido vago e perguntar.
    runtime, tools, events, final = await _turn(tmp_path, OfflineRouterLLM(), text)

    assert final == CLARIFY_REPLY
    assert "?" in final and "ocasião" in final
    assert tools.calls == []
    assert tools.artifacts == []
    assert "error" not in [e.get("type") for e in events]
    meta = _last_meta(runtime)
    assert meta["intent"] == "clarify"
    assert meta["outcome"] == "done"


@pytest.mark.asyncio
async def test_e7_json_router_keeps_the_model_question(tmp_path):
    question = "Você procura uma peça para qual ocasião?"
    llm = FakeLLM(routes=[route("clarify", reply=question)])

    runtime, tools, _events, final = await _turn(tmp_path, llm, "me ajuda")

    assert final == question
    assert tools.calls == []
    assert _last_meta(runtime)["intent"] == "clarify"


@pytest.mark.asyncio
async def test_e7_native_clarify_without_question_mark_uses_canonical_reply(tmp_path):
    llm = FakeLLM()
    llm.tool_results.append(ToolCallResult(calls=[ToolCall(
        name="clarify", arguments={"reply": "Diga mais sobre o que você quer"},
    )]))

    runtime, tools, _events, final = await _turn(tmp_path, llm, "me ajuda")

    assert final == CLARIFY_REPLY
    assert tools.calls == []
    assert _last_meta(runtime)["intent"] == "clarify"


@pytest.mark.asyncio
async def test_e7_vague_pattern_does_not_capture_request_with_context(tmp_path):
    # Regressão: "algo" sozinho é vago, mas "algo pra um jantar" merece busca.
    runtime, tools, _events, _final = await _turn(
        tmp_path, OfflineRouterLLM(), "Me sugere algo pra um jantar")

    assert _last_meta(runtime)["intent"] == "recommend"
    assert any(call == "search_by_text" for call, _payload in tools.calls)
