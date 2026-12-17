"""Definições de ferramentas usadas no roteamento via tool calling nativo.

As funções representam intenções, não as tools do proxy. O objetivo é que o modelo
escolha a intenção de forma estruturada; a execução continua nos pipelines, que
mantêm filtros determinísticos, ordem dos artefatos e limite de try-on.
"""
from __future__ import annotations

from typing import Any

_GARMENT_TYPES = ["TOP", "BOTTOM", "DRESS", "OUTERWEAR", "ACCESSORY"]
_COLORS = ["branco", "preto", "amarelo", "azul", "verde", "vermelho", "bege", "rosa"]


def _function(name: str, description: str, properties: dict[str, Any],
              required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


_PREFERENCES = {
    "type": "object",
    "description": "Preferências explicitamente declaradas pela pessoa nesta mensagem.",
    "properties": {
        "disliked_colors": {"type": "array", "items": {"type": "string", "enum": _COLORS}},
        "favorite_colors": {"type": "array", "items": {"type": "string", "enum": _COLORS}},
        "size": {"type": "string", "description": "P, M, G, GG etc."},
        "style": {"type": "string", "description": "Ex.: minimalista, casual, esportivo"},
    },
    "additionalProperties": False,
}

ROUTER_TOOLS: list[dict[str, Any]] = [
    _function(
        "recommend",
        "A pessoa pediu peças de roupa, sugestão de look ou quer provar/ver uma peça. "
        "Gere de 1 a 3 termos curtos de busca e extraia restrições e preferências.",
        {
            "queries": {
                "type": "array",
                "minItems": 1,
                "maxItems": 3,
                "items": {"type": "string"},
                "description": "Termos curtos para o catálogo, ex.: 'camisa linho praia'.",
            },
            "max_price": {"type": "number", "description": "Preço máximo em reais, se dito."},
            "min_price": {"type": "number", "description": "Preço mínimo em reais, se dito."},
            "colors": {"type": "array", "items": {"type": "string", "enum": _COLORS}},
            "types": {"type": "array", "items": {"type": "string", "enum": _GARMENT_TYPES}},
            "genders": {
                "type": "array",
                "items": {"type": "string", "enum": ["FEMALE", "MALE", "UNISEX"]},
                "description": "Gênero pedido explicitamente; unissex serve para qualquer pessoa.",
            },
            "sizes": {
                "type": "array",
                "items": {"type": "string", "enum": ["PP", "P", "M", "G", "GG", "XG", "XGG"]},
                "description": "Tamanho pedido explicitamente, se a pessoa disse.",
            },
            "preferences": _PREFERENCES,
            "uses_context": {
                "type": "boolean",
                "description": "Verdadeiro se a mensagem depende de peça vista antes ('a jaqueta', 'essa peça').",
            },
        },
        ["queries"],
    ),
    _function(
        "look_review",
        "A pessoa pediu opinião sobre o look que está usando ou sobre a última foto/look salvo.",
        {},
        [],
    ),
    _function(
        "small_talk",
        "Saudação, pergunta geral ou tarefa sem relação com moda, como pedidos de código ou programação. "
        "Responda de forma curta e correta; nunca recomende peças nem gere queries de busca para esses pedidos.",
        {"reply": {"type": "string", "description": "Resposta curta em português."}},
        ["reply"],
    ),
    _function(
        "clarify",
        "Pedido vago demais para recomendar. Faça uma pergunta específica.",
        {"reply": {"type": "string", "description": "Pergunta curta em português."}},
        ["reply"],
    ),
]
