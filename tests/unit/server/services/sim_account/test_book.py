"""The simulated account's arithmetic: what the ledger adds up to, what the limits allow, when an order fills."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal as D
from zoneinfo import ZoneInfo

import pytest

from src.server.services.sim_account import desk
from src.server.services.sim_account.book import Book, Order, fill_price, refusals, sale_fees

NY = ZoneInfo("America/New_York")
OPENS, CLOSES = datetime(2026, 12, 28, 9, 30, tzinfo=NY), datetime(2026, 12, 28, 16, 0, tzinfo=NY)
LIMITS = {"max_position": 0.10, "max_sector": 0.30, "min_cash": 0.05, "max_orders_a_day": 5, "max_drawdown": 0.15}
RATES = {"sec_per_million": 20.60, "finra_per_share": 0.000195, "finra_max": 9.79}


def entry(kind, cash=0, qty=0, symbol=None):
    return {"kind": kind, "cash": cash, "qty": qty, "symbol": symbol}


def test_the_ledger_adds_up_to_cash_shares_cost_and_gains() -> None:
    book = Book.of([
        entry("open", 100_000), entry("buy", -9_000, 100, "KO"), entry("buy", -1_100, 10, "KO"), entry("dividend", 56.1, symbol="KO"),
        entry("sell", 5_000, -50, "KO"), entry("fee", "-0.12", symbol="KO"),
    ])
    held = book.holdings["KO"]
    assert held.qty == 60 and round(held.average, 4) == D("91.8182")
    assert book.cash == D("94955.98") and book.dividends == D("56.1") and book.fees == D("0.12")
    # Half a hundred at 100, bought at an average of 91.82, less the fee.
    assert round(book.realized, 2) == D("408.97")
    assert book.value({"KO": D(95)}) == D("94955.98") + 5_700


def test_a_split_changes_the_shares_and_not_the_cost_and_a_closed_position_is_gone() -> None:
    split = desk.entry_for("forward_splits", {"new_rate": 4, "old_rate": 1}, D(10))
    book = Book.of([entry("open", 10_000), entry("buy", -4_000, 10, "X"), entry("split", 0, split["qty"], "X")])
    assert book.holdings["X"].qty == 40 and book.holdings["X"].average == 100
    assert desk.entry_for("reverse_splits", {"new_rate": 1, "old_rate": 10}, D(40))["qty"] == -36
    assert desk.entry_for("cash_dividends", {"rate": 0.51}, D(100))["cash"] == D("51.00")
    assert Book.of([entry("buy", -100, 1, "X"), entry("sell", 90, -1, "X")]).holdings == {}


def test_only_a_sale_pays_the_regulators_each_rounded_up() -> None:
    # 10,000 at 20.60 a million is 0.206, 100 shares at 0.000195 is 0.0195.
    assert sale_fees(D(100), D(10_000), RATES) == D("0.21") + D("0.02")
    assert sale_fees(D(1_000_000), D(1), RATES) == D("0.01") + D("9.79")


BOOK = Book.of([entry("open", 100_000), entry("buy", -8_000, 80, "KO"), entry("buy", -9_000, 90, "PEP"), entry("buy", -9_000, 90, "MDLZ")])
PRICES = {s: D(100) for s in ("KO", "PEP", "MDLZ", "MSFT")}
SECTORS = {"KO": "Staples", "PEP": "Staples", "MDLZ": "Staples"}


def refused(side, symbol, qty, *, sector=None, waiting=(), today=0, peak=100_000, book=BOOK):
    return refusals(Order(symbol, side, D(qty), D(100), sector), book, PRICES, LIMITS, sectors=SECTORS, open_orders=waiting, orders_today=today, peak=D(peak))


@pytest.mark.parametrize(("why", "found"), [
    (None, refused("buy", "MSFT", 100)),
    ("MSFT would be 10.1%", refused("buy", "MSFT", 101)),
    ("KO would be 10.1%", refused("buy", "KO", 21)),
    ("the sector Staples would be 30.1%", refused("buy", "KHC", 41, sector="Staples")),
    # What waits to fill counts as if it had.
    ("MSFT would be 11.0%", refused("buy", "MSFT", 50, waiting=[Order("MSFT", "buy", D(60), D(100))])),
    ("5 orders were placed today", refused("buy", "MSFT", 1, today=5)),
    ("below its high", refused("buy", "MSFT", 1, peak=120_000)),
    (None, refused("sell", "KO", 80, today=9, peak=500_000)),
    ("only 80 KO can be sold", refused("sell", "KO", 81)),
    ("only 30 KO can be sold", refused("sell", "KO", 40, waiting=[Order("KO", "sell", D(50), D(100))])),
    ("only 0 MSFT", refused("sell", "MSFT", 1)),
])
def test_the_limits(why, found) -> None:
    assert found == [] if why is None else any(why in f for f in found), found


def test_cash_stays_above_its_floor() -> None:
    book = Book.of([entry("open", 100_000), entry("buy", -88_000, 880, "SPY")])
    assert any("cash would fall to 4.0%" in f for f in refused("buy", "MSFT", 80, book=book))


@pytest.mark.parametrize(("price", "side", "limit", "placed", "printed", "last"), [
    (100, "buy", None, -60, 0, 100),              # placed before the open, fills on the first print
    (None, "buy", None, 60, 30, 100),             # a price printed before the order is known already
    (None, "buy", None, -60, -10, 100),           # before the session
    (None, "buy", None, -60, 6.5 * 3600, 100),    # at the close and after
    (None, "buy", 99, 0, 10, 100), (99, "buy", 100, 0, 10, 99), (None, "sell", 101, 0, 10, 100), (102, "sell", 101, 0, 10, 102),
])
def test_an_order_fills_only_on_a_later_print_inside_the_session(price, side, limit, placed, printed, last) -> None:
    at = [OPENS + timedelta(seconds=s) for s in (placed, printed)]
    found = fill_price(side, D(limit) if limit else None, at[0], at[1], D(last), OPENS, CLOSES)
    assert found == (None if price is None else D(price))
