"""The simulated account's arithmetic: what its ledger adds up to, what its
owner's limits allow, what a sale costs and when an order fills. Nothing here
reads a clock, a price or a database."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from typing import Any

CENT = Decimal("0.01")


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, ROUND_HALF_UP)


@dataclass
class Holding:
    qty: Decimal = Decimal(0)
    #: What the shares still held cost, at average cost.
    cost: Decimal = Decimal(0)

    @property
    def average(self) -> Decimal:
        return self.cost / self.qty if self.qty else Decimal(0)


@dataclass
class Book:
    cash: Decimal = Decimal(0)
    holdings: dict[str, Holding] = field(default_factory=dict)
    realized: Decimal = Decimal(0)
    dividends: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)

    @classmethod
    def of(cls, entries: Iterable[Mapping[str, Any]]) -> Book:
        """The account its ledger entries, oldest first, add up to."""
        book = cls()
        for e in entries:
            qty, cash = Decimal(str(e["qty"])), Decimal(str(e["cash"]))
            book.cash += cash
            if e["kind"] == "fee":
                book.fees -= cash
                book.realized += cash
            elif e["kind"] == "dividend":
                book.dividends += cash
            if not qty:
                continue
            held = book.holdings.setdefault(e["symbol"], Holding())
            if e["kind"] == "buy":
                held.cost -= cash
            elif e["kind"] == "sell":
                part = held.average * -qty
                book.realized += cash - part
                held.cost -= part
            held.qty += qty
            if not held.qty:
                del book.holdings[e["symbol"]]
        return book

    def value(self, prices: Mapping[str, Decimal]) -> Decimal:
        """Cash and holdings at ``prices``; one without a price counts at cost."""
        return self.cash + sum((h.qty * prices[s] if s in prices else h.cost for s, h in self.holdings.items()), Decimal(0))


@dataclass(frozen=True)
class Order:
    """One order as the rules see it. ``price`` is what it would trade near."""

    symbol: str
    side: str
    qty: Decimal
    price: Decimal
    sector: str | None = None

    @property
    def amount(self) -> Decimal:
        return self.qty * self.price


def sale_fees(qty: Decimal, amount: Decimal, rates: Mapping[str, Any]) -> Decimal:
    """What the regulators take on a sale, each rounded up to a cent."""
    sec = (amount * Decimal(str(rates["sec_per_million"])) / 1_000_000).quantize(CENT, ROUND_CEILING)
    taf = min((qty * Decimal(str(rates["finra_per_share"]))).quantize(CENT, ROUND_CEILING), Decimal(str(rates["finra_max"])))
    return sec + taf


def _pct(value: Any) -> str:
    return f"{Decimal(str(value)) * 100:.1f}%"


def refusals(
    order: Order, book: Book, prices: Mapping[str, Decimal], limits: Mapping[str, Any], *,
    sectors: Mapping[str, str | None], open_orders: Iterable[Order], orders_today: int, peak: Decimal,
) -> list[str]:
    """Why the account's limits turn this order down; [] when they allow it.

    Orders still open count as filled. A sale is held only to what is owned:
    the limits exist to stop risk from growing."""
    waiting = list(open_orders)
    held = book.holdings.get(order.symbol, Holding()).qty
    if order.side == "sell":
        free = held - sum((o.qty for o in waiting if o.symbol == order.symbol and o.side == "sell"), Decimal(0))
        return [] if order.qty <= free else [f"only {free.normalize():f} {order.symbol} can be sold; the account does not sell short"]
    equity = book.value(prices)
    buys = [o for o in waiting if o.side == "buy"]
    spent = sum((o.amount for o in buys), Decimal(0)) + order.amount
    found = []

    def over(name: str, share: Decimal, limit: str) -> None:
        if equity <= 0 or share / equity > Decimal(str(limits[limit])):
            found.append(f"{name} would be {_pct(share / equity) if equity > 0 else 'all'} of the account; the limit is {_pct(limits[limit])}")

    def worth(symbols: Iterable[str]) -> Decimal:
        return sum((book.holdings[s].qty * prices.get(s, book.holdings[s].average) for s in symbols), Decimal(0))

    same = [o for o in buys if o.symbol == order.symbol]
    over(order.symbol, worth([order.symbol] if held else []) + sum((o.amount for o in same), Decimal(0)) + order.amount, "max_position")
    if order.sector:
        peers = [s for s in book.holdings if (order.sector if s == order.symbol else sectors.get(s)) == order.sector]
        coming = sum((o.amount for o in buys if (order.sector if o.symbol == order.symbol else sectors.get(o.symbol)) == order.sector), Decimal(0))
        over(f"the sector {order.sector}", worth(peers) + coming + order.amount, "max_sector")
    left = book.cash - spent
    if left < equity * Decimal(str(limits["min_cash"])):
        found.append(f"cash would fall to {_pct(left / equity) if equity > 0 else 'nothing'} of the account; at least {_pct(limits['min_cash'])} stays in cash")
    if orders_today >= int(limits["max_orders_a_day"]):
        found.append(f"{orders_today} orders were placed today; the limit is {limits['max_orders_a_day']}")
    if peak > 0 and equity < peak * (1 - Decimal(str(limits["max_drawdown"]))):
        found.append(f"the account is {_pct(1 - equity / peak)} below its high; past {_pct(limits['max_drawdown'])} it may only sell")
    return found


def fill_price(side: str, limit: Decimal | None, placed: datetime, printed: datetime, price: Decimal, opens: datetime, closes: datetime) -> Decimal | None:
    """The price an order fills at on this print, or None.

    Only a trade printed after the order was placed and inside the regular
    session counts, so an order never fills at a price that was already
    known. A limit order takes the print when it is as good as its limit."""
    if printed <= placed or not opens <= printed < closes:
        return None
    if limit is not None and (price > limit if side == "buy" else price < limit):
        return None
    return price
