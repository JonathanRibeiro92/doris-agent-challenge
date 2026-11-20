import httpx
import pytest

from config import Settings
from tools_client import ToolError, ToolsClient


def settings():
    return Settings(proxy_url="http://proxy", openrouter_api_key="", openrouter_base_url="http://llm",
                    model="m", router_model="m", db_path=":memory:", tool_timeout_s=2,
                    llm_timeout_s=2, max_turn_s=90, max_retries=1)


@pytest.mark.asyncio
async def test_success_envelope():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/tools/search_by_text"
        return httpx.Response(200, json={"ok": True, "data": {"products": [{"search_item_id": "p01"}]}})

    client = ToolsClient(settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                                      base_url="http://proxy"))
    products = await client.search("c1", "linho")
    assert products[0]["search_item_id"] == "p01"
    await client.aclose()


@pytest.mark.asyncio
async def test_non_retryable_error_does_not_retry():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(422, json={"ok": False, "error": {
            "code": "not_found", "message": "não existe", "retryable": False}})

    client = ToolsClient(settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                                      base_url="http://proxy"))
    with pytest.raises(ToolError) as exc:
        await client.garment("c1", "inexistente")
    assert exc.value.code == "not_found"
    assert len(calls) == 1
    await client.aclose()


@pytest.mark.asyncio
async def test_retryable_error_retries():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, json={"ok": False, "error": {
                "code": "upstream_timeout", "message": "lento", "retryable": True}})
        return httpx.Response(200, json={"ok": True, "data": {"garment_id": "g1"}})

    client = ToolsClient(settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                                      base_url="http://proxy"))
    result = await client.garment("c1", "p01")
    assert result["garment_id"] == "g1"
    assert len(calls) == 2
    await client.aclose()
