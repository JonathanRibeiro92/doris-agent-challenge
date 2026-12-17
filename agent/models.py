"""Tipos internos e parsing do request OpenAI-compatible enviado pelo proxy.

Os modelos usam Pydantic v2: o contrato é validado na fronteira (request do proxy e
envelope das tools) e os objetos internos carregam os mesmos nomes de sempre.
"""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Intent = Literal["recommend", "look_review", "small_talk", "clarify"]

MAX_IMAGES_PER_TURN = 4


class IncomingMessage(BaseModel):
    """Mensagem atual: texto e imagens anexadas (o proxy não envia histórico)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = ""
    image_urls: list[str] = Field(default_factory=list)


class ChatRequest(BaseModel):
    """Request já normalizado, com identidade e metadata obrigatórias."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    user: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    profile: dict[str, Any] = Field(default_factory=dict)
    message: IncomingMessage
    model: str = "doris-agent"
    stream: bool = True


class RouteResult(BaseModel):
    """Saída do roteador. `intent` é validado para evitar estados invisíveis."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: Intent
    queries: list[str] = Field(default_factory=list)
    constraints: dict[str, Any] = Field(default_factory=dict)
    preferences: dict[str, Any] = Field(default_factory=dict)
    reply: str = ""
    uses_context: bool = False


class TurnContext(BaseModel):
    """Estado mutável do turno, carregado do store e enriquecido pelos pipelines."""

    request: ChatRequest
    history: list[dict[str, Any]] = Field(default_factory=list)
    preferences: dict[str, Any] = Field(default_factory=dict)
    route: RouteResult | None = None
    products: list[dict[str, Any]] = Field(default_factory=list)
    tryon: dict[str, Any] | None = None
    answer_parts: list[str] = Field(default_factory=list)
    # Item 4: contexto já montado (janela/resumo/memórias) e dados vindos do store.
    context: dict[str, Any] = Field(default_factory=dict)
    memories: list[dict[str, Any]] = Field(default_factory=list)
    previous_products: list[dict[str, Any]] = Field(default_factory=list)
    # Item 1: modelo escolhido para este turno e auditoria da decisão.
    model: str = ""
    model_choice: dict[str, Any] = Field(default_factory=dict)


class ToolErrorInfo(BaseModel):
    """Campo `error` do envelope do proxy."""

    model_config = ConfigDict(extra="ignore")

    code: str = "tool_error"
    message: str = "falha na tool"
    retryable: bool = False


class ToolEnvelope(BaseModel):
    """Envelope `{ok, data, error}` usado por todas as tools do proxy."""

    model_config = ConfigDict(extra="ignore")

    ok: bool
    data: dict[str, Any] | None = None
    error: ToolErrorInfo | None = None


class ToolCall(BaseModel):
    """Uma chamada de função devolvida pela OpenRouter."""

    model_config = ConfigDict(extra="ignore")

    id: str = ""
    name: str = Field(min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolCallResult(BaseModel):
    """Resposta de uma chamada com `tools`: chamadas e eventual texto do modelo."""

    model_config = ConfigDict(extra="forbid")

    content: str = ""
    calls: list[ToolCall] = Field(default_factory=list)


def _clean_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return " ".join(str(part.get("text", "")) for part in value
                        if isinstance(part, dict) and part.get("type") == "text").strip()
    return str(value or "").strip()


def user_content(text: str, image_urls: list[str] | None = None,
                 *, max_images: int = MAX_IMAGES_PER_TURN) -> list[dict[str, Any]]:
    """Monta o conteúdo multimodal da OpenAI a partir de texto e imagens anexadas.

    Aceita URLs http(s) e data URLs de imagem. Limita a quantidade para conter
    custo/tamanho do payload; o texto sempre vem primeiro.
    """
    parts: list[dict[str, Any]] = [{"type": "text", "text": str(text)}]
    attached = 0
    for raw in (image_urls or []):
        if attached >= max_images:
            break
        if not isinstance(raw, str):
            continue
        url = raw.strip()
        if not (url.startswith("http://") or url.startswith("https://")
                or url.startswith("data:image/")):
            continue
        parts.append({"type": "image_url", "image_url": {"url": url}})
        attached += 1
    return parts


def parse_request(body: dict[str, Any]) -> ChatRequest:
    """Extrai e valida o que o contrato garante. Levanta ValueError se faltar algo essencial."""
    if not isinstance(body, dict):
        raise ValueError("corpo da requisição inválido")
    metadata = body.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError("metadata inválido")
    conversation_id = metadata.get("conversation_id")
    user = body.get("user")
    if not conversation_id or not user:
        raise ValueError("metadata.conversation_id e user são obrigatórios")

    messages = body.get("messages") or []
    if not messages or not isinstance(messages[-1], dict):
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
                images.append(str(url))

    # O model_validate final garante as restrições de non-empty mesmo se o chamador
    # usar parse_request diretamente com valores inválidos.
    return ChatRequest.model_validate({
        "user": str(user),
        "conversation_id": str(conversation_id),
        "profile": dict(metadata.get("profile") or {}),
        "message": {"text": text, "image_urls": images},
        "model": str(body.get("model") or "doris-agent"),
        "stream": bool(body.get("stream", True)),
    })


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
