"""What the simulated account's own scheduled runs may cost in a day.

Only a run the account's schedule started carries the mark, and its subagents
spend from the same budget. A turn the user sends, a company research and
every other automation carry none, so nothing here ever counts or stops them.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ptc_agent.agent.middleware.credit_gate import LeaseVerdict
from src.config.env import USD_TO_CREDITS_RATE
from src.config.settings import get_sim_account_config
from src.server.database import sim_account as db

logger = logging.getLogger(__name__)
NEW_YORK = ZoneInfo("America/New_York")
#: On an automation's metadata and on every run it starts.
MARK = "sim_account"


async def usd_cny() -> float:
    """Yuan per dollar, FRED's latest daily rate."""
    from src.server.services.open_data import fred

    try:
        rows = (await fred.series({"name": "DEXCHUS", "limit": 5}, None))["data"]
        return float(next(r["value"] for r in rows if r.get("value") is not None))
    except Exception:  # noqa: BLE001 - the configured rate is on the high side
        return get_sim_account_config().usd_cny


async def is_own_run(run_metadata: Mapping[str, Any] | None, server_sent_on: str | None) -> bool:
    """Whether the account's schedule started this run, or the server is
    carrying one on (a subagent's report, a resume after a restart) in the
    thread it opened. A message the user sends in that thread is theirs."""
    if (run_metadata or {}).get(MARK):
        return True
    if not server_sent_on:
        return False
    from src.server.database.conversation import get_thread_by_id

    thread = await get_thread_by_id(server_sent_on)
    return bool(((thread or {}).get("metadata") or {}).get(MARK))


def limit_of(account: Mapping[str, Any]) -> float:
    return float(account["settings"].get("daily_cny", get_sim_account_config().daily_cny))


async def today(user_id: str, account: Mapping[str, Any]) -> dict[str, Any]:
    """``{limit_cny, spent_cny, rate}`` for the New York day."""
    day = datetime.now(NEW_YORK).date()
    used, rate = (await db.spent(user_id, day)).get(day, 0.0), await usd_cny()
    return {"limit_cny": limit_of(account), "spent_cny": round(used / USD_TO_CREDITS_RATE * rate, 2), "rate": rate, "day": day}


async def left(user_id: str) -> float:
    """Credits its runs may still spend today; 0 without an account."""
    account = await db.of_user(user_id)
    if account is None:
        return 0.0
    cost = await today(user_id, account)
    return max(0.0, (cost["limit_cny"] - cost["spent_cny"]) / cost["rate"] * USD_TO_CREDITS_RATE)


class SimBudgetPort:
    """The gate's port on the account's own daily limit instead of a quota
    service: a lease is what is left today, asked again as the run spends."""

    def __init__(self, user_id: str) -> None:
        self._user_id = user_id

    async def acquire(self, user_id: str, run_ref: str, spent_credits: float, rate_multiplier: float = 1.0, byok: bool = False) -> LeaseVerdict | None:
        rest = await left(self._user_id)
        if rest <= 0:
            return LeaseVerdict(granted=False, quota={"message": "模拟交易今天的自动运行费用已到上限，明天（纽约时间）继续。你在对话里主动提问不受影响。"})
        return LeaseVerdict(granted=True, ceiling_credits=spent_credits + rest, ttl_seconds=300)

    async def release(self, user_id: str, run_ref: str, generation: int | None = None) -> None:
        return None

    async def heartbeat(self, kind: str, run_ref: str, credits: float) -> bool:
        await db.note_spend(self._user_id, run_ref, datetime.now(NEW_YORK).date(), credits)
        return True


async def history(user_id: str, days: int = 31) -> dict[date, float]:
    """Yuan per New York day, for the page."""
    rate = await usd_cny()
    found = await db.spent(user_id, datetime.now(NEW_YORK).date() - timedelta(days=days))
    return {day: round(credits / USD_TO_CREDITS_RATE * rate, 2) for day, credits in found.items()}
