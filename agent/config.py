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

    @classmethod
    def from_env(cls) -> "Settings":
        default_db = Path(__file__).resolve().parent / "data" / "agent.db"
        return cls(
            proxy_url=os.getenv("PROXY_URL", "http://proxy:3000").rstrip("/"),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
            openrouter_base_url=os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/"),
            model=os.getenv("DORIS_MODEL", "openai/gpt-6-luna"),
            router_model=os.getenv("DORIS_ROUTER_MODEL", os.getenv("DORIS_MODEL", "openai/gpt-6-luna")),
            db_path=os.getenv("AGENT_DB_PATH", str(default_db)),
            tool_timeout_s=float(os.getenv("TOOL_TIMEOUT_S", "25")),
            llm_timeout_s=float(os.getenv("LLM_TIMEOUT_S", "30")),
            max_turn_s=float(os.getenv("MAX_TURN_S", "92")),
            max_retries=int(os.getenv("TOOL_MAX_RETRIES", "1")),
        )
