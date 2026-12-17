"""Adapter: implementa os contratos de `core.memory` sobre o SQLite da Doris.

Toda a especificidade da aplicação (preferências de moda, estado da busca, ids de
conversa) fica aqui; `core/` continua reutilizável em outro agente.
"""
from __future__ import annotations

from typing import Any, Sequence

from core.memory import MemoryCandidate, MemoryDecision, MemoryStore, SnapshotStore


class DorisMemoryStore(MemoryStore, SnapshotStore):
    def __init__(self, store: Any) -> None:
        self.store = store

    def save(self, user_id: str, candidates: Sequence[MemoryCandidate]) -> None:
        preferences: dict[str, Any] = {}
        facts: list[dict[str, Any]] = []
        for candidate in candidates:
            if candidate.kind == "preference":
                if candidate.key == "disliked_colors" and isinstance(candidate.value, list):
                    current = preferences.get("disliked_colors") or []
                    preferences["disliked_colors"] = list(dict.fromkeys(
                        list(current) + [str(color) for color in candidate.value]))
                elif candidate.value not in (None, "", []):
                    preferences[candidate.key] = candidate.value
            elif candidate.kind in {"fact", "decision"}:
                facts.append({
                    "kind": candidate.kind,
                    "key": candidate.key,
                    "value": candidate.value,
                    "score": candidate.score,
                    "source": candidate.reason,
                })
        self.store.save_preferences(user_id, preferences)
        self.store.save_memories(user_id, facts)

    def save_snapshot(self, conversation_id: str, user_id: str,
                      preferences: dict[str, Any], state: dict[str, Any]) -> None:
        # Preferências descobertas pelo roteador no mesmo turno precisam valer já
        # para a seletora; a gravação em disco acontece aqui, fora do hot path.
        self.store.save_preferences(user_id, preferences)
        if state:
            self.store.save_state(conversation_id, state)

    def log_decisions(self, conversation_id: str, user_id: str,
                      decision: MemoryDecision) -> None:
        items: list[dict[str, Any]] = [
            {"action": "save", "kind": item.kind, "key": item.key,
             "value": item.value, "reason": item.reason, "score": item.score}
            for item in decision.saved
        ]
        items.extend(
            {"action": "discard", "kind": "noise", "key": "",
             "value": item.get("text") or "", "reason": item.get("reason") or "",
             "score": 0.0}
            for item in decision.discarded
        )
        self.store.log_memory_decisions(conversation_id, user_id, items)
