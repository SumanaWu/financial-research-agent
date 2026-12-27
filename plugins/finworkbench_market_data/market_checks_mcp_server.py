#!/usr/bin/env python3
"""Market checks MCP server: live US quotes, and three checks the server works
out (``src/server/services/open_data/checks.py``) so that no agent has to
write them again.

Tools:
- get_quotes: US quotes with the time of each print
- verify_news: who stands behind a piece of news
- event_study: what followed the like of an event before
- portfolio_risk: concentration, volatility, beta, falls
"""

# NOTE: Tool docstrings in this file are hand-tuned agent prompt surface (parsed
# into agent prompts and generated sandbox wrappers) and are content-pinned by
# tests/unit/mcp_servers/test_agent_contract.py. Read mcp_servers/AGENT_CONTRACT.md
# before editing; intentional changes must regenerate agent_docstring_lock.json.

from __future__ import annotations

try:
    from _bootstrap import MCPServer  # script launch: mcp_servers/ is sys.path[0]
except ModuleNotFoundError:  # imported as a package module (tests)
    from mcp_servers._bootstrap import MCPServer

from typing import Dict, List, Optional

from mcp_servers._gateway import call
from mcp_servers._schemas import BOOL, OBJECT, RECORDS, STR, STR_LIST, described, envelope_schema, output_model

mcp = MCPServer("MarketChecksMCP")

NUMBER = {"type": "number"}
_BENCH = described(STR, "What it is compared with.")

_OUT_GET_QUOTES = output_model("GetQuotesOut", envelope_schema(RECORDS, echo={"missing": described(STR_LIST, "Symbols without a quote; omitted when none.")}))


@mcp.tool()
def get_quotes(symbols: List[str]) -> _OUT_GET_QUOTES:
    """Latest US stock and ETF prices, with when and where each printed.

    Args:
        symbols: 1 to 100 US tickers; pass them all at once.

    Returns:
        dict: {count, data, source, missing}. data: list of {symbol, currency, price,
        as_of (UTC), age_seconds, venue, session, open, high, low, volume,
        previous_close, change_percent}. price may be from extended hours; as_of
        says. On error: {error, detail}.
    """
    return call("quotes", symbols=symbols)


_OUT_VERIFY_NEWS = output_model(
    "VerifyNewsOut",
    envelope_schema(RECORDS, echo={"claim": STR, "since": STR, "filings": described(RECORDS, "SEC filings of the symbols since then."), "not_searched": described(STR_LIST, "Places that did not answer.")}),
)


@mcp.tool()
def verify_news(claim: str, symbols: Optional[List[str]] = None, since: Optional[str] = None) -> _OUT_VERIFY_NEWS:
    """Who stands behind a piece of news: searches the web, a newswire and SEC
    filings, and merges reprints. Use before treating a report as a fact.

    Args:
        claim: The news in one plain sentence, in the language its sources write in.
        symbols: Up to 5 tickers it is about.
        since: YYYY-MM-DD; default 14 days ago.

    Returns:
        dict: {claim, since, count, data, filings, not_searched, source}. data: one
        row per story, {title, url, published_at, summary, kind, publisher, also,
        said_of_claim}. kind is official (a regulator), issuer (the company), press,
        reprint or post; also lists publishers that carried the same story;
        said_of_claim is the share of the claim's words on the page, not agreement:
        read the page. Confirmed takes an official or issuer page, or two press
        stories; no rows means no page carries it. On error: {error, detail}.
    """
    return call("verify_news", claim=claim, symbols=symbols, since=since)


_OUT_EVENT_STUDY = output_model(
    "EventStudyOut",
    envelope_schema(
        RECORDS, frame=("symbol",),
        echo={"event": STR, "benchmark": _BENCH, "since": STR, "summary": described(OBJECT, "Horizon to the spread of returns above the benchmark."),
              "few_cases": described(BOOL, "Present when there are fewer than 10: too few to lean on.")},
    ),
)


@mcp.tool()
def event_study(
    symbol: str, event: str, move: Optional[float] = None, dates: Optional[List[str]] = None, horizons: Optional[List[int]] = None, years: int = 10
) -> _OUT_EVENT_STUDY:
    """What a stock did after the like of an event before, against SPY. A base
    rate to start a judgment from, not a forecast.

    Args:
        symbol: One ticker.
        event: drop, gain, earnings or dates.
        move: For drop and gain: the least one-day move, a fraction, 0.07.
        dates: For dates: YYYY-MM-DD.
        horizons: Trading days after it; default [1, 5, 20, 60].
        years: How far back, 1 to 20.

    Returns:
        dict: {symbol, event, benchmark, since, summary, few_cases, count, data,
        source}. summary: per horizon "20d": {cases, median_excess, beat_benchmark,
        worst, best}. data: per event, ascending: {date, move, benchmark_move,
        return_20d, excess_20d, ...}. Returns are fractions from that day's close,
        dividends left out. On error: {error, detail}.
    """
    return call("event_study", symbol=symbol, event=event, move=move, dates=dates, horizons=horizons, years=years)


_OUT_PORTFOLIO_RISK = output_model(
    "PortfolioRiskOut",
    envelope_schema(
        RECORDS,
        echo={"benchmark": _BENCH, "from": STR, "to": STR, "days": NUMBER, "volatility": NUMBER, "benchmark_volatility": NUMBER, "beta": NUMBER,
              "max_drawdown": NUMBER, "benchmark_max_drawdown": NUMBER, "worst_day": NUMBER, "worst_20_days": NUMBER, "total": NUMBER, "cash_weight": NUMBER,
              "largest": NUMBER, "largest_five": NUMBER, "equal_bets": described(NUMBER, "How many equal positions would be as spread out."),
              "sectors": OBJECT, "most_alike": RECORDS, "if_market_falls": described(OBJECT, "By beta alone; single-stock news comes on top."),
              "not_measured": described(STR_LIST, "Holdings with less than a year of prices, left out of the risk figures.")},
    ),
)


@mcp.tool()
def portfolio_risk(holdings: List[Dict], cash: float = 0) -> _OUT_PORTFOLIO_RISK:
    """Risk of a portfolio as it stands: concentration, sectors, volatility,
    beta, past falls and each holding's share of the risk.

    Args:
        holdings: 1 to 50 of {"symbol": "AAPL", "value": 12000}, values in one currency.
        cash: In the same currency.

    Returns:
        dict: {count, data, benchmark, from, to, days, volatility, beta, max_drawdown,
        worst_day, worst_20_days, total, cash_weight, largest, largest_five,
        equal_bets, sectors, most_alike, if_market_falls, not_measured, source}. data:
        per holding, largest first: {symbol, weight, volatility, beta, share_of_risk,
        sector}. All shares and returns are fractions; the past figures hold today's
        weights over up to three years. On error: {error, detail}.
    """
    return call("portfolio_risk", holdings=holdings, cash=cash)


if __name__ == "__main__":
    mcp.run(transport="stdio")
