"""Point-in-time valuation: market prices on the research dates and the multiples they imply.

Prices come from Yahoo's chart API, split-adjusted; the split events it returns
are undone so each price is what the stock traded at on that day, in the same
share terms as the share count the company reported then. Share counts are the
cover-page ``dei:EntityCommonStockSharesOutstanding`` of filings accepted before
the research cutoff. Nothing after the as-of date is read.
"""

import json
import math
from datetime import UTC, date, datetime, timedelta
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?period1={start}&period2={end}&interval=1d&events=split"
# A generic client name: the user's SEC identity is for SEC only.
USER_AGENT = "Mozilla/5.0 (compatible; company-research)"
SHARE_TAG = "EntityCommonStockSharesOutstanding"
NY = ZoneInfo("America/New_York")


def _epoch(day):
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def fetch_chart(ticker, start, end, *, opener=urlopen):
    """Daily closes and split events for ``ticker`` from ``start`` to ``end`` (inclusive)."""
    url = CHART_URL.format(ticker=ticker, start=_epoch(start), end=_epoch(end + timedelta(days=1)))
    with opener(Request(url, headers={"User-Agent": USER_AGENT}), timeout=30) as response:
        data = json.loads(response.read())
    result = (data.get("chart") or {}).get("result") or []
    if not result:
        error = (data.get("chart") or {}).get("error") or {}
        raise ValueError(error.get("description") or "No price data")
    return url, result[0]


def daily_closes(chart):
    """[(date, split-adjusted close)] in New York trading dates, gaps dropped."""
    stamps = chart.get("timestamp") or []
    closes = ((chart.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    rows = []
    for stamp, close in zip(stamps, closes):
        if isinstance(close, (int, float)) and math.isfinite(close) and close > 0:
            rows.append((datetime.fromtimestamp(stamp, NY).date(), float(close)))
    return rows


def split_events(chart):
    """[(date, ratio)] of splits, ratio = new shares per old share."""
    events = []
    for event in ((chart.get("events") or {}).get("splits") or {}).values():
        numerator, denominator = event.get("numerator"), event.get("denominator")
        if numerator and denominator:
            events.append((datetime.fromtimestamp(event["date"], NY).date(), numerator / denominator))
    return sorted(events)


def split_factor(splits, after, through):
    """Product of split ratios effective in (after, through]."""
    factor = 1.0
    for day, ratio in splits:
        if after < day <= through:
            factor *= ratio
    return factor


def price_on(closes, splits, day, *, chart_end):
    """The unadjusted close on the last trading day on or before ``day``."""
    eligible = [(d, c) for d, c in closes if d <= day]
    if not eligible:
        return None
    traded, close = eligible[-1]
    if (day - traded).days > 7:
        return None
    # Yahoo adjusts every close for splits up to the chart's end; undo those after the trade date.
    return traded, round(close * split_factor(splits, traded, chart_end), 4)


def month_ends(closes, splits, through):
    """[[date, close]] of each month's last trading day up to ``through``, in the
    share terms of that day: one line a split does not break."""
    kept = {}
    for day, close in closes:
        if day <= through:
            kept[(day.year, day.month)] = (day, close)
    later = split_factor(splits, through, closes[-1][0]) if closes else 1
    return [[day.isoformat(), round(close * later, 2)] for day, close in kept.values()]


def share_counts(companyfacts, filings, cutoff_at):
    """Cover-page share counts from filings accepted before the cutoff."""
    eligible = {}
    for filing in filings:
        accepted = filing.get("acceptanceDateTime")
        if not accepted or filing.get("form") not in ("10-K", "10-K/A", "10-Q", "10-Q/A"):
            continue
        stamp = datetime.fromisoformat(accepted.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=NY)
        if stamp <= cutoff_at:
            eligible[filing["accessionNumber"]] = filing
    records = (
        (companyfacts.get("facts") or {}).get("dei", {}).get(SHARE_TAG, {}).get("units", {}).get("shares", [])
    )
    counts = {}
    for fact in records:
        if fact.get("accn") in eligible and isinstance(fact.get("val"), (int, float)) and fact["val"] > 0:
            key = (fact["end"], fact["accn"])
            # A company with several share classes reports one fact per class: add them.
            counts[key] = counts.get(key, 0) + fact["val"]
    return sorted(
        ({"date": end, "shares": value, "accession": accn} for (end, accn), value in counts.items()),
        key=lambda c: (c["date"], c["accession"]),
    )


def shares_near(counts, period_end, *, window=150):
    """The count the period's own annual report gave: first cover date on or after the period end."""
    after = [c for c in counts if 0 <= (date.fromisoformat(c["date"]) - period_end).days <= window]
    if after:
        return after[0]
    before = [c for c in counts if 0 < (period_end - date.fromisoformat(c["date"])).days <= window]
    return before[-1] if before else None


def build_valuation(*, ticker, chart, chart_url, metrics, observations, counts, as_of, cutoff_day):
    """valuation.json: one row per fiscal year in metrics plus the as-of date."""
    closes, splits = daily_closes(chart), split_events(chart)
    chart_end = closes[-1][0] if closes else as_of
    prices, rows = {}, []

    def price(day):
        found = price_on(closes, splits, min(day, as_of), chart_end=chart_end)
        if not found:
            return None
        traded, value = found
        entry = prices.setdefault(traded.isoformat(), {
            "id": f"price:{ticker}:{traded.isoformat()}",
            "date": traded.isoformat(),
            "close": value,
            "source": "Yahoo Finance daily close, split events undone",
            "url": chart_url,
        })
        return entry

    def cite(metric_names, end):
        return [o["source_id"] for o in observations if o["end"] == end and o["metric"] in metric_names]

    def row(row_id, label, day, shares, period_row):
        quote = price(day)
        if not quote or not shares:
            return None
        count = shares["shares"]
        # Shares are reported on the cover date; restate them in the share terms of the price date.
        cover = date.fromisoformat(shares["date"])
        traded = date.fromisoformat(quote["date"])
        if cover > traded:
            count = count / split_factor(splits, traded, cover)
        elif traded > cover:
            count = count * split_factor(splits, cover, traded)
        market_cap = quote["close"] * count
        revenue = period_row.get("revenue")
        income = period_row.get("net_income")
        fcf = period_row.get("free_cashflow")
        net_debt = period_row.get("net_debt")
        ebitda = period_row.get("ebitda")
        ev = market_cap + net_debt if net_debt is not None else None
        end = period_row["period"]
        return {
            "id": row_id,
            "label": label,
            "basis_period": end,
            "price_date": quote["date"],
            "price": quote["close"],
            "shares": round(count),
            "shares_date": shares["date"],
            "market_cap": round(market_cap),
            "pe": round(market_cap / income, 2) if income and income > 0 else None,
            "ps": round(market_cap / revenue, 2) if revenue and revenue > 0 else None,
            "fcf_yield": round(fcf / market_cap, 4) if fcf is not None and market_cap else None,
            "ev": round(ev) if ev is not None else None,
            "ev_ebitda": round(ev / ebitda, 2) if ev is not None and ebitda and ebitda > 0 else None,
            "sources": [quote["id"], shares["accession"], *cite(("net_income", "revenue", "operating_cashflow", "capex", "debt", "debt_current", "short_borrowings", "other_short_borrowings", "cash", "short_investments", "operating_income", "d_and_a"), end)],
        }

    for period_row in metrics:
        period_end = date.fromisoformat(period_row["period"])
        made = row(f"valuation:{period_row['period']}", f"FY {period_row['period']}", period_end,
                   shares_near(counts, period_end), period_row)
        if made:
            rows.append(made)
    if metrics:
        latest = [c for c in counts if date.fromisoformat(c["date"]) <= cutoff_day]
        made = row("valuation:as_of", f"As of {as_of.isoformat()}", as_of, latest[-1] if latest else None, metrics[-1])
        if made:
            rows.append(made)
    result = {
        "ticker": ticker,
        "as_of": as_of.isoformat(),
        "method": "Market cap = unadjusted close × cover-page shares outstanding; P/E and P/S on the fiscal year's net income and revenue; FCF yield = free cash flow / market cap; EV = market cap + total debt (long-term debt with its current portion and short-term borrowings, as tagged) − cash and short-term investments at the fiscal year end; EV/EBITDA on the fiscal year's operating income plus depreciation and amortization.",
        "rows": rows,
        "prices": sorted(prices.values(), key=lambda p: p["date"]),
        "history": month_ends(closes, splits, as_of),
        "splits": [{"date": d.isoformat(), "ratio": r} for d, r in splits],
    }
    if not rows:
        result["reason"] = "no price or share count on the research dates"
    return result
