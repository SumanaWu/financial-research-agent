"""Evidence ready before writing (industry measures, fiscal calendar,
a checklist that follows the collected evidence)."""

from datetime import UTC, datetime
from types import SimpleNamespace

from src.company_research.briefs import annual_table, fiscal_years
from src.company_research.check import coverage_items, risk_needed
from src.company_research.core import calculate, industry_kind, select_facts

FILING = {"accessionNumber": "k", "form": "10-K", "acceptanceDateTime": "2025-02-20T16:00:00.000Z", "reportDate": "2024-12-31"}


def facts(**tags):
    return {"facts": {"us-gaap": {tag: {"units": {"USD": rows}} for tag, rows in tags.items()}}}


def flow(value, start="2024-01-01", end="2024-12-31"):
    return {"accn": "k", "start": start, "end": end, "val": value}


def instant(value, end="2024-12-31"):
    return {"accn": "k", "end": end, "val": value}


def test_industry_kind_sorts_by_sic() -> None:
    assert [industry_kind(s) for s in (6021, "6022", 6199, 6211, 6331, 7372, None)] == [
        "bank", "bank", "lender", "broker", "insurance", "general", "general"]


def test_bank_line_items_and_measures() -> None:
    data = facts(
        RevenuesNetOfInterestExpense=[flow(100)], NetIncomeLoss=[flow(30)],
        InterestIncomeExpenseNet=[flow(60)], NoninterestIncome=[flow(40)], NoninterestExpense=[flow(55)],
        ProvisionForLoanLeaseAndOtherLosses=[flow(5)], Assets=[instant(3000)], Deposits=[instant(2000)],
        FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss=[instant(1000)],
    )
    observations = select_facts(data, [FILING], datetime(2025, 6, 30, tzinfo=UTC))
    metrics = {o["metric"] for o in observations}
    assert {"net_interest_income", "noninterest_expense", "provision", "deposits", "loans"} <= metrics
    row = calculate(observations)[-1]
    assert row["efficiency_ratio"] == 0.55 and row["loan_to_deposit"] == 0.5 and row["roa"] == 0.01
    assert row["provision_ratio"] == 0.005
    lines, ids = annual_table([row], observations, "bank")
    text = "\n".join(lines)
    assert "净利息收入" in text and "效率比" in text and "贷存比" in text
    assert "经营现金流" not in text and "毛利率" not in text
    assert "FY2024" in text and "2024-01-01~2024-12-31" in text
    # The same row for an industrial company shows no bank items.
    assert "净利息收入" not in "\n".join(annual_table([row], observations, "general")[0])


def test_fiscal_year_follows_the_quarter_rule() -> None:
    observations = [{"metric": "revenue", "start": "2023-07-01", "end": "2024-06-30", "value": 1, "source_id": "a"}]
    assert fiscal_years([{"period": "2024-06-30"}], observations) == {"2024-06-30": ("FY2024", "2023-07-01")}


def _refs(kinds=(), metrics=(), quarters=()):
    return SimpleNamespace(
        kind_of={f"p{i}": k for i, k in enumerate(kinds)},
        metric_of={f"m{i}": m for i, m in enumerate(metrics)},
        quarters=list(quarters), valuation={}, peers={}, anomalies=[],
    )


def test_bank_checklist_asks_for_bank_items_not_cash_flow() -> None:
    refs = _refs(metrics=("revenue", "net_income", "net_interest_income", "provision", "deposits", "loans", "operating_cashflow", "assets"))
    items = {i["key"]: i for i in coverage_items(refs, "trends", kind="bank")}
    assert items["operating_cashflow"]["applicable"] is False and items["operating_cashflow"]["reason"] == "该行业不适用"
    assert items["capex"]["applicable"] is False
    assert items["net_interest_income"]["applicable"] and items["credit"]["applicable"] and items["deposits_loans"]["applicable"]
    assert "premiums" not in items
    # A broker without deposits is not asked about them.
    broker = {i["key"]: i for i in coverage_items(refs, "trends", kind="broker")}
    assert "deposits_loans" not in broker and broker["operating_cashflow"]["applicable"]
    general = {i["key"] for i in coverage_items(refs, "trends")}
    assert "net_interest_income" not in general


def test_any_company_is_asked_only_for_figures_it_discloses() -> None:
    # A company that never tags capex or cash flow (any industry, any SIC).
    refs = _refs(metrics=("revenue", "net_income", "assets"))
    items = {i["key"]: i for i in coverage_items(refs, "trends")}
    assert items["revenue"]["applicable"] and items["margin"]["applicable"] and items["balance"]["applicable"]
    assert items["capex"]["applicable"] is False and items["capex"]["reason"]
    assert items["operating_cashflow"]["applicable"] is False
    assert items["quarters"]["applicable"] is False


def test_disclosure_corrects_the_sic_kind() -> None:
    from src.company_research.core import industry_from

    assert industry_from(6712, {"deposits", "net_interest_income", "revenue"}) == "bank"
    assert industry_from(9999, {"premiums", "claims"}) == "insurance"
    assert industry_from(7372, {"revenue", "net_income"}) == "general"
    assert industry_from(6211, {"deposits", "net_interest_income"}) == "broker"


def test_risk_threshold_follows_the_collected_paragraphs() -> None:
    one = _refs(kinds=("paragraph:risk",))
    assert risk_needed(one) == 1
    item = coverage_items(one, "risks")[0]
    assert item["applicable"] and "1 处" in item["label"]
    assert risk_needed(_refs(kinds=("paragraph:risk",) * 5)) == 3
    none = coverage_items(_refs(), "risks")[0]
    assert none["applicable"] is False and none["reason"]


def _quarters():
    def q(label, start, end, value, sources, parts=()):
        return {"label": label, "start": start, "end": end, "fiscal_year_start": "2024-10-01",
                "values": {"revenue": {"value": value, "sources": sources, "parts": list(parts)}}}
    return [
        q("FY2025 Q1", "2024-10-01", "2024-12-31", 100.0, ["a:Revenues:2024-12-31"]),
        q("FY2025 Q2", "2025-01-01", "2025-03-31", 90.0, ["b:Revenues:2025-03-31"]),
        q("FY2025 Q3", "2025-04-01", "2025-06-30", 80.0, ["c:Revenues:2025-06-30"],
          parts=[{"source_id": "c:Revenues:2025-06-30", "value": 270.5, "start": "2024-10-01", "end": "2025-06-30"}]),
    ]


def test_short_ids_name_single_quarters_year_to_date_and_sums_apart() -> None:
    from src.company_research.check import fact_aliases

    aliases = fact_aliases([], [], _quarters())
    assert aliases["fact:revenue:FY2025Q3"]["value"] == 80.0
    assert aliases["fact:revenue:FY2025YTD-Q3"]["value"] == 270.5
    assert aliases["calc:revenue:FY2025Q1-Q3:sum"]["value"] == 270.0
    assert aliases["calc:revenue:FY2025Q1-Q3:sum"]["sources"] == ["a:Revenues:2024-12-31", "b:Revenues:2025-03-31", "c:Revenues:2025-06-30"]


def test_placeholders_and_short_ids_become_figures_and_filing_ids() -> None:
    from src.company_research.check import expand_claims, fact_aliases

    refs = SimpleNamespace(aliases=fact_aliases([], [], _quarters()))
    claims = [
        {"text": "第三季度收入 {fact:revenue:FY2025Q3}。", "sources": []},
        {"text": "前三季度收入 2.7 亿美元。", "sources": ["fact:revenue:FY2025YTD-Q3"]},
        {"text": "没有占位符。", "sources": ["x"]},
    ]
    out, fixes = expand_claims(refs, claims)
    assert out[0]["text"] == "第三季度收入 0.00 亿美元。" or "亿美元" in out[0]["text"]
    assert out[0]["sources"] == ["c:Revenues:2025-06-30"]
    assert out[1]["sources"] == ["c:Revenues:2025-06-30"]
    assert [f["claim"] for f in fixes] == [0, 1] and fixes[0]["text"] == out[0]["text"]
    assert out[2] == claims[2]


def test_a_calculated_short_id_cites_only_its_own_inputs() -> None:
    from src.company_research.check import fact_aliases

    obs = [
        {"metric": m, "start": "2023-01-01", "end": "2023-12-31", "value": v, "source_id": f"k:{m}:2023"}
        for m, v in (("revenue", 100.0), ("net_income", 10.0), ("capex", 5.0), ("operating_cashflow", 20.0))
    ] + [{"metric": "revenue", "start": "2022-01-01", "end": "2022-12-31", "value": 90.0, "source_id": "k:revenue:2022"}]
    metrics = [{"period": "2023-12-31", "net_margin": 0.1, "revenue_growth": 100 / 90 - 1}]
    aliases = fact_aliases(obs, metrics, [])
    assert sorted(aliases["calc:net_margin:FY2023"]["sources"]) == ["k:net_income:2023", "k:revenue:2023"]
    assert sorted(aliases["calc:revenue_growth:FY2023"]["sources"]) == ["k:revenue:2022", "k:revenue:2023"]


def test_cash_flow_swings_are_not_anomalies_for_banks_lenders_or_brokers() -> None:
    from src.company_research.check import anomaly_applies

    assert not anomaly_applies("broker", "operating_cashflow") and not anomaly_applies("bank", "free_cashflow")
    assert anomaly_applies("broker", "net_income") and anomaly_applies("general", "operating_cashflow")
    assert anomaly_applies("insurance", "operating_cashflow")


def test_an_anomaly_item_names_the_figure_to_cite() -> None:
    refs = SimpleNamespace(
        kind_of={}, metric_of={"k:ocf": "operating_cashflow"}, quarters=[], valuation={}, peers={},
        anomalies=[{"metric": "operating_cashflow", "period": "2023-12-31", "change": -1.6}],
        aliases={"fact:operating_cashflow:FY2023": {"sources": ["k:ocf"], "value": -1.0}},
        period_of={"k:ocf": "2023-12-31"},
    )
    item = next(i for i in coverage_items(refs, "trends") if i["key"].startswith("anomaly:"))
    assert "fact:operating_cashflow:FY2023" in item["label"]


def test_notes_and_their_tables_are_read_apart_from_the_sections_tables() -> None:
    from src.company_research.evidence import cell_ids, split_sections

    blocks = ["Item 7. Management's Discussion", "Revenue grew because of services demand across regions." * 2,
              "Item 8. Financial Statements and Supplementary Data", "Note 12 - Segment Information",
              "The Company reports five segments based on geography and product lines." * 2]
    tables = [
        {"at": 2, "rows": [["", "2024", "2023"], ["Revenue", "100", "90"], ["Cost", "60", "55"]]},
        {"at": 5, "rows": [["Segment", "2024", "2023"], ["Americas", "1,000", "900"], ["Europe", "(50)", "40%"]]},
    ]
    sections = split_sections(blocks, "10-K", tables)
    assert sections["table"][0]["within"] == "mdna" and sections["notetable"][0]["within"] == "notes"
    assert "notes" in sections
    table = {"id": "a#notetable-p1", **sections["notetable"][0]}
    assert cell_ids(table) == ["a#notetable-p1:r1c2", "a#notetable-p1:r1c3", "a#notetable-p1:r2c2",
                               "a#notetable-p1:r2c3", "a#notetable-p1:r3c2", "a#notetable-p1:r3c3"]


def test_a_cell_citation_carries_only_its_own_figure(tmp_path) -> None:
    import json as _json

    from src.company_research.check import References, _check_text

    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "a.json").write_text(_json.dumps({"report_date": "2024-12-31", "sections": {"notetable": [
        {"id": "a#notetable-p1", "heading": "(In millions)", "text": "Americas | 1,000 | 900",
         "rows": [["Segment", "2024", "2023"], ["Americas", "1,000", "900"], ["Margin", "12.5%", "11%"]]}]}}))
    refs = References(tmp_path)
    assert refs.values["a#notetable-p1:r2c2"] == [1_000_000_000.0]
    assert refs.values["a#notetable-p1:r3c2"] == [0.125]
    assert not _check_text(refs, 0, "美洲收入 10.00 亿美元。", ["a#notetable-p1:r2c2"])
    # The other year's figure in the same table does not pass through this cell.
    assert _check_text(refs, 0, "美洲收入 9.00 亿美元。", ["a#notetable-p1:r2c2"])
    assert refs.kind_of["a#notetable-p1:r2c2"] == "cell"


def test_cells_counted_without_the_rows_name_are_put_right(tmp_path) -> None:
    import json as _json

    from src.company_research.check import References, check_and_repair

    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "a.json").write_text(_json.dumps({"report_date": "2024-12-31", "sections": {"notetable": [
        {"id": "a#notetable-p1", "heading": "(In millions)", "text": "Americas | 1,000 | 900 | 800",
         "rows": [["Segment", "2024", "2023", "2022"], ["Americas", "1,000", "900", "800"], ["Net leverage", "4.9x", "5.1x", "5.3x"]]}]}}))
    refs, cell = References(tmp_path), "a#notetable-p1:r{}c{}".format
    read = lambda text, *sources: check_and_repair(refs, "trends", [{"text": text, "sources": list(sources)}])  # noqa: E731
    issues, _, (claim,) = read("美洲收入 10.00 亿美元，上年 9.00 亿美元。", cell(2, 1), cell(2, 2))
    assert not issues and claim["sources"] == [cell(2, 2), cell(2, 3)]
    assert not read("净杠杆 4.9 倍。", cell(3, 2))[0]
    # A real cell of another year is not swapped for the one that fits, nor a wrong figure passed.
    assert read("2024 年美洲收入 9.00 亿美元。", cell(2, 2))[0]
    assert read("美洲收入 7.00 亿美元。", cell(2, 1))[0]


def test_an_earnings_call_is_cited_by_speaker_turn() -> None:
    from src.company_research.evidence import call_turns

    content = ("Tim Cook: Services revenue reached an all-time record this quarter, up strongly year over year.\n"
               "Analyst: Thanks.\n"
               "Luca Maestri: Gross margin was 46.2%, above the high end of our guidance range for the quarter.")
    turns = call_turns(content)
    assert [t["heading"] for t in turns] == ["Tim Cook", "Luca Maestri"]  # a one-word turn is too short to cite


def test_calls_held_before_the_cutoff_reach_the_evidence(monkeypatch) -> None:
    import asyncio
    import json as _json
    from datetime import date

    from ptc_agent.agent.middleware.background_subagent.workflow import research_host
    from src.tools.sec import earnings_call
    from src.tools.sec.earnings_call import EarningsCall

    class Backend:
        def __init__(self):
            self.files = {
                "r/raw/market.json": _json.dumps({"ticker": "AAPL"}),
                "r/sources.json": _json.dumps([
                    {"id": "k", "form": "10-K", "reportDate": "2024-09-28"},
                    {"id": "q", "form": "10-Q", "reportDate": "2024-12-28"},
                ]),
            }

        async def aread_text(self, path):
            return self.files.get(path)

        async def awrite_text(self, path, text):
            self.files[path] = text
            return True

    async def fake(symbol, kind, period_end):
        held = date(2024, 10, 31) if period_end == "2024-09-28" else date(2025, 1, 30)
        return EarningsCall("CEO: words " * 20, 2024, 4, held)

    monkeypatch.setattr(earnings_call, "fetch_matching_earnings_call", fake)
    backend = Backend()
    monkeypatch.setenv("FMP_API_KEY", "x")
    asyncio.run(research_host._attach_earnings_calls(backend, "r", {"spec": {"as_of": "2024-12-31"}}))
    record = _json.loads(backend.files["r/raw/transcripts.json"])
    # The 10-Q's call was held after the cutoff: left out.
    assert record["status"] == "ok" and [c["accession"] for c in record["calls"]] == ["k"]
    monkeypatch.delenv("FMP_API_KEY")
    asyncio.run(research_host._attach_earnings_calls(backend, "r", {"spec": {"as_of": "2024-12-31"}}))
    assert _json.loads(backend.files["r/raw/transcripts.json"])["status"] == "not_configured"


def test_the_companys_own_non_gaap_reconciliation_leads_the_trends_evidence() -> None:
    from src.company_research.briefs import select_paragraphs

    filing = {"accession": "e", "form": "8-K", "report_date": "2025-02-11", "sections": {
        "press": [{"id": "e#press-p1", "heading": "", "text": "Revenue grew 3% on higher volumes across all regions."}],
        "presstable": [
            {"id": "e#presstable-p1", "heading": "Condensed balance sheet", "text": "Assets | 100", "rows": [["Assets", "100"]]},
            {"id": "e#presstable-p2", "heading": "Reconciliation of free cash flow excluding the IRS tax deposit (non-GAAP)",
             "text": "Free cash flow | 4,741", "rows": [["Free cash flow", "4,741"]]},
        ]}}
    order = [p["id"] for p in select_paragraphs([filing], "trends")]
    assert order[0] == "e#presstable-p2"
    assert "e#presstable-p1" in order  # the release's other tables still follow


def test_net_debt_adds_what_the_long_term_debt_tag_leaves_out() -> None:
    from src.company_research.core import _cash_total, _debt_total

    noncurrent = {"debt": 100.0, "debt_current": 10.0, "short_borrowings": 5.0, "other_short_borrowings": 2.0}
    assert _debt_total(noncurrent, {"debt": "LongTermDebtNoncurrent"})[0] == 115.0
    # Commercial paper and other short-term borrowings tagged apart are both counted.
    assert _debt_total(noncurrent, {"debt": "LongTermDebtAndCapitalLeaseObligations", "short_borrowings": "CommercialPaper"})[0] == 117.0
    # LongTermDebt already holds the current portion: only short-term borrowings are added.
    assert _debt_total(noncurrent, {"debt": "LongTermDebt"})[0] == 105.0
    assert _debt_total({"debt": 120.0, "debt_current": 10.0}, {"debt": "DebtLongtermAndShorttermCombinedAmount"})[0] == 120.0
    total, basis = _debt_total({"debt": 100.0}, {"debt": "LongTermDebtNoncurrent"})
    assert total == 100.0 and "未披露一年内到期部分" in basis
    assert _cash_total({"cash": 30.0, "short_investments": 20.0}, {"cash": "CashAndCashEquivalentsAtCarryingValue"})[0] == 50.0
    assert _cash_total({"cash": 30.0, "short_investments": 20.0}, {"cash": "CashCashEquivalentsAndShortTermInvestments"})[0] == 30.0


def test_a_foreign_issuer_is_read_in_its_taxonomy_and_reporting_currency() -> None:
    from src.company_research.core import calculate, facts_profile, select_facts, validate_bundle

    filing = {"accessionNumber": "f", "form": "20-F", "acceptanceDateTime": "2024-04-18T06:00:00.000Z", "reportDate": "2023-12-31"}
    later = {"accessionNumber": "g", "form": "20-F", "acceptanceDateTime": "2025-04-17T06:00:00.000Z", "reportDate": "2024-12-31"}

    def fact(value, end="2023-12-31", accn="f", start="2023-01-01"):
        return {"accn": accn, "start": start, "end": end, "val": value}

    facts = {"facts": {"ifrs-full": {
        "Revenue": {"units": {"TWD": [fact(2_161_736e6), fact(2_894_307e6, "2024-12-31", "g", "2024-01-01")],
                              "USD": [fact(70_000e6)]}},
        "ProfitLossAttributableToOwnersOfParent": {"units": {"TWD": [fact(838_498e6)]}},
        "Assets": {"units": {"TWD": [{"accn": "f", "end": "2023-12-31", "val": 5_532_371e6}]}},
    }}}
    assert facts_profile(facts) == {"taxonomy": "ifrs-full", "currency": "TWD"}
    observations = select_facts(facts, [filing, later], datetime(2024, 12, 31, 23, 59, tzinfo=UTC))
    # The FY2024 report was filed after the cutoff: not read. No USD convenience figure mixed in.
    assert {o["end"] for o in observations} == {"2023-12-31"}
    assert {o["unit"] for o in observations} == {"TWD"}
    revenue = next(o for o in observations if o["metric"] == "revenue")
    assert revenue["value"] == 2_161_736e6 and revenue["tag"] == "Revenue"
    from src.company_research.core import ResearchRequest

    spec = ResearchRequest(cik="0001046179", as_of="2024-12-31")
    rows = calculate(observations)
    assert not [e for e in validate_bundle(spec, observations, rows)["errors"] if e.startswith(("invalid_value", "mixed_currency"))]


def test_a_forty_f_filers_full_year_six_k_facts_are_annual() -> None:
    from src.company_research.core import select_facts

    filings = [{"accessionNumber": "a", "form": "40-F", "acceptanceDateTime": "2025-02-01T00:00:00.000Z", "reportDate": "2024-12-31"},
               {"accessionNumber": "s", "form": "6-K", "acceptanceDateTime": "2025-01-30T00:00:00.000Z", "reportDate": "2024-12-31"}]
    facts = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"CAD": [
        {"accn": "s", "start": "2024-01-01", "end": "2024-12-31", "val": 4450e6, "fp": "FY"},
        {"accn": "s", "start": "2024-10-01", "end": "2024-12-31", "val": 1100e6, "fp": "Q4"},
    ]}}}}}
    observations = select_facts(facts, filings, datetime(2025, 6, 30, tzinfo=UTC))
    assert [(o["metric"], o["value"], o["unit"]) for o in observations] == [("net_income", 4450e6, "CAD")]


def test_amounts_are_written_in_the_reporting_currency() -> None:
    from src.company_research.briefs import money
    from src.company_research.core import CURRENCY

    token = CURRENCY.set("TWD")
    try:
        assert money(2e11) == "2,000.00 亿新台币"
    finally:
        CURRENCY.reset(token)
    assert money(2e11) == "2,000.00 亿美元"


def test_the_workbook_carries_the_judgment_backtest_when_history_is_given(tmp_path) -> None:
    import json as _json

    from openpyxl import Workbook

    from src.company_research.cli import backtest_sheet

    (tmp_path / "analysis").mkdir()
    assert backtest_sheet(Workbook(), tmp_path) is None
    (tmp_path / "analysis" / "judgment_history.json").write_text(_json.dumps({
        "stats": {"windows": [{"window": "0-6m", "support": 2, "weaken": 1, "mixed": 0, "insufficient": 1, "pending": 0, "decided": 3, "support_rate": 0.6667}],
                  "total": {"support": 2, "weaken": 1, "mixed": 0, "insufficient": 1, "pending": 0, "decided": 3, "support_rate": 0.6667},
                  "judgments": 4, "never_reviewed": 1},
        "judgments": [{"id": "J1", "statement": "S", "events": [{"as_of": "2024-12-31", "kind": "proposed"}, {"as_of": "2025-03-31", "kind": "review", "verdict": "support"}]}],
    }))
    ws = backtest_sheet(Workbook(), tmp_path)
    rows = list(ws.values)
    assert rows[1][:8] == ("0-6m", 2, 1, 0, 1, 0, 3, 0.6667) and rows[2][0] == "All"
    assert any(r and r[0] == "J1" and "support" in r[2] for r in rows)


def test_a_document_too_large_to_read_is_a_gap_not_a_failure() -> None:
    from src.company_research.core import fold_delivery

    checks = {"state": "partial", "errors": [], "gaps": []}
    out = fold_delivery(checks, analysis={}, snapshot={"skipped_documents": ["0000019617-23-000231"]})
    assert out["state"] == "partial"
    assert out["gaps"] == ["Filing document too large to read: 0000019617-23-000231"]


def test_a_year_on_year_rate_belongs_to_the_amount_before_it() -> None:
    from types import SimpleNamespace

    from src.company_research.check import yoy_issues

    entry = lambda value, source: {"value": value, "sources": [source]}  # noqa: E731
    refs = SimpleNamespace(aliases={
        "fact:net_income:FY2025Q3": entry(853e6, "old"), "fact:net_income:FY2026Q3": entry(766e6, "new"),
        "fact:revenue:FY2026Q3": entry(2785e6, "sales"),
    })
    assert not yoy_issues(refs, "净利润 7.66 亿美元，同比下降约 10.2%。", ["new"])
    assert not yoy_issues(refs, "净利润 7.66 亿美元 同比降 10%。", ["new"])
    # The fall of net income in all, beside the shareholders' part.
    assert "-10.2%" in yoy_issues(refs, "净利润 7.66 亿美元 同比降 14%。", ["new"])[0]
    assert yoy_issues(refs, "净利润 7.66 亿美元 同比增 10%。", ["new"])
    # Nothing to work it out from, or another source's figure: not judged here.
    assert not yoy_issues(refs, "收入 27.85 亿美元 同比增 9%。", ["sales"])
    assert not yoy_issues(refs, "分部利润 7.66 亿美元 同比降 14%。", ["segment"])


def test_a_loss_already_named_takes_its_size_and_no_space_is_left() -> None:
    from src.company_research.check import expand_claims

    entry = {"value": -1.33e8, "sources": ["a:NetIncomeLoss:2023-12-31"], "metric": "net_income", "ratio": False}
    refs = SimpleNamespace(aliases={"fact:net_income:FY2023": entry}, currency="USD")
    out, _ = expand_claims(refs, [{"text": "净亏损 {fact:net_income:FY2023} 收窄；净利润为 {fact:net_income:FY2023}，低于上年。", "sources": []}])
    assert out[0]["text"] == "净亏损 1.33 亿美元收窄；净利润为 -1.33 亿美元，低于上年。"
