"""The simulated account against real PostgreSQL, with prices of the test's
own: an order through the order ledger, its fill, and what a restart or a
second worker may not repeat."""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from decimal import Decimal as D
from uuid import uuid4

import pytest
from langchain_core.messages import ToolMessage

from src.server.services.sim_account import desk

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
NY = desk.NEW_YORK
WHY = {"reason": "现金流稳定", "objection": "增长慢", "wrong_if": "销量连续两季下降", "review_on": date(2027, 2, 10)}


class Market:
    """One price for everything, printed at ``printed``."""

    def __init__(self, monkeypatch) -> None:
        self.price, self.printed, self.actions = D(100), datetime.now(NY), {}

        async def quotes(symbols):
            return {s: {"price": self.price, "as_of": self.printed, "venue": "iex", "session": "", "close": self.price, "previous_close": self.price} for s in set(symbols)}

        async def sectors(symbols):
            return dict.fromkeys(symbols)

        async def session_for(moment):
            day = moment.astimezone(NY).date()
            return day, datetime.combine(day, datetime.min.time(), NY), datetime.combine(day, datetime.max.time(), NY)

        async def corporate_actions(symbols, start, end):
            return self.actions

        monkeypatch.setattr(desk, "quotes", quotes)
        monkeypatch.setattr(desk, "sectors_of", sectors)
        monkeypatch.setattr(desk, "session_for", session_for)
        monkeypatch.setattr(desk.alpaca, "configured", lambda: True)
        monkeypatch.setattr(desk.alpaca, "corporate_actions", corporate_actions)


@pytest.fixture
def market(monkeypatch):
    return Market(monkeypatch)


async def _order(user_id, args, *, asks=False, dies=False):
    """One order through the ledger, as the approval middleware runs it."""
    from src.server.services.egress.order_ledger import OrderAttemptLedger

    ledger = OrderAttemptLedger(user_id=user_id, thread_id=str(uuid4()), run_id=str(uuid4()), turn_index=0)
    stamp = {"server": "simulated", "vendor": "simulated", "tool": "SimOrder", "approval": asks, "order": {"action": "place", "mode": "paper"}}
    proposed = await ledger.propose(str(uuid4()), "call", "SimOrder", stamp, args)
    grant = await ledger.consume(proposed.attempt_id)
    out = await desk.place(user_id, grant.token, args)
    if dies:
        return proposed.attempt_id, grant, out
    await ledger.complete(proposed.attempt_id, ToolMessage(content=json.dumps(out, default=str), tool_call_id="call", name="SimOrder"))
    return proposed.attempt_id, grant, out


async def _account(user_id):
    await desk.open_account(user_id, 100_000)
    return await desk.db.of_user(user_id)


async def test_an_order_waits_for_a_later_print_and_fills_once(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    account = await _account(user_id)
    market.printed = datetime.now(NY) - timedelta(seconds=1)
    order_id, _, placed = await _order(user_id, {"symbol": "KO", "side": "buy", "amount": 9_050, **WHY})
    assert placed["status"] == "working" and placed["quantity"] == "90"
    # The price it was sized by was already known.
    assert await desk.match() == 0
    market.printed, market.price = datetime.now(NY) + timedelta(seconds=1), D("100.5")
    assert sum(await asyncio.gather(desk.match(), desk.match(), desk.match())) == 1
    account_id = str(account["account_id"])
    fills = [e for e in await desk.db.entries(account_id) if e["kind"] == "buy"]
    assert len(fills) == 1 and fills[0]["cash"] == D("-9045.00")
    [decision] = await desk.db.decisions(account_id)
    assert decision["action"] == "buy" and str(decision["attempt_id"]) == order_id and decision["order_status"] == "filled"


async def test_orders_at_the_same_moment_share_one_limit(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    await _account(user_id)
    made = await asyncio.gather(*(_order(user_id, {"symbol": "KO", "side": "buy", "quantity": 60, **WHY}) for _ in range(3)))
    assert sorted(m[2]["status"] for m in made) == ["refused", "refused", "working"]
    assert "12.0% of the account" in next(m[2]["why"] for m in made if m[2]["status"] == "refused")


async def test_an_order_needs_a_grant_and_the_user_s_say_when_they_ask_for_it(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    account = await _account(user_id)
    with pytest.raises(desk.Refused, match="no approved order"):
        await desk.place(user_id, str(uuid4()), {"symbol": "KO", "side": "buy", "quantity": 1, **WHY})
    # The account was switched to asking after this turn's tools were made.
    await desk.db.change(str(account["account_id"]), settings={"auto_approve": False})
    with pytest.raises(desk.Refused, match="confirms each"):
        await _order(user_id, {"symbol": "KO", "side": "buy", "quantity": 1, **WHY})


async def test_a_dividend_is_credited_once_and_a_split_cancels_what_waits(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    account = await _account(user_id)
    account_id, today = str(account["account_id"]), date.today()
    await desk.db.add_entries(account_id, [{"key": "k", "at": datetime.now(NY), "day": today, "kind": "buy", "symbol": "KO", "qty": 10, "price": 100, "cash": -1000}])
    await _order(user_id, {"symbol": "KO", "side": "sell", "quantity": 5, **WHY})
    ex = today + timedelta(days=1)
    market.actions = {
        "cash_dividends": [{"symbol": "KO", "ex_date": ex.isoformat(), "rate": 0.5, "payable_date": None}],
        "forward_splits": [{"symbol": "KO", "ex_date": ex.isoformat(), "new_rate": 2, "old_rate": 1}],
        "spin_offs": [{"source_symbol": "KO", "ex_date": ex.isoformat()}],
    }
    for _ in range(2):
        await desk.apply_actions(await desk.db.of_user(user_id), ex, again=True)
    rows = await desk.db.entries(account_id)
    assert [e["cash"] for e in rows if e["kind"] == "dividend"] == [D("5.00")]
    assert desk.Book.of(rows).holdings["KO"].qty == 20
    assert await desk.db.open_orders(account_id) == []
    # What it does not handle is told, not guessed.
    assert (await desk.db.of_user(user_id))["state"]["notices"] == [{"symbol": "KO", "kind": "spin_offs", "day": ex.isoformat()}]


async def test_one_account_at_a_time_and_a_closed_one_keeps_its_record(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    first = await _account(user_id)
    with pytest.raises(desk.Refused):
        await desk.open_account(user_id)
    await desk.db.close(str(first["account_id"]))
    assert (await _account(user_id))["account_id"] != first["account_id"]
    assert await desk.db.entries(str(first["account_id"]))


async def test_an_order_whose_turn_died_after_it_was_taken_still_fills(seed_user, patched_get_db_connection, market) -> None:
    user_id = seed_user["user_id"]
    await _account(user_id)
    order_id, _, _ = await _order(user_id, {"symbol": "KO", "side": "buy", "quantity": 5, **WHY}, dies=True)
    market.printed = datetime.now(NY) + timedelta(seconds=1)
    assert await desk.match() == 0
    async with patched_get_db_connection() as conn:
        # The table keeps its own updated_at, so the time is moved with the trigger off.
        await conn.execute("ALTER TABLE order_attempts DISABLE TRIGGER USER")
        await conn.execute("UPDATE order_attempts SET updated_at = NOW() - INTERVAL '4 minutes' WHERE attempt_id = %s", (order_id,))
        await conn.execute("ALTER TABLE order_attempts ENABLE TRIGGER USER")
    assert await desk.match() == 1


async def test_with_nothing_traded_since_the_close_the_account_shows_that_session(seed_user, patched_get_db_connection, market) -> None:
    from src.server.services.sim_account import view

    user_id = seed_user["user_id"]
    account = await _account(user_id)
    account_id, friday = str(account["account_id"]), date.today() - timedelta(days=2)
    await desk.db.add_entries(account_id, [{"key": "k", "at": datetime.now(NY), "day": friday, "kind": "buy", "symbol": "KO", "qty": 10, "price": 100, "cash": -1000}])
    for day, close in ((friday - timedelta(days=1), 100), (friday, 110)):
        await desk.db.write_day(account_id, {"day": day, "equity": 99_000 + 10 * close, "cash": 99_000, "benchmark": 100_000, "benchmark_close": 100, "detail": {"closes": {"KO": str(close)}}})
    market.printed, market.price = datetime.combine(friday, datetime.min.time(), NY), D("110.4")
    shown = await view.snapshot(user_id)
    assert (shown["day"], shown["equity"], shown["day_change"]) == (friday, 100_100.0, 100.0)
    market.printed = datetime.now(NY)
    shown = await view.snapshot(user_id)
    assert (shown["day"], shown["equity"], shown["day_change"]) == (datetime.now(NY).date(), 100_104.0, 4.0)
