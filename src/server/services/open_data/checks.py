"""Three things an agent used to work out by hand each time: who stands behind
a piece of news, what happened after the like of an event before, and what a
portfolio risks. The figures are the program's; the judgment is the reader's."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from ptc_agent.core import source_grade
from src.server.services.open_data import alpaca, sec
from src.server.services.open_data.source import SourceError, day, remembered

_READS = asyncio.Semaphore(8)
BENCHMARK = "SPY"
#: Fewer than this many cases say little; the answer says so.
FEW = 10
#: The share of a claim's words and figures a page must carry to be shown for it.
MENTIONS = 0.5


async def closes(symbol: str, since: date) -> dict[str, float]:
    """Date -> split-adjusted close, oldest first, from the chart's own source."""

    async def make() -> dict[str, float]:
        from src.data_client import get_market_data_provider
        from src.data_client.normalize import symbol_timezone

        provider = await get_market_data_provider()
        try:
            async with _READS:
                bars = await provider.get_daily(symbol, from_date=since.isoformat(), to_date=date.today().isoformat())
        except Exception as error:  # noqa: BLE001 - the chain names its own failures in the log
            raise SourceError("upstream_error", f"no daily prices for {symbol} ({type(error).__name__})") from None
        zone = symbol_timezone(symbol)
        found = {datetime.fromtimestamp(b["time"] / 1000, zone).date().isoformat(): float(b["close"]) for b in bars or [] if b.get("close")}
        if not found:
            raise SourceError("not_found", f"no daily prices for {symbol}")
        return dict(sorted(found.items()))

    return await remembered("closes", f"{symbol}:{since.isoformat()}", 3600, make)


def _symbol(value: Any) -> str:
    symbol = str(value or "").strip().upper()
    if not re.fullmatch(r"[\^A-Z0-9][A-Z0-9.\-=]{0,14}", symbol):
        raise SourceError("invalid_argument", f"{value!r} is not a ticker")
    return symbol


# --- news --------------------------------------------------------------------


def _same_story(a: str, b: str) -> bool:
    a, b = (re.sub(r"\W+", " ", x.casefold()).strip() for x in (a, b))
    return bool(a and b) and (a in b or b in a or SequenceMatcher(None, a, b).ratio() > 0.75)


def _terms(text: str) -> set[str]:
    """What a page on the same news would also say: its longer words, its
    figures, and pairs of Chinese or Japanese characters."""
    text = text.casefold()
    words = {w[:6] for w in re.findall(r"[a-zà-ÿ]{4,}", text)} | set(re.findall(r"\d[\d,.]*\d|\d", text))
    return words | {run[i:i + 2] for run in re.findall(r"[\u3040-\u9fff]{2,}", text) for i in range(len(run) - 1)}


async def _searched(query: str) -> list[dict[str, Any]]:
    from src.tools.web.providers.deepseek import DeepSeekAPI

    try:
        results, _ = await DeepSeekAPI().search(query, count=20)
    except Exception:  # noqa: BLE001 - one of three places looked in; the answer names it
        return []
    return [{"title": r.title or r.content[:100], "url": r.url.split("#")[0], "published_at": r.published_date, "summary": r.content[:400]} for r in results]


async def verify_news(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    claim = str(args.get("claim") or "").strip()
    if not 4 <= len(claim) <= 500:
        raise SourceError("invalid_argument", "claim must be the news in one sentence, 4 to 500 characters")
    symbols = [_symbol(s) for s in args.get("symbols") or []][:5]
    since = day(args.get("since"), "since") or (date.today() - timedelta(days=14)).isoformat()
    us = [s for s in symbols if alpaca.is_us_symbol(s)]

    async def wire() -> list[dict[str, Any]]:
        if not us or not alpaca.configured():
            return []
        return [
            {k: n[k] for k in ("title", "url", "published_at")} | {"summary": n["summary"][:400]}
            for n in await alpaca.news(us, start=f"{since}T00:00:00Z")
        ]

    async def filed() -> list[dict[str, Any]]:
        if not us:
            return []
        rows = (await sec.events({"symbols": us, "since": since}, user_id))["data"]
        return [{k: r[k] for k in ("symbol", "form", "items", "filed", "url") if k in r} for r in rows][-15:]

    parts = await asyncio.gather(_searched(f"{claim} after:{since}"), _searched(claim), wire(), filed(), return_exceptions=True)
    pages, seen = [], set()
    for part in parts[:3]:
        for page in part if isinstance(part, list) else []:
            if page["url"] and page["url"] not in seen:
                seen.add(page["url"])
                pages.append(page)
    asked = _terms(claim)
    told = {p["url"]: len(asked & _terms(f"{p['title']} {p['summary']}")) / max(1, len(asked)) for p in pages}
    pages = [p for p in pages if told[p["url"]] >= MENTIONS]
    # One line a story, under whoever stands closest to the event.
    order = [source_grade.OFFICIAL, source_grade.ISSUER, source_grade.PRESS, source_grade.REPRINT, source_grade.POST]
    stories: list[dict[str, Any]] = []
    for page in sorted(pages, key=lambda p: order.index(source_grade.kind(p["url"]))):
        row = {**page, "said_of_claim": round(told[page["url"]], 2), "kind": source_grade.kind(page["url"]), "publisher": source_grade.publisher(page["url"])}
        first = next((s for s in stories if _same_story(s["title"], page["title"])), None)
        if first is None:
            stories.append({**row, "also": []})
        elif row["publisher"] not in (first["publisher"], *first["also"]):
            first["also"].append(row["publisher"])
    filings = parts[3] if isinstance(parts[3], list) else []
    return {
        "data": sorted(stories, key=lambda s: -s["said_of_claim"])[:12], "claim": claim, "since": since, "filings": filings,
        "not_searched": [name for name, part in zip(("search", "search", "alpaca news", "sec filings"), parts) if not isinstance(part, list)],
    }


# --- what followed before ------------------------------------------------------


def after_events(prices: dict[str, float], bench: dict[str, float], events: list[str], horizons: list[int]) -> list[dict[str, Any]]:
    """Per event day (the first session on or after it): the day's own move,
    and the return over each horizon beside the benchmark's."""
    days = [d for d in prices if d in bench]
    rows, last = [], -1
    for event in sorted(set(events)):
        i = next((k for k, d in enumerate(days) if d >= event), None)
        if i is None or i == 0 or i == last:
            continue
        last = i
        base = days[i]
        row: dict[str, Any] = {"date": base, "move": round(prices[base] / prices[days[i - 1]] - 1, 4), "benchmark_move": round(bench[base] / bench[days[i - 1]] - 1, 4)}
        for h in horizons:
            if i + h < len(days):
                own, other = prices[days[i + h]] / prices[base] - 1, bench[days[i + h]] / bench[base] - 1
                row[f"return_{h}d"], row[f"excess_{h}d"] = round(own, 4), round(own - other, 4)
        rows.append(row)
    return rows


def _spread(moves: list[float]) -> dict[str, Any]:
    ordered = sorted(moves)
    return {
        "cases": len(moves), "median_excess": round(median(moves), 4), "beat_benchmark": round(sum(m > 0 for m in moves) / len(moves), 2),
        "worst": ordered[0], "best": ordered[-1],
    }


async def event_study(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbol = _symbol(args.get("symbol"))
    event = str(args.get("event") or "")
    years = int(args.get("years") or 10)
    if not 1 <= years <= 20:
        raise SourceError("invalid_argument", "years must be 1 to 20")
    horizons = sorted({int(h) for h in args.get("horizons") or [1, 5, 20, 60]})
    if not horizons or horizons[0] < 1 or horizons[-1] > 250 or len(horizons) > 6:
        raise SourceError("invalid_argument", "horizons must be up to 6 numbers of trading days, 1 to 250")
    since = date.today().replace(day=1) - timedelta(days=365 * years)
    prices, bench = await asyncio.gather(closes(symbol, since), closes(BENCHMARK, since))
    days = list(prices)
    if event in ("drop", "gain"):
        size = abs(float(args.get("move") or 0))
        if not 0.01 <= size <= 0.9:
            raise SourceError("invalid_argument", "move must be a fraction, 0.01 to 0.9, for a drop or a gain")
        sign = -1 if event == "drop" else 1
        dates = [d for before, d in zip(days, days[1:]) if sign * (prices[d] / prices[before] - 1) >= size]
    elif event == "earnings":
        rows = (await sec.events({"symbols": [symbol], "since": since.isoformat(), "kinds": ["event"]}, user_id))["data"]
        dates = [_market_day(r) for r in rows if "2.02" in str(r.get("items") or "")]
    elif event == "dates":
        dates = [d for d in (day(v, "dates") for v in args.get("dates") or []) if d]
    else:
        raise SourceError("invalid_argument", "event must be drop, gain, earnings or dates")
    rows = after_events(prices, bench, dates, horizons)
    if not rows:
        raise SourceError("not_found", f"no such event for {symbol} since {since.isoformat()}")
    summary = {f"{h}d": _spread(found) for h in horizons if (found := [r[f"excess_{h}d"] for r in rows if f"excess_{h}d" in r])}
    return {
        "data": rows, "symbol": symbol, "event": event, "benchmark": BENCHMARK, "since": days[0], "summary": summary,
        **({"few_cases": True} if len(rows) < FEW else {}),
    }


def _market_day(filing: dict[str, Any]) -> str:
    """The session a filing could first move: the next day's for one accepted
    after the close."""
    accepted = datetime.fromisoformat(filing["accepted_at"]).astimezone(ZoneInfo("America/New_York"))
    return (accepted.date() + timedelta(days=accepted.hour >= 16)).isoformat()


# --- a portfolio ---------------------------------------------------------------


def _returns(prices: dict[str, float], days: list[str]) -> np.ndarray:
    values = np.array([prices[d] for d in days])
    return values[1:] / values[:-1] - 1


def _worst_fall(path: np.ndarray) -> float:
    peak = np.maximum.accumulate(path)
    return float((path / peak - 1).min())


def risk_of(weights: dict[str, float], prices: dict[str, dict[str, float]], bench: dict[str, float]) -> dict[str, Any]:
    """Risk of today's weights held over the past common days. Cash is what
    the weights leave out."""
    days = [d for d in bench if all(d in prices[s] for s in weights)]
    if len(days) < 60:
        raise SourceError("not_found", "the holdings share fewer than 60 trading days of prices")
    names = list(weights)
    w = np.array([weights[s] for s in names])
    each, market = np.array([_returns(prices[s], days) for s in names]), _returns(bench, days)
    cov, book = np.atleast_2d(np.cov(each)), w @ each
    variance = float(w @ cov @ w)
    path = np.concatenate([[1.0], np.cumprod(1 + book)])
    betas = [float(np.cov(r, market)[0, 1] / market.var(ddof=1)) for r in each]
    corr = np.atleast_2d(np.corrcoef(each))
    pairs = sorted(((round(float(corr[i, j]), 2), names[i], names[j]) for i in range(len(names)) for j in range(i)), reverse=True)
    twenty = path[20:] / path[:-20] - 1
    return {
        "days": len(days), "from": days[0], "to": days[-1],
        "volatility": round(math.sqrt(variance * 252), 4), "benchmark_volatility": round(float(market.std(ddof=1)) * math.sqrt(252), 4),
        "beta": round(float(w @ np.array(betas)), 2), "max_drawdown": round(_worst_fall(path), 4),
        "benchmark_max_drawdown": round(_worst_fall(np.concatenate([[1.0], np.cumprod(1 + market)])), 4),
        "worst_day": round(float(book.min()), 4), "worst_20_days": round(float(twenty.min()), 4),
        "holdings": [
            {"symbol": s, "weight": round(float(w[i]), 4), "volatility": round(float(each[i].std(ddof=1)) * math.sqrt(252), 4), "beta": round(betas[i], 2),
             "share_of_risk": round(float(w[i] * (cov @ w)[i] / variance), 4) if variance else 0.0}
            for i, s in enumerate(names)
        ],
        "most_alike": [{"pair": [a, b], "correlation": c} for c, a, b in pairs[:3]],
    }


async def portfolio_risk(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    held = args.get("holdings")
    if not isinstance(held, list) or not 1 <= len(held) <= 50:
        raise SourceError("invalid_argument", "holdings must be 1 to 50 of {symbol, value}")
    values: dict[str, float] = {}
    for h in held:
        if not isinstance(h, dict) or not isinstance(h.get("value"), (int, float)) or h["value"] <= 0:
            raise SourceError("invalid_argument", "each holding needs a symbol and a value above 0, all in one currency")
        values[_symbol(h.get("symbol"))] = values.get(_symbol(h.get("symbol")), 0.0) + float(h["value"])
    cash = float(args.get("cash") or 0)
    total = sum(values.values()) + cash
    since = date.today().replace(day=1) - timedelta(days=365 * 3)
    names = [*values, BENCHMARK]
    read = await asyncio.gather(*(closes(s, since) for s in names), return_exceptions=True)
    prices = {s: r for s, r in zip(names, read) if isinstance(r, dict)}
    if BENCHMARK not in prices:
        raise SourceError("upstream_error", f"no prices for {BENCHMARK}")
    # A new listing would cut every holding's history to its own.
    short = [s for s in values if s in prices and len(prices[s]) < 250]
    measured = {s: values[s] / total for s in values if s in prices and s not in short}
    if not measured:
        raise SourceError("not_found", "none of the holdings has a year of prices")
    from src.server.services.cache.profile_cache_service import get_profiles

    risk = await asyncio.to_thread(risk_of, measured, prices, prices[BENCHMARK])
    profiles = await get_profiles(list(values))
    sectors: dict[str, float] = {}
    for symbol, value in values.items():
        sector = (profiles.found.get(symbol) or {}).get("sector") or "Unknown"
        sectors[sector] = sectors.get(sector, 0.0) + value / total
    weights = sorted((v / total for v in values.values()), reverse=True)
    rows = risk.pop("holdings")
    for row in rows:
        row["sector"] = (profiles.found.get(row["symbol"]) or {}).get("sector")
    return {
        "data": sorted(rows, key=lambda r: -r["weight"]), "benchmark": BENCHMARK, **risk,
        "total": round(total, 2), "cash_weight": round(cash / total, 4), "largest": round(weights[0], 4), "largest_five": round(sum(weights[:5]), 4),
        "equal_bets": round(1 / sum((x / sum(weights)) ** 2 for x in weights), 1),
        "sectors": {k: round(v, 4) for k, v in sorted(sectors.items(), key=lambda kv: -kv[1])},
        "if_market_falls": {f"{int(m * 100)}%": round(-m * risk["beta"], 4) for m in (0.1, 0.2, 0.35)},
        **({"not_measured": [s for s in values if s not in measured]} if len(measured) < len(values) else {}),
    }
