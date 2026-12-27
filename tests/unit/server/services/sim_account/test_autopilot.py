"""When the simulated account starts a run of its own, and what stops it."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from src.server.services.sim_account import autopilot, desk, spend

NY = desk.NEW_YORK
MONDAY = date(2026, 12, 28)


def at(hour, minute=0, day=MONDAY):
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=NY)


@pytest.fixture
def world(monkeypatch):
    """One account holding KO, a market open on weekdays, nothing new."""
    w = SimpleNamespace(
        account={"user_id": "u", "account_id": "a", "automation_id": "auto", "opened_on": MONDAY, "opening_cash": 100_000, "settings": {"auto_run": True}, "state": {}},
        news=[], moves=[], filings=[], spent=0.0, started=[],
    )

    async def sessions(start, end):
        return [(start, at(9, 30, start), at(16, 0, start))] if start == end and start.weekday() < 5 else []

    async def start(account, title, task, auto):
        w.started.append((title, task))
        auto["runs"] = auto.get("runs", 0) + 1
        return True

    async def change(account_id, *, state=None, **_):
        w.account["state"] |= state or {}

    async def said(value):
        return value

    monkeypatch.setattr(desk, "sessions", sessions)
    monkeypatch.setattr(desk, "quotes", lambda s: said({}))
    monkeypatch.setattr(autopilot, "_start", start)
    monkeypatch.setattr(autopilot, "overnight", lambda *_: said(w.news))
    monkeypatch.setattr(autopilot, "moved", lambda *_: w.moves)
    monkeypatch.setattr(autopilot, "_filings", lambda *_: said(w.filings))
    monkeypatch.setattr(autopilot.db, "change", change)
    monkeypatch.setattr(autopilot.db, "entries", lambda *_, **__: said([{"kind": "buy", "cash": -900, "qty": 10, "symbol": "KO"}]))
    monkeypatch.setattr(spend, "today", lambda *_: said({"limit_cny": 50.0, "spent_cny": w.spent, "rate": 7.0}))
    return w


@pytest.mark.asyncio
async def test_a_quiet_morning_calls_no_model_and_is_not_looked_at_twice(world) -> None:
    assert await autopilot.look(world.account, at(8, 29)) is None and "opened" not in world.account["state"].get("auto", {})
    assert await autopilot.look(world.account, at(8, 31)) is None and world.started == []
    world.news = ["KO 新申报"]
    # Looked at once: what comes later that morning is an event of the session.
    assert await autopilot.look(world.account, at(8, 45)) is None


@pytest.mark.asyncio
async def test_news_before_the_open_starts_one_run_and_a_holiday_none(world) -> None:
    world.news = ["KO 新申报 8-K"]
    assert await autopilot.look(world.account, at(8, 31, date(2026, 12, 27))) is None
    assert await autopilot.look(world.account, at(8, 31)) == "开盘前"
    assert "KO 新申报 8-K" in world.started[0][1] and await autopilot.look(world.account, at(8, 32)) is None


@pytest.mark.asyncio
async def test_a_day_has_three_events_at_most_and_the_same_one_counts_once(world) -> None:
    world.moves = [("KO", -0.08, 0.0)]
    assert await autopilot.look(world.account, at(10)) == "盘中事件"
    assert await autopilot.look(world.account, at(10, 20)) is None
    for n in range(3):
        world.filings = [{"accession": f"x{n}", "symbol": "KO", "form": "8-K", "kind": "event", "url": "u"}]
        await autopilot.look(world.account, at(11 + n))
    assert len(world.started) == 3
    # The next day starts over.
    world.filings = []
    assert await autopilot.look(world.account, at(10, day=MONDAY + timedelta(days=1))) == "盘中事件"


@pytest.mark.asyncio
async def test_with_the_day_s_money_gone_it_is_skipped_not_failed(world) -> None:
    world.news, world.spent = ["KO 新申报"], 49.5
    assert await autopilot.look(world.account, at(8, 31)) is None
    assert world.started == [] and world.account["state"]["auto"]["stopped"] == "开盘前"


def test_a_move_counts_beyond_the_market_and_only_on_a_new_print() -> None:
    def quote(price, previous, printed=at(10)):
        return {"price": D(price), "previous_close": D(previous), "close": D(previous), "as_of": printed, "session": printed.date().isoformat()}

    known = {"SPY": quote(97, 100), "KO": quote(94, 100), "MSFT": quote(91, 100), "OLD": quote(50, 100, at(15, day=date(2026, 12, 24)))}
    assert autopilot.moved(known, ["KO", "MSFT", "OLD", "GONE"], at(9, 30)) == [("MSFT", pytest.approx(-0.09), pytest.approx(-0.03))]


@pytest.mark.asyncio
async def test_the_cap_holds_the_account_s_runs_and_nobody_else_s(monkeypatch) -> None:
    state = {"left": 100.0}

    async def left(_):
        return state["left"]

    monkeypatch.setattr(spend, "left", left)
    port = spend.SimBudgetPort("u")
    assert (await port.acquire("u", "r", 40.0)).ceiling_credits == 140.0
    state["left"] = 0.0
    refused = await port.acquire("u", "r", 40.0)
    assert refused.granted is False and "上限" in refused.quota["message"]

    async def thread(_):
        return {"metadata": {spend.MARK: "a"}}

    monkeypatch.setattr("src.server.database.conversation.get_thread_by_id", thread)
    assert await spend.is_own_run({spend.MARK: "a"}, None) and await spend.is_own_run({}, "thread")
    # The user's own message, in that very thread too.
    assert not await spend.is_own_run({}, None)
