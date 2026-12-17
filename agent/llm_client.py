"""Cliente da OpenRouter (API compatível com OpenAI): texto, JSON, streaming e tool calls."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from config import Settings
from models import ToolCall, ToolCallResult, parse_json_object


class LLMError(Exception):
    pass


class LLMClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client or httpx.AsyncClient(
            base_url=settings.openrouter_base_url,
            timeout=httpx.Timeout(settings.llm_timeout_s),
            headers={
                "Authorization": f"Bearer {settings.openrouter_api_key}",
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/dorisopensource/doris-agent-challenge",
                "X-Title": "Doris Agent",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _payload(self, system: str, user: Any, *, model: str | None,
                 temperature: float, max_tokens: int, stream: bool,
                 json_mode: bool, tools: list[dict[str, Any]] | None = None,
                 tool_choice: Any = None) -> dict[str, Any]:
        content = user if isinstance(user, list) else [{"type": "text", "text": str(user)}]
        payload: dict[str, Any] = {
            "model": model or self.settings.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": content},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        return payload

    def _require_key(self) -> None:
        if not self.settings.openrouter_api_key:
            raise LLMError("OPENROUTER_API_KEY não configurada")

    async def text(self, system: str, user: Any, *, model: str | None = None,
                   temperature: float = 0.4, max_tokens: int = 900) -> str:
        self._require_key()
        payload = self._payload(system, user, model=model, temperature=temperature,
                                max_tokens=max_tokens, stream=False, json_mode=False)
        # RF-14: erros HTTP (ex.: 429 do plano free) precisam virar LLMError para
        # que a resposta final use o texto determinístico em vez de derrubar o turno.
        try:
            response = await self._client.post("/chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"falha ao obter texto da OpenRouter: {exc}") from exc
        try:
            return str(body["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"resposta inesperada da OpenRouter: {body!r}") from exc

    async def json(self, system: str, user: Any, *, model: str | None = None,
                   temperature: float = 0.1, max_tokens: int = 1200) -> dict[str, Any]:
        self._require_key()
        payload = self._payload(system, user, model=model, temperature=temperature,
                                max_tokens=max_tokens, stream=False, json_mode=True)
        try:
            response = await self._client.post("/chat/completions", json=payload)
            if response.status_code == 400:  # modelo sem response_format
                payload.pop("response_format", None)
                response = await self._client.post("/chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
            raw = str(body["choices"][0]["message"]["content"] or "")
        except (httpx.HTTPError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"falha ao obter JSON da OpenRouter: {exc}") from exc
        parsed = parse_json_object(raw)
        if not parsed:
            raise LLMError("OpenRouter não retornou um JSON válido")
        return parsed

    async def call_tools(self, system: str, user: Any, *, tools: list[dict[str, Any]],
                         model: str | None = None, temperature: float = 0.1,
                         max_tokens: int = 900, tool_choice: Any = None) -> ToolCallResult:
        """Chama o modelo com definições de ferramentas e devolve as `tool_calls`.

        Se o modelo preferir responder em texto (modelos sem suporte a tools), o texto
        é preservado em `content` para o chamador decidir o fallback.
        """
        self._require_key()
        payload = self._payload(system, user, model=model, temperature=temperature,
                                max_tokens=max_tokens, stream=False, json_mode=False,
                                tools=tools, tool_choice=tool_choice)
        try:
            response = await self._client.post("/chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
            choices = body.get("choices")
            if not isinstance(choices, list) or not choices:
                raise LLMError("resposta sem choices na OpenRouter")
            message = choices[0].get("message") or {}
        except LLMError:
            raise
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise LLMError(f"falha no tool calling da OpenRouter: {exc}") from exc

        calls: list[ToolCall] = []
        for item in message.get("tool_calls") or []:
            if not isinstance(item, dict):
                continue
            function = item.get("function") or {}
            name = str(function.get("name") or "").strip()
            if not name:
                continue
            arguments = function.get("arguments") or {}
            if isinstance(arguments, str):
                arguments = parse_json_object(arguments)
            if not isinstance(arguments, dict):
                arguments = {}
            calls.append(ToolCall(id=str(item.get("id") or ""), name=name,
                                  arguments=arguments))
        content = str(message.get("content") or "")
        return ToolCallResult(content=content, calls=calls)

    async def stream_text(self, system: str, user: Any, *, model: str | None = None,
                          temperature: float = 0.4, max_tokens: int = 900) -> AsyncIterator[str]:
        self._require_key()
        payload = self._payload(system, user, model=model, temperature=temperature,
                                max_tokens=max_tokens, stream=True, json_mode=False)
        try:
            async with self._client.stream("POST", "/chat/completions", json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if raw == "[DONE]":
                        break
                    try:
                        obj = json.loads(raw)
                        choices = obj.get("choices") or []
                        delta = choices[0].get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            yield str(piece)
                    except (ValueError, IndexError, AttributeError):
                        continue
            return
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMError(f"falha no streaming da OpenRouter: {exc}") from exc
