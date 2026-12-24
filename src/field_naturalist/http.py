"""A small JSON-over-HTTP client with caching, pacing and retries.

Every outbound request in this project goes through `JsonApiClient`, so the
rate-limit behaviour lives in one place:

* responses are cached in memory and (optionally) on disk for `cache_ttl` seconds;
* requests are serialised and spaced at least `min_interval` seconds apart;
* 429 and 5xx responses and network errors are retried with exponential
  backoff, honouring a `Retry-After` header when the server sends one.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import httpx

from .safety import clean_text

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class ApiError(Exception):
    """An upstream API call failed. `status` is None for network errors."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class JsonApiClient:
    def __init__(
        self,
        base_url: str,
        *,
        headers: dict[str, str] | None = None,
        min_interval: float = 0.0,
        cache_ttl: float = 3600.0,
        cache_dir: Path | None = None,
        max_retries: int = 4,
        backoff_base: float = 1.0,
        max_backoff: float = 60.0,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._headers = dict(headers or {})
        self._min_interval = min_interval
        self._cache_ttl = cache_ttl
        self._cache_dir = cache_dir
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._max_backoff = max_backoff
        self._timeout = timeout
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._memory: dict[str, tuple[float, Any]] = {}
        self._last_request: float | None = None
        self._lock: anyio.Lock | None = None
        self._http: httpx.AsyncClient | None = None

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self.request("GET", path, params=params)

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send one request. `headers` are added to this request only."""
        params = {k: v for k, v in (params or {}).items() if v is not None}
        key = self._cache_key(method, path, params, json_body)
        hit, value = self._cache_get(key)
        if hit:
            return value

        if self._lock is None:
            self._lock = anyio.Lock()
        async with self._lock:
            # Another task may have filled the cache while we waited.
            hit, value = self._cache_get(key)
            if hit:
                return value
            value = await self._fetch_with_retries(method, path, params, json_body, headers)
            self._cache_put(key, value)
            return value

    # ------------------------------------------------------------------ fetch

    async def _fetch_with_retries(
        self,
        method: str,
        path: str,
        params: dict[str, Any],
        json_body: Any,
        headers: dict[str, str] | None,
    ) -> Any:
        if self._http is None:
            # Redirects are not followed: a redirect must never carry our
            # credential headers to a different host.
            self._http = httpx.AsyncClient(
                headers=self._headers,
                timeout=self._timeout,
                transport=self._transport,
                follow_redirects=False,
            )
        last_error = ApiError(None, "request was not attempted")
        for attempt in range(self._max_retries + 1):
            await self._pace()
            retry_after: float | None = None
            try:
                response = await self._http.request(
                    method,
                    self._base_url + path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                last_error = ApiError(None, f"network error ({type(exc).__name__})")
            else:
                if response.status_code in RETRY_STATUS:
                    retry_after = _parse_retry_after(response.headers.get("retry-after"))
                    last_error = ApiError(response.status_code, _error_message(response))
                elif response.status_code >= 300:
                    # 4xx will not improve on retry, and a 3xx is refused
                    # rather than followed (see the note on redirects above).
                    raise ApiError(response.status_code, _error_message(response))
                else:
                    try:
                        return response.json()
                    except ValueError as exc:
                        raise ApiError(response.status_code, "response was not valid JSON") from exc
            if attempt < self._max_retries:
                await self._sleep(self._backoff_delay(attempt, retry_after))
        raise last_error

    async def _pace(self) -> None:
        if self._last_request is not None and self._min_interval > 0:
            wait = self._last_request + self._min_interval - self._clock()
            if wait > 0:
                await self._sleep(wait)
        self._last_request = self._clock()

    def _backoff_delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(self._max_backoff, max(0.0, retry_after))
        base = min(self._max_backoff, self._backoff_base * (2**attempt))
        return base + random.uniform(0, base * 0.25)

    # ------------------------------------------------------------------ cache

    def _cache_key(self, method: str, path: str, params: dict[str, Any], body: Any) -> str:
        # Headers are deliberately left out, so an API key never reaches the
        # cache key or a cache file name.
        raw = json.dumps([method, self._base_url + path, params, body], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _cache_get(self, key: str) -> tuple[bool, Any]:
        if self._cache_ttl <= 0:
            return False, None
        entry = self._memory.get(key)
        if entry is not None:
            if entry[0] > time.time():
                return True, entry[1]
            del self._memory[key]
        if self._cache_dir is not None:
            try:
                stored = json.loads((self._cache_dir / f"{key}.json").read_text())
                expires = float(stored["expires"])
                if expires > time.time():
                    self._memory[key] = (expires, stored["value"])
                    return True, stored["value"]
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return False, None

    def _cache_put(self, key: str, value: Any) -> None:
        if self._cache_ttl <= 0:
            return
        expires = time.time() + self._cache_ttl
        self._memory[key] = (expires, value)
        if self._cache_dir is not None:
            try:
                self._cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                path = self._cache_dir / f"{key}.json"
                path.write_text(json.dumps({"expires": expires, "value": value}))
            except OSError:
                pass  # A read-only cache directory must not break a tool call.


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None  # HTTP-date form: fall back to exponential backoff.


def _error_message(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = str(body.get("message") or body.get("error") or "")
    except ValueError:
        pass
    # Upstream error text is untrusted, so it is cleaned and kept short.
    detail = clean_text(detail, 200)
    return f"HTTP {response.status_code}" + (f": {detail}" if detail else "")
