"""``decision_brief``: what a decision starts from, with what is missing named."""

from __future__ import annotations

import pytest

from src.server.services.open_data import alpaca, brief, checks, sec
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account import view


def quarter(end, label, revenue, income):
    return {"period_end": end, "fiscal_label": label, "revenue": revenue, "net_income": income, "currency": "USD", "source_url": f"https://sec.gov/{end}"}


ROWS = [
    quarter("2025-09-26", "2025 Q3", 12.5e9, 3.7e9), quarter("2025-12-31", "2025 Q4", 12.0e9, 2.5e9), quarter("2026-03-27", "2026 Q1", 12.2e9, 3.3e9),
    quarter("2026-06-26", "2026 Q2", 13.0e9, 3.9e9), quarter("2026-09-25", "2026 Q3", 13.0e9, 4.0e9),
]


@pytest.fixture
def sources(monkeypatch):
    async def quotes(args, _):
        return {"data": [{"symbol": s, "price": 94.0, "as_of": "2026-12-24T18:00:00Z", "venue": "iex", "change_percent": 0.5} for s in args["symbols"]]}

    async def rows(value):
        return value

    async def gone(*_):
        raise SourceError("not_found", "SEC EDGAR answered HTTP 404")

    monkeypatch.setattr(alpaca, "quotes", quotes)
    monkeypatch.setattr(sec, "financials", lambda *_: rows({"data": ROWS}))
    monkeypatch.setattr(sec, "events", lambda *_: rows({"data": [{"filed": "2026-10-22", "form": "10-Q", "kind": "report", "url": "https://sec.gov/q", "items": []}]}))
    monkeypatch.setattr(checks, "portfolio_risk", gone)
    monkeypatch.setattr(checks, "event_study", gone)
    monkeypatch.setattr(view, "snapshot", lambda _: rows(None))
    return monkeypatch


@pytest.mark.asyncio
async def test_figures_come_as_facts_with_their_period_unit_and_source(sources) -> None:
    out = await brief.decision_brief({"symbol": "ko"}, "u")
    texts = [f["text"] for f in out["data"]]
    assert "KO 2026 Q3（截至 2026-09-25）营收 130.00 亿美元，上年同期 125.00 亿美元，同比 +4.0%" in texts
    # The last four quarters, not five.
    assert any("最近四个季度" in t and "合计营收 502.00 亿美元" in t for t in texts)
    assert all(f["sources"] and f["sources"][0] for f in out["data"])
    assert out["held"] is None and out["account"] is None
    # The next report is due about a quarter after the last one.
    assert out["review_on"] >= "2027-01-28" and len(out["gaps"]) == 3


@pytest.mark.asyncio
async def test_a_fund_without_statements_is_a_gap_and_no_quote_is_the_end(sources) -> None:
    async def gone(*_):
        raise SourceError("not_found", "SEC EDGAR answered HTTP 404")

    sources.setattr(sec, "financials", gone)
    out = await brief.decision_brief({"symbol": "SPY"}, "u")
    assert any("基金" in g for g in out["gaps"]) and not any("404" in g for g in out["gaps"])
    sources.setattr(alpaca, "quotes", gone)
    with pytest.raises(SourceError):
        await brief.decision_brief({"symbol": "KO"}, "u")
