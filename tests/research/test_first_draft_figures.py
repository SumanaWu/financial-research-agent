"""Ways a filing prints a figure and a writer tells it: read wrongly, a right
sentence was removed; not read at all, a wrong one passed."""

from __future__ import annotations

import json

import pytest

from src.company_research.briefs import evidence_entry
from src.company_research.check import (
    References,
    check_and_repair,
    check_claims,
    coverage_items,
    paragraph_numbers,
    wrong_way,
)
from src.company_research.core import industry_from


def _folder(tmp_path, facts=(), rows=None, heading="(in millions)"):
    (tmp_path / "observations.json").write_text(json.dumps([
        {"source_id": f"a:{m}:{end}", "metric": m, "end": end, "value": v, "unit": "USD"} for m, end, v in facts]), "utf-8")
    if rows:
        (tmp_path / "evidence").mkdir()
        (tmp_path / "evidence" / "a.json").write_text(json.dumps({"report_date": "2024-12-31", "sections": {"table": [
            {"id": "a#table-p1", "heading": heading, "text": "\n".join(" | ".join(r) for r in rows), "rows": rows}]}}), "utf-8")
    return References(tmp_path)


def _wrong(refs, text, *sources):
    return [i["problem"] for i in check_claims(refs, "trends", [{"text": text, "sources": list(sources)}])]


@pytest.mark.parametrize(("text", "value"), [
    ("Net leverage was 2.2x at year end", 2.2),
    ("a total ratio of 6.0 times", 6.0),
    ("an interest coverage covenant of 4.75 to 1.00", 4.75),
    ("a debt ratio of 0.67:1", 0.67),
    ("a net loss of $(56.0) million", -56.0e6),
])
def test_multiples_and_bracketed_dollars_are_read(text, value) -> None:
    assert any(v == pytest.approx(value) for v in paragraph_numbers(text))


@pytest.mark.parametrize(("text", "wrong"), [
    ("从 100 亿降至 106 亿", True),
    ("FY2024 为 98.72 亿，FY2025 降至 110.35 亿", True),
    ("由 533.35 增至 577.69 亿", False),
    ("由 577.69 增至 533.35 亿", True),
    ("收入 119 亿，低于上年的 90 亿", True),
    ("毛利率 28.1%，高于上年的 31.3%", True),
    ("毛利率 31.3%，高于上年的 28.1%", False),
    ("资产负债率由 49.41% 降至 56.84%", True),
    ("负债从 5,129.36 亿降至 5,654.06 亿", True),
    ("净亏损由 1.20 亿收窄至 1.50 亿", False),  # told by size: the check cannot say
    # Compared in pairs: the two side by side are not each other's.
    ("净利率为30.03%，ROE为11.45%，均高于2023年的25.96%和10.91%", False),
    ("P/E 15.00倍、P/S 4.69倍，低于2025年末的15.23倍和4.76倍，但高于2024年末的11.46倍和3.77倍", False),
])
def test_a_direction_the_two_figures_deny(text, wrong) -> None:
    assert bool(wrong_way(text)) is wrong


def test_a_reported_minus_may_be_told_in_words_but_not_dropped(tmp_path) -> None:
    refs = _folder(tmp_path, [("free_cashflow", "2024-12-31", -3.56e8), ("operating_cashflow", "2024-12-31", 2.0e8)])
    loss, gain = "a:free_cashflow:2024-12-31", "a:operating_cashflow:2024-12-31"
    assert _wrong(refs, "自由现金流为 -3.56 亿美元", loss) == []
    assert _wrong(refs, "自由现金流缺口 3.56 亿美元", loss) == []
    assert _wrong(refs, "自由现金流为 3.56 亿美元", loss)
    assert _wrong(refs, "经营现金流为 -2.00 亿美元", gain)


def test_a_fall_is_not_denied_by_another_rate_of_its_size(tmp_path) -> None:
    rows = [["% change", "2025"], ["Latin America", "(4)%"], ["Europe", "12%"]]
    refs = _folder(tmp_path, [("revenue", "2025-12-31", 104.0e8), ("revenue", "2024-12-31", 100.0e8)], rows=rows, heading="Growth")
    assert _wrong(refs, "收入增长 4%，拉美 -4%、欧洲 +12%", "a:revenue:2025-12-31", "a:revenue:2024-12-31", "a#table-p1") == []


def test_an_outflow_named_at_the_start_of_the_clause_is_told(tmp_path) -> None:
    refs = _folder(tmp_path, [("operating_cashflow", "2023-12-31", -1.49e8), ("operating_cashflow", "2024-12-31", -3.47e8)])
    assert _wrong(refs, "经营现金流出从 2023 财年的 1.49 亿美元扩大到 2024 财年的 3.47 亿美元",
                  "a:operating_cashflow:2023-12-31", "a:operating_cashflow:2024-12-31") == []


def test_a_table_in_a_brief_prints_the_column_of_every_figure() -> None:
    entry = {"id": "a#table-p1", "text": "", "rows": [["In millions", "2025", "2024"], ["Total", "", "472", "n/a"]]}
    assert evidence_entry(entry).splitlines()[1:] == ["r1: In millions | c2: 2025 | c3: 2024", "r2: Total |  | c3: 472 | n/a"]


def test_the_printed_column_is_the_one_the_check_reads(tmp_path) -> None:
    rows = [["(in millions)", "2024", "2023"], ["Net sales", "50,317", "45,440"]]
    refs = _folder(tmp_path, rows=rows)
    printed = evidence_entry({"id": "a#table-p1", "text": "", "rows": rows}).splitlines()[2]
    column = printed.split(": 45,440")[0].rsplit("c", 1)[1]
    assert _wrong(refs, "2023 年净销售额 454.40 亿美元", f"a#table-p1:r2c{column}") == []


def test_a_cell_of_words_is_cited_as_its_table(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["Product", "Patent expiry", "Net sales"], ["Alpha", "late 2031", "120"], ["Beta", "2033", "95"]])
    issues, _fixes, claims = check_and_repair(refs, "business", [{"text": "Alpha 的专利 2031 年到期", "sources": ["a#table-p1:r2c2"]}])
    assert issues == [] and claims[0]["sources"] in (["a#table-p1"], ["a#table-p1:r2c2"])


def test_an_item_last_disclosed_years_ago_is_not_asked_for() -> None:
    from types import SimpleNamespace as N

    def refs(end):
        return N(kind_of={}, metric_of={"m0": "capex", "m1": "revenue"}, quarters=[], valuation={}, peers={}, anomalies=[],
                 observations=[{"source_id": "m0", "metric": "capex", "end": end, "fy": int(end[:4])},
                               *({"source_id": "m1", "metric": "revenue", "end": f"{y}-12-31", "fy": y} for y in (2023, 2024, 2025))])
    asked = {end: {i["key"]: i for i in coverage_items(refs(end), "trends")}["capex"]["applicable"] for end in ("2025-12-31", "2022-12-31")}
    assert asked == {"2025-12-31": True, "2022-12-31": False}


def test_a_mortgage_trust_is_read_as_a_lender() -> None:
    assert industry_from(6798, {"net_interest_income", "net_income"}) == "lender"
    # A trust that owns buildings reports revenue, whatever else it reports.
    assert industry_from(6798, {"net_interest_income", "revenue"}) != "lender"
