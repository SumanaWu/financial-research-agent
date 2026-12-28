"""The simulated account as its page and its agent see it, and what is written
about its decisions."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from src.config.settings import get_sim_account_config
from src.server.database import sim_account as db
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account import desk, spend
from src.server.services.sim_account.book import Book, money

ACTIONS = ("buy", "add", "hold", "trim", "sell", "avoid")
VERDICTS = ("right", "wrong", "unclear")


def _n(value: Any, places: int = 2) -> float:
    return round(float(value), places)


def _share(part: Decimal, whole: Decimal) -> float:
    return round(float(part / whole), 4) if whole else 0.0


def order_row(o: Mapping[str, Any]) -> dict[str, Any]:
    j = o["order_json"] or {}
    return {
        "order_id": str(o["attempt_id"]), "symbol": (j.get("instrument") or {}).get("symbol"), "side": j.get("side"), "quantity": float(j.get("qty") or 0),
        "type": j.get("order_type"), "limit_price": float(j["limit_price"]) if j.get("limit_price") else None, "status": o["status"],
        "placed_at": o["executed_at"] or o["created_at"], "filled_price": _n(o["avg_fill_price"], 4) if o["avg_fill_price"] is not None else None, "done_at": o["completed_at"],
        "fees": float((o["fees"] or {}).get("amount") or 0), "why": (o["failure"] or {}).get("message"), "thread_id": str(o["thread_id"]) if o["thread_id"] else None,
    }


async def snapshot(user_id: str) -> dict[str, Any] | None:
    """Everything about the account now, or None when there is none open."""
    account = await db.of_user(user_id)
    if account is None:
        return None
    account_id = str(account["account_id"])
    rows, waiting, days, made, cost = await asyncio.gather(
        db.entries(account_id), db.open_orders(account_id), db.daily(account_id), db.decisions(account_id), spend.today(user_id, account),
    )
    book = Book.of(rows)
    symbols = {desk.BENCHMARK, *book.holdings, *((o["order_json"].get("instrument") or {}).get("symbol") for o in waiting)}
    try:
        known, sectors = await asyncio.gather(desk.quotes(symbols), desk.sectors_of(book.holdings))
        late = None
    except SourceError as error:
        # The last closes stand in, and the page says so.
        known, sectors, late = {}, {}, error.detail
    closes = {s: Decimal(p) for s, p in (days[-1]["detail"].get("closes") or {}).items()} if days else {}
    today = datetime.now(desk.NEW_YORK).date()
    bench_quote = known.get(desk.BENCHMARK)
    # Once a session is written and nothing traded since, its closes are the
    # prices: the live feed is one exchange's last trade, a few cents off.
    settled = bool(days) and (bench_quote is None or bench_quote["as_of"].astimezone(desk.NEW_YORK).date() <= days[-1]["day"])
    live = {s: q["price"] for s, q in known.items()}
    prices = {**live, **closes} if settled else {**closes, **live}
    equity = book.value(prices)
    shown = days[-1]["day"] if settled else today
    earlier = [d for d in days if d["day"] < shown]
    before = Decimal(str(earlier[-1]["equity"] if earlier else account["opening_cash"]))
    opening = Decimal(str(account["opening_cash"]))
    last_bench = (Decimal(str(days[-1]["benchmark"])), Decimal(str(days[-1]["benchmark_close"]))) if days else (opening, Decimal(str(account["benchmark_open"])))
    bench = last_bench[0] if settled or bench_quote is None else last_bench[0] * bench_quote["price"] / last_bench[1]
    peak = max([opening, equity, *(Decimal(str(d["equity"])) for d in days)])
    limits = desk.limits_of(account)
    since = datetime.combine(today, time(), desk.NEW_YORK)
    placed = await db.placed_since(account_id, since)
    holdings = []
    for symbol, h in sorted(book.holdings.items(), key=lambda x: -(x[1].qty * prices.get(x[0], x[1].average))):
        price, quote = prices.get(symbol, h.average), known.get(symbol)
        worth = h.qty * price
        holdings.append({
            "symbol": symbol, "quantity": float(h.qty), "average_cost": _n(h.average, 4), "price": _n(price, 4), "as_of": quote["as_of"] if quote else None,
            "venue": quote["venue"] if quote else None, "value": _n(worth), "weight": _share(worth, equity), "gain": _n(worth - h.cost), "gain_pct": _share(worth - h.cost, h.cost),
            "day_pct": _share(price - quote["previous_close"], quote["previous_close"]) if quote and quote["previous_close"] else None, "sector": sectors.get(symbol),
        })
    by_sector: dict[str, float] = {}
    for h in holdings:
        if h["sector"]:
            by_sector[h["sector"]] = round(by_sector.get(h["sector"], 0) + h["weight"], 4)
    return {
        "account_id": account_id, "opened_on": account["opened_on"], "opening_cash": _n(opening), "benchmark": account["benchmark"], "as_of": datetime.now(UTC),
        "day": shown, "equity": _n(equity), "cash": _n(book.cash), "day_change": _n(equity - before), "day_change_pct": _share(equity - before, before),
        "total_return": _share(equity - opening, opening), "benchmark_return": _share(bench - opening, opening),
        "realized": _n(book.realized), "dividends": _n(book.dividends), "fees": _n(book.fees), "prices_late": late,
        "holdings": holdings, "open_orders": [order_row(o) for o in waiting],
        "room": {
            "largest_position": {"used": max((h["weight"] for h in holdings), default=0.0), "limit": limits["max_position"]},
            "largest_sector": {"used": max(by_sector.values(), default=0.0), "limit": limits["max_sector"], "name": max(by_sector, key=by_sector.get, default=None)},
            "cash": {"used": _share(book.cash, equity), "limit": limits["min_cash"]},
            "orders_today": {"used": placed, "limit": limits["max_orders_a_day"]},
            "below_high": {"used": _share(peak - equity, peak), "limit": limits["max_drawdown"]},
        },
        "decisions_due": [decision_row(d) for d in made if d["reviewed_at"] is None and d["review_on"] <= today],
        "notices": account["state"].get("notices") or [],
        "settings": {
            **limits, "auto_approve": desk.auto_approves(account), "auto_run": account["settings"].get("auto_run", False) is True,
            "daily_cny": account["settings"].get("daily_cny", get_sim_account_config().daily_cny),
        },
        "spend": cost,
    }


async def curve(user_id: str) -> dict[str, Any]:
    """Each session's close beside the benchmark's, and the decisions to mark on it."""
    account = await db.of_user(user_id)
    if account is None:
        return {"days": [], "decisions": []}
    account_id = str(account["account_id"])
    days, made = await asyncio.gather(db.daily(account_id), db.decisions(account_id))
    opening = _n(account["opening_cash"])
    return {
        "days": [{"day": account["opened_on"] - timedelta(days=1), "equity": opening, "benchmark": opening}]
        + [{"day": d["day"], "equity": _n(d["equity"]), "benchmark": _n(d["benchmark"])} for d in days],
        "decisions": await _with_outcomes(made),
    }


def decision_row(d: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "decision_id": str(d["decision_id"]), "symbol": d["symbol"], "action": d["action"], "reason": d["reason"], "objection": d["objection"], "wrong_if": d["wrong_if"],
        "review_on": d["review_on"], "made_at": d["created_at"], "price": _n(d["price"], 4) if d["price"] is not None else None,
        "order_id": str(d["attempt_id"]) if d["attempt_id"] else None, "order_status": d["order_status"],
        "filled_price": _n(d["avg_fill_price"], 4) if d["avg_fill_price"] is not None else None, "filled_quantity": float(d["filled_qty"]) if d["filled_qty"] is not None else None,
        "thread_id": str(d["thread_id"]) if d["thread_id"] else None, "review": d["review"], "reviewed_at": d["reviewed_at"],
    }


async def _with_outcomes(made: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each decision with what the stock and the benchmark have done since, on
    prices adjusted for splits."""
    from src.server.services.open_data.checks import closes

    rows = [decision_row(d) for d in made]
    if not rows:
        return rows
    since = min(r["made_at"] for r in rows).date() - timedelta(days=7)
    # One key a month, so a page looked at every day finds its prices cached.
    names = sorted({desk.BENCHMARK, *(r["symbol"] for r in rows)})
    found = dict(zip(names, await asyncio.gather(*(closes(s, since.replace(day=1)) for s in names), return_exceptions=True)))

    def moved(symbol: str, day: str, until: str | None) -> float | None:
        prices = found[symbol]
        if isinstance(prices, BaseException):
            return None
        then = [p for d, p in prices.items() if d <= day]
        now = [p for d, p in prices.items() if until is None or d <= until]
        return round(now[-1] / then[-1] - 1, 4) if then and now else None

    for r in rows:
        day = r["made_at"].astimezone(desk.NEW_YORK).date().isoformat()
        until = r["reviewed_at"].astimezone(desk.NEW_YORK).date().isoformat() if r["reviewed_at"] else None
        own, bench = moved(r["symbol"], day, until), moved(desk.BENCHMARK, day, until)
        r["since"] = {"return": own, "benchmark": bench, "excess": round(own - bench, 4) if own is not None and bench is not None else None}
    return rows


async def due_reviews(user_id: str) -> list[dict[str, Any]]:
    account = await db.of_user(user_id)
    if account is None:
        return []
    today = datetime.now(desk.NEW_YORK).date()
    return await _with_outcomes([d for d in await db.decisions(str(account["account_id"])) if d["reviewed_at"] is None and d["review_on"] <= today])


def written(args: Mapping[str, Any]) -> dict[str, Any]:
    """The reasons a decision has to come with, checked."""
    out: dict[str, Any] = {}
    for field in ("reason", "objection", "wrong_if"):
        text = str(args.get(field) or "").strip()
        if len(text) < 2:
            raise desk.Refused(f"{field} is missing: a decision is recorded with its reason, the strongest objection and what would show it wrong")
        out[field] = text[:1200]
    try:
        out["review_on"] = date.fromisoformat(str(args.get("review_on") or ""))
    except ValueError:
        raise desk.Refused("review_on must be a date, YYYY-MM-DD") from None
    today = datetime.now(desk.NEW_YORK).date()
    if not today < out["review_on"] <= today + timedelta(days=400):
        raise desk.Refused("review_on must be after today and within 400 days")
    return out


async def decide(user_id: str, args: Mapping[str, Any], *, thread_id: str | None = None) -> str:
    """Record a decision that places no order; its id."""
    account = await db.of_user(user_id)
    if account is None:
        raise desk.Refused("there is no simulated account")
    symbol = desk.alpaca.spelled(str(args.get("symbol") or ""))
    if args.get("action") not in ("hold", "avoid"):
        raise desk.Refused("action must be hold or avoid; buying and selling is recorded with the order")
    known = await desk.quotes([symbol, desk.BENCHMARK])
    if symbol not in known:
        raise desk.Refused(f"there is no quote for {symbol}")
    return await db.add_decision(str(account["account_id"]), {
        **written(args), "symbol": symbol, "action": args["action"], "price": money(known[symbol]["price"]),
        "benchmark_price": known[desk.BENCHMARK]["price"] if desk.BENCHMARK in known else None, "thread_id": thread_id,
    })


async def review(user_id: str, args: Mapping[str, Any]) -> None:
    account = await db.of_user(user_id)
    if account is None:
        raise desk.Refused("there is no simulated account")
    if args.get("verdict") not in VERDICTS or args.get("because") not in ("judgment", "luck", "both"):
        raise desk.Refused(f"verdict must be one of {', '.join(VERDICTS)}, and because one of judgment, luck, both")
    lesson = str(args.get("lesson") or "").strip()
    if len(lesson) < 2:
        raise desk.Refused("lesson is missing: what to do the same or differently")
    if not await db.review_decision(str(account["account_id"]), str(args.get("decision_id") or ""), {"verdict": args["verdict"], "because": args["because"], "lesson": lesson[:1200]}):
        raise desk.Refused("there is no such decision waiting for its review")
