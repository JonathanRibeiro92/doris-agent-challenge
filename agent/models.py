"""Tipos internos e parsing do request OpenAI-compatible enviado pelo proxy."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class IncomingMessage:
    text: str
    image_urls: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ChatRequest:
    user: str
    conversation_id: str
    profile: dict[str, Any]
    message: IncomingMessage
    model: str = "doris-agent"
    stream: bool = True


@dataclass(frozen=True)
class RouteResult:
    intent: str  # recommend | look_review | small_talk | clarify
    queries: list[str] = field(default_factory=list)
    constraints: dict[str, Any] = field(default_factory=dict)
    preferences: dict[str, Any] = field(default_factory=dict)
    reply: str = ""
    uses_context: bool = False


@dataclass
class TurnContext:
    request: ChatRequest
    history: list[dict[str, Any]] = field(default_factory=list)
    preferences: dict[str, Any] = field(default_factory=dict)
    route: RouteResult | None = None
    products: list[dict[str, Any]] = field(default_factory=list)
    tryon: dict[str, Any] | None = None
    answer_parts: list[str] = field(default_factory=list)


def _clean_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(str(part.get("text", "")) for part in value
                        if isinstance(part, dict) and part.get("type") == "text").strip()
    return str(value or "").strip()


def parse_request(body: dict[str, Any]) -> ChatRequest:
    """Extrai apenas o que o contrato garante. Levanta ValueError se faltar algo essencial."""
    if not isinstance(body, dict):
        raise ValueError("corpo da requisição inválido")
    metadata = body.get("metadata") or {}
    conversation_id = metadata.get("conversation_id")
    user = body.get("user")
    if not conversation_id or not user:
        raise ValueError("metadata.conversation_id e user são obrigatórios")

    messages = body.get("messages") or []
    if not messages:
        raise ValueError("messages vazio")
    content = messages[-1].get("content", "")
    text = _clean_text(content)
    images: list[str] = []
    if isinstance(content, list):
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "image_url":
                continue
            image = part.get("image_url") or {}
            url = image.get("url") if isinstance(image, dict) else None
            if url:
                images.append(url)

    return ChatRequest(
        user=str(user),
        conversation_id=str(conversation_id),
        profile=dict(metadata.get("profile") or {}),
        message=IncomingMessage(text=text, image_urls=images),
        model=str(body.get("model") or "doris-agent"),
        stream=bool(body.get("stream", True)),
    )


def parse_json_object(raw: str) -> dict[str, Any]:
    """Tolerates code fences and extra prose around a JSON object."""
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    start, end = clean.find("{"), clean.rfind("}")
    if start >= 0 and end > start:
        clean = clean[start:end + 1]
    try:
        parsed = json.loads(clean)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
