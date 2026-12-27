"""US stock data from Alpaca's free plan. Read only: this module knows the
data hosts and two read endpoints of the paper account, and no order endpoint.

Two feeds are free. IEX is live but one exchange with a few percent of the
volume; the consolidated tape (SIP) is complete but 15 minutes late. A quote
takes its price from whichever printed last and everything else, the day's
range, volume and the official closes, from the tape."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any

from src.server.services.open_data.source import Source, SourceError, remembered

SOURCE = Source("Alpaca", interval_s=0.05, hosts=frozenset({"data.alpaca.markets", "paper-api.alpaca.markets"}))
_DATA = "https://data.alpaca.markets"
_MARKET = "https://paper-api.alpaca.markets/v2"
MAX_SYMBOLS = 100
#: How far behind the free plan's consolidated tape is.
TAPE_DELAY_S = 15 * 60


def configured() -> bool:
    return bool(os.getenv("ALPACA_API_KEY_ID") and os.getenv("ALPACA_API_SECRET_KEY"))


async def _get(url: str, **params: Any) -> Any:
    if not configured():
        raise SourceError("client_unavailable", "Alpaca's keys are not set on the server")
    headers = {"APCA-API-KEY-ID": os.environ["ALPACA_API_KEY_ID"], "APCA-API-SECRET-KEY": os.environ["ALPACA_API_SECRET_KEY"]}
    return await SOURCE.json(url, params={k: v for k, v in params.items() if v is not None}, headers=headers)


def spelled(symbol: str) -> str:
    """``BRK-B`` and ``BRK.B`` are ``BRK.B`` here."""
    return symbol.strip().upper().removesuffix(".US").replace("-", ".")


def is_us_symbol(symbol: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", spelled(symbol)))


def at(stamp: str) -> datetime:
    """Alpaca writes nanoseconds, which ``fromisoformat`` cuts itself."""
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


async def snapshots(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Spelled symbol -> {price, as_of, venue, open, high, low, volume, close,
    session, previous_close}; one without a trade is left out."""
    asked = ",".join(dict.fromkeys(spelled(s) for s in symbols))
    live, tape = await asyncio.gather(*(_get(f"{_DATA}/v2/stocks/snapshots", symbols=asked, feed=feed) for feed in ("iex", "delayed_sip")))
    out = {}
    for symbol, full in tape.items():
        if not full or not full.get("latestTrade") or not full.get("dailyBar"):
            continue
        trades = [(full["latestTrade"], "consolidated tape, 15 min late")]
        if (live.get(symbol) or {}).get("latestTrade"):
            trades.append((live[symbol]["latestTrade"], "IEX, live"))
        trade, venue = max(trades, key=lambda t: at(t[0]["t"]))
        today, before = full["dailyBar"], full.get("prevDailyBar") or {}
        session = at(today["t"]).date().isoformat()
        newer = (live.get(symbol) or {}).get("dailyBar") or {}
        if newer and at(newer["t"]).date().isoformat() > session:
            # The first minutes of a day, which the tape does not have yet.
            before, today, session = today, newer, at(newer["t"]).date().isoformat()
        out[symbol] = {
            "price": trade["p"], "as_of": trade["t"], "venue": venue, "open": today["o"], "high": max(today["h"], newer.get("h") or 0) if newer else today["h"],
            "low": min(today["l"], newer["l"]) if newer and newer.get("l") else today["l"], "volume": today["v"], "close": today["c"], "session": session,
            "previous_close": before.get("c"),
        }
    return out


async def bars(symbols: list[str], *, start: str, end: str | None = None, timeframe: str = "1Min", feed: str = "iex", limit: int = 10_000) -> dict[str, list[dict[str, Any]]]:
    """Bars as printed, not adjusted, oldest first."""
    out: dict[str, list[dict[str, Any]]] = {}
    token = None
    while True:
        page = await _get(
            f"{_DATA}/v2/stocks/bars", symbols=",".join(dict.fromkeys(spelled(s) for s in symbols)), timeframe=timeframe, start=start, end=end,
            adjustment="raw", feed=feed, limit=limit, page_token=token,
        )
        for symbol, rows in (page.get("bars") or {}).items():
            out.setdefault(symbol, []).extend(rows)
        token = page.get("next_page_token")
        if not token:
            return out


async def corporate_actions(symbols: list[str], *, start: str, end: str) -> dict[str, list[dict[str, Any]]]:
    """Splits, dividends and the like that take effect in the window, by kind.

    Alpaca selects by the day it processes one, for a dividend its payment
    day, weeks after the shares trade without it."""
    out: dict[str, list[dict[str, Any]]] = {}
    token, until = None, (date.fromisoformat(end) + timedelta(days=120)).isoformat()
    while True:
        page = await _get(f"{_DATA}/v1/corporate-actions", symbols=",".join(spelled(s) for s in symbols), start=start, end=until, limit=1000, page_token=token)
        for kind, rows in (page.get("corporate_actions") or {}).items():
            out.setdefault(kind, []).extend(r for r in rows if start <= (r.get("ex_date") or r.get("effective_date") or r["process_date"]) <= end)
        token = page.get("next_page_token")
        if not token:
            return {kind: rows for kind, rows in out.items() if rows}


async def news(symbols: list[str], *, start: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    page = await _get(f"{_DATA}/v1beta1/news", symbols=",".join(spelled(s) for s in symbols) or None, start=start, limit=min(limit, 50), sort="desc")
    return [
        {"title": n["headline"], "summary": n.get("summary") or "", "published_at": n["created_at"], "publisher": n.get("source") or "", "url": n.get("url") or "", "symbols": n.get("symbols") or []}
        for n in page.get("news") or []
    ]


async def sessions(start: str, end: str) -> list[dict[str, Any]]:
    """Trading days with their opening and closing time in New York."""

    async def make() -> list[dict[str, Any]]:
        return [{"date": d["date"], "open": d["open"], "close": d["close"]} for d in await _get(f"{_MARKET}/calendar", start=start, end=end)]

    return await remembered("alpaca", f"sessions:{start}:{end}", 12 * 3600, make)


async def quotes(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbols = args.get("symbols")
    symbols = [symbols] if isinstance(symbols, str) else symbols
    if not isinstance(symbols, list) or not 1 <= len(symbols) <= MAX_SYMBOLS:
        raise SourceError("invalid_argument", f"symbols must be a list of 1 to {MAX_SYMBOLS} US tickers")
    asked = [str(s) for s in symbols if is_us_symbol(str(s))]
    held = await snapshots(asked) if asked else {}
    now = datetime.now(UTC)
    rows = []
    for symbol in dict.fromkeys(asked):
        found = held.get(spelled(symbol))
        if not found:
            continue
        before = found["previous_close"]
        rows.append({
            "symbol": symbol.strip().upper(), "currency": "USD", **{k: found[k] for k in ("price", "as_of", "venue", "session", "open", "high", "low", "volume", "previous_close")},
            "change_percent": round((found["price"] / before - 1) * 100, 4) if before else None, "age_seconds": int((now - at(found["as_of"])).total_seconds()),
        })
    missing = [str(s) for s in symbols if str(s).strip().upper() not in {r["symbol"] for r in rows}]
    if not rows:
        raise SourceError("not_found", f"no US quote for {', '.join(missing[:10])}")
    return {"data": rows, **({"missing": missing} if missing else {})}
