"""Busca, filtro determinístico e seleção dos melhores itens."""
from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from typing import Any, AsyncIterator

from config import Settings
from llm_client import LLMClient, LLMError
from models import MAX_IMAGES_PER_TURN, TurnContext, user_content
from prompts import SEARCH
from tools_client import ToolsClient

COLORS: dict[str, set[str]] = {
    "branco": {"branco", "branca", "off-white", "offwhite", "off white", "white"},
    "preto": {"preto", "preta"},
    "amarelo": {"amarelo", "amarela", "mostarda", "manteiga"},
    "azul": {"azul", "marinho"},
    "verde": {"verde", "salvia"},
    "vermelho": {"vermelho", "vermelha"},
    "bege": {"bege", "areia", "creme", "caqui", "caramelo"},
}


def norm(text: str) -> str:
    return unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()


def _product_text(product: dict[str, Any]) -> str:
    return norm(" ".join(str(product.get(k) or "") for k in ("name", "description")) + " "
                + " ".join(str(t) for t in (product.get("tags") or [])))


def _canonical_colors(value: Any) -> set[str]:
    out: set[str] = set()
    values = value if isinstance(value, list) else [value]
    for raw in values:
        for word in re.findall(r"[a-z]+", norm(raw)):
            if len(word) < 4:
                continue
            for key, synonyms in COLORS.items():
                if word.startswith(key[:5]) or key.startswith(word[:5]) or any(
                        word.startswith(s[:5]) or s.startswith(word[:5]) for s in synonyms):
                    out.add(key)
    return out


def matches_color(product: dict[str, Any], color: Any) -> bool:
    keys = _canonical_colors(color)
    haystack = _product_text(product)
    return any(word in haystack for key in keys for word in COLORS[key])


def colors_from_text(text: str) -> list[str]:
    """Cores pedidas em texto livre (ex.: 'camisa branca' → ['branco'])."""
    return sorted(_canonical_colors(norm(text)))


_GENDERS: dict[str, str] = {
    "feminino": "FEMALE", "feminina": "FEMALE", "female": "FEMALE",
    "mulher": "FEMALE", "mulheres": "FEMALE",
    "masculino": "MALE", "masculina": "MALE", "male": "MALE",
    "homem": "MALE", "homens": "MALE",
    "unissex": "UNISEX", "unisex": "UNISEX",
}
_GENDER_MATCHES: dict[str, set[str]] = {
    "FEMALE": {"FEMALE", "UNISEX"},
    "MALE": {"MALE", "UNISEX"},
    "UNISEX": {"UNISEX"},
}
_SIZES = {"PP", "P", "M", "G", "GG", "XG", "XGG"}


def _canonical_genders(value: Any) -> set[str]:
    out: set[str] = set()
    for raw in (value if isinstance(value, list) else [value]):
        for word in re.findall(r"[a-z]+", norm(raw)):
            if word in _GENDERS:
                out.add(_GENDERS[word])
    return out


def product_genders(product: dict[str, Any]) -> set[str]:
    """Gênero vindo da tool, de tags/descrição ou UNISEX quando não informado."""
    explicit = _canonical_genders(product.get("gender") or product.get("genders"))
    if explicit:
        return explicit
    haystack = " ".join([str(product.get("description") or ""),
                         " ".join(str(t) for t in (product.get("tags") or []))])
    return _canonical_genders(haystack) or {"UNISEX"}


def requested_genders(constraints: dict[str, Any], profile: dict[str, Any] | None) -> set[str]:
    """Gênero pedido explicitamente; na falta dele, usa o perfil da pessoa."""
    wanted = _canonical_genders(constraints.get("genders") or constraints.get("gender"))
    if not wanted and profile:
        wanted = _canonical_genders(profile.get("gender"))
    return wanted


def product_sizes(product: dict[str, Any]) -> set[str]:
    """Tamanhos explicitamente expostos pela tool; vazio se o catálogo não informa."""
    out: set[str] = set()
    for key in ("sizes", "available_sizes", "size"):
        for raw in (product.get(key) if isinstance(product.get(key), list)
                    else [product.get(key)]):
            for token in re.findall(r"[a-z]{1,3}", norm(raw)):
                if token.upper() in _SIZES:
                    out.add(token.upper())
    for tag in product.get("tags") or []:
        match = re.match(r"(?:tamanho|size)\s*[: ]\s*([a-z]{1,3})", norm(tag))
        if match and match.group(1).upper() in _SIZES:
            out.add(match.group(1).upper())
    return out


def requested_sizes(constraints: dict[str, Any], preferences: dict[str, Any]) -> set[str]:
    """Tamanho pedido na mensagem ou já conhecido nas preferências persistidas."""
    values = constraints.get("sizes") or constraints.get("size")
    if not values and preferences.get("size"):
        values = [preferences["size"]]
    if not values:
        return set()
    items = values if isinstance(values, list) else [values]
    return {str(v).strip().upper() for v in items
            if v is not None and str(v).strip() and str(v).strip().upper() in _SIZES}


def _price_ok(product: dict[str, Any], constraints: dict[str, Any]) -> bool:
    price = product.get("price")
    if not isinstance(price, (int, float)):
        return False
    def as_number(value: Any) -> float | None:
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    maximum, minimum = as_number(constraints.get("max_price")), as_number(constraints.get("min_price"))
    if maximum is not None and price > maximum:
        return False
    if minimum is not None and price < minimum:
        return False
    return True


def filter_products(products: list[dict[str, Any]], constraints: dict[str, Any],
                    preferences: dict[str, Any],
                    profile: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Filtros rígidos: preço e cores odiadas; suaves: cor, tipo, gênero e tamanho pedidos."""
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for product in products:
        item_id = str(product.get("search_item_id") or "")
        if item_id and item_id not in seen:
            seen.add(item_id)
            unique.append(product)

    disliked = preferences.get("disliked_colors") or []
    valid = [p for p in unique
             if _price_ok(p, constraints) and not any(matches_color(p, c) for c in disliked)]
    if not valid:
        return []

    requested = constraints.get("colors") or []
    if requested:
        matching = [p for p in valid if any(matches_color(p, c) for c in requested)]
        if matching:
            valid = matching

    wanted_types = {norm(t) for t in (constraints.get("types") or [])}
    if wanted_types:
        matching = [p for p in valid if norm(p.get("type")) in wanted_types]
        if matching:
            valid = matching

    wanted_genders = requested_genders(constraints, profile)
    if wanted_genders:
        allowed: set[str] = set()
        for gender in wanted_genders:
            allowed |= _GENDER_MATCHES.get(gender, {gender})
        matching = [p for p in valid if product_genders(p) & allowed]
        if matching:
            valid = matching

    wanted_sizes = requested_sizes(constraints, preferences)
    if wanted_sizes:
        # Peças sem informação de tamanho não são descartadas: ausência de dado não é reprovação.
        matching = [p for p in valid if not product_sizes(p) or product_sizes(p) & wanted_sizes]
        if matching:
            valid = matching
    return valid


async def _select(llm: LLMClient, settings: Settings, ctx: TurnContext,
                  candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summary = [{
        "search_item_id": p.get("search_item_id"),
        "name": p.get("name"),
        "store": p.get("store"),
        "price": p.get("price"),
        "currency_symbol": p.get("currency_symbol", "R$"),
        "tags": p.get("tags"),
        "description": str(p.get("description") or "")[:280],
    } for p in candidates]
    payload = {
        "pedido": ctx.request.message.text,
        "contexto": ctx.context,
        "imagens_anexadas": min(len(ctx.request.message.image_urls), MAX_IMAGES_PER_TURN),
        "restricoes": ctx.route.constraints if ctx.route else {},
        "preferencias": ctx.preferences,
        "perfil": ctx.request.profile,
        "candidatos": summary,
    }
    content = user_content(json.dumps(payload, ensure_ascii=False),
                           ctx.request.message.image_urls)
    try:
        result = await llm.json(SEARCH, content,
                                model=ctx.model or settings.router_model, max_tokens=700)
        chosen = result.get("selected") or []
        ids = [str(item.get("search_item_id")) for item in chosen
               if isinstance(item, dict) and item.get("search_item_id")][:2]
        by_id = {str(p.get("search_item_id")): p for p in candidates}
        selected = [dict(by_id[item_id], reason=str(next(
            (c.get("reason", "") for c in chosen if isinstance(c, dict)
             and str(c.get("search_item_id")) == item_id), ""))) for item_id in ids if item_id in by_id]
        if selected:
            return selected
    except (LLMError, Exception):  # noqa: BLE001 — fallback determinístico
        pass
    return [dict(p, reason="Boa opção dentro do seu pedido") for p in candidates[:2]]


def _simple_query(text: str) -> str:
    words = re.findall(r"[a-zA-ZÀ-ÿ]+", norm(text))
    return " ".join(words[:3]) or "roupa"


async def run(llm: LLMClient, tools: ToolsClient, settings: Settings,
              ctx: TurnContext, progress: Any) -> AsyncIterator[dict[str, Any]]:
    cid = ctx.request.conversation_id
    queries = (ctx.route.queries if ctx.route else []) or [_simple_query(ctx.request.message.text)]
    yield progress.start("search", "Buscando peças…")

    results = await asyncio.gather(
        *[tools.search(cid, query, limit=8) for query in queries[:3]],
        return_exceptions=True,
    )
    found: list[dict[str, Any]] = []
    for result in results:
        if isinstance(result, list):
            found.extend(result)
    constraints = ctx.route.constraints if ctx.route else {}
    selected = filter_products(found, constraints, ctx.preferences, ctx.request.profile)

    if not selected:
        try:
            extra = await tools.search(cid, _simple_query(ctx.request.message.text), limit=8)
        except Exception:  # noqa: BLE001
            extra = []
        selected = filter_products(extra, constraints, ctx.preferences, ctx.request.profile)

    if not selected:
        yield progress.fail("search", "Nenhuma peça encontrada")
        ctx.products = []
        return

    yield progress.update("search", f"Encontrei {len(selected)} opção(ões); escolhendo as melhores…")
    ctx.products = await _select(llm, settings, ctx, selected)
    yield progress.update("search", "Peças escolhidas")
