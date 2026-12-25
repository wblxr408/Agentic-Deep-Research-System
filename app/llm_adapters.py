"""Small compatibility adapters for providers that are not OpenAI wire-compatible."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import AsyncIterator, Iterator
from types import SimpleNamespace
from typing import Any

import httpx

from app.llm_usage import normalize_usage

_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504, 529})


def _build_anthropic_body(
    *,
    model: str,
    messages: list[dict[str, Any]],
    stream: bool,
    max_tokens: int,
    temperature: float | None,
    cache_control: dict | None,
) -> dict[str, Any]:
    system = "\n\n".join(str(item.get("content", "")) for item in messages if item.get("role") == "system")
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": [
            {"role": item.get("role", "user"), "content": item.get("content", "")}
            for item in messages
            if item.get("role") != "system"
        ],
        "stream": stream,
    }
    if system:
        if cache_control is not None:
            # Explicit block-level prefix cache marker on the static system prompt.
            body["system"] = [{"type": "text", "text": system, "cache_control": cache_control}]
        else:
            body["system"] = system
    if temperature is not None:
        body["temperature"] = temperature
    if cache_control is not None:
        body["cache_control"] = cache_control
    return body


def _should_retry_response(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response is not None and exc.response.status_code in _RETRYABLE_STATUSES
    return False


def _parse_sse_data_line(line: str) -> dict[str, Any] | None:
    if not line or line.startswith(":"):
        return None
    if not line.startswith("data:"):
        return None
    raw = line[5:].strip()
    if not raw or raw == "[DONE]":
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


class _AnthropicCompletions:
    def __init__(
        self,
        client: httpx.Client,
        base_url: str,
        headers: dict[str, str],
        timeout: Any = None,
        max_retries: int = 1,
    ) -> None:
        self._client = client
        self._base_url = base_url
        self._headers = headers
        self._timeout = timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
        self._max_retries = max(0, int(max_retries))

    def create(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        stream: bool = False,
        max_tokens: int = 1024,
        temperature: float | None = None,
        cache_control: dict | None = None,
        **_: Any,
    ) -> Any:
        body = _build_anthropic_body(
            model=model,
            messages=messages,
            stream=stream,
            max_tokens=max_tokens,
            temperature=temperature,
            cache_control=cache_control,
        )
        if stream:
            return self._stream(body)
        last_error: BaseException | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.post(
                    f"{self._base_url}/v1/messages",
                    headers=self._headers,
                    json=body,
                    timeout=self._timeout,
                )
                response.raise_for_status()
                payload = response.json()
                content = "".join(
                    item.get("text", "") for item in payload.get("content", []) if item.get("type") == "text"
                )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                    usage=SimpleNamespace(**normalize_usage(payload.get("usage"), protocol="anthropic_messages")),
                )
            except Exception as exc:
                last_error = exc
                if attempt >= self._max_retries or not _should_retry_response(exc):
                    raise
                time.sleep(random.uniform(0.15, min(3.0, 0.5 * (2 ** attempt))))
        assert last_error is not None
        raise last_error

    def _stream(self, body: dict[str, Any]) -> Iterator[Any]:
        native_usage: dict[str, Any] = {}
        completed = False
        delivered_any = False
        attempt = 0
        while True:
            try:
                with self._client.stream(
                    "POST",
                    f"{self._base_url}/v1/messages",
                    headers=self._headers,
                    json=body,
                    timeout=self._timeout,
                ) as response:
                    response.raise_for_status()
                    for line in response.iter_lines():
                        payload = _parse_sse_data_line(line)
                        if payload is None:
                            continue
                        event_type = payload.get("type")
                        if event_type == "message_start":
                            native_usage.update(payload.get("message", {}).get("usage") or {})
                        elif event_type == "message_delta":
                            # Message usage is cumulative, not a per-event token delta.
                            native_usage.update(payload.get("usage") or {})
                        elif event_type == "message_stop":
                            completed = True
                        elif event_type == "content_block_delta":
                            delta = payload.get("delta", {}).get("text", "")
                            if delta:
                                delivered_any = True
                                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=delta))])
                    if completed:
                        yield SimpleNamespace(
                            choices=[],
                            usage=SimpleNamespace(**normalize_usage(native_usage, protocol="anthropic_messages")),
                        )
                return
            except Exception as exc:
                if delivered_any or attempt >= self._max_retries or not _should_retry_response(exc):
                    raise
                attempt += 1
                time.sleep(random.uniform(0.15, min(3.0, 0.5 * (2 ** (attempt - 1)))))


class AnthropicCompatibleClient:
    """Expose Anthropic Messages as the limited chat.completions surface agents use."""

    def __init__(
        self,
        http_client: httpx.Client,
        base_url: str,
        headers: dict[str, str],
        *,
        max_retries: int = 1,
    ) -> None:
        self._http_client, self._headers = http_client, headers
        self._max_retries = max(0, int(max_retries))
        self.chat = SimpleNamespace(
            completions=_AnthropicCompletions(http_client, base_url, headers, max_retries=self._max_retries)
        )
        self.base_url = base_url

    def with_options(self, *, timeout=None, max_retries=None, **_):
        retries = self._max_retries if max_retries is None else max(0, int(max_retries))
        result = AnthropicCompatibleClient(self._http_client, self.base_url, self._headers, max_retries=retries)
        result.chat.completions._timeout = timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
        return result


class _AsyncAnthropicCompletions:
    def __init__(
        self,
        client: httpx.AsyncClient,
        base_url: str,
        headers: dict[str, str],
        timeout: Any = None,
        max_retries: int = 1,
    ) -> None:
        self._client = client
        self._base_url = base_url
        self._headers = headers
        self._timeout = timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
        self._max_retries = max(0, int(max_retries))

    async def create(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        stream: bool = False,
        max_tokens: int = 1024,
        temperature: float | None = None,
        cache_control: dict | None = None,
        **_: Any,
    ) -> Any:
        body = _build_anthropic_body(
            model=model,
            messages=messages,
            stream=stream,
            max_tokens=max_tokens,
            temperature=temperature,
            cache_control=cache_control,
        )
        if stream:
            return self._stream(body)
        last_error: BaseException | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await self._client.post(
                    f"{self._base_url}/v1/messages",
                    headers=self._headers,
                    json=body,
                    timeout=self._timeout,
                )
                response.raise_for_status()
                payload = response.json()
                content = "".join(
                    item.get("text", "") for item in payload.get("content", []) if item.get("type") == "text"
                )
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                    usage=SimpleNamespace(**normalize_usage(payload.get("usage"), protocol="anthropic_messages")),
                )
            except Exception as exc:
                last_error = exc
                if attempt >= self._max_retries or not _should_retry_response(exc):
                    raise
                await asyncio.sleep(random.uniform(0.15, min(3.0, 0.5 * (2 ** attempt))))
        assert last_error is not None
        raise last_error

    async def _stream(self, body: dict[str, Any]) -> AsyncIterator[Any]:
        native_usage: dict[str, Any] = {}
        completed = False
        delivered_any = False
        attempt = 0
        while True:
            try:
                async with self._client.stream(
                    "POST",
                    f"{self._base_url}/v1/messages",
                    headers=self._headers,
                    json=body,
                    timeout=self._timeout,
                ) as response:
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        payload = _parse_sse_data_line(line)
                        if payload is None:
                            continue
                        event_type = payload.get("type")
                        if event_type == "message_start":
                            native_usage.update(payload.get("message", {}).get("usage") or {})
                        elif event_type == "message_delta":
                            native_usage.update(payload.get("usage") or {})
                        elif event_type == "message_stop":
                            completed = True
                        elif event_type == "content_block_delta":
                            delta = payload.get("delta", {}).get("text", "")
                            if delta:
                                delivered_any = True
                                yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=delta))])
                    if completed:
                        yield SimpleNamespace(
                            choices=[],
                            usage=SimpleNamespace(**normalize_usage(native_usage, protocol="anthropic_messages")),
                        )
                return
            except Exception as exc:
                if delivered_any or attempt >= self._max_retries or not _should_retry_response(exc):
                    raise
                attempt += 1
                await asyncio.sleep(random.uniform(0.15, min(3.0, 0.5 * (2 ** (attempt - 1)))))


class AsyncAnthropicCompatibleClient:
    """Async counterpart exposing Anthropic Messages as chat.completions."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        base_url: str,
        headers: dict[str, str],
        *,
        max_retries: int = 1,
    ) -> None:
        self._http_client, self._headers = http_client, headers
        self._max_retries = max(0, int(max_retries))
        self.chat = SimpleNamespace(
            completions=_AsyncAnthropicCompletions(http_client, base_url, headers, max_retries=self._max_retries)
        )
        self.base_url = base_url

    def with_options(self, *, timeout=None, max_retries=None, **_):
        retries = self._max_retries if max_retries is None else max(0, int(max_retries))
        result = AsyncAnthropicCompatibleClient(self._http_client, self.base_url, self._headers, max_retries=retries)
        result.chat.completions._timeout = timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT
        return result
