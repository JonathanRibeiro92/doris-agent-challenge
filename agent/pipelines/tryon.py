"""Criação da peça, try-on e publicação dos artefatos no chat."""
from __future__ import annotations

import asyncio
from typing import Any, AsyncIterator

from models import TurnContext
from tools_client import ToolsClient, ToolError


async def run(tools: ToolsClient, ctx: TurnContext, progress: Any) -> AsyncIterator[dict[str, Any]]:
    if not ctx.products:
        return
    cid = ctx.request.conversation_id
    chosen = ctx.products[:2]
    yield progress.start("garment", "Preparando a peça…")

    results = await asyncio.gather(
        *[tools.garment(cid, str(p.get("search_item_id"))) for p in chosen],
        return_exceptions=True,
    )
    pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for product, result in zip(chosen, results):
        if isinstance(result, dict) and result.get("garment_id"):
            pairs.append((product, result))
    if not pairs:
        # RF-14/E2: sem garment não existe card nem try-on. Limpa a seleção para a
        # resposta final não prometer um card que nunca foi publicado.
        ctx.products = []
        ctx.answer_parts.append(
            "Não consegui preparar as peças agora. Tente novamente em instantes.")
        yield progress.fail("garment", "Não consegui preparar a peça")
        return
    yield progress.update("garment", "Peça pronta")

    for product, _ in pairs:
        await tools.show(cid, "PRODUCT", str(product["search_item_id"]))

    yield progress.start("tryon", "Gerando seu try-on…")
    try:
        result = await tools.tryon(cid, str(pairs[0][1]["garment_id"]))
    except ToolError as exc:
        # RF-14/E3: falha não retryable (ou esgotou retries) deve terminar com
        # `done`, texto amigável e sem claim de try-on pronto no card.
        ctx.products = []
        ctx.answer_parts.append(
            "Não consegui gerar o try-on agora. As peças continuam disponíveis; tente de novo.")
        yield progress.fail("tryon", f"Não consegui gerar o try-on: {exc.message}")
        return
    ctx.tryon = result
    artifact_id = result.get("tryon_id") or result.get("look_id")
    if artifact_id:
        await tools.show(cid, "TRYON_CARD", str(artifact_id))
    yield progress.update("tryon", "Try-on pronto")
