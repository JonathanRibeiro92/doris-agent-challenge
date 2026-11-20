"""Helpers de streaming SSE no formato OpenAI + extensão `doris`."""
from __future__ import annotations

import json
from typing import Any


def _frame(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def text_event(text: str) -> dict[str, Any]:
    return {
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


def finish_event() -> dict[str, Any]:
    return {
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
    }


def feedback_event(event_id: str, text: str, state: str = "running") -> dict[str, Any]:
    return {
        "object": "chat.completion.chunk",
        "choices": [],
        "doris": {"type": "feedback", "id": event_id, "text": text, "state": state},
    }


def error_event(message: str) -> dict[str, Any]:
    return {"error": {"message": message, "type": "agent_error"}}


def frame(obj: dict[str, Any]) -> str:
    return _frame(obj)


DONE = "data: [DONE]\n\n"


class Progress:
    """Cria eventos internos de feedback com id estável (running → done/error).

    O app.py converte esses eventos para o formato SSE com o campo `doris`.
    """

    def __init__(self) -> None:
        self._ids: dict[str, str] = {}
        self._counter = 0

    def _id(self, key: str) -> str:
        if key not in self._ids:
            self._counter += 1
            self._ids[key] = f"{key}-{self._counter}"
        return self._ids[key]

    def start(self, key: str, text: str) -> dict[str, Any]:
        return {"type": "feedback", "id": self._id(key), "text": text, "state": "running"}

    def update(self, key: str, text: str, state: str = "done") -> dict[str, Any]:
        return {"type": "feedback", "id": self._id(key), "text": text, "state": state}

    def fail(self, key: str, text: str) -> dict[str, Any]:
        return {"type": "feedback", "id": self._id(key), "text": text, "state": "error"}
