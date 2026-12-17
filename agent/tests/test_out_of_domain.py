"""Pedidos fora do domínio da moda não podem virar busca, cards ou try-on."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import pytest

from config import Settings
from fakes import FakeLLM, FakeTools, route, selected
from llm_client import LLMError
from models import ChatRequest, IncomingMessage, ToolCall, ToolCallResult
from orchestrator import AgentRuntime, OUT_OF_DOMAIN_REPLY, _is_out_of_domain_task

QUESTION = "você consegue escrever um programa python que gere uma calculadora?"


class OfflineRouterLLM(FakeLLM):
    """Sem OpenRouter: o fallback heurístico precisa proteger o domínio sozinho."""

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


async def _turn(tmp_path: Any, llm: FakeLLM, text: str, cid: str = "offdomain"):
    tools = FakeTools()
    runtime = AgentRuntime(_settings(tmp_path), llm=llm, tools=tools)
    request = ChatRequest(
        user="u_dev", conversation_id=cid, profile={"name": "Dev"},
        message=IncomingMessage(text=text),
    )
    events = [event async for event in runtime.handle(request)]
    await runtime.memory.wait_idle()
    final = " ".join(" ".join(str(e.get("delta", "")) for e in events
                              if e.get("type") == "text").split())
    return runtime, tools, events, final


def _last_meta(runtime: AgentRuntime, cid: str = "offdomain") -> dict[str, Any]:
    with sqlite3.connect(runtime.store.db_path) as conn:
        row = conn.execute(
            "SELECT meta FROM turns WHERE conversation_id = ? AND role = 'assistant' "
            "ORDER BY seq DESC LIMIT 1", (cid,),
        ).fetchone()
    return json.loads(row[0]) if row else {}


@pytest.mark.parametrize(("text", "expected"), [
    (QUESTION, True),
    ("Me escreva um script em Python", True),
    ("Quero uma calculadora em JavaScript", True),
    ("camisa de linho branca", False),
    ("Quero uma camisa com estampa de código de barras", False),
])
def test_detecta_tarefa_fora_do_dominio_sem_sequestrar_pedido_de_moda(text, expected):
    assert _is_out_of_domain_task(text) is expected


@pytest.mark.asyncio
async def test_programa_python_sem_modelo_nao_chama_tools(tmp_path):
    runtime, tools, events, final = await _turn(tmp_path, OfflineRouterLLM(), QUESTION)

    assert final == OUT_OF_DOMAIN_REPLY
    assert tools.calls == []
    assert tools.artifacts == []
    assert "error" not in [e.get("type") for e in events]
    meta = _last_meta(runtime)
    assert meta["intent"] == "small_talk"
    assert meta["outcome"] == "done"


@pytest.mark.asyncio
async def test_programa_python_classificado_como_recommend_eh_corrigido(tmp_path):
    llm = FakeLLM(routes=[route("recommend", queries=["programa python calculadora"])],
                  selections=[selected("p01")])

    runtime, tools, _events, final = await _turn(tmp_path, llm, QUESTION)

    assert final == OUT_OF_DOMAIN_REPLY
    assert tools.calls == []
    assert tools.artifacts == []
    assert _last_meta(runtime)["intent"] == "small_talk"


@pytest.mark.asyncio
async def test_tool_call_nativa_errada_tambem_eh_corrigida(tmp_path):
    llm = FakeLLM(selections=[selected("p01")])
    llm.tool_results.append(ToolCallResult(calls=[ToolCall(
        name="recommend", arguments={"queries": ["programa python calculadora"]},
    )]))

    runtime, tools, _events, final = await _turn(tmp_path, llm, QUESTION)

    assert final == OUT_OF_DOMAIN_REPLY
    assert tools.calls == []
    assert _last_meta(runtime)["intent"] == "small_talk"


@pytest.mark.asyncio
async def test_pedido_de_moda_com_palavra_de_codigo_continua_recomendando(tmp_path):
    text = "Quero uma camisa com estampa de código de barras"
    llm = OfflineRouterLLM(selections=[selected("p01")])

    runtime, tools, _events, _final = await _turn(tmp_path, llm, text)

    assert _last_meta(runtime)["intent"] == "recommend"
    assert any(call == "search_by_text" for call, _payload in tools.calls)
