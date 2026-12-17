"""Cliente HTTP assíncrono para as tools do proxy (envelope {ok, data, error})."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from pydantic import ValidationError

from config import Settings
from models import ToolEnvelope

log = logging.getLogger("doris.tools")


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _log(level: int, tool: str, cid: str, message: str, *args: Any) -> None:
    """Loga uma chamada de tool com identificadores que permitem reconstruir o turno."""
    log.log(level, "tool=%s conversation_id=%s " + message, tool, cid, *args)


class ToolError(Exception):
    def __init__(self, message: str, code: str = "tool_error", status: int = 0,
                 retryable: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.retryable = retryable


class ToolsClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=settings.proxy_url,
            timeout=httpx.Timeout(settings.tool_timeout_s),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def call(self, tool: str, conversation_id: str, **payload: Any) -> dict[str, Any]:
        # RF-14: retry só para 5xx com `retryable:true`. Erros como `not_found`
        # e respostas 4xx são definitivos — repeti-los só gastaria o orçamento do turno.
        body = {"conversation_id": conversation_id, **payload}
        last_error: ToolError | None = None
        for attempt in range(self.settings.max_retries + 1):
            started = time.monotonic()
            try:
                response = await self._client.post(f"/tools/{tool}", json=body)
            except httpx.HTTPError as exc:
                last_error = ToolError(f"falha de rede ao chamar {tool}: {exc}", "network", 0, True)
                _log(logging.WARNING, tool, conversation_id,
                     "status=network attempt=%d duration_ms=%d error=%s",
                     attempt + 1, _ms(started), str(exc)[:200])
            else:
                try:
                    data = response.json()
                except ValueError:
                    data = {}
                try:
                    envelope = ToolEnvelope.model_validate(data)
                except ValidationError:
                    envelope = ToolEnvelope(
                        ok=False,
                        error={"code": "invalid_envelope",
                               "message": f"{tool} retornou um envelope inválido",
                               "retryable": False},
                    )
                if envelope.ok:
                    _log(logging.INFO, tool, conversation_id,
                         "status=ok attempt=%d duration_ms=%d",
                         attempt + 1, _ms(started))
                    return envelope.data or {}
                error = envelope.error
                last_error = ToolError(
                    str(error.message) if error else f"{tool} falhou (HTTP {response.status_code})",
                    str(error.code) if error else "tool_error",
                    response.status_code,
                    bool(error.retryable) if error else False,
                )
                _log(logging.WARNING, tool, conversation_id,
                     "status=error code=%s attempt=%d duration_ms=%d message=%s",
                     last_error.code, attempt + 1, _ms(started), last_error.message[:200])
                # Só tenta de novo se o proxy sinalizou erro transitório de servidor.
                if response.status_code < 500 or not last_error.retryable:
                    raise last_error
            if attempt < self.settings.max_retries:
                await asyncio.sleep(0.25 * (attempt + 1))
        assert last_error is not None
        raise last_error

    async def search(self, cid: str, query: str, limit: int = 8) -> list[dict[str, Any]]:
        data = await self.call("search_by_text", cid, query=query, limit=min(12, max(1, limit)))
        products = data.get("products")
        return [p for p in products if isinstance(p, dict)] if isinstance(products, list) else []

    async def garment(self, cid: str, search_item_id: str) -> dict[str, Any]:
        return await self.call("garment_creation", cid, search_item_id=search_item_id)

    async def tryon(self, cid: str, garment_id: str) -> dict[str, Any]:
        return await self.call("tryon", cid, garment_ids=[garment_id], avatar_pose="NORMAL")

    async def looks(self, cid: str, limit: int = 20) -> list[dict[str, Any]]:
        data = await self.call("looks", cid, limit=limit)
        looks = data.get("looks")
        return [lk for lk in looks if isinstance(lk, dict)] if isinstance(looks, list) else []

    async def wardrobe(self, cid: str, garment_types: list[str] | None = None) -> list[dict[str, Any]]:
        payload = {"garment_types": garment_types} if garment_types else {}
        data = await self.call("wardrobe", cid, **payload)
        garments = data.get("garments")
        return [g for g in garments if isinstance(g, dict)] if isinstance(garments, list) else []

    async def avatar(self, cid: str) -> dict[str, Any]:
        return await self.call("avatar", cid)

    async def show(self, cid: str, kind: str, value: str) -> None:
        await self.call("show_artifact", cid, type=kind, value=value)
