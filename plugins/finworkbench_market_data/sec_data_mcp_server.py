#!/usr/bin/env python3
"""SEC data MCP server: company figures, filings and insiders from EDGAR.

The FinWorkbench server reads EDGAR (``src/server/services/open_data/sec.py``)
and these tools ask it (``mcp_servers/_gateway.py``), so neither the identity
SEC requires nor EDGAR's own formats reach the computer.

Tools:
- get_financials: statements of up to 20 companies in one call
- get_segments: figures by segment, geography and product
- get_company_events: filings and 8-K events since a date
- get_filing_text: a filing's text, or its passages on a question
- get_insider_trades: Form 4 transactions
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

from typing import List, Optional

from mcp_servers._gateway import call
from mcp_servers._schemas import OBJECT, RECORDS, STR, STR_LIST, TRUNCATED, described, envelope_schema, output_model

mcp = MCPServer("SecDataMCP")

_FAILED = described(OBJECT, "Symbol to the reason it gave nothing; omitted when all answered.")
_URL = described(STR, "The filing's official address, to cite.")

_OUT_GET_FINANCIALS = output_model(
    "GetFinancialsOut",
    envelope_schema(RECORDS, echo={"period": STR, "not_tagged": described(OBJECT, "Symbol to the main metrics it does not tag."), "not_checked": described(STR_LIST, "Symbols whose quarters were not all held against the filed statements."), "failed": _FAILED}),
)


@mcp.tool()
def get_financials(symbols: List[str], period: str = "annual", count: int = 4) -> _OUT_GET_FINANCIALS:
    """Income, cash flow and balance sheet figures with ratios, as filed with
    the SEC. First choice for US-listed companies: pass all of them at once.

    Args:
        symbols: 1 to 20 tickers, ["AAPL", "MSFT"].
        period: annual or quarter.
        count: Newest periods of each, 1 to 10.

    Returns:
        dict: {count, data, source, not_tagged, not_checked, failed}. data: one flat dict per
        company and period, ascending: {symbol, period_end, fiscal_label "FY2026",
        currency, revenue, gross_profit, operating_income, net_income,
        operating_cashflow, capex, free_cashflow, assets, equity, debt_total,
        cash_total, buybacks, dividends, sbc, gross_margin, operating_margin,
        fcf_margin, revenue_growth, source_url, tags}. Units of `currency`; ratios
        are fractions; a figure not tagged is absent. On error: {error, detail}.
    """
    return call("sec_financials", symbols=symbols, period=period, count=count)


_OUT_GET_SEGMENTS = output_model(
    "GetSegmentsOut",
    envelope_schema(RECORDS, frame=("symbol",), echo={"form": STR, "filed": STR, "source_url": _URL}),
)


@mcp.tool()
def get_segments(symbol: str, period: str = "annual", count: int = 3) -> _OUT_GET_SEGMENTS:
    """Revenue, profit and other figures by segment, geography and product, from
    the company's latest report. SEC filers only.

    Args:
        symbol: One ticker.
        period: annual or quarter.
        count: Periods, 1 to 3; one report holds no more.

    Returns:
        dict: {symbol, form, filed, source_url, count, data, source}. data: list of
        {axis, member, metric, tag, period_start, period_end, value, unit}. axis is
        total, segment, geography, product, or two joined as "segment / subsegment"
        with member "Brand / Greater China". metric is revenue, operating_income,
        gross_profit, ..., else the company's own tag. "total" rows are the company's,
        to check sums against. On error: {error, detail}.
    """
    return call("sec_segments", symbol=symbol, period=period, count=count)


_OUT_GET_COMPANY_EVENTS = output_model(
    "GetCompanyEventsOut",
    envelope_schema(RECORDS, echo={"since": STR, "failed": _FAILED, "truncated": TRUNCATED}),
)


@mcp.tool()
def get_company_events(symbols: List[str], since: Optional[str] = None, kinds: Optional[List[str]] = None) -> _OUT_GET_COMPANY_EVENTS:
    """What companies filed with the SEC since a date: 8-K events, reports, large
    holders, offerings, mergers. Use for "what happened" and to date an event.

    Args:
        symbols: 1 to 20 tickers.
        since: YYYY-MM-DD; default 90 days ago.
        kinds: From event, report, holder, offering, merger, proxy, insider;
            default all but proxy and insider.

    Returns:
        dict: {since, count, data, source, failed}. data: list of {symbol, filed,
        accepted_at, kind, form, items, period_end, accession, url}, ascending;
        items name the 8-K subject ("2.02 Results of operations"); accepted_at is
        when it became public, UTC. On error: {error, detail}.
    """
    return call("sec_events", symbols=symbols, since=since, kinds=kinds)


_OUT_GET_FILING_TEXT = output_model(
    "GetFilingTextOut",
    envelope_schema(RECORDS, frame=("symbol",), echo={"form": STR, "filed": STR, "period_end": STR, "accession": STR, "source_url": _URL}),
)


@mcp.tool()
def get_filing_text(symbol: str, form: str = "10-K", query: Optional[str] = None, accession: Optional[str] = None, statement: Optional[str] = None) -> _OUT_GET_FILING_TEXT:
    """A company's SEC filing: passages on a question, one financial statement
    or all of its text. For what management said, why figures moved, and lines
    get_financials lacks (not_tagged).

    Args:
        symbol: One ticker.
        form: The newest 10-K, 10-Q, 8-K (with attached releases), 20-F, DEF 14A.
        query: Words to find, in the filing's language. Without it or statement,
            the whole text, 300,000 characters or more: do not print it.
        accession: A particular filing, of any year, from get_company_events
            or a get_financials row.
        statement: income, balance or cash_flow: every line as filed.

    Returns:
        dict: {symbol, form, filed, period_end, accession, source_url, count, data,
        source}. data: list of {at, text} in reading order, up to 8 passages, or one
        item with everything. A table row is one line, cells separated by " | ".
        On error: {error, detail}.
    """
    return call("sec_filing_text", symbol=symbol, form=form, query=query, accession=accession, statement=statement)


_OUT_GET_INSIDER_TRADES = output_model(
    "GetInsiderTradesOut",
    envelope_schema(RECORDS, frame=("symbol", "currency"), echo={"since": STR, "truncated": TRUNCATED}),
)


@mcp.tool()
def get_insider_trades(symbol: str, days: int = 90) -> _OUT_GET_INSIDER_TRADES:
    """Share transactions by a company's directors, officers and 10% owners, from
    SEC Form 4. Only codes P and S are choices to trade on the market.

    Args:
        symbol: One ticker.
        days: How far back, 1 to 365.

    Returns:
        dict: {symbol, currency, since, count, data, source}. data: list of {date,
        owner, title, code, what, acquired, shares, price, value, shares_after,
        planned_10b5_1, filed, url}, ascending. planned_10b5_1 is a sale scheduled
        in advance, which says little. On error: {error, detail}.
    """
    return call("sec_insiders", symbol=symbol, days=days)


if __name__ == "__main__":
    mcp.run(transport="stdio")
