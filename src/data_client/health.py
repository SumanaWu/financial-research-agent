"""Whether a data source has been answering: a rest after repeated failures,
and a record every worker shares.

The rest is each worker's own, which at worst asks a source that is down once
more per worker. The record is in Redis, for the account page and the logs."""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

#: Failures in a row before a source is left alone, and for how long at first.
FAILURES = 4
REST_S = 60.0
MAX_REST_S = 900.0
#: A source that answers says so this often, not at every read.
_NOTE_EVERY_S = 30.0
_HEALTH_TTL_S = 14 * 24 * 3600


def health_key(source: str) -> str:
    return f"opendata-health:{source}"


def _redis() -> Any | None:
    try:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        return cache.client if getattr(cache, "enabled", False) else None
    except Exception:  # noqa: BLE001 - no cache, no record
        return None


class SourceHealth:
    def __init__(self, name: str) -> None:
        self.name = name
        self._failures = 0
        self._rests = 0
        self._until = 0.0
        self._noted = 0.0

    @property
    def resting(self) -> bool:
        return time.monotonic() < self._until

    async def answered(self) -> None:
        self._failures = self._rests = 0
        self._until = 0.0
        if time.monotonic() - self._noted >= _NOTE_EVERY_S:
            self._noted = time.monotonic()
            await self._note({"ok_at": str(int(time.time())), "problem": ""})

    async def failed(self, problem: str, *, down: bool = True) -> None:
        """``down`` is False for a refusal that is about us (a wrong key): it is
        recorded, and the source is still asked. One failure after a rest is
        enough for the next, longer rest."""
        if down:
            self._failures += 1
            if self._failures >= FAILURES:
                self._failures = FAILURES - 1
                rest = min(REST_S * 2**self._rests, MAX_REST_S)
                self._rests += 1
                self._until = time.monotonic() + rest
                logger.warning("data_source.resting | source=%s seconds=%.0f problem=%s", self.name, rest, problem)
        self._noted = 0.0
        await self._note({"failed_at": str(int(time.time())), "problem": problem[:120]})

    async def _note(self, fields: dict[str, str]) -> None:
        client = _redis()
        if client is None:
            return
        try:
            await client.hset(health_key(self.name), mapping=fields)
            await client.expire(health_key(self.name), _HEALTH_TTL_S)
        except Exception:  # noqa: BLE001 - a record of health, never a reason to fail
            logger.debug("source health write failed", exc_info=True)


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
