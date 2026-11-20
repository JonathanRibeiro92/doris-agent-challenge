import json

import httpx
import pytest

from config import Settings
from llm_client import LLMClient, LLMError

TOOLS = [{"type": "function", "function": {"name": "recommend", "parameters": {}}}]


def settings() -> Settings:
    return Settings(
        proxy_url="http://proxy", openrouter_api_key="test-key",
        openrouter_base_url="http://llm", model="m", router_model="m",
        db_path=":memory:", tool_timeout_s=2, llm_timeout_s=2,
        max_turn_s=90, max_retries=0,
    )


def client_for(handler) -> LLMClient:
    transport = httpx.MockTransport(handler)
    return LLMClient(settings(), httpx.AsyncClient(transport=transport, base_url="http://llm"))


@pytest.mark.asyncio
async def test_call_tools_parses_function_calls():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "call_1",
                "type": "function",
                "function": {
                    "name": "recommend",
                    "arguments": json.dumps({"queries": ["camisa linho"],
                                             "max_price": 300}),
                },
            }],
        }}]})

    client = client_for(handler)
    result = await client.call_tools("sistema", "mensagem", tools=TOOLS)

    assert captured["tools"] == TOOLS
    assert captured["tool_choice"] == "auto"
    assert captured["stream"] is False
    assert result.content == ""
    assert len(result.calls) == 1
    assert result.calls[0].id == "call_1"
    assert result.calls[0].name == "recommend"
    assert result.calls[0].arguments == {"queries": ["camisa linho"], "max_price": 300}
    await client.aclose()


@pytest.mark.asyncio
async def test_call_tools_keeps_text_when_model_ignores_tools():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {
            "role": "assistant",
            "content": '{"intent":"small_talk","reply":"Oi!"}',
            "tool_calls": None,
        }}]})

    client = client_for(handler)
    result = await client.call_tools("sistema", "mensagem", tools=TOOLS)

    assert result.calls == []
    assert result.content == '{"intent":"small_talk","reply":"Oi!"}'
    await client.aclose()


@pytest.mark.asyncio
async def test_call_tools_http_error_becomes_llm_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "indisponível"})

    client = client_for(handler)
    with pytest.raises(LLMError):
        await client.call_tools("sistema", "mensagem", tools=TOOLS)
    await client.aclose()


@pytest.mark.asyncio
async def test_text_http_error_becomes_llm_error():
    # RF-14: 429 do plano free não pode escapar como HTTPStatusError, senão o
    # turno inteiro cai em `outcome=error` em vez de usar o fallback determinístico.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "cota excedida"})

    client = client_for(handler)
    with pytest.raises(LLMError):
        await client.text("sistema", "mensagem")
    await client.aclose()
