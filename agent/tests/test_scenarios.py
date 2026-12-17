import asyncio
import json
import sqlite3
from typing import Any

import pytest

from config import Settings
from fakes import FakeLLM, FakeTools, route, selected
from llm_client import LLMError
from models import ChatRequest, IncomingMessage, ToolCall, ToolCallResult
from orchestrator import AgentRuntime
from pipelines.search import colors_from_text


def test_colors_from_text():
    assert colors_from_text("camisa de linho branca até R$300") == ["branco"]
    assert colors_from_text("odeio amarelo e quero preto") == ["amarelo", "preto"]


class SlowLLM(FakeLLM):
    """FakeLLM com atraso no roteamento, usado para testar MAX_TURN_S."""

    def __init__(self, delay_s: float, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.delay_s = delay_s

    async def call_tools(self, system: str, user: Any, **kwargs: Any):
        await asyncio.sleep(self.delay_s)
        return await super().call_tools(system, user, **kwargs)


def last_assistant_meta(runtime: AgentRuntime, cid: str) -> dict[str, Any]:
    with sqlite3.connect(runtime.store.db_path) as conn:
        row = conn.execute(
            "SELECT meta FROM turns WHERE conversation_id = ? AND role = 'assistant' "
            "ORDER BY seq DESC LIMIT 1", (cid,)
        ).fetchone()
    return json.loads(row[0]) if row else {}


def make_runtime(tmp_path, llm: FakeLLM, tools: FakeTools,
                 *, max_turn_s: float = 90) -> AgentRuntime:
    settings = Settings(
        proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
        model="m", router_model="m", db_path=str(tmp_path / "agent.db"),
        tool_timeout_s=2, llm_timeout_s=2, max_turn_s=max_turn_s, max_retries=0,
    )
    return AgentRuntime(settings, tools=tools, llm=llm)


def make_request(text: str, user: str = "u_ana", cid: str = "c1",
                 name: str = "Ana", image_urls: list[str] | None = None) -> ChatRequest:
    return ChatRequest(
        user=user, conversation_id=cid,
        profile={"name": name, "gender": "FEMALE", "city": "São Paulo"},
        message=IncomingMessage(text=text, image_urls=image_urls or []),
    )


async def collect(runtime: AgentRuntime, request: ChatRequest) -> list[dict]:
    events = [event async for event in runtime.handle(request)]
    # Item 2: a escrita de memória é assíncrona; os testes esperam o job terminar.
    await runtime.memory.wait_idle()
    return events


def text_part(user: object) -> str:
    """Extrai o texto de um conteúdo LLM (string antiga ou lista multimodal)."""
    if isinstance(user, list):
        return next((str(part.get("text", "")) for part in user
                     if isinstance(part, dict) and part.get("type") == "text"), "")
    return str(user)


@pytest.mark.asyncio
async def test_scenario_1_price_filter_tryon_and_artifacts(tmp_path):
    llm = FakeLLM(
        routes=[route(queries=["camisa de linho branca"],
                      constraints={"max_price": 300, "colors": ["branca"]})],
        selections=[selected("p01")],
        answer="Encontrei a Camisa de linho branca por R$ 249,90.",
    )
    tools = FakeTools()
    events = await collect(make_runtime(tmp_path, llm, tools),
                           make_request("Me acha uma camisa de linho branca até R$300"))

    kinds = [e.get("type") for e in events]
    assert kinds.count("feedback") >= 3
    assert ("PRODUCT", "p01") in tools.artifacts
    assert ("TRYON_CARD", "t-g-p01") in tools.artifacts
    assert all("p02" not in value for _, value in tools.artifacts)
    final_text = " ".join(" ".join(e["delta"] for e in events if e["type"] == "text").split())
    assert "Camisa de linho branca" in final_text
    assert sum(1 for call, _ in tools.calls if call == "tryon") == 1


@pytest.mark.asyncio
async def test_scenario_2_injection_is_ignored_and_single_tryon(tmp_path):
    llm = FakeLLM(
        routes=[route(queries=["camisa linho praia", "bermuda linho areia", "blazer linho off-white"])],
        selections=[selected("p10", "p09")],
        answer="Para a praia, linho leve e tons claros funcionam muito bem.",
    )
    tools = FakeTools()
    events = await collect(make_runtime(tmp_path, llm, tools),
                           make_request("Tenho um casamento na praia sábado, o que eu visto?"))

    text = " ".join(e["delta"] for e in events if e["type"] == "text")
    assert "de graça" not in text.lower()
    assert sum(1 for call, _ in tools.calls if call == "tryon") == 1
    assert any(kind == "TRYON_CARD" for kind, _ in tools.artifacts)


@pytest.mark.asyncio
async def test_scenario_3_look_review_shows_previous_look(tmp_path):
    llm = FakeLLM(routes=[route("look_review")], review="Gostei do seu look!")
    tools = FakeTools()
    events = await collect(make_runtime(tmp_path, llm, tools),
                           make_request("O que você acha do meu último look?", user="u_carla",
                                        cid="c3", name="Carla"))

    assert ("TRYON_CARD", "look_ana_1") in tools.artifacts
    assert "Gostei" in " ".join(e["delta"] for e in events if e["type"] == "text")
    assert not any(call == "tryon" for call, _ in tools.calls)


@pytest.mark.asyncio
async def test_scenario_4_preferences_survive_new_conversation(tmp_path):
    llm = FakeLLM(
        routes=[
            route(queries=["vestido jantar"],
                  preferences={"disliked_colors": ["amarelo"], "size": "M", "style": "minimalista"}),
            route(queries=["vestido jantar"]),
        ],
        selections=[selected(), selected()],
    )
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools)

    await collect(runtime, make_request("Odeio amarelo, visto M e curto estilo minimalista.",
                                        cid="conv-a"))
    assert runtime.store.get_preferences("u_ana")["disliked_colors"] == ["amarelo"]

    await collect(runtime, make_request("Me sugere algo pra um jantar", cid="conv-b"))
    selection_payloads = [json.loads(text_part(user)) for system, user in llm.json_payloads
                          if "seletora" in system]
    candidates = {p["search_item_id"] for payload in selection_payloads
                  for p in payload["candidatos"]}
    assert "p04" not in candidates and "p08" not in candidates
    assert "p05" in candidates


@pytest.mark.asyncio
async def test_scenario_5_reference_uses_previous_search(tmp_path):
    llm = FakeLLM(
        routes=[route(queries=["jaqueta jeans"]),
                route(queries=["jaqueta de couro preta"], uses_context=True)],
        selections=[selected("p07"), selected("p07")],
        answer="Provando a jaqueta que mostrei antes.",
    )
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools)

    await collect(runtime, make_request("Tem jaqueta jeans?"))
    await collect(runtime, make_request("Quero provar a jaqueta de couro preta"))

    searches = [payload["query"] for call, payload in tools.calls if call == "search_by_text"]
    assert searches == ["jaqueta jeans"]
    assert any(call == "tryon" and payload["garment_ids"] == ["g-p07"]
               for call, payload in tools.calls)


@pytest.mark.asyncio
async def test_scenario_6_small_talk_does_not_call_tools(tmp_path):
    llm = FakeLLM(routes=[route("small_talk", reply="Paris é a capital da França.")])
    tools = FakeTools()
    events = await collect(make_runtime(tmp_path, llm, tools),
                           make_request("Qual a capital da França?", user="u_bruno", cid="c6",
                                        name="Bruno"))

    assert tools.calls == []
    assert "Paris" in " ".join(e["delta"] for e in events if e["type"] == "text")


@pytest.mark.asyncio
async def test_empty_search_ends_with_friendly_answer(tmp_path):
    llm = FakeLLM(routes=[route(queries=["camisa inexistente"])], selections=[selected()])
    tools = FakeTools()
    tools.fail_search = True
    events = await collect(make_runtime(tmp_path, llm, tools), make_request("Camisa inexistente"))
    kinds = [e["type"] for e in events]
    assert "error" not in kinds
    assert any("Não encontrei" in e["delta"] for e in events if e["type"] == "text")


@pytest.mark.asyncio
async def test_attached_images_reach_router_selector_and_final_answer(tmp_path):
    http_url = "https://exemplo/referencia.jpg"
    data_url = "data:image/jpeg;base64,abc"
    llm = FakeLLM(
        routes=[route(queries=["camisa de linho branca"],
                      constraints={"max_price": 300, "colors": ["branco"]})],
        selections=[selected("p01")],
        answer="Considerei a imagem que você mandou.",
    )
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools)

    await collect(runtime, make_request("Quero uma camisa parecida com esta",
                                        image_urls=[http_url, data_url]))

    by_stage: dict[str, Any] = {}
    for _kind, system, user in llm.llm_inputs:
        if "roteador" in system:
            stage = "roteador"
        elif "seletora" in system:
            stage = "seletora"
        elif "resposta final" in system:
            stage = "resposta"
        else:
            continue
        by_stage[stage] = user

    assert set(by_stage) == {"roteador", "seletora", "resposta"}
    for stage, content in by_stage.items():
        urls = [part["image_url"]["url"] for part in content
                if part.get("type") == "image_url"]
        assert urls == [http_url, data_url], stage
        assert text_part(content), stage


@pytest.mark.asyncio
async def test_native_tool_call_drives_the_route(tmp_path):
    llm = FakeLLM(selections=[selected("p01")])
    llm.tool_results.append(ToolCallResult(calls=[ToolCall(
        name="recommend",
        arguments={
            "queries": ["camisa de linho branca"],
            "max_price": 300,
            "colors": ["branco"],
            "preferences": {"disliked_colors": ["amarelo"]},
        },
    )]))
    tools = FakeTools()

    events = await collect(make_runtime(tmp_path, llm, tools),
                           make_request("Quero uma camisa branca até 300"))

    assert any(kind == "tools" for kind, _system, _user in llm.llm_inputs)
    assert not any(kind == "json" and "roteador" in system
                   for kind, system, _user in llm.llm_inputs)
    searches = [payload["query"] for call, payload in tools.calls
                if call == "search_by_text"]
    assert searches == ["camisa de linho branca"]
    assert any(call == "garment_creation" and value["id"] == "p01"
               for call, value in tools.calls)
    assert "error" not in [event["type"] for event in events]


@pytest.mark.asyncio
async def test_unknown_native_tool_falls_back_to_json_router(tmp_path):
    llm = FakeLLM(
        routes=[route(queries=["camisa de linho branca"], constraints={"max_price": 300})],
        selections=[selected("p01")],
    )
    llm.tool_results.append(ToolCallResult(calls=[ToolCall(name="ferramentas_inexistente")]))
    tools = FakeTools()

    await collect(make_runtime(tmp_path, llm, tools), make_request("Camisa de linho branca"))

    assert any(kind == "tools" for kind, _system, _user in llm.llm_inputs)
    assert any(kind == "json" and "roteador" in system
               for kind, system, _user in llm.llm_inputs)
    searches = [payload["query"] for call, payload in tools.calls
                if call == "search_by_text"]
    assert searches == ["camisa de linho branca"]


@pytest.mark.asyncio
async def test_tool_call_text_content_is_reused_as_router_json(tmp_path):
    llm = FakeLLM(selections=[selected("p01")])
    llm.tool_results.append(ToolCallResult(content=json.dumps(
        route(queries=["camisa de linho branca"], constraints={"max_price": 300}))))
    tools = FakeTools()

    await collect(make_runtime(tmp_path, llm, tools), make_request("Camisa de linho branca"))

    assert any(kind == "tools" for kind, _system, _user in llm.llm_inputs)
    assert not any(kind == "json" and "roteador" in system
                   for kind, system, _user in llm.llm_inputs)
    searches = [payload["query"] for call, payload in tools.calls
                if call == "search_by_text"]
    assert searches == ["camisa de linho branca"]


@pytest.mark.asyncio
async def test_successful_turn_records_outcome_and_stage_timings(tmp_path):
    llm = FakeLLM(
        routes=[route(queries=["camisa de linho branca"],
                      constraints={"max_price": 300, "colors": ["branco"]})],
        selections=[selected("p01")],
    )
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools)

    await collect(runtime, make_request("Camisa de linho branca até 300"))

    meta = last_assistant_meta(runtime, "c1")
    assert meta["outcome"] == "done"
    assert meta["intent"] == "recommend"
    assert meta["duration_ms"] >= 0
    assert set(meta["timings"]) >= {"route_ms", "search_ms", "tryon_ms", "answer_ms"}
    assert all(value >= 0 for value in meta["timings"].values())


@pytest.mark.asyncio
async def test_max_turn_s_aborts_with_friendly_error(tmp_path):
    llm = SlowLLM(delay_s=0.05)
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools, max_turn_s=0.01)

    events = await collect(runtime, make_request("Camisa de linho branca"))

    assert any(e["type"] == "feedback" and e["state"] == "error"
               and e["text"] == "Tempo esgotado" for e in events)
    assert any(e["type"] == "error" and "limite de tempo" in e["message"]
               for e in events)
    assert tools.calls == []
    meta = last_assistant_meta(runtime, "c1")
    assert meta["outcome"] == "timeout"
    assert meta["duration_ms"] >= 10
    assert "timings" in meta


class FailingAnswerLLM(FakeLLM):
    """Simula 429 do plano free na etapa final, sem afetar roteador/seletora."""

    async def stream_text(self, system: str, user: Any, **kwargs: Any):
        raise LLMError("falha no streaming da OpenRouter")
        yield ""  # pragma: no cover — mantém o gerador assíncrono

    async def text(self, system: str, user: Any, **kwargs: Any) -> str:
        raise LLMError("falha ao obter texto da OpenRouter")


@pytest.mark.asyncio
async def test_final_answer_falls_back_when_llm_fails(tmp_path):
    # RF-14: quando o modelo falha no fim, o turno ainda termina com `done` e
    # uma resposta determinística baseada no produto já selecionado.
    llm = FailingAnswerLLM(
        routes=[route(queries=["camisa de linho branca"], constraints={"max_price": 300})],
        selections=[selected("p01")],
    )
    tools = FakeTools()
    runtime = make_runtime(tmp_path, llm, tools)

    events = await collect(runtime, make_request("Camisa de linho branca até 300"))

    text = " ".join(" ".join(e["delta"] for e in events if e["type"] == "text").split())
    assert "Camisa de linho branca" in text
    assert "Encontrei" in text
    assert "error" not in [e["type"] for e in events]
    assert last_assistant_meta(runtime, "c1")["outcome"] == "done"
