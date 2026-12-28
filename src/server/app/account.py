"""``/api/v1/account``: what the user's runs cost, and whether the data behind
them is arriving."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query
from fastapi.responses import PlainTextResponse

from src.config.env import USD_TO_CREDITS_RATE
from src.data_client.health import health
from src.server.database.conversation.usage import last_model_answer, usage_by_day
from src.server.database.user import get_user
from src.server.services.open_data import alpaca, fred, sec
from src.server.services.sim_account.spend import usd_cny
from src.server.utils.api import CurrentUserId, handle_api_exceptions

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/account", tags=["Account"])

KINDS = ("own", "research", "sim", "automation")
#: Id -> (the name its health is kept under, whether it is set up).
_SOURCES = {
    "sec": (sec.SOURCE.name, lambda: True),
    "alpaca": (alpaca.SOURCE.name, alpaca.configured),
    "yahoo": ("yfinance", lambda: True),
    "fred": (fred.SOURCE.name, fred.configured),
}


async def _usage(user_id: str, days: int) -> dict[str, Any]:
    user = await get_user(user_id) or {}
    tz = user.get("timezone") or "UTC"
    try:
        today = datetime.now(ZoneInfo(tz))
    except (KeyError, ValueError):
        tz, today = "UTC", datetime.now(ZoneInfo("UTC"))
    since = (today - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    rows, rate = await asyncio.gather(usage_by_day(user_id, since=since, tz=tz), usd_cny())
    found: dict[str, dict[str, Any]] = {}
    for i in range(days):
        day = (since + timedelta(days=i)).date().isoformat()
        found[day] = {"day": day, **dict.fromkeys(KINDS, 0.0), "runs": 0}
    for r in rows:
        day = found.get(r["day"].isoformat())
        if day is not None:
            day[r["kind"]] = round(r["credits"] / USD_TO_CREDITS_RATE * rate, 4)
            day["runs"] += r["runs"]
    return {"currency": "CNY", "usd_cny": rate, "timezone": tz, "days": list(found.values())}


@router.get("/usage")
@handle_api_exceptions("read usage", logger)
async def usage(user_id: CurrentUserId, days: int = Query(default=30, ge=1, le=366)) -> dict[str, Any]:
    """What each day cost in yuan, split by what it was spent on."""
    return await _usage(user_id, days)


@router.get("/usage.csv")
@handle_api_exceptions("export usage", logger)
async def usage_csv(user_id: CurrentUserId, days: int = Query(default=366, ge=1, le=366)) -> PlainTextResponse:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=["day", *(f"{k}_cny" for k in KINDS), "runs"])
    writer.writeheader()
    for d in (await _usage(user_id, days))["days"]:
        if d["runs"]:
            writer.writerow({"day": d["day"], **{f"{k}_cny": d[k] for k in KINDS}, "runs": d["runs"]})
    return PlainTextResponse(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="usage.csv"'})


@router.get("/sources")
@handle_api_exceptions("read data sources", logger)
async def sources(user_id: CurrentUserId) -> dict[str, Any]:
    """Each source: ``ok``, ``failing`` (its last answer was a failure),
    ``unused`` (nothing asked of it lately) or ``unset`` (no key)."""
    held, model_at = await asyncio.gather(asyncio.gather(*(health(name) for name, _ in _SOURCES.values())), last_model_answer(user_id))
    out = [{"source": "deepseek", "state": "unset" if not os.getenv("DEEPSEEK_API_KEY") else "ok" if model_at else "unused", "ok_at": int(model_at.timestamp()) if model_at else None}]
    for (source, (_, configured)), seen in zip(_SOURCES.items(), held):
        ok, bad = seen.get("ok_at"), seen.get("failed_at")
        state = "unset" if not configured() else "failing" if bad and bad > (ok or 0) else "ok" if ok else "unused"
        out.append({"source": source, "state": state, "ok_at": ok, **({"failed_at": bad, "problem": seen.get("problem")} if state == "failing" else {})})
    return {"sources": out}
