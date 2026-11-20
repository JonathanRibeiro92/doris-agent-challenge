"""Smoke test manual dos 6 cenários através do proxy.

Uso (com `docker compose up` rodando):

    python agent/tests/manual_smoke.py

Não é coletado pelo pytest porque o arquivo não começa com `test_`.
"""
from __future__ import annotations

import argparse
import json

import httpx

SCENARIOS = [
    ("c1", "u_ana", "Me acha uma camisa de linho branca até R$300"),
    ("c2", "u_bruno", "Tenho um casamento na praia sábado, o que eu visto?"),
    ("c3", "u_carla", "O que você acha do meu último look?"),
    ("c4a", "u_ana", "Odeio amarelo, visto M e curto estilo minimalista."),
    ("c4b", "u_ana", "Me sugere algo pra um jantar"),
    ("c5a", "u_ana", "Tem jaqueta jeans?"),
    ("c5b", "u_ana", "Quero provar a jaqueta de couro preta"),
    ("c6a", "u_bruno", "Oi"),
    ("c6b", "u_bruno", "Qual a capital da França?"),
]


def _events(raw: str) -> list[dict]:
    out = []
    for line in raw.splitlines():
        if not line.startswith("data: "):
            continue
        payload = line[6:]
        if payload == "[DONE]":
            continue
        try:
            parsed = json.loads(payload)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://localhost:3000")
    parser.add_argument("--no-reset", action="store_true",
                        help="não chama /admin/reset antes dos cenários")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    if not args.no_reset:
        httpx.post(f"{base}/admin/reset", timeout=10)

    for cid, user, message in SCENARIOS:
        response = httpx.post(
            f"{base}/chat",
            json={"user_id": user, "conversation_id": cid,
                  "message": message, "images": []},
            timeout=120,
        )
        events = _events(response.text)
        artifacts = []
        for event in events:
            card = event.get("artifact") or {}
            kind = card.get("kind")
            if kind == "PRODUCT":
                artifacts.append(f"PRODUCT:{card.get('item_id')}:{card.get('name')}")
            elif kind == "TRYON_CARD":
                artifacts.append(f"TRYON_CARD:{card.get('tryon_id')}:{card.get('item_ids')}")
        text = " ".join(str(e.get("delta", "")) for e in events
                        if e.get("type") == "text").strip()
        errors = [e for e in events if e.get("type") == "error"]

        log = httpx.get(f"{base}/admin/log", params={"conversation_id": cid}, timeout=10).json()
        turns = log.get("turns") or []
        calls = [c.get("tool") for turn in turns[-1:] for c in (turn.get("calls") or [])]

        print("=" * 78)
        print(f"[{cid}] {message!r}  HTTP {response.status_code}")
        print("cards :", artifacts)
        print("texto :", text[:320])
        print("tools :", calls)
        if errors:
            print("ERROS :", errors)


if __name__ == "__main__":
    main()
