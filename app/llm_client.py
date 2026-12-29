"""
LLM Client Factory - Creates LLM clients with runtime configuration.

Priority: Runtime config > DB config > Environment variables
"""

from __future__ import annotations

import atexit
import importlib.util
import logging
import random
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from openai import AsyncOpenAI, OpenAI

from app.config import get_settings
from app.endpoint_resolver import resolve_endpoint
from app.llm_adapters import AnthropicCompatibleClient, AsyncAnthropicCompatibleClient
from app.llm_usage import price_usage, usage_from_response

logger = logging.getLogger(__name__)

_HTTP2_AVAILABLE = importlib.util.find_spec("h2") is not None
_POOL_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=40,
    keepalive_expiry=30.0,
)
_HTTP_POOL_LOCK = threading.Lock()
_HTTP_POOLS: dict[tuple[str, float, float, float, float], httpx.Client] = {}
_ASYNC_POOL_LOCK = threading.Lock()
_ASYNC_HTTP_POOLS: dict[tuple[str, float, float, float, float], httpx.AsyncClient] = {}
_MAX_POOLED_ORIGINS = 32
_RETRYABLE_HTTP_STATUSES = frozenset({429, 502, 503, 504, 529})

MODEL_PRICING_USD_PER_1K: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.005, 0.015),
}


def _origin_pool_key(base_url: str, timeout: httpx.Timeout) -> tuple[str, float, float, float, float]:
    parsed = urlsplit(str(base_url))
    scheme = (parsed.scheme or "https").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    origin = f"{scheme}://{host}:{port}"
    return (
        origin,
        float(timeout.connect or 10.0),
        float(timeout.read or 90.0),
        float(timeout.write or 30.0),
        float(timeout.pool or 10.0),
    )


def _shared_http_client(base_url: str, timeout: httpx.Timeout) -> httpx.Client:
    """Return a process-wide pooled httpx.Client keyed by (origin, timeout profile)."""
    key = _origin_pool_key(base_url, timeout)
    with _HTTP_POOL_LOCK:
        client = _HTTP_POOLS.get(key)
        if client is not None and not client.is_closed:
            return client
        if len(_HTTP_POOLS) >= _MAX_POOLED_ORIGINS:
            oldest_key = next(iter(_HTTP_POOLS))
            oldest = _HTTP_POOLS.pop(oldest_key, None)
            if oldest is not None and not oldest.is_closed:
                try:
                    oldest.close()
                except Exception:
                    pass
        client = httpx.Client(
            timeout=timeout,
            limits=_POOL_LIMITS,
            http2=_HTTP2_AVAILABLE,
        )
        _HTTP_POOLS[key] = client
        return client


def _shared_async_http_client(base_url: str, timeout: httpx.Timeout) -> httpx.AsyncClient:
    """Return a process-wide pooled httpx.AsyncClient keyed by (origin, timeout profile)."""
    key = _origin_pool_key(base_url, timeout)
    with _ASYNC_POOL_LOCK:
        client = _ASYNC_HTTP_POOLS.get(key)
        if client is not None and not client.is_closed:
            return client
        if len(_ASYNC_HTTP_POOLS) >= _MAX_POOLED_ORIGINS:
            _ASYNC_HTTP_POOLS.pop(next(iter(_ASYNC_HTTP_POOLS)), None)
        client = httpx.AsyncClient(
            timeout=timeout,
            limits=_POOL_LIMITS,
            http2=_HTTP2_AVAILABLE,
        )
        _ASYNC_HTTP_POOLS[key] = client
        return client


def close_llm_http_pools() -> None:
    """Close all shared synchronous LLM HTTP connection pools cleanly."""
    with _HTTP_POOL_LOCK:
        clients = list(_HTTP_POOLS.values())
        _HTTP_POOLS.clear()
    for client in clients:
        try:
            if not client.is_closed:
                client.close()
        except Exception:
            pass


async def aclose_llm_http_pools() -> None:
    """Close both synchronous and asynchronous shared LLM HTTP pools on shutdown."""
    close_llm_http_pools()
    with _ASYNC_POOL_LOCK:
        clients = list(_ASYNC_HTTP_POOLS.values())
        _ASYNC_HTTP_POOLS.clear()
    for client in clients:
        try:
            if not client.is_closed:
                await client.aclose()
        except Exception:
            pass


atexit.register(close_llm_http_pools)


def _llm_timeout_and_retries(*, reasoning_output: int = 0) -> tuple[httpx.Timeout, int]:
    resilience = getattr(get_settings(), "resilience", None)
    read = getattr(resilience, "llm_read_timeout_seconds", 90.0)
    if reasoning_output and "llm_read_timeout_seconds" not in getattr(resilience, "model_fields_set", ()):
        # Non-streaming responses can be silent until all reasoning has finished.
        # Allow for prefill and about 40 generated tokens/s. Explicit settings win.
        read = max(read, min(1800, 30 + reasoning_output / 40))
    timeout = httpx.Timeout(
        connect=getattr(resilience, "llm_connect_timeout_seconds", 10.0),
        read=read,
        write=getattr(resilience, "llm_write_timeout_seconds", 30.0),
        pool=getattr(resilience, "llm_pool_timeout_seconds", 10.0),
    )
    max_retries = int(getattr(resilience, "llm_max_retries", 1))
    return timeout, max(0, max_retries)


def _is_retryable_llm_error(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response is not None and exc.response.status_code in _RETRYABLE_HTTP_STATUSES
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int) and status_code in _RETRYABLE_HTTP_STATUSES:
        return True
    name = type(exc).__name__
    return name in {"RateLimitError", "APIConnectionError", "APITimeoutError", "InternalServerError"}


def _jitter_backoff_seconds(attempt: int, base: float = 0.4, cap: float = 4.0) -> float:
    return random.uniform(0.0, min(cap, base * (2 ** attempt)))


def get_llm_client_config() -> dict[str, Any]:
    """
    Get LLM client configuration with priority:
    1. Runtime config (set via API)
    2. Database config
    3. Environment variables

    Returns:
        Dict with provider, model, api_key, api_base, temperature, max_tokens
    """
    from app.api.config import get_runtime_llm_config

    # Check runtime config first
    runtime_config = get_runtime_llm_config()
    if runtime_config:
        return {
            "provider": runtime_config.provider,
            "model": runtime_config.model,
            "api_key": runtime_config.api_key,
            "api_base": runtime_config.api_base,
            "temperature": runtime_config.temperature,
            "max_tokens": runtime_config.max_tokens,
            "fallback_provider": runtime_config.fallback_provider,
            "fallback_model": runtime_config.fallback_model,
            "fallback_api_key": runtime_config.fallback_api_key,
            "routing": runtime_config.routing,
            'decision':runtime_config.decision.model_dump() if runtime_config.decision else None,
        }

    # Fallback to environment variables
    from app.model_scope import environment_model_allowed
    if not environment_model_allowed():
        raise ValueError('personal_model_configuration_required')
    settings = get_settings()
    return {
        "provider": settings.llm.provider,
        "model": settings.llm.model,
        "api_key": settings.llm.api_key,
        "api_base": settings.llm.api_base,
        "temperature": settings.llm.temperature,
        "max_tokens": settings.llm.max_tokens,
        "fallback_provider": settings.llm.fallback_provider,
        "fallback_model": settings.llm.fallback_model,
        "fallback_api_key": settings.llm.fallback_api_key,
        "routing": settings.llm.routing,
    }


def _create_client_for_config(config: dict[str, Any]) -> Any:
    final_api_key = str(config.get("api_key") or "")
    final_api_base = config.get("api_base")
    endpoint = resolve_endpoint(str(config.get("provider", "openai")), final_api_key, final_api_base)
    timeout, max_retries = _llm_timeout_and_retries()
    http_client = _shared_http_client(endpoint.base_url, timeout)
    if not endpoint.openai_compatible:
        return AnthropicCompatibleClient(http_client, endpoint.base_url, endpoint.headers, max_retries=max_retries)
    return OpenAI(
        api_key=final_api_key or "ollama",
        base_url=endpoint.base_url,
        default_headers=endpoint.headers,
        http_client=http_client,
        timeout=timeout,
        max_retries=max_retries,
    )


def _create_async_client_for_config(config: dict[str, Any]) -> Any:
    final_api_key = str(config.get("api_key") or "")
    final_api_base = config.get("api_base")
    endpoint = resolve_endpoint(str(config.get("provider", "openai")), final_api_key, final_api_base)
    timeout, max_retries = _llm_timeout_and_retries()
    http_client = _shared_async_http_client(endpoint.base_url, timeout)
    if not endpoint.openai_compatible:
        return AsyncAnthropicCompatibleClient(http_client, endpoint.base_url, endpoint.headers, max_retries=max_retries)
    return AsyncOpenAI(
        api_key=final_api_key or "ollama",
        base_url=endpoint.base_url,
        default_headers=endpoint.headers,
        http_client=http_client,
        timeout=timeout,
        max_retries=max_retries,
    )


def create_async_llm_client(
    api_key: str | None = None,
    api_base: str | None = None,
) -> Any:
    """Create an async LLM client backed by the process-wide pooled httpx.AsyncClient."""
    config = get_llm_client_config()
    return _create_async_client_for_config({
        **config,
        "api_key": api_key or config.get("api_key", ""),
        "api_base": api_base or config.get("api_base"),
    })


def create_llm_client(
    api_key: str | None = None,
    api_base: str | None = None,
) -> Any:
    """
    Create an OpenAI-compatible LLM client.

    Uses runtime config if available, otherwise falls back to env vars.

    Args:
        api_key: Override API key (optional)
        api_base: Override API base URL (optional)

    Returns:
        OpenAI client instance
    """
    config = get_llm_client_config()

    return _create_client_for_config({
        **config,
        "api_key": api_key or config.get("api_key", ""),
        "api_base": api_base or config.get("api_base"),
    })


def get_fallback_llm_config() -> dict[str, Any] | None:
    config = get_llm_client_config()
    provider = config.get("fallback_provider")
    model = config.get("fallback_model")
    api_key = config.get("fallback_api_key")
    if not provider or not model:
        return None
    return {
        "provider": provider,
        "model": model,
        "api_key": api_key or config.get("api_key", ""),
        # A fallback endpoint can be supplied as its provider default. Keeping
        # the primary custom base out avoids silently routing to a wrong host.
        "api_base": None,
    }


def create_fallback_llm_client() -> tuple[Any, str] | None:
    config = get_fallback_llm_config()
    if not config:
        return None
    return _create_client_for_config(config), str(config["model"])


class StreamInterruptedError(RuntimeError):
    """The provider failed after report text was already delivered."""


def call_chat_with_fallback(
    primary_client: Any,
    primary_model: str,
    fallback: tuple[Any, str] | None,
    **kwargs: Any,
) -> tuple[Any, str, bool]:
    """Call a non-streaming model and fail over only before any response exists."""
    try:
        return primary_client.chat.completions.create(model=primary_model, **kwargs), primary_model, False
    except Exception as primary_error:
        from app.llm_budget import BudgetedClient, TokenBudgetExceeded
        if isinstance(primary_error, TokenBudgetExceeded):
            raise
        if fallback is None:
            raise
        fallback_client, fallback_model = fallback
        if isinstance(primary_client, BudgetedClient):
            fallback_client = BudgetedClient(fallback_client,primary_client.budget,primary_client.purpose,
                skill_packet=primary_client.skill_packet,operation=primary_client.operation,
                content_unit_id=primary_client.content_unit_id)
        logger.warning("Primary LLM request failed before response; using fallback: %s", type(primary_error).__name__)
        return fallback_client.chat.completions.create(model=fallback_model, **kwargs), fallback_model, True


def call_chat_stream_with_fallback(
    primary_client: Any,
    primary_model: str,
    fallback: tuple[Any, str] | None,
    *,
    on_chunk: Callable[[str], None] | None = None,
    **kwargs: Any,
) -> tuple[str, Any, str, bool]:
    """Stream chat completions, failing over only before the first text delta arrives."""
    stream_kwargs = {**kwargs, "stream": True}

    def _consume(client: Any, model: str) -> tuple[str, Any]:
        parts: list[str] = []
        final_usage: Any = None
        delivered = False
        try:
            stream = client.chat.completions.create(model=model, **stream_kwargs)
            for chunk in stream:
                chunk_usage = getattr(chunk, "usage", None)
                if chunk_usage is not None:
                    final_usage = chunk_usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                text = getattr(delta, "content", None) if delta is not None else None
                if text:
                    delivered = True
                    parts.append(text)
                    if on_chunk is not None:
                        on_chunk(text)
            return "".join(parts), final_usage
        except Exception as exc:
            if delivered:
                raise StreamInterruptedError(f"stream_interrupted:{type(exc).__name__}") from exc
            raise

    try:
        text, usage = _consume(primary_client, primary_model)
        return text, usage, primary_model, False
    except StreamInterruptedError:
        raise
    except Exception as primary_error:
        from app.llm_budget import BudgetedClient, TokenBudgetExceeded
        if isinstance(primary_error, TokenBudgetExceeded) or fallback is None:
            raise
        fallback_client, fallback_model = fallback
        if isinstance(primary_client, BudgetedClient):
            fallback_client = BudgetedClient(
                fallback_client,
                primary_client.budget,
                primary_client.purpose,
                skill_packet=primary_client.skill_packet,
                operation=primary_client.operation,
                content_unit_id=primary_client.content_unit_id,
            )
        logger.warning(
            "Primary streaming LLM request failed before first chunk; using fallback: %s",
            type(primary_error).__name__,
        )
        text, usage = _consume(fallback_client, fallback_model)
        return text, usage, fallback_model, True


_LLM_SINGLEFLIGHT: Any = None


def _get_llm_singleflight() -> Any:
    global _LLM_SINGLEFLIGHT
    if _LLM_SINGLEFLIGHT is None:
        from app.crawl_cache import SingleflightGroup
        _LLM_SINGLEFLIGHT = SingleflightGroup()
    return _LLM_SINGLEFLIGHT


async def call_chat_async_singleflight(
    cache_key: str,
    primary_client: Any,
    primary_model: str,
    fallback: tuple[Any, str] | None,
    **kwargs: Any,
) -> tuple[Any, str, bool]:
    """Coalesce concurrent identical non-streaming LLM calls onto one in-flight request."""
    import asyncio
    group = _get_llm_singleflight()
    return await group.do(
        cache_key,
        lambda: asyncio.to_thread(
            call_chat_with_fallback,
            primary_client,
            primary_model,
            fallback,
            **kwargs,
        ),
    )


def get_llm_model() -> str:
    """Get the current LLM model name."""
    config = get_llm_client_config()
    return config.get("model", "qwen-plus")


def get_llm_temperature() -> float:
    """Get the current LLM temperature."""
    config = get_llm_client_config()
    return config.get("temperature", 0.7)


def get_llm_max_tokens() -> int:
    """Get the current LLM max tokens."""
    config = get_llm_client_config()
    return config.get("max_tokens", 8192)


def _estimate_ascii_non_ascii(text: str) -> tuple[int, int]:
    """O(N) C-speed split of ASCII vs non-ASCII/CJK characters using UTF-8 byte length."""
    char_len = len(text)
    if not char_len:
        return 0, 0
    utf8_len = len(text.encode("utf-8"))
    if utf8_len == char_len:
        return char_len, 0
    non_ascii = min(char_len, (utf8_len - char_len + 1) // 2)
    return char_len - non_ascii, non_ascii


def estimate_text_tokens(text: str | None) -> int:
    """Approximate token count with bilingual ASCII (~4 chars/tok) and CJK (~1.33 chars/tok) scaling."""
    if not text:
        return 0
    ascii_chars, non_ascii_chars = _estimate_ascii_non_ascii(text)
    if non_ascii_chars == 0:
        return max(1, ascii_chars // 4)
    return max(1, (ascii_chars + non_ascii_chars * 3) // 4)


def estimate_messages_tokens(messages: list[dict[str, Any]] | None) -> int:
    """Approximate token usage for OpenAI-style chat messages without giant intermediate strings."""
    if not messages:
        return 0
    ascii_total = 0
    non_ascii_total = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role", "")
        if role:
            a, na = _estimate_ascii_non_ascii(str(role))
            ascii_total += a
            non_ascii_total += na
        content = message.get("content", "")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    a, na = _estimate_ascii_non_ascii(part["text"])
                else:
                    a, na = _estimate_ascii_non_ascii(str(part))
                ascii_total += a
                non_ascii_total += na
        elif content:
            a, na = _estimate_ascii_non_ascii(str(content))
            ascii_total += a
            non_ascii_total += na
    if ascii_total == 0 and non_ascii_total == 0:
        return 0
    if non_ascii_total == 0:
        return max(1, ascii_total // 4)
    return max(1, (ascii_total + non_ascii_total * 3) // 4)


def estimate_cost_usd(
    model: str | None,
    *,
    prompt_tokens: int,
    completion_tokens: int,
) -> float:
    """Estimate request cost for models with known pricing."""
    if not model:
        return 0.0
    pricing = MODEL_PRICING_USD_PER_1K.get(model)
    if not pricing:
        return 0.0
    prompt_price, completion_price = pricing
    return round((prompt_tokens / 1000.0) * prompt_price + (completion_tokens / 1000.0) * completion_price, 6)


def collect_usage_metrics(
    *,
    response: Any | None = None,
    model: str | None = None,
    messages: list[dict[str, Any]] | None = None,
    completion_text: str | None = None,
) -> dict[str, Any]:
    """
    Normalize provider usage into a stable structure.

    If the provider does not return usage, fall back to a simple token estimate.
    """
    native_usage = usage_from_response(response)
    prompt_tokens = native_usage['prompt_tokens']
    completion_tokens = native_usage['completion_tokens']
    total_tokens = native_usage['total_tokens']
    estimated = False

    if prompt_tokens is None:
        prompt_tokens = estimate_messages_tokens(messages)
        estimated = True
    if completion_tokens is None:
        completion_tokens = estimate_text_tokens(completion_text)
        estimated = True
    if total_tokens is None:
        total_tokens = int(prompt_tokens or 0) + int(completion_tokens or 0)
        estimated = True

    rates = MODEL_PRICING_USD_PER_1K.get(model)
    price = {'input_per_million': rates[0]*1000, 'output_per_million': rates[1]*1000,
             'source': 'legacy_model_reference_not_endpoint_quote', 'basis': 'static_reference'} if rates else None
    cost = price_usage(native_usage, price)

    return {
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
        "total_tokens": int(total_tokens or 0),
        **cost,
        "provider_usage": native_usage,
        "estimated": estimated,
        "model": model,
    }


class LLMClientWrapper:
    """
    Wrapper that provides a lazily-initialized LLM client.

    Usage:
        client_wrapper = LLMClientWrapper()
        response = client_wrapper.client.chat.completions.create(...)
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
    ):
        self._api_key = api_key
        self._api_base = api_base
        self._client: OpenAI | None = None

    @property
    def client(self) -> OpenAI:
        """Get or create the LLM client."""
        if self._client is None:
            self._client = create_llm_client(
                api_key=self._api_key,
                api_base=self._api_base,
            )
        return self._client

    @property
    def model(self) -> str:
        """Get the current model name."""
        return get_llm_model()

    @property
    def temperature(self) -> float:
        """Get the current temperature."""
        return get_llm_temperature()

    @property
    def max_tokens(self) -> int:
        """Get the current max tokens."""
        return get_llm_max_tokens()

    def reset(self) -> None:
        """Reset the client to pick up new config."""
        self._client = None
