"""Filing watch: tell the user when a researched company files a new 10-K or 10-Q.

Each trading day after 18:00 New York time, one worker (a Redis claim per
day) checks every user's latest delivered research per company against SEC's
submissions: one SEC read per company, whoever researched it. A filing SEC
accepted after the research's cutoff that the user has not been told about
becomes an alert on that research thread's metadata, which the result card
shows with its "review with new data" button and Home lists until the user
dismisses it. The same filing is announced once. The user turns it off in
settings (``other_preference.filing_watch`` false).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

NEW_YORK = ZoneInfo("America/New_York")
RUN_AFTER_HOUR = 18
POLL_S = 15 * 60
ALERTS_KEY = "company_research_alerts"
PREFERENCE = "filing_watch"
MAX_SEEN = 200


def due(now: datetime, last_run_date: str | None) -> str | None:
    """The New York date to run for, when a run is due now, else None."""
    local = now.astimezone(NEW_YORK)
    if local.weekday() >= 5 or local.hour < RUN_AFTER_HOUR:
        return None
    day = local.date().isoformat()
    return None if day == last_run_date else day


async def latest_researches(user_id: str | None = None) -> list[dict]:
    """Each user's most recent research per company, with what it was told already."""
    from src.server.database.conversation.threads_read import latest_research_threads

    return await latest_research_threads(user_id)


async def _watching(user_id: str, cache: dict[str, bool]) -> bool:
    if user_id not in cache:
        from src.server.database.user import get_user_preferences

        try:
            prefs = await get_user_preferences(user_id)
        except Exception:  # noqa: BLE001 - unreadable settings: keep the default (on)
            prefs = None
        other = (prefs or {}).get("other_preference") or {}
        cache[user_id] = other.get(PREFERENCE) is not False
    return cache[user_id]


def new_alert(metadata: dict, filings: list[dict], now: datetime) -> dict | None:
    """The thread's next alert value when ``filings`` hold one not yet announced."""
    previous = metadata.get(ALERTS_KEY) or {}
    seen = set(previous.get("seen") or [])
    fresh = [f for f in filings if f.get("accession") and f["accession"] not in seen]
    if not fresh:
        return None
    return {
        "filings": filings,
        "new": [f["accession"] for f in fresh],
        "seen": (list(seen) + [f["accession"] for f in fresh])[-MAX_SEEN:],
        "suggested_as_of": filings[-1]["accepted_date"] if filings else None,
        "checked_at": now.isoformat(),
        "dismissed": False,
    }


async def run_once(now: datetime | None = None, *, fetch=None) -> dict:
    """Check every watched research once; return what was announced."""
    from src.company_research.cli import get_json
    from src.company_research.core import ResearchRequest, cutoff
    from src.server.database.conversation.threads_write import set_thread_metadata_key
    from src.server.services.company_research import filings_after

    now = now or datetime.now(timezone.utc)
    fetch = fetch or (lambda cik, identity: asyncio.to_thread(get_json, f"https://data.sec.gov/submissions/CIK{cik}.json", identity))
    watching: dict[str, bool] = {}
    submissions: dict[str, Any] = {}
    announced, checked, failed = [], 0, 0
    for row in await latest_researches():
        user_id = str(row["user_id"])
        if not await _watching(user_id, watching):
            continue
        metadata = row.get("metadata") or {}
        try:
            request = ResearchRequest(**metadata["company_research"])
        except Exception:  # noqa: BLE001 - a malformed scope is skipped
            continue
        if request.cik not in submissions:
            try:
                submissions[request.cik] = await fetch(request.cik, metadata.get("company_research_identity"))
            except Exception as e:  # noqa: BLE001 - SEC unreachable for one company
                logger.info(f"Filing watch: SEC read failed for CIK {request.cik}: {e}")
                submissions[request.cik] = None
        if submissions[request.cik] is None:
            failed += 1
            continue
        checked += 1
        alert = new_alert(metadata, filings_after(submissions[request.cik], cutoff(request)), now)
        if alert is None:
            continue
        thread_id = str(row["thread_id"])
        await set_thread_metadata_key(thread_id, ALERTS_KEY, alert)
        announced.append({"user_id": user_id, "thread_id": thread_id, "new": alert["new"]})
    return {"checked": checked, "failed": failed, "announced": announced}


async def user_alerts(user_id: str) -> list[dict]:
    """The user's research threads with an alert they have not dismissed."""
    return [
        {
            "thread_id": str(row["thread_id"]),
            "workspace_id": str(row["workspace_id"]),
            "title": row.get("title") or "",
            **{k: (row["metadata"][ALERTS_KEY] or {}).get(k) for k in ("filings", "new", "suggested_as_of", "checked_at")},
        }
        for row in await latest_researches(user_id)
        if ((row.get("metadata") or {}).get(ALERTS_KEY) or {}).get("new")
        and not (row["metadata"][ALERTS_KEY] or {}).get("dismissed")
    ]


async def dismiss(thread_id: str, user_id: str) -> bool:
    from fastapi import HTTPException

    from src.server.database.conversation.threads_read import get_thread_auth_meta, get_thread_by_id
    from src.server.database.conversation.threads_write import set_thread_metadata_key

    owner = await get_thread_auth_meta(thread_id)
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    alert = (((await get_thread_by_id(thread_id)) or {}).get("metadata") or {}).get(ALERTS_KEY)
    if not alert:
        return False
    return await set_thread_metadata_key(thread_id, ALERTS_KEY, {**alert, "dismissed": True})


class FilingWatch:
    """The daily check, one per process; a Redis claim keeps it to one worker a day."""

    _instance: "FilingWatch | None" = None

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._last: str | None = None

    @classmethod
    def get_instance(cls) -> "FilingWatch":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="filing-watch")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _claim(self, day: str) -> bool:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        if not getattr(cache, "enabled", False) or cache.client is None:
            return True
        return bool(await cache.client.set(f"filing_watch:{day}", "1", nx=True, ex=int(timedelta(days=3).total_seconds())))

    async def _loop(self) -> None:
        while True:
            try:
                day = due(datetime.now(timezone.utc), self._last)
                if day:
                    self._last = day
                    if await self._claim(day):
                        result = await run_once()
                        logger.info(f"Filing watch {day}: checked {result['checked']}, failed {result['failed']}, announced {len(result['announced'])}")
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the loop keeps running; the next day tries again
                logger.warning("Filing watch run failed", exc_info=True)
            await asyncio.sleep(POLL_S)
