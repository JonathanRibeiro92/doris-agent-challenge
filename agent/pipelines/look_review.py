"""Opinião sobre o último look da pessoa."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

from config import Settings
from llm_client import LLMClient, LLMError
from models import TurnContext
from prompts import REVIEW
from tools_client import ToolsClient


async def run(llm: LLMClient, tools: ToolsClient, settings: Settings,
              ctx: TurnContext, progress: Any) -> AsyncIterator[dict[str, Any]]:
    cid = ctx.request.conversation_id
    yield progress.start("review", "Buscando seu último look…")
    looks = await tools.looks(cid, limit=5)
    if not looks:
        yield progress.fail("review", "Não encontrei looks salvos")
        ctx.answer_parts.append("Não encontrei nenhum look salvo no seu perfil ainda. "
                                "Quer que eu monte um para você?")
        return

    look = looks[0]
    look_id = look.get("look_id")
    if look_id:
        await tools.show(cid, "TRYON_CARD", str(look_id))
    yield progress.update("review", "Encontrei seu último look")

    details = {k: look.get(k) for k in ("description", "garment_ids", "created_at")}
    content: list[dict[str, Any]] = [
        {"type": "text", "text": "Último look: " + json.dumps(details, ensure_ascii=False)
         + "\nPreferências conhecidas: " + json.dumps(ctx.preferences, ensure_ascii=False)},
    ]
    image_url = look.get("tryon_image_url")
    if isinstance(image_url, str) and image_url.startswith("http"):
        content.append({"type": "image_url", "image_url": {"url": image_url}})

    try:
        review = await llm.text(REVIEW, content, model=settings.router_model, max_tokens=500)
        ctx.answer_parts.append(review)
    except LLMError:
        description = str(look.get("description") or "seu look")
        ctx.answer_parts.append(
            f"Gostei do seu último look — {description}. A combinação tem personalidade. "
            "Se quiser, posso sugerir uma peça para complementar."
        )
