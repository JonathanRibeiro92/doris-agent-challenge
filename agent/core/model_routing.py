"""Roteamento de modelos por complexidade — independente de domínio/transporte.

A classe recebe só texto (e sinais opcionais como número de imagens e turnos de
histórico) e devolve :class:`ModelChoice`, com modelo, nível, pontuação e motivo.
A regra de segurança é simples: só vai para o modelo pequeno quando a classificação
é inequívoca; na dúvida, modelo grande.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any


def normalize(text: Any) -> str:
    return unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()


@dataclass(frozen=True)
class ModelChoice:
    model: str
    tier: str  # "small" | "large"
    reason: str
    score: int

    def as_dict(self) -> dict[str, Any]:
        return {"model": self.model, "tier": self.tier,
                "reason": self.reason, "score": self.score}


_GREETING = re.compile(
    r"^(?:oi|oie|ola|bom dia|boa tarde|boa noite|e ai|tudo bem|oi da vida)"
    r"\s*(?:[!?.]|\s)*$"
)
_ACK = re.compile(
    r"^(?:obrigad[oa]|obrigado|valeu|ok|certo|sim|nao|não|beleza|legal|show|entendi|blz)"
    r"\s*(?:[!?.]|\s)*$"
)
_SIMPLE_QUESTION = re.compile(r"^(?:qual|quem|quando|onde|quantos?|como)\b")
_CODE = re.compile(
    r"\b(python|javascript|typescript|java|c\+\+|c#|php|ruby|rust|programar|programacao|"
    r"programa|codigo|codificar|script|algoritmo|calculadora|funcao|metodo|classe|debug|"
    r"compilar|html|css|sql|react|angular|vue|node|dotnet|excel|planilha)\b"
)
_REASONING = re.compile(
    r"\b(analise|analisar|compare|comparar|explique|explica|explicar|por que|porque|motivo|"
    r"passo a passo|diferen.ca|avalie|avaliar|estrategia|estratégia|plano|relacao|relação)\b"
)
_TASK = re.compile(
    r"\b(acha|achar|ache|busca|busque|sugere|sugira|arruma|arrume|prov[ae]|experimentar|"
    r"preciso|monte|monta|escolha|escolher|recomende|recomenda|opini[ao]|"
    r"vestir|veste|olhar|veja|mostra|mostre)\b|r\$|reais"
)


class ComplexityRouter:
    """Classifica a complexidade da mensagem e escolhe o modelo adequado."""

    def __init__(self, small_model: str, large_model: str, *,
                 short_words: int = 9, long_chars: int = 140) -> None:
        self.small_model = small_model or large_model
        self.large_model = large_model or small_model
        self.short_words = max(1, int(short_words))
        self.long_chars = max(40, int(long_chars))

    def choose(self, text: str, *, image_count: int = 0,
               history_turns: int = 0) -> ModelChoice:
        clean = " ".join(normalize(text).split())
        words = clean.split()
        word_count = len(words)
        reasons: list[str] = []

        if _GREETING.fullmatch(clean):
            return ModelChoice(self.small_model, "small", "saudação curta", 0)
        if _ACK.fullmatch(clean):
            return ModelChoice(self.small_model, "small", "resposta curta/confirmação", 0)

        simple_question = bool(_SIMPLE_QUESTION.search(clean)) and word_count <= 12
        if simple_question and not _CODE.search(clean) and not _REASONING.search(clean):
            return ModelChoice(self.small_model, "small", "pergunta factual simples", 0)

        score = 0
        if word_count >= self.short_words:
            score += 1
            reasons.append(f"{word_count} palavras")
        if word_count >= self.short_words * 2:
            score += 2
            reasons.append("texto longo")
        if len(clean) >= self.long_chars:
            score += 1
            reasons.append("muitos caracteres")
        if len(clean) >= self.long_chars * 2:
            score += 2
            reasons.append("texto muito longo")
        if _CODE.search(clean):
            score += 3
            reasons.append("tarefa de código/programação")
        if _REASONING.search(clean):
            score += 2
            reasons.append("raciocínio/comparação")
        if _TASK.search(clean) or re.search(r"\b\d+(?:[.,]\d+)?\b", clean):
            score += 2
            reasons.append("tarefa com restrições/valores")
        if image_count > 0:
            score += 2
            reasons.append(f"{image_count} imagem(ns) anexada(s)")
        if history_turns > 4:
            score += 1
            reasons.append("histórico longo")
        if clean.count("?") > 1 or clean.count(",") >= 2 or clean.count(" e ") >= 2:
            score += 1
            reasons.append("múltiplas partes")
        if word_count >= 3 and "?" in clean:
            score += 1
            reasons.append("pergunta sem padrão simples (dúvida)")

        if score <= 0:
            return ModelChoice(self.small_model, "small", "mensagem curta sem sinais de complexidade", 0)
        return ModelChoice(self.large_model, "large",
                           ", ".join(reasons) or "sinais de complexidade", score)
