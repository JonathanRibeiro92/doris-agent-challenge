"""Servidor HTTP do agente: /health e /v1/chat/completions (SSE OpenAI + extensão Doris)."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from models import parse_request
from orchestrator import AgentRuntime
from sse import (DONE, error_event, feedback_event, finish_event, frame, text_event)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("doris.agent")

_runtime: AgentRuntime | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _runtime
    _runtime = AgentRuntime()
    log.info("agente pronto")
    yield
    if _runtime:
        await _runtime.aclose()
    _runtime = None


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "status": "ready"}


@app.post("/v1/chat/completions")
async def chat(request: Request) -> StreamingResponse:
    body = await request.json()
    try:
        chat_request = parse_request(body)
    except (ValueError, TypeError) as exc:
        error_message = str(exc)

        async def invalid():
            yield frame(error_event(error_message))
            yield DONE
        return StreamingResponse(invalid(), media_type="text/event-stream")

    assert _runtime is not None
    runtime = _runtime
    log.info("turno iniciado conversation_id=%s user=%s",
             chat_request.conversation_id, chat_request.user)

    async def events():
        failed = False
        try:
            async for event in runtime.handle(chat_request):
                kind = event.get("type")
                if kind == "text":
                    yield frame(text_event(str(event.get("delta", ""))))
                elif kind == "feedback":
                    yield frame(feedback_event(
                        str(event.get("id", "step")),
                        str(event.get("text", "")),
                        str(event.get("state", "running")),
                    ))
                elif kind == "error":
                    failed = True
                    log.error("erro no turno %s: %s", chat_request.conversation_id,
                              event.get("message"))
                    yield frame(error_event(str(event.get("message", "erro no agente"))))
            if not failed:
                yield frame(finish_event())
            yield DONE
        except Exception as exc:  # noqa: BLE001
            log.exception("falha fatal no turno %s", chat_request.conversation_id)
            yield frame(error_event(str(exc)[:300]))
            yield DONE
        finally:
            log.info("turno encerrado conversation_id=%s", chat_request.conversation_id)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
