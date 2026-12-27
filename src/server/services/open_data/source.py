"""One public data source as the server reads it: paced, cached, and given up
on for a while when it keeps failing.

Every worker shares the cached copies and the health record through Redis;
the breaker and the pacing are each worker's own, which at worst asks a source
that is down once more per worker. Keys and the SEC identity stay in this
process: a caller gets data or a ``SourceError``, whose text names neither.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import zlib
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx

from src.tools.web.breaker import CircuitBreaker, CircuitState

logger = logging.getLogger(__name__)
# httpx logs each address it asks at INFO, and FRED takes its key in the address.
logging.getLogger("httpx").setLevel(logging.WARNING)

_TIMEOUT_S = 25.0
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_HEALTH_TTL_S = 14 * 24 * 3600


class SourceError(Exception):
    """Why a source gave no data. ``code`` is one of the envelope's error codes
    (``mcp_servers/AGENT_CONTRACT.md``); ``detail`` is safe to show anyone."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _redis() -> Any | None:
    try:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        return cache.client if getattr(cache, "enabled", False) else None
    except Exception:  # noqa: BLE001 - no cache means a direct read
        return None


def day(value: Any, name: str) -> str | None:
    """``value`` as an ISO date, or None when there is none."""
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise SourceError("invalid_argument", f"{name} must be a date, YYYY-MM-DD") from None


def cache_key(source: str, key: str) -> str:
    return f"opendata:{source}:{key}"


def health_key(source: str) -> str:
    return f"opendata-health:{source}"


async def remembered(source: str, key: str, ttl_s: int, make: Callable[[], Any]) -> Any:
    """``make()``'s JSON value, kept ``ttl_s``; a cache that fails is no cache."""
    client = _redis()
    name = cache_key(source, key)
    if client is not None:
        try:
            held = await client.get(name)
            if held:
                return json.loads(zlib.decompress(held))
        except Exception:  # noqa: BLE001
            logger.debug("open data cache read failed", exc_info=True)
    value = await make()
    if client is not None:
        try:
            await client.set(name, zlib.compress(json.dumps(value, ensure_ascii=False).encode()), ex=ttl_s)
        except Exception:  # noqa: BLE001
            logger.debug("open data cache write failed", exc_info=True)
    return value


class Source:
    """A public HTTP source: ``get`` with pacing, one retry, a breaker and a
    record of when it last answered."""

    def __init__(self, name: str, *, interval_s: float = 0.0, hosts: frozenset[str]) -> None:
        self.name = name
        self.hosts = hosts
        self._interval = interval_s
        self._last = 0.0
        self._pace = asyncio.Lock()
        self.breaker = CircuitBreaker(name=f"open-data:{name}", failure_threshold=4, recovery_timeout=60.0, success_threshold=1)

    async def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> bytes:
        """The body; ``SourceError`` for anything else. Only an https address
        of this source's own hosts is asked, whatever a caller passed."""
        parsed = httpx.URL(url)
        if parsed.scheme != "https" or parsed.host not in self.hosts:
            raise SourceError("invalid_argument", f"{self.name} is not read at {parsed.host}")
        await self.breaker.check_state()
        if self.breaker.state is CircuitState.OPEN:
            raise SourceError("upstream_error", f"{self.name} has been failing and is not asked again for a minute")
        problem = "no answer"
        for attempt in range(2):
            await self._wait()
            try:
                async with httpx.AsyncClient(timeout=_TIMEOUT_S, follow_redirects=False) as client:
                    response = await client.get(url, params=params, headers=headers)
            except httpx.HTTPError as error:
                problem = type(error).__name__
            else:
                status = response.status_code
                if status == 200:
                    await self.breaker.record_success()
                    await self._note(True, "")
                    return response.content
                problem = f"HTTP {status}"
                if status not in _RETRY_STATUS:
                    # The source works; this request was wrong or not allowed.
                    await self.breaker.record_success()
                    code = {404: "not_found", 401: "auth_failed", 403: "auth_failed"}.get(status, "invalid_argument")
                    if code == "auth_failed":
                        await self._note(False, problem)
                    raise SourceError(code, f"{self.name} answered {problem}")
            if attempt == 0:
                await asyncio.sleep(1.5)
        await self.breaker.record_failure(reason=problem)
        await self._note(False, problem)
        raise SourceError("rate_limited" if problem == "HTTP 429" else "upstream_error", f"{self.name} did not answer ({problem})")

    async def json(self, url: str, **kw: Any) -> Any:
        body = await self.get(url, **kw)
        try:
            return json.loads(body)
        except ValueError:
            raise SourceError("upstream_error", f"{self.name} answered with something other than JSON") from None

    async def _wait(self) -> None:
        if not self._interval:
            return
        async with self._pace:
            left = self._last + self._interval - time.monotonic()
            if left > 0:
                await asyncio.sleep(left)
            self._last = time.monotonic()

    async def _note(self, ok: bool, problem: str) -> None:
        client = _redis()
        if client is None:
            return
        try:
            now = str(int(time.time()))
            fields = {"ok_at": now, "problem": ""} if ok else {"failed_at": now, "problem": problem[:120]}
            await client.hset(health_key(self.name), mapping=fields)
            await client.expire(health_key(self.name), _HEALTH_TTL_S)
        except Exception:  # noqa: BLE001 - a record of health, never a reason to fail
            logger.debug("open data health write failed", exc_info=True)


async def health(source: str) -> dict[str, Any]:
    """When ``source`` last answered and last failed, from every worker."""
    client = _redis()
    if client is None:
        return {}
    try:
        held = await client.hgetall(health_key(source))
    except Exception:  # noqa: BLE001
        return {}
    text = {(k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v) for k, v in (held or {}).items()}
    return {"ok_at": int(text.get("ok_at") or 0) or None, "failed_at": int(text.get("failed_at") or 0) or None, "problem": text.get("problem") or None}
