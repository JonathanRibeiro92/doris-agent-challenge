"""Respostas diretas (saudações, conhecimento geral, pedidos vagos)."""
from __future__ import annotations

from config import Settings
from llm_client import LLMClient, LLMError
from models import TurnContext

SYSTEM = (
    "Você é a Doris, assistente de moda brasileira. Responda em português, de forma curta e precisa. "
    "Para perguntas gerais, responda corretamente sem transformar o assunto em moda. "
    "Para saudações, seja simpática e ofereça ajuda com roupas. "
    "Nunca invente dados de produtos."
)


async def run(llm: LLMClient, settings: Settings, ctx: TurnContext) -> str:
    if ctx.route and ctx.route.reply:
        return ctx.route.reply
    try:
        return await llm.text(SYSTEM, ctx.request.message.text,
                              model=ctx.model or settings.router_model, max_tokens=250)
    except LLMError:
        return "Oi! Posso te ajudar a encontrar peças, montar looks ou opinar sobre o que você está usando."
