"""The server's SEC reads: one place for caching, on top of the collector's
throttled, retrying ``get_json``.

The ticker table changes daily at most and is ~1 MB, so it is kept 24 hours;
a company's submissions are kept 10 minutes, long enough for a form lookup,
an updates check and a review started from it to share one read. Redis holds
the copies so every worker shares them; without Redis each read goes to SEC.
The identity is never part of a key or a value.
"""

from __future__ import annotations

import asyncio
import json
import logging

logger = logging.getLogger(__name__)

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
TICKERS_TTL_S = 24 * 3600
SUBMISSIONS_TTL_S = 10 * 60


def submissions_url(cik: str) -> str:
    return f"https://data.sec.gov/submissions/CIK{str(cik).zfill(10)}.json"


def _key(url: str) -> str:
    return "sec:" + url.removeprefix("https://")


async def _redis():
    try:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        if getattr(cache, "enabled", False) and cache.client is not None:
            return cache.client
    except Exception:  # noqa: BLE001 - no cache means a direct read
        pass
    return None


async def sec_json(url: str, identity: str, ttl_s: int) -> dict:
    """``url``'s JSON from the cache when fresh, else from SEC (then cached)."""
    from src.company_research.cli import get_json

    client = await _redis()
    if client is not None:
        try:
            cached = await client.get(_key(url))
            if cached:
                return json.loads(cached)
        except Exception:  # noqa: BLE001 - a cache error falls through to SEC
            logger.debug("SEC cache read failed", exc_info=True)
    data = await asyncio.to_thread(get_json, url, identity)
    if client is not None:
        try:
            await client.set(_key(url), json.dumps(data), ex=ttl_s)
        except Exception:  # noqa: BLE001
            logger.debug("SEC cache write failed", exc_info=True)
    return data


async def tickers(identity: str) -> dict:
    return await sec_json(TICKERS_URL, identity, TICKERS_TTL_S)


async def submissions(cik: str, identity: str) -> dict:
    return await sec_json(submissions_url(cik), identity, SUBMISSIONS_TTL_S)
