"""Testes da migração RF-15: a orquestração precisa ser um grafo LangGraph real."""
from __future__ import annotations

import pytest
from langgraph.graph.state import CompiledStateGraph

from config import Settings
from fakes import FakeLLM, FakeTools
from orchestrator import AgentRuntime


def test_runtime_exposes_compiled_graph_with_pipeline_nodes(tmp_path):
    # Os nós com nomes de pipeline garantem que a migração não virou um "grafo de uma etapa":
    # busca, try-on, review e small talk continuam sendo unidades independentes.
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=1, llm_timeout_s=1, max_turn_s=10, max_retries=0,
    )
    runtime = AgentRuntime(settings, llm=FakeLLM(), tools=FakeTools())

    assert isinstance(runtime.graph.compiled, CompiledStateGraph)
    nodes = set(runtime.graph.compiled.get_graph().nodes)
    assert {"route", "search", "tryon", "review", "small_talk", "answer", "finalize"} <= nodes
