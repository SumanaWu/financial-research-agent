"""Opens the simulated account, takes and fills its orders, and closes its days.

Prices are real (Alpaca). Nothing leaves this project: an order is a row, a
fill is a ledger entry at a price that printed after the order was placed."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from src.config.settings import get_sim_account_config
from src.server.database import sim_account as db
from src.server.services.open_data import alpaca
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account.book import Book, Order, fill_price, money, refusals, sale_fees

logger = logging.getLogger(__name__)
NEW_YORK = ZoneInfo("America/New_York")
BENCHMARK = "SPY"
#: The complete tape prints 15 minutes late, so a session's last fills and its
#: closing prices are known only after this.
SETTLED_AFTER = timedelta(minutes=20)
#: What an owner may set, and nobody else: the account page writes these, no tool does.
LIMITS = ("max_position", "max_sector", "min_cash", "max_orders_a_day", "max_drawdown")
_HANDLED = ("forward_splits", "reverse_splits", "stock_dividends", "cash_dividends")


class Refused(Exception):
    """Why the account does not take this; the text is for the agent and the user."""


def limits_of(account: Mapping[str, Any]) -> dict[str, Any]:
    start = get_sim_account_config()
    return {k: account["settings"].get(k, getattr(start, k)) for k in LIMITS}


# --- sessions and prices ---------------------------------------------------------


async def sessions(start: date, end: date) -> list[tuple[date, datetime, datetime]]:
    """Trading days with their opening and closing moments."""
    def moment(day: str, clock: str) -> datetime:
        return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), NEW_YORK)

    return [(date.fromisoformat(s["date"]), moment(s["date"], s["open"]), moment(s["date"], s["close"])) for s in await alpaca.sessions(start.isoformat(), end.isoformat())]


async def session_for(moment: datetime) -> tuple[date, datetime, datetime]:
    """The session an order placed at ``moment`` trades in: the one running, or the next."""
    day = moment.astimezone(NEW_YORK).date()
    return next(s for s in await sessions(day, day + timedelta(days=10)) if s[2] > moment)


async def quotes(symbols: Iterable[str]) -> dict[str, dict[str, Any]]:
    """Symbol -> {price, as_of, venue, previous_close, session}; one without a quote is absent."""
    asked = sorted(set(symbols))
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(asked), alpaca.MAX_SYMBOLS):
        found = await alpaca.snapshots(asked[i:i + alpaca.MAX_SYMBOLS])
        for symbol, q in found.items():
            out[symbol] = {
                "price": Decimal(str(q["price"])), "as_of": alpaca.at(q["as_of"]), "venue": q["venue"], "session": q["session"],
                "close": Decimal(str(q["close"])) if q.get("close") else None,
                "previous_close": Decimal(str(q["previous_close"])) if q.get("previous_close") else None,
            }
    return out


async def sectors_of(symbols: Iterable[str]) -> dict[str, str | None]:
    """Symbol -> sector; None for a fund and for one nobody has filed."""
    from src.server.services.cache.profile_cache_service import get_profiles

    asked = sorted(set(symbols))
    try:
        found = (await get_profiles(asked)).found
    except Exception:  # noqa: BLE001 - without sectors that one limit cannot be checked; the others are
        logger.warning("[SIM] no sectors for %s", asked, exc_info=True)
        return dict.fromkeys(asked)
    return {s: (found.get(s) or {}).get("sector") or None for s in asked}


# --- opening and changing ----------------------------------------------------------


async def open_account(user_id: str, cash: float | None = None) -> dict[str, Any]:
    if not alpaca.configured():
        raise Refused("模拟账户需要 Alpaca 的免费行情 key：填好 .env 的 ALPACA_API_KEY_ID 和 ALPACA_API_SECRET_KEY 后重启服务。")
    amount = Decimal(str(cash or get_sim_account_config().opening_cash))
    if not Decimal(1_000) <= amount <= Decimal(100_000_000):
        raise Refused("初始资金要在 1,000 到 1 亿美元之间。")
    now = datetime.now(UTC)
    price = (await quotes([BENCHMARK]))[BENCHMARK]["price"]
    account = await db.create(user_id, cash=amount, opened_on=now.astimezone(NEW_YORK).date(), benchmark=BENCHMARK, benchmark_open=price, settings={}, at=now)
    if account is None:
        raise Refused("已经有一个模拟账户了。")
    return account


# --- orders -------------------------------------------------------------------------


def _decimal(value: Any, name: str) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        raise Refused(f"{name} must be a number") from None
    if not number.is_finite() or number <= 0:
        raise Refused(f"{name} must be above zero")
    return number


def _waiting(rows: Iterable[Mapping[str, Any]], known: Mapping[str, dict[str, Any]]) -> list[Order]:
    out = []
    for r in rows:
        o = r["order_json"] or {}
        symbol = (o.get("instrument") or {}).get("symbol")
        if not symbol or not o.get("qty"):
            continue
        near = known[symbol]["price"] if symbol in known else Decimal(str(o.get("limit_price") or 0))
        out.append(Order(symbol, o["side"], Decimal(str(o["qty"])), near))
    return out


async def place(user_id: str, attempt_id: str, args: Mapping[str, Any], *, thread_id: str | None = None) -> dict[str, Any]:
    """Check an order against the owner's limits and leave it to fill.

    ``{status, order_id, ...}``; what the limits turn down is ``refused`` with
    every reason, so one answer is enough to size the order again."""
    from src.server.database.order_attempts import get_attempt

    account = await db.of_user(user_id)
    if account is None:
        raise Refused("there is no simulated account; the user opens one on the account page")
    account_id = str(account["account_id"])
    attempt = await get_attempt(attempt_id)
    if attempt is None or attempt["status"] != "submitting" or attempt["user_id"] != user_id:
        raise Refused("this call holds no approved order")
    if not attempt["approval_required"] and not auto_approves(account):
        raise Refused("the user now confirms each simulated order; place it again")
    symbol = alpaca.spelled(str(args.get("symbol") or ""))
    side = str(args.get("side") or "")
    if side not in ("buy", "sell"):
        raise Refused("side must be buy or sell")
    if not alpaca.is_us_symbol(symbol):
        raise Refused(f"{symbol or 'this'} is not a US stock or ETF, which is all the simulated account trades")
    qty, amount, limit = _decimal(args.get("quantity"), "quantity"), _decimal(args.get("amount"), "amount"), _decimal(args.get("limit_price"), "limit_price")
    if (qty is None) == (amount is None):
        raise Refused("give either quantity or amount")

    await apply_actions(account)
    held = Book.of(await db.entries(account_id))
    waiting = await db.open_orders(account_id)
    named = {symbol, BENCHMARK, *held.holdings, *(o.symbol for o in _waiting(waiting, {}))}
    known, sectors = await asyncio.gather(quotes(named), sectors_of(named - {BENCHMARK} | {symbol}))
    if symbol not in known:
        raise Refused(f"there is no quote for {symbol}")
    near = limit or known[symbol]["price"]
    if qty is None:
        qty = (amount / near).to_integral_value(ROUND_FLOOR)
        if qty < 1:
            raise Refused(f"{money(amount)} buys no whole share of {symbol} at {near}")
    elif qty != qty.to_integral_value() and not (side == "sell" and symbol in held.holdings and qty == held.holdings[symbol].qty):
        raise Refused("quantity must be whole shares")
    if qty == qty.to_integral_value():
        qty = qty.quantize(Decimal(1))
    now = datetime.now(UTC)
    day = now.astimezone(NEW_YORK).date()
    peak = max([Decimal(str(account["opening_cash"])), *(Decimal(str(r["equity"])) for r in await db.daily(account_id))])
    _, opens, closes = await session_for(now)
    async with db.locked(account_id) as cur:
        # Read again under the lock: another order may have been taken since.
        book = Book.of(await db.entries(account_id, cur=cur))
        # An order is the account's only once it was bound under this lock.
        rows = [r for r in await db.open_orders(account_id, cur=cur) if str(r["attempt_id"]) != attempt_id]
        order = Order(symbol, side, qty, near, sectors.get(symbol))
        why = refusals(
            order, book, {s: q["price"] for s, q in known.items()}, limits_of(account), sectors=sectors, open_orders=_waiting(rows, known),
            orders_today=await db.placed_since(account_id, datetime.combine(day, time(), NEW_YORK), cur=cur), peak=peak,
        )
        if why:
            return {"status": "refused", "why": "; ".join(why)}
        await db.bind_order(attempt_id, account_id, {**(attempt["order_json"] or {}), "qty": f"{qty:f}"}, cur)
        if args.get("reason"):
            await db.add_decision(account_id, {
                "symbol": symbol, "action": _action(side, qty, book, symbol), **{k: args[k] for k in ("reason", "objection", "wrong_if", "review_on")},
                "price": known[symbol]["price"], "benchmark_price": known[BENCHMARK]["price"] if BENCHMARK in known else None, "attempt_id": attempt_id, "thread_id": thread_id,
            }, cur)
    return {
        "status": "working", "order_id": attempt_id, "symbol": symbol, "side": side, "quantity": f"{qty:f}", "type": "limit" if limit else "market",
        **({"limit_price": f"{limit:f}"} if limit else {}), "last_price": f"{known[symbol]['price']:f}", "last_price_at": known[symbol]["as_of"].isoformat(),
        "fills": "at the next trade printed in this session" if opens <= now else f"after the open, {opens:%Y-%m-%d %H:%M} New York time",
        "expires": f"{closes:%Y-%m-%d %H:%M} New York time",
    }


def _action(side: str, qty: Decimal, book: Book, symbol: str) -> str:
    held = book.holdings.get(symbol)
    if side == "buy":
        return "add" if held else "buy"
    return "sell" if held and qty >= held.qty else "trim"


def auto_approves(account: Mapping[str, Any]) -> bool:
    return account["settings"].get("auto_approve", True) is not False


async def cancel(account: Mapping[str, Any], order_id: str, why: str = "cancelled on request") -> bool:
    if order_id not in {str(o["attempt_id"]) for o in await db.open_orders(str(account["account_id"]))}:
        return False
    return await db.end_order(order_id, "cancelled", why=why)


# --- fills ----------------------------------------------------------------------------


async def match(now: datetime | None = None) -> int:
    """Fill or expire every waiting order; how many ended."""
    now = now or datetime.now(UTC)
    await db.settle_interrupted()
    waiting = [o for o in await db.open_orders() if o["status"] == "working"]
    if not waiting:
        return 0
    placed = {str(o["attempt_id"]): await session_for(o["executed_at"]) for o in waiting}
    due = [o for o in waiting if now >= placed[str(o["attempt_id"])][1]]
    if not due:
        return 0
    accounts = {str(a["account_id"]): a for a in await db.every_open()}
    for account_id in {str(o["account_id"]) for o in due}:
        await apply_actions(accounts[account_id])
    known = await quotes(o["order_json"]["instrument"]["symbol"] for o in due)
    ended = 0
    for o in due:
        attempt_id = str(o["attempt_id"])
        day, opens, closes = placed[attempt_id]
        quote = known.get(o["order_json"]["instrument"]["symbol"])
        limit = o["order_json"].get("limit_price")
        price = fill_price(
            o["order_json"]["side"], Decimal(str(limit)) if limit else None, o["executed_at"], quote["as_of"], quote["price"], opens, closes,
        ) if quote else None
        try:
            if price is not None:
                ended += await _fill(str(o["account_id"]), attempt_id, price, quote, day)
            elif now > closes + SETTLED_AFTER:
                ended += await db.end_order(attempt_id, "expired", why="the session closed without a trade it could fill at")
        except LookupError:
            continue
    return ended


async def _fill(account_id: str, attempt_id: str, price: Decimal, quote: Mapping[str, Any], day: date) -> bool:
    async with db.locked(account_id) as cur:
        order = await db.lock_order(attempt_id, cur)
        if order is None:
            return False
        o = order["order_json"]
        symbol, side, qty = o["instrument"]["symbol"], o["side"], Decimal(str(o["qty"]))
        book = Book.of(await db.entries(account_id, cur=cur))
        amount = money(qty * price)
        if side == "buy" and amount > book.cash:
            return await db.end_order(attempt_id, "cancelled", cur, why=f"it would have cost {amount} and the account holds {money(book.cash)} in cash")
        if side == "sell" and (symbol not in book.holdings or qty > book.holdings[symbol].qty):
            return await db.end_order(attempt_id, "cancelled", cur, why="the account no longer holds enough shares")
        seen = {"venue": quote["venue"], "printed": quote["as_of"].isoformat()}
        rows = [{
            "key": f"fill:{attempt_id}", "at": quote["as_of"], "day": day, "kind": side, "symbol": symbol, "qty": qty if side == "buy" else -qty,
            "price": price, "cash": -amount if side == "buy" else amount, "attempt_id": attempt_id, "detail": seen,
        }]
        fees = sale_fees(qty, amount, get_sim_account_config().model_dump()) if side == "sell" else Decimal(0)
        if fees:
            rows.append({"key": f"fee:{attempt_id}", "at": quote["as_of"], "day": day, "kind": "fee", "symbol": symbol, "cash": -fees, "attempt_id": attempt_id})
        await db.add_entries(account_id, rows, cur)
        return await db.end_order(attempt_id, "filled", cur, qty=qty, price=price, fees={"amount": f"{fees:f}", "currency": "USD"} if fees else None)


# --- splits, dividends and the daily close ----------------------------------------------


async def apply_actions(account: Mapping[str, Any], today: date | None = None, *, again: bool = False) -> None:
    """Enter the splits and dividends of what was held on each ex-date.

    Before the open of that day: the price already reflects them then. A
    dividend is credited on its ex-date rather than its payment date, so the
    account's value does not dip in between. ``again`` asks once more after
    the day was done, a week back, for one published late."""
    today = today or datetime.now(NEW_YORK).date()
    account_id = str(account["account_id"])
    done = date.fromisoformat(account["state"].get("actions_through") or account["opened_on"].isoformat())
    if done >= today and not again:
        return
    start = max(account["opened_on"], min(done, today - timedelta(days=7))) + timedelta(days=1)
    rows = await db.entries(account_id)
    symbols = {r["symbol"] for r in rows if r["symbol"]} | {(o["order_json"].get("instrument") or {}).get("symbol") for o in await db.open_orders(account_id)} - {None}
    notices = list(account["state"].get("notices") or [])
    if symbols and start <= today:
        found = await alpaca.corporate_actions(sorted(symbols), start=start.isoformat(), end=today.isoformat())
        events = sorted(((a["ex_date"], kind, a) for kind in _HANDLED for a in found.get(kind, [])), key=lambda e: (e[0], e[1] == "cash_dividends"))
        for ex_date, kind, a in events:
            day = date.fromisoformat(ex_date)
            async with db.locked(account_id) as cur:
                held = Book.of(await db.entries(account_id, before=day, cur=cur)).holdings.get(a["symbol"])
                entry = entry_for(kind, a, held.qty) if held else None
                if entry:
                    await db.add_entries(account_id, [{**entry, "day": day, "at": datetime.combine(day, time(), NEW_YORK), "symbol": a["symbol"], "key": f"{kind}:{a['symbol']}:{ex_date}"}], cur)
            if kind != "cash_dividends":
                for o in await db.open_orders(account_id):
                    if o["order_json"]["instrument"]["symbol"] == a["symbol"] and o["executed_at"].astimezone(NEW_YORK).date() < day:
                        await db.end_order(str(o["attempt_id"]), "cancelled", why=f"{a['symbol']} split its shares on {ex_date}; size the order again")
        for kind in sorted(set(found) - set(_HANDLED)):
            for a in found[kind]:
                name = a.get("symbol") or a.get("old_symbol") or a.get("acquiree_symbol") or a.get("source_symbol")
                notice = {"symbol": name, "kind": kind, "day": a.get("ex_date") or a.get("effective_date") or a.get("process_date")}
                if notice not in notices:
                    notices.append(notice)
    account["state"]["actions_through"] = today.isoformat()
    await db.change(account_id, state={"actions_through": today.isoformat(), "notices": notices[-20:]})


def entry_for(kind: str, action: Mapping[str, Any], held: Decimal) -> dict[str, Any] | None:
    """What a split or dividend does to ``held`` shares, as a ledger entry."""
    if kind == "cash_dividends":
        rate = Decimal(str(action["rate"]))
        return {"kind": "dividend", "cash": money(held * rate), "price": rate, "detail": {"payable": action.get("payable_date")}}
    if kind == "stock_dividends":
        more = held * Decimal(str(action["rate"]))
    else:
        more = held * Decimal(str(action["new_rate"])) / Decimal(str(action["old_rate"])) - held
    return {"kind": "split", "qty": more.quantize(Decimal("0.000001")), "detail": {k: action[k] for k in ("new_rate", "old_rate", "rate") if k in action}}


async def close_days(account: Mapping[str, Any], now: datetime | None = None) -> int:
    """Write the row of every session that has closed since the last one.

    Worked out from the ledger and that day's closes, so days the server was
    off are filled in the same as any other. How many were written."""
    now = now or datetime.now(UTC)
    account_id = str(account["account_id"])
    history = await db.daily(account_id)
    first = history[-1]["day"] + timedelta(days=1) if history else account["opened_on"]
    today = now.astimezone(NEW_YORK).date()
    if first > today:
        return 0
    closed = [d for d, _, closes in await sessions(first, today) if closes + SETTLED_AFTER <= now]
    if not closed:
        return 0
    await apply_actions(account, today, again=True)
    rows = await db.entries(account_id)
    bench = account["benchmark"]
    symbols = sorted({r["symbol"] for r in rows if r["symbol"]} | {bench})
    bars, actions = await asyncio.gather(
        alpaca.bars(symbols, start=closed[0].isoformat(), end=closed[-1].isoformat(), timeframe="1Day", feed="sip"),
        alpaca.corporate_actions([bench], start=closed[0].isoformat(), end=closed[-1].isoformat()),
    )
    printed = {(s, alpaca.at(b["t"]).astimezone(NEW_YORK).date()): Decimal(str(b["c"])) for s, found in bars.items() for b in found}
    paid = {date.fromisoformat(a["ex_date"]): Decimal(str(a["rate"])) for a in actions.get("cash_dividends", [])}
    worth, before = (Decimal(str(history[-1]["benchmark"])), Decimal(str(history[-1]["benchmark_close"]))) if history else (Decimal(str(account["opening_cash"])), Decimal(str(account["benchmark_open"])))
    last = {s: Decimal(str(p)) for s, p in (history[-1]["detail"].get("closes") or {}).items()} if history else {}
    for day in closed:
        close = printed.get((bench, day))
        if close is None:
            raise SourceError("upstream_error", f"no close for {bench} on {day}")
        # The benchmark's dividends are reinvested: the account keeps its own too.
        ex = [d for d in paid if (history[-1]["day"] if history else account["opened_on"]) < d <= day]
        worth *= (close + sum((paid.pop(d) for d in ex), Decimal(0))) / before
        before = close
        book = Book.of(r for r in rows if r["day"] <= day)
        last |= {s: printed[(s, day)] for s in book.holdings if (s, day) in printed}
        await db.write_day(account_id, {
            "day": day, "equity": money(book.value(last)), "cash": money(book.cash), "benchmark": money(worth), "benchmark_close": close,
            "detail": {"closes": {s: f"{last[s]:f}" for s in book.holdings if s in last}},
        })
        history = [*history, {"day": day}]
    return len(closed)
