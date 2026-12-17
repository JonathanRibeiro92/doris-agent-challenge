"""Prompts versionados em arquivos .md, carregados com UTF-8 explícito."""
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def load(name: str) -> str:
    return (_DIR / f"{name}.md").read_text(encoding="utf-8").strip()


ROUTER = load("router")
ROUTER_TOOLS = load("router_tools")
SEARCH = load("search")
ANSWER = load("answer")
REVIEW = load("review")
