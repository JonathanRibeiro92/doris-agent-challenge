"""Engenharia de contexto reutilizável: janela recente + resumo + memórias + orçamento.

O módulo não depende de nenhuma aplicação. Ele recebe mensagens ``{role, content}``
(ou objetos :class:`Message`), itens de memória e a mensagem atual, e devolve um
pacote pronto para virar JSON no prompt de qualquer LLM.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable


def normalize(text: Any) -> str:
    """Remove acentos e caixa para comparações estáveis entre mensagens."""
    return unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()


@dataclass(frozen=True)
class Message:
    """Mensagem genérica de conversa (qualquer domínio)."""

    role: str
    content: str


@dataclass(frozen=True)
class MemoryFact:
    """Informação durável que vale acompanhar a conversa."""

    key: str
    value: Any
    kind: str = "fact"
    score: float = 1.0


@dataclass(frozen=True)
class ContextPackage:
    """Contexto montado dentro de um orçamento determinístico."""

    recent: tuple[Message, ...]
    summary: str
    memories: tuple[MemoryFact, ...]
    current: str
    token_estimate: int
    truncated: bool
    history_total: int

    def as_payload(self) -> dict[str, Any]:
        """Formato estável para injeção em prompts (JSON serializável)."""
        return {
            "recent_messages": [{"role": m.role, "content": m.content} for m in self.recent],
            "summary": self.summary,
            "memories": [
                {"kind": m.kind, "key": m.key, "value": m.value} for m in self.memories
            ],
            "current_message": self.current,
            "stats": {
                "token_estimate": self.token_estimate,
                "truncated": self.truncated,
                "history_total": self.history_total,
            },
        }


def _as_message(item: Any) -> Message | None:
    if isinstance(item, Message):
        return item if item.content.strip() else None
    if isinstance(item, dict):
        content = str(item.get("content") or "")
        if content.strip():
            return Message(role=str(item.get("role") or "user"), content=content)
    return None


class ContextAssembler:
    """Monta o contexto de um turno.

    Estratégia (explícita e configurável):

    * ``recent_limit`` mensagens mais recentes formam a janela principal;
    * se o histórico ultrapassa ``summary_after``, as mensagens anteriores à
      janela são comprimidas em um resumo extractivo (sem chamada de LLM, sem
      custo e sem latency no hot path);
    * memórias são ordenadas por ``score`` e limitadas por ``max_memory_items``;
    * ``max_chars`` é o teto total. A ordem de corte é: mensagem atual → resumo →
      memórias → janela recente (da mais nova para a mais antiga). Nada é
      silenciosamente perdido: ``truncated`` sinaliza quando houve corte.
    """

    def __init__(self, *, recent_limit: int = 8, summary_after: int = 16,
                 max_chars: int = 4000, max_memory_items: int = 12,
                 message_chars: int = 600, summary_chars: int = 700,
                 memory_chars: int = 180) -> None:
        self.recent_limit = max(1, int(recent_limit))
        self.summary_after = max(self.recent_limit, int(summary_after))
        self.max_chars = max(600, int(max_chars))
        self.max_memory_items = max(0, int(max_memory_items))
        self.message_chars = max(80, int(message_chars))
        self.summary_chars = max(80, int(summary_chars))
        self.memory_chars = max(40, int(memory_chars))

    @staticmethod
    def _clip(text: str, limit: int) -> tuple[str, bool]:
        clean = " ".join(str(text or "").split())
        if len(clean) <= limit:
            return clean, False
        return clean[: max(0, limit - 1)].rstrip() + "…", True

    def _summarize(self, older: list[Message]) -> tuple[str, bool]:
        """Comprime turnos antigos em frases curtas e deduplicadas.

        É extractivo de propósito: nenhuma LLM é chamada só para resumir, então a
        etapa não adiciona custo nem espera ao caminho principal da resposta.
        """
        if not older:
            return "", False
        seen: set[str] = set()
        parts: list[str] = []
        for message in older:
            if message.role != "user":
                continue
            first = re.split(r"(?<=[.!?])\s+|\n", message.content.strip())[0]
            sentence = first[:160].strip()
            fingerprint = normalize(sentence)[:80]
            if not fingerprint or fingerprint in seen:
                continue
            seen.add(fingerprint)
            parts.append(sentence)
        if not parts:
            return "", False
        joined = "; ".join(parts)
        return self._clip(joined, self.summary_chars)

    def build(self, *, history: Iterable[Any], memories: Iterable[Any],
              current: str) -> ContextPackage:
        messages = [message for message in (_as_message(item) for item in history)
                    if message is not None]
        truncated = False

        if len(messages) <= self.summary_after:
            recent, older = list(messages), []
        else:
            recent = list(messages[-self.recent_limit:])
            older = list(messages[:-self.recent_limit])

        summary, clipped_summary = self._summarize(older)
        truncated = truncated or clipped_summary

        facts: list[MemoryFact] = []
        for item in memories:
            if isinstance(item, MemoryFact):
                fact = item
            elif isinstance(item, dict):
                key = str(item.get("key") or "")
                if not key:
                    continue
                try:
                    score = float(item.get("score", 1.0))
                except (TypeError, ValueError):
                    score = 1.0
                fact = MemoryFact(key=key, value=item.get("value"),
                                  kind=str(item.get("kind") or "fact"), score=score)
            else:
                continue
            facts.append(fact)
        facts.sort(key=lambda fact: (-fact.score, fact.key))
        facts = facts[: self.max_memory_items]

        # Orçamento: reserva espaço para o que é sempre necessário antes de
        # preencher a janela de histórico.
        budget = self.max_chars
        current_text, clipped = self._clip(current, self.message_chars)
        truncated = truncated or clipped
        budget -= len(current_text)

        summary_text, clipped = self._clip(summary, min(self.summary_chars, max(80, budget // 4)))
        truncated = truncated or clipped
        budget -= len(summary_text)

        kept_memories: list[MemoryFact] = []
        for fact in facts:
            value, clipped = self._clip(str(fact.value), self.memory_chars)
            truncated = truncated or clipped
            entry = self._clip(f"{fact.kind}:{fact.key}={value}", self.memory_chars + 80)[0]
            if len(entry) > max(0, budget // 4) or len(kept_memories) >= self.max_memory_items:
                truncated = True
                continue
            budget -= len(entry)
            kept_memories.append(MemoryFact(key=fact.key, value=value,
                                            kind=fact.kind, score=fact.score))

        kept_recent: list[Message] = []
        for message in reversed(recent):
            content, clipped = self._clip(message.content, self.message_chars)
            truncated = truncated or clipped
            if len(content) + len(message.role) + 12 > budget:
                truncated = True
                continue
            budget -= len(content) + len(message.role) + 12
            kept_recent.append(Message(role=message.role, content=content))
        kept_recent.reverse()

        used = (len(current_text) + len(summary_text)
                + sum(len(f"{m.kind}:{m.key}={m.value}") for m in kept_memories)
                + sum(len(m.content) + len(m.role) + 12 for m in kept_recent))
        return ContextPackage(
            recent=tuple(kept_recent),
            summary=summary_text,
            memories=tuple(kept_memories),
            current=current_text,
            token_estimate=max(1, math.ceil(used / 4)),
            truncated=truncated,
            history_total=len(messages),
        )
