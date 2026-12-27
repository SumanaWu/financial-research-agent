"""The simulated account's clock: fills, daily closes, and the few runs an
agent makes on its own.

The program looks first and calls a model only when there is something new to
judge. One worker does each round, on a Redis claim; what has been done is on
the account's row, so a restart neither repeats nor loses a day.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
from typing import Any

from src.config.settings import get_sim_account_config
from src.server.database import automation as auto_db
from src.server.database import automation_executions as exec_db
from src.server.database import sim_account as db
from src.server.services.open_data import sec
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account import desk, spend, view

logger = logging.getLogger(__name__)
TICK_S = 15
#: Between two looks at the holdings during a session.
WATCH_S = 5 * 60
BEFORE_OPEN = time(8, 30)
WEEKLY = time(10, 0)
#: Runs of a day that may open an investment discussion; later ones look and record.
DISCUSSIONS_A_DAY = 2
#: A start needs at least this much of the day's limit left, in yuan.
WORTH_STARTING_CNY = 1.0
NAME = "模拟交易"
WORKSPACE = "模拟账户"

_COMMON = """这是模拟账户的自动运行，没有人在线回答问题。先用 SimAccount 看账户和各项限额，再做判断。
- 只根据查得到来源的事实；消息先用 `tools.market_checks.verify_news` 核实，单一来源不作为交易理由。
- “不动”是正常结论。不为了有动作而交易，也不要突破限额。
- 每个决定都要写明理由、最强的反对意见、什么情况说明错了、何时复核：交易写在 SimOrder 里，不交易用 SimAccount 的 record 记录。
- 最后用三五句话说明看了什么、做了什么、为什么。"""


def _discuss(allowed: bool) -> str:
    return (
        "确实需要决定买卖时，用工作流 investment-review 讨论，最多一只股票；它的结论是参考，下单前再核对限额。"
        if allowed else "今天的投资讨论次数已经用完：这次只核实和记录，除非持有的理由已被推翻，否则不交易。"
    )


# --- what there is to judge ---------------------------------------------------


async def overnight(account: Mapping[str, Any], user_id: str, now: datetime) -> list[str]:
    """What happened to the holdings since the last close, and what is due."""
    account_id = str(account["account_id"])
    held = sorted(desk.Book.of(await db.entries(account_id)).holdings)
    found = [f"决定到了复核日：{d['symbol']}（{d['action']}，decision_id {d['decision_id']}）" for d in await view.due_reviews(user_id)]
    if held:
        today = now.astimezone(desk.NEW_YORK).date()
        earlier = await desk.sessions(today - timedelta(days=8), today - timedelta(days=1))
        closed = earlier[-1][2] if earlier else now - timedelta(days=3)
        found += [f"{r['symbol']} 新申报 {r['form']}（{'；'.join(r.get('items') or []) or r['kind']}）：{r['url']}" for r in await _filings(held, closed)]
        known = await desk.quotes([*held, desk.BENCHMARK])
        found += [f"{s} 盘前 {m:+.1%}（SPY {b:+.1%}）" for s, m, b in moved(known, held, closed)]
    for notice in account["state"].get("notices") or []:
        if notice["day"] and notice["day"] >= (now - timedelta(days=1)).date().isoformat():
            found.append(f"{notice['symbol']} 有公司行动（{notice['kind']}，{notice['day']}），账户没有自动处理，需要核对")
    return found


def moved(known: Mapping[str, Mapping[str, Any]], held: list[str], since: datetime) -> list[tuple[str, float, float]]:
    """Holdings whose move goes beyond the benchmark's by the configured size,
    on prices printed after ``since``."""
    def change(symbol: str) -> float | None:
        q = known.get(symbol)
        if not q or q["as_of"] <= since:
            return None
        # Before the first trade of a day the feed's own day is still the last one.
        base = q["previous_close"] if q["session"] == q["as_of"].astimezone(desk.NEW_YORK).date().isoformat() else q.get("close")
        return float(q["price"] / base - 1) if base else None

    market = change(desk.BENCHMARK) or 0.0
    size = get_sim_account_config().event_move
    return [(s, m, market) for s in held if (m := change(s)) is not None and abs(m - market) >= size]


async def _filings(symbols: list[str], since: datetime) -> list[dict[str, Any]]:
    try:
        rows = (await sec.events({"symbols": symbols, "since": since.astimezone(desk.NEW_YORK).date().isoformat(), "kinds": ["event", "report", "holder", "merger"]}, None))["data"]
    except SourceError:
        return []
    return [r for r in rows if datetime.fromisoformat(r["accepted_at"].replace("Z", "+00:00")) > since]


# --- starting a run -------------------------------------------------------------


async def turn_on(user_id: str, account: Mapping[str, Any]) -> None:
    """Give the account the automation its runs are recorded under."""
    if account["automation_id"]:
        await auto_db.update_automation(str(account["automation_id"]), user_id, status="active", failure_count=0)
    else:
        from src.server.database.workspace import get_workspaces_for_user
        from src.server.services.workspace_manager import WorkspaceManager

        mine, _ = await get_workspaces_for_user(user_id, limit=200)
        place = next((w for w in mine if w["name"] == WORKSPACE), None) or await WorkspaceManager.get_instance().create_workspace(user_id=user_id, name=WORKSPACE)
        # No next_run_at: this file decides when, after looking.
        made = await auto_db.create_automation(
            user_id=user_id, name=NAME, trigger_type="cron", cron_expression="30 8 * * 1-5", timezone="America/New_York", next_run_at=None,
            instruction=_COMMON, workspace_id=str(place["workspace_id"]), thread_strategy="new", max_failures=20, metadata={spend.MARK: str(account["account_id"])},
        )
        await db.change(str(account["account_id"]), automation_id=str(made["automation_id"]))
    await db.change(str(account["account_id"]), settings={"auto_run": True}, state={"auto": {**(account["state"].get("auto") or {}), "watched_from": datetime.now(UTC).isoformat()}})


async def turn_off(account: Mapping[str, Any]) -> None:
    await db.change(str(account["account_id"]), settings={"auto_run": False})


async def _start(account: Mapping[str, Any], title: str, task: str, auto: dict[str, Any]) -> bool:
    from src.server.services.automation_scheduler import AutomationScheduler

    user_id, automation_id = account["user_id"], str(account["automation_id"])
    row = await auto_db.get_automation(automation_id, user_id)
    if row is None or row["status"] != "active":
        logger.warning("[SIM] its automation is %s; not starting", row and row["status"])
        return False
    allowed = auto.get("runs", 0) < DISCUSSIONS_A_DAY
    row = await auto_db.update_automation(automation_id, user_id, name=f"{NAME}：{title}", instruction=f"{task}\n\n{_COMMON}\n- {_discuss(allowed)}")
    scheduler = AutomationScheduler.get_instance()
    execution = await exec_db.create_execution(automation_id=automation_id, scheduled_at=datetime.now(UTC), server_id=scheduler.server_id)
    scheduler.dispatch(row, execution, name=f"sim_{automation_id[:8]}")
    auto["runs"] = auto.get("runs", 0) + 1
    logger.info("[SIM] started %s", title)
    return True


async def look(account: dict[str, Any], now: datetime) -> str | None:
    """One look at whether the account has something to judge; what was started."""
    user_id, account_id = account["user_id"], str(account["account_id"])
    local = now.astimezone(desk.NEW_YORK)
    today = local.date().isoformat()
    auto = dict(account["state"].get("auto") or {})
    if auto.get("day") != today:
        auto = {k: v for k, v in auto.items() if k in ("weekly", "watched_from")} | {"day": today}
    was = dict(auto)
    title = task = None
    session = next((s for s in await desk.sessions(local.date(), local.date()) if s[0] == local.date()), None)
    if session and BEFORE_OPEN <= local.time() and now < session[1] and not auto.get("opened"):
        auto["opened"] = True
        news = await overnight(account, user_id, now)
        if news:
            title, task = "开盘前", "开盘前检查。程序查到的新情况：\n" + "\n".join(f"- {n}" for n in news) + "\n逐条判断是否改变持有的理由；到期的决定先看 SimAccount 的 due，再用 review 写结论。"
    elif session and session[1] <= now < session[2] and auto.get("events", 0) < get_sim_account_config().max_events_a_day and now.timestamp() - auto.get("watched", 0) >= WATCH_S:
        auto["watched"] = int(now.timestamp())
        held = sorted(desk.Book.of(await db.entries(account_id)).holdings)
        if held:
            seen = list(auto.get("seen") or [])
            known = await desk.quotes([*held, desk.BENCHMARK])
            news = [(f"{s}:move", f"{s} 今天 {m:+.1%}，SPY {b:+.1%}") for s, m, b in moved(known, held, session[1])]
            news += [(r["accession"], f"{r['symbol']} 新申报 {r['form']}（{'；'.join(r.get('items') or []) or r['kind']}）：{r['url']}") for r in await _filings(held, session[1])]
            news = [n for n in news if n[0] not in seen]
            if news:
                auto |= {"seen": [*seen, *(k for k, _ in news)], "events": auto.get("events", 0) + 1}
                title, task = "盘中事件", "持仓在盘中出现新情况：\n" + "\n".join(f"- {n}" for _, n in news) + "\n先按技能 why-moving 核实原因，再判断是否改变持有的理由。找不到可靠原因就如实说明。"
    elif local.weekday() == 5 and local.time() >= WEEKLY and auto.get("weekly") != today:
        auto["weekly"] = today
        title, task = "一周复盘", (
            "一周复盘。用技能 decision-review 复核到期的决定，对比账户和 SPY 这一周的表现，用 `tools.market_checks.portfolio_risk` 看持仓风险。"
            "再看用户的自选股和已交付的公司研究里有没有值得投资讨论的一只；休市时下的单会排到下一个开盘。"
        )
    if title:
        cost = await spend.today(user_id, account)
        if cost["limit_cny"] - cost["spent_cny"] < WORTH_STARTING_CNY:
            # Told once, on the page; not a failure and not tried again today.
            auto["stopped"] = title
            title = None
        elif not await _start(account, title, str(task), auto):
            title = None
    if auto != was or account["state"].get("auto") != auto:
        await db.change(account_id, state={"auto": auto})
    return title


# --- the loop -----------------------------------------------------------------------


async def tick(now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    accounts = await db.every_open()
    if not accounts:
        return
    await desk.match(now)
    for account in accounts:
        try:
            closed = await desk.close_days(account, now)
            if closed:
                logger.info("[SIM] closed %d day(s) of %s", closed, account["account_id"])
            if account["settings"].get("auto_run") is True and account["automation_id"]:
                await look(account, now)
        except SourceError as error:
            logger.warning("[SIM] %s waits for its data: %s", account["account_id"], error.detail)


class SimAccountClock:
    """The loop, one per process; a Redis claim keeps each round to one worker."""

    _instance: SimAccountClock | None = None

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    @classmethod
    def get_instance(cls) -> SimAccountClock:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="sim-account-clock")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _claim(self) -> bool:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        if not getattr(cache, "enabled", False) or cache.client is None:
            return True
        return bool(await cache.client.set("sim_account:tick", "1", nx=True, ex=TICK_S - 1))

    async def _loop(self) -> None:
        while True:
            try:
                if await self._claim():
                    await tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the next round tries again
                logger.warning("[SIM] a round failed", exc_info=True)
            await asyncio.sleep(TICK_S)


__all__ = ["SimAccountClock", "look", "moved", "overnight", "tick", "turn_off", "turn_on"]
