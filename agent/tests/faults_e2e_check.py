"""Valida E1–E3 com o proxy real e o agente real, sem chamar a OpenRouter.

Roda em processo separado (ver `test_faults_e2e.py`) porque `proxy/app` e
`agent/app.py` têm o mesmo nome de módulo. No Windows, `PYTHONUTF8=1` é necessário
para o proxy ler os seeds acentuados.
"""
from __future__ import annotations

import asyncio
import gc
import json
import logging
import sys
import tempfile
import types
import uuid
from dataclasses import replace
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO / "agent"
PROXY_DIR = REPO / "proxy"

# Ordem importa: `agent/` primeiro para `import app` ser o servidor do agente.
sys.path[:0] = [str(AGENT_DIR), str(AGENT_DIR / "tests"), str(PROXY_DIR)]

import app as agent_app_module  # noqa: E402
from config import Settings  # noqa: E402
from fakes import FakeLLM, route, selected  # noqa: E402
from orchestrator import AgentRuntime  # noqa: E402
from tools_client import ToolsClient  # noqa: E402

# Após guardar a referência ao app do agente, troca `app` pelo pacote do proxy.
proxy_package = types.ModuleType("app")
proxy_package.__path__ = [str(PROXY_DIR / "app")]
sys.modules["app"] = proxy_package
from app.main import create_app  # noqa: E402
from app.settings import Settings as ProxySettings  # noqa: E402

FAULTS_FILE = AGENT_DIR / "faults" / "e1-e3.json"
logging.getLogger("httpx").setLevel(logging.WARNING)


def events_from(raw: str) -> list[dict]:
    """Converte o SSE do proxy em eventos; ignora o marcador final [DONE]."""
    events = []
    for line in raw.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:]
        if payload != "[DONE]":
            events.append(json.loads(payload))
    return events


def text_of(events: list[dict]) -> str:
    return "".join(e.get("delta", "") for e in events if e.get("type") == "text")


def failed_step(events: list[dict], prefix: str) -> bool:
    """Feedback de etapa com state=error, sem transformar o turno em erro SSE."""
    return any(e.get("type") == "feedback" and str(e.get("id", "")).startswith(prefix)
               and e.get("state") == "error" for e in events)


async def run_turn(client: httpx.AsyncClient, runtime: AgentRuntime,
                   llm: FakeLLM, message: str) -> tuple[list[dict], list[dict]]:
    """Envia um turno pelo proxy e devolve os eventos e as chamadas de tool do /admin/log."""
    runtime.llm = llm
    cid = f"fault-{uuid.uuid4().hex}"
    response = await client.post("/chat", json={
        "user_id": "u_ana", "conversation_id": cid, "message": message,
    })
    assert response.status_code == 200, response.text
    events = events_from(response.text)
    assert events[-1].get("type") == "done", events
    assert not [e for e in events if e.get("type") == "error"], events

    log = (await client.get("/admin/log", params={"conversation_id": cid})).json()
    assert len(log["turns"]) == 1, log
    assert log["turns"][0]["outcome"] == "done", log
    return events, [c for turn in log["turns"] for c in turn["calls"]]


async def main() -> None:
    assert FAULTS_FILE.is_file(), FAULTS_FILE
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        proxy_settings = replace(
            ProxySettings(), db_path=str(tmp_path / "proxy.db"),
            latency_scale=0.0, faults_file=FAULTS_FILE,
        )
        settings = Settings(
            proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
            model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
            tool_timeout_s=5, llm_timeout_s=5, max_turn_s=30, max_retries=1,
        )
        proxy = create_app(proxy_settings,
                           agent_transport=httpx.ASGITransport(agent_app_module.app))
        runtime = AgentRuntime(settings, tools=ToolsClient(settings, httpx.AsyncClient(
            transport=httpx.ASGITransport(proxy), base_url="http://proxy")), llm=FakeLLM())
        agent_app_module._runtime = runtime

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(proxy),
                                         base_url="http://proxy") as client:
                # E1: a busca vazia deve virar texto amigável, não erro SSE.
                events, calls = await run_turn(client, runtime, FakeLLM(
                    routes=[route(queries=["camisa xadrez inexistente"])],
                    selections=[selected("p01")]), "Camisa xadrez inexistente")
                searches = [c for c in calls if c["tool"] == "search_by_text"]
                assert len(searches) == 2, searches  # query original + reformulação
                assert all(c["status"] == 200 and c["response"]["data"]["products"] == []
                           for c in searches), searches
                assert "Não encontrei" in text_of(events), events
                assert failed_step(events, "search"), events
                e1 = {"buscas_vazias": len(searches), "texto": text_of(events)[:80]}

                # E2: 503 retryable deve tentar 2 vezes (TOOL_MAX_RETRIES=1) e desistir.
                events, calls = await run_turn(client, runtime, FakeLLM(
                    routes=[route(queries=["camisa de linho branca premium"])],
                    selections=[selected("p02")]), "Camisa de linho branca premium")
                garments = [c for c in calls if c["tool"] == "garment_creation"]
                assert len(garments) == 2, garments
                assert all(c["status"] == 503
                           and c["response"]["error"]["code"] == "upstream_timeout"
                           and c["response"]["error"]["retryable"] is True
                           for c in garments), garments
                assert not [c for c in calls if c["tool"] == "tryon"], calls
                assert "Não consegui preparar" in text_of(events), events
                assert failed_step(events, "garment"), events
                e2 = {"tentativas_garment": len(garments), "texto": text_of(events)[:80]}

                # E3: erro não retryable executa uma vez, sem loop e sem erro SSE.
                events, calls = await run_turn(client, runtime, FakeLLM(
                    routes=[route(queries=["camisa de linho branca"])],
                    selections=[selected("p01")]), "Camisa de linho branca")
                tryons = [c for c in calls if c["tool"] == "tryon"]
                assert len(tryons) == 1, tryons
                assert tryons[0]["status"] == 422, tryons
                assert tryons[0]["response"]["error"]["code"] == "not_found", tryons
                assert tryons[0]["response"]["error"]["retryable"] is False, tryons
                assert "Não consegui gerar o try-on" in text_of(events), events
                assert failed_step(events, "tryon"), events
                e3 = {"tentativas_tryon": len(tryons), "texto": text_of(events)[:80]}
        finally:
            await runtime.aclose()
            await proxy.state.agent.aclose()
            # O Store do proxy mantém a conexão SQLite aberta; no Windows isso
            # impediria o TemporaryDirectory de apagar o arquivo.
            proxy.state.store.db.close()
            gc.collect()  # libera conexões locais do ConversationStore antes da limpeza

    print("SUMMARY " + json.dumps({"E1": e1, "E2": e2, "E3": e3}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
