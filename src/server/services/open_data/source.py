"""One public data source as the server reads it: paced, cached, and given up
on for a while when it keeps failing.

Every worker shares the cached copies and the health record through Redis; the
pacing is each worker's own. Keys and the SEC identity stay in this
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

from src.data_client.health import SourceHealth, _redis

logger = logging.getLogger(__name__)
# httpx logs each address it asks at INFO, and FRED takes its key in the address.
logging.getLogger("httpx").setLevel(logging.WARNING)

_TIMEOUT_S = 25.0
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class SourceError(Exception):
    """Why a source gave no data. ``code`` is one of the envelope's error codes
    (``mcp_servers/AGENT_CONTRACT.md``); ``detail`` is safe to show anyone."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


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
    """A public HTTP source: ``get`` with pacing, one retry, a rest after
    repeated failures and a record of when it last answered."""

    def __init__(self, name: str, *, interval_s: float = 0.0, hosts: frozenset[str]) -> None:
        self.name = name
        self.hosts = hosts
        self._interval = interval_s
        self._last = 0.0
        self._pace = asyncio.Lock()
        self.health = SourceHealth(name)

    async def get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> bytes:
        """The body; ``SourceError`` for anything else. Only an https address
        of this source's own hosts is asked, whatever a caller passed."""
        parsed = httpx.URL(url)
        if parsed.scheme != "https" or parsed.host not in self.hosts:
            raise SourceError("invalid_argument", f"{self.name} is not read at {parsed.host}")
        if self.health.resting:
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
                    await self.health.answered()
                    return response.content
                problem = f"HTTP {status}"
                if status not in _RETRY_STATUS:
                    # The source works; this request was wrong or not allowed.
                    code = {404: "not_found", 401: "auth_failed", 403: "auth_failed"}.get(status, "invalid_argument")
                    if code == "auth_failed":
                        await self.health.failed(problem, down=False)
                    raise SourceError(code, f"{self.name} answered {problem}")
            if attempt == 0:
                await asyncio.sleep(1.5)
        await self.health.failed(problem)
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
