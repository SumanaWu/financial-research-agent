"""Batch research: resolving, queueing, the program's table and the summary check."""

from __future__ import annotations

import pytest

from src.tools.secretary import research_batch as rb

TABLE = {
    "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    "1": {"cik_str": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP"},
    "2": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE HATHAWAY INC"},
}


@pytest.mark.asyncio
async def test_tickers_and_ciks_resolve_once_and_unknowns_are_listed(monkeypatch):
    monkeypatch.setattr("src.company_research.cli.get_json", lambda url, identity: TABLE)
    rows, unknown = await rb.resolve_companies("id", ["aapl", "789019", "AAPL", "brk.b", "ZZZZ"])
    assert [r["ticker"] for r in rows] == ["AAPL", "MSFT", "BRK-B"]
    assert rows[0]["cik"] == "0000320193" and unknown == ["ZZZZ"]


def _batch(n):
    return {"batch_id": "b0123456789ab", "as_of": "2025-06-30", "rows": [
        {"ticker": f"T{i}", "title": f"Co {i}", "cik": str(i).zfill(10), "workspace_id": "w", "state": "queued"} for i in range(n)
    ]}


@pytest.mark.asyncio
async def test_at_most_four_run_and_the_rest_start_as_others_finish(monkeypatch):
    states: dict[str, str] = {}

    async def row_state(row, user_id):
        return states.get(row["thread_id"], "running")

    monkeypatch.setattr(rb, "_row_state", row_state)
    started = []

    async def start_row(row):
        if row["ticker"] == "T5":
            return None, "workspace not found"
        started.append(row["ticker"])
        return f"t-{row['ticker']}", None

    batch = await rb.advance(_batch(7), "u", start_row)
    assert started == ["T0", "T1", "T2", "T3"]
    assert [r["state"] for r in batch["rows"]][4:] == ["queued"] * 3
    states.update({"t-T0": "partial", "t-T1": "failed"})
    batch = await rb.advance(batch, "u", start_row)
    # T4 starts, T5 fails to start (its row only), T6 starts.
    assert started == ["T0", "T1", "T2", "T3", "T4", "T6"]
    assert batch["rows"][5]["state"] == "dispatch_failed" and "workspace" in batch["rows"][5]["error"]
    view = rb.overview(batch)
    assert view["counts"] == {"partial": 1, "failed": 1, "running": 4, "dispatch_failed": 1} and not view["finished"]
    states.update({f"t-T{i}": "partial" for i in (2, 3, 4, 6)})
    assert rb.overview(await rb.advance(batch, "u", start_row))["finished"]


@pytest.mark.asyncio
async def test_the_table_comes_from_each_research_and_a_summary_is_held_to_it(monkeypatch):
    async def research_result(thread_id, user_id, acquire=False):
        return {
            "company": "Apple Inc.", "root": f"research/{thread_id}",
            "latest": {"period": "2024-09-28", "revenue": 391_035_000_000, "revenue_growth": 0.0202, "net_income": 93_736_000_000, "gross_margin": 0.4621},
            "valuation": {"pe": 37.5, "ev_ebitda": 26.1},
            "quality": {"number_rate": 1.0, "coverage_rate": 0.95},
            "judgments": {"items": [{"statement": "服务是增长引擎"}]},
        }

    # Patch the module summary_table imports from (sys.modules), not the package
    # attribute, which another test may have left pointing at an older copy.
    import importlib
    import sys

    importlib.import_module("src.server.services.company_research")
    monkeypatch.setattr(sys.modules["src.server.services.company_research"], "research_result", research_result)
    batch = _batch(2)
    batch["rows"][0].update(thread_id="t1", state="partial")
    batch["rows"][1].update(state="dispatch_failed", error="busy")
    table = await rb.summary_table(batch, "u")
    assert table[0]["revenue_yi"] == 3910.35 and table[0]["gross_margin_pct"] == 46.2 and table[0]["pe"] == 37.5
    assert table[0]["report"] == "research/t1/report.html" and table[0]["judgments"] == ["服务是增长引擎"]
    assert table[1]["error"] == "busy" and "revenue_yi" not in table[1]
    assert rb.check_summary("苹果收入 3910.35 亿美元，毛利率 46.2%，市盈率 37.5 倍。", table) == []
    problems = rb.check_summary("苹果收入 4100 亿美元。", table)
    assert problems and "4100" in problems[0]


def test_summary_rejects_another_issuers_number_or_metric():
    rows = [{"ticker": "AAA", "revenue_yi": 100, "net_income_yi": 40},
            {"ticker": "BBB", "revenue_yi": 40, "net_income_yi": 5}]
    assert rb.check_summary("AAA 收入 40 亿美元。", rows)
    assert not rb.check_summary("AAA 收入 100 亿美元，BBB 收入 40 亿美元。", rows)
    assert rb.check_summary("收入 100 亿美元。", rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [5, 16])
async def test_batch_checkpoints_each_dispatch_and_recovers(monkeypatch, count):
    import json
    from unittest.mock import AsyncMock

    batch = _batch(count)
    starts, checkpoints = [], []

    async def start(row):
        starts.append(row["ticker"])
        return row["ticker"], None

    async def checkpoint(user, data):
        checkpoints.append(json.dumps(data))

    monkeypatch.setattr(rb, "_row_state", AsyncMock(return_value="partial"))
    monkeypatch.setattr(rb, "save_batch", checkpoint)
    lock = AsyncMock()
    lock.owned.return_value = True
    for _ in range(5):
        await rb.advance(batch, "u", start, lock=lock)
        if rb.overview(batch)["finished"]:
            break
        batch = json.loads(checkpoints[-1])
    assert len(set(starts)) == len(starts) == len(checkpoints) == count
    assert rb.overview(batch)["finished"]
    client = AsyncMock()
    client.lock = lambda *args, **kwargs: lock
    lock.acquire.return_value = False
    assert await rb.pump(client, "u", batch["batch_id"]) is None


def test_amounts_keep_their_own_currency_and_are_not_compared_across():
    rows = [{"ticker": "TSM", "company": "TSMC", "currency": "TWD", "revenue_yi": 28943.08, "gross_margin_pct": 56.1, "pe": 25.0},
            {"ticker": "AAPL", "company": "Apple", "currency": "USD", "revenue_yi": 3910.35, "gross_margin_pct": 46.2, "pe": 37.5}]
    assert rb.check_summary("TSM 收入 28,943.08 亿新台币。AAPL 收入 3,910.35 亿美元。", rows) == []
    assert "币种不符" in rb.check_summary("TSM 收入 28,943.08 亿美元。", rows)[0]
    assert any("不同币种" in p for p in rb.check_summary("TSM 收入高于 AAPL。", rows))
    assert any("不同币种" in p for p in rb.check_summary("两家公司收入合计很大。", rows))
    # Rates and multiples can be compared whatever the currency.
    assert rb.check_summary("TSM 毛利率 56.1%，高于 AAPL 毛利率 46.2%。", rows) == []


def test_the_backtest_adds_counts_first_and_shows_no_rate_of_a_few():
    few = {"support": 2, "weaken": 1, "mixed": 1, "insufficient": 1, "never_reviewed": 3, "decided": 4, "support_rate": 0.5}
    many = {"support": 6, "weaken": 1, "mixed": 1, "insufficient": 0, "never_reviewed": 0, "decided": 8, "support_rate": 0.75}
    rows = [{"ticker": "AAA", "backtest": few}, {"ticker": "BBB", "backtest": None}]
    alone = rb.backtest_total(rows)
    assert alone["support"] == 2 and alone["support_rate_pct"] is None and "不计算" in alone["note"]
    rows[1]["backtest"] = many
    total = rb.backtest_total(rows)
    assert (total["decided"], total["support_rate_pct"]) == (12, 66.7)  # 8 of 12, not the mean of the two rates
    assert rb.check_summary("AAA 有 2 条得到支持，1 条被削弱。所有公司合计 8 条得到支持，支持率 66.7%。", rows, total) == []
    assert rb.check_summary("AAA 有 3 条得到支持。", rows, total)
    assert rb.backtest_total([{"ticker": "AAA"}]) is None
