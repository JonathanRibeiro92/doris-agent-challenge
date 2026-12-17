"""Persistência leve: histórico por conversa, estado volátil e preferências por usuário."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConversationStore:
    def __init__(self, db_path: str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS turns (
                    conversation_id TEXT NOT NULL,
                    user_id        TEXT NOT NULL,
                    seq            INTEGER NOT NULL,
                    role           TEXT NOT NULL,
                    content        TEXT NOT NULL,
                    meta           TEXT,
                    created_at     TEXT NOT NULL,
                    PRIMARY KEY (conversation_id, seq)
                );
                CREATE TABLE IF NOT EXISTS preferences (
                    user_id     TEXT NOT NULL,
                    key         TEXT NOT NULL,
                    value       TEXT NOT NULL,
                    updated_at  TEXT NOT NULL,
                    PRIMARY KEY (user_id, key)
                );
                CREATE TABLE IF NOT EXISTS turn_state (
                    conversation_id TEXT PRIMARY KEY,
                    payload         TEXT NOT NULL,
                    updated_at      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS memories (
                    user_id     TEXT NOT NULL,
                    kind        TEXT NOT NULL,
                    key         TEXT NOT NULL,
                    value       TEXT NOT NULL,
                    score       REAL NOT NULL,
                    source      TEXT,
                    updated_at  TEXT NOT NULL,
                    PRIMARY KEY (user_id, kind, key)
                );
                CREATE TABLE IF NOT EXISTS memory_decisions (
                    conversation_id TEXT NOT NULL,
                    seq             INTEGER NOT NULL,
                    user_id         TEXT NOT NULL,
                    action          TEXT NOT NULL,
                    kind            TEXT,
                    key             TEXT,
                    value           TEXT,
                    reason          TEXT,
                    score           REAL,
                    created_at      TEXT NOT NULL,
                    PRIMARY KEY (conversation_id, seq)
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5)

    # ── histórico ────────────────────────────────────────────────────────────
    def append_turn(self, cid: str, user_id: str, role: str, content: str,
                    meta: dict[str, Any] | None = None) -> None:
        with self._connect() as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE conversation_id = ?", (cid,)
            ).fetchone()[0]
            conn.execute(
                "INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cid, user_id, seq, role, content[:8000],
                 json.dumps(meta or {}, ensure_ascii=False), _now()),
            )

    def recent(self, cid: str, limit: int = 12) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content FROM turns WHERE conversation_id = ? "
                "ORDER BY seq DESC LIMIT ?", (cid, limit)
            ).fetchall()
        return [{"role": role, "content": content} for role, content in reversed(rows)]

    # ── preferências de longo prazo (por user completo, com sufixo) ──────────
    def get_preferences(self, user_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT key, value FROM preferences WHERE user_id = ?", (user_id,)
            ).fetchall()
        out: dict[str, Any] = {}
        for key, value in rows:
            try:
                out[key] = json.loads(value)
            except ValueError:
                out[key] = value
        return out

    def save_preferences(self, user_id: str, preferences: dict[str, Any]) -> None:
        if not isinstance(preferences, dict) or not preferences:
            return
        with self._connect() as conn:
            for key, value in preferences.items():
                if value is None or value == "" or value == []:
                    continue
                conn.execute(
                    "INSERT INTO preferences VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(user_id, key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (user_id, str(key), json.dumps(value, ensure_ascii=False), _now()),
                )

    # ── estado do turno (resultados da busca para resolver referências) ──────
    def save_state(self, cid: str, payload: dict[str, Any]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO turn_state VALUES (?, ?, ?) "
                "ON CONFLICT(conversation_id) DO UPDATE SET payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (cid, json.dumps(payload, ensure_ascii=False), _now()),
            )

    def get_state(self, cid: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload FROM turn_state WHERE conversation_id = ?", (cid,)
            ).fetchone()
        if not row:
            return {}
        try:
            parsed = json.loads(row[0])
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    # ── memórias duráveis e auditoria das decisões ────────────────────────────
    def save_memories(self, user_id: str, items: list[dict[str, Any]]) -> None:
        """Salva fatos/decisões avaliados fora do hot path."""
        if not items:
            return
        with self._connect() as conn:
            for item in items:
                key = str(item.get("key") or "").strip()
                if not key:
                    continue
                conn.execute(
                    "INSERT INTO memories VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(user_id, kind, key) DO UPDATE SET "
                    "value=excluded.value, score=excluded.score, "
                    "source=excluded.source, updated_at=excluded.updated_at",
                    (user_id, str(item.get("kind") or "fact"), key,
                     json.dumps(item.get("value"), ensure_ascii=False),
                     float(item.get("score") or 1.0), str(item.get("source") or ""), _now()),
                )

    def get_memories(self, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT kind, key, value, score, source FROM memories WHERE user_id = ? "
                "ORDER BY score DESC, updated_at DESC LIMIT ?", (user_id, limit)
            ).fetchall()
        out: list[dict[str, Any]] = []
        for kind, key, value, score, source in rows:
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                parsed = value
            out.append({"kind": kind, "key": key, "value": parsed,
                        "score": score, "source": source})
        return out

    def log_memory_decisions(self, cid: str, user_id: str,
                             items: list[dict[str, Any]]) -> None:
        """Registro auditável do que foi guardado e do que foi descartado."""
        if not items:
            return
        with self._connect() as conn:
            seq = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM memory_decisions WHERE conversation_id = ?",
                (cid,),
            ).fetchone()[0]
            for item in items:
                conn.execute(
                    "INSERT INTO memory_decisions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cid, seq, user_id, str(item.get("action") or "discard"),
                     str(item.get("kind") or ""), str(item.get("key") or ""),
                     json.dumps(item.get("value"), ensure_ascii=False),
                     str(item.get("reason") or ""), float(item.get("score") or 0.0), _now()),
                )
                seq += 1

    def memory_log(self, cid: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT action, kind, key, value, reason, score FROM memory_decisions "
                "WHERE conversation_id = ? ORDER BY seq", (cid,)
            ).fetchall()
        out: list[dict[str, Any]] = []
        for action, kind, key, value, reason, score in rows:
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                parsed = value
            out.append({"action": action, "kind": kind, "key": key,
                        "value": parsed, "reason": reason, "score": score})
        return out
