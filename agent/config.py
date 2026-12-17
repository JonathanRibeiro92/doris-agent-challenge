"""Configuração do agente, lida de variáveis de ambiente (docker-compose + .env)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    proxy_url: str
    openrouter_api_key: str
    openrouter_base_url: str
    model: str
    router_model: str
    db_path: str
    tool_timeout_s: float
    llm_timeout_s: float
    max_turn_s: float
    max_retries: int
    # Item 4: orçamento da engenharia de contexto (defaults preservam o comportamento atual).
    context_recent: int = 8
    context_summary_after: int = 16
    context_max_chars: int = 4000
    # Item 1/3: modelos por complexidade. Vazios = compatibilidade com DORIS_MODEL/DORIS_ROUTER_MODEL.
    small_model: str = ""
    large_model: str = ""
    memory_model: str = ""
    memory_load_timeout_s: float = 0.5
    memory_min_score: float = 0.5

    @classmethod
    def from_env(cls) -> "Settings":
        default_db = Path(__file__).resolve().parent / "data" / "agent.db"
        default_model = os.getenv("DORIS_MODEL", "openai/gpt-6-luna")
        small_default = os.getenv("DORIS_ROUTER_MODEL", default_model)
        return cls(
            proxy_url=os.getenv("PROXY_URL", "http://proxy:3000").rstrip("/"),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
            openrouter_base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            model=default_model,
            router_model=small_default,
            db_path=os.getenv("AGENT_DB_PATH", str(default_db)),
            tool_timeout_s=float(os.getenv("TOOL_TIMEOUT_S", "25")),
            llm_timeout_s=float(os.getenv("LLM_TIMEOUT_S", "30")),
            max_turn_s=float(os.getenv("MAX_TURN_S", "92")),
            max_retries=int(os.getenv("TOOL_MAX_RETRIES", "1")),
            context_recent=int(os.getenv("DORIS_CONTEXT_RECENT", "8")),
            context_summary_after=int(os.getenv("DORIS_CONTEXT_SUMMARY_AFTER", "16")),
            context_max_chars=int(os.getenv("DORIS_CONTEXT_MAX_CHARS", "4000")),
            small_model=os.getenv("DORIS_SMALL_MODEL", small_default),
            large_model=os.getenv("DORIS_LARGE_MODEL", default_model),
            memory_model=os.getenv("DORIS_MEMORY_MODEL", small_default),
            memory_load_timeout_s=float(os.getenv("DORIS_MEMORY_LOAD_TIMEOUT_S", "0.5")),
            memory_min_score=float(os.getenv("DORIS_MEMORY_MIN_SCORE", "0.5")),
        )
