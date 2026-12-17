import json

import pytest
from fastapi.testclient import TestClient

import app as app_module


class StubRuntime:
    async def handle(self, request):
        yield {"type": "feedback", "id": "tryon-1", "text": "Gerando…", "state": "running"}
        yield {"type": "feedback", "id": "tryon-1", "text": "Pronto", "state": "done"}
        yield {"type": "text", "delta": "Olá, "}
        yield {"type": "text", "delta": "pronto!"}

    async def aclose(self):
        return None


BODY = {
    "model": "doris-agent", "stream": True, "user": "u_ana",
    "messages": [{"role": "user", "content": [
        {"type": "text", "text": "Me acha uma camisa"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,abc"}},
    ]}],
    "metadata": {"conversation_id": "c1",
                 "profile": {"name": "Ana", "gender": "FEMALE", "city": "São Paulo"}},
}


def _frames(raw: str):
    frames = []
    for line in raw.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:]
        if payload == "[DONE]":
            frames.append("[DONE]")
        else:
            frames.append(json.loads(payload))
    return frames


def test_health():
    with TestClient(app_module.app) as client:
        assert client.get("/health").json()["ok"] is True


def test_chat_stream_contract():
    with TestClient(app_module.app) as client:
        app_module._runtime = StubRuntime()
        response = client.post("/v1/chat/completions", json=BODY)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = _frames(response.text)
    assert frames[-1] == "[DONE]"
    assert frames[-2]["choices"][0]["finish_reason"] == "stop"
    feedback = [f for f in frames if isinstance(f, dict) and f.get("doris")]
    assert len(feedback) == 2 and feedback[0]["doris"]["id"] == feedback[1]["doris"]["id"]
    assert feedback[0]["choices"] == []
    text = "".join(f["choices"][0]["delta"]["content"] for f in frames
                   if isinstance(f, dict) and f.get("choices")
                   and f["choices"][0].get("delta", {}).get("content"))
    assert text == "Olá, pronto!"


def test_invalid_body_returns_error_stream():
    with TestClient(app_module.app) as client:
        response = client.post("/v1/chat/completions", json={"messages": []})
    frames = _frames(response.text)
    assert frames[-1] == "[DONE]"
    assert frames[0]["error"]["type"] == "agent_error"
