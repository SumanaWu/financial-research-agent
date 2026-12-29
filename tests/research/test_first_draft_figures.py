"""Ways a filing prints a figure and a writer tells it: read wrongly, a right
sentence was removed; not read at all, a wrong one passed."""

from __future__ import annotations

import json

import pytest

from src.company_research.briefs import _own_years, annual_table, evidence_entry
from src.company_research.check import (
    References,
    calculated,
    check_and_repair,
    check_claims,
    cited_line,
    coverage_items,
    fact_aliases,
    paragraph_numbers,
    text_numbers,
    wrong_way,
)
from src.company_research.core import calculate, company_fiscal_years, filter_analysis, filter_judgments, industry_from
from src.company_research.evidence import parse_document
from src.company_research.report import _pending_name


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


def _years(*rows):
    """Annual observations: (metric, year, value), calendar years."""
    instant = {"assets", "equity", "deposits", "loans"}
    return [{"source_id": f"a{y}:{m}:{y}-12-31", "metric": m, "end": f"{y}-12-31", "value": v, "unit": "USD", "tag": m,
             "accession": f"a{y}", **({} if m in instant else {"start": f"{y}-01-01"})} for m, y, v in rows]


BANK = [("net_interest_income", 2023, 60e8), ("noninterest_income", 2023, 40e8), ("noninterest_expense", 2023, 58e8),
        ("net_interest_income", 2024, 66e8), ("noninterest_income", 2024, 44e8), ("noninterest_expense", 2024, 55e8),
        ("net_income", 2023, 20e8), ("net_income", 2024, 25e8)]


def test_the_annual_table_sets_the_years_side_by_side() -> None:
    observations = _years(*BANK)
    lines, ids = annual_table(calculate(observations), observations, "bank")
    row = next(line for line in lines if line.startswith("| 归母净利润 "))
    assert row == "| 归母净利润 | 20.00 亿美元 | 25.00 亿美元 | fact:net_income:<财年> |"
    assert {"fact:net_income:FY2023", "fact:net_income:FY2024", "a2024:net_income:2024-12-31"} <= ids
    assert any(line.startswith("| 指标 | FY2023 | FY2024 |") for line in lines)


def test_a_bank_that_states_no_total_gets_one_and_its_efficiency_ratio(tmp_path) -> None:
    observations = _years(*BANK)
    rows = calculate(observations)
    assert [r["net_revenue"] for r in rows] == [100e8, 110e8]
    assert [r["efficiency_ratio"] for r in rows] == [0.58, 0.5]
    # One that states its revenue is measured over that, and gets no second total.
    stated = calculate(observations + _years(("revenue", 2023, 101e8), ("revenue", 2024, 111e8)))
    assert [r["net_revenue"] for r in stated] == [None, None]
    aliases = fact_aliases(observations, rows, [])
    assert aliases["calc:efficiency_ratio:FY2024"]["sources"] == [
        f"a2024:{m}:2024-12-31" for m in ("noninterest_expense", "net_interest_income", "noninterest_income")]


def test_the_year_a_company_names_differently_is_told(tmp_path) -> None:
    facts = {"facts": {"us-gaap": {"Assets": {"units": {"USD": [
        {"end": "2024-02-03", "fy": 2023, "fp": "FY", "form": "10-K", "accn": "a1"},
        {"end": "2024-02-03", "fy": 2024, "fp": "FY", "form": "10-K", "accn": "a2"},  # last year's column of the next report
        {"end": "2025-02-01", "fy": 2024, "fp": "FY", "form": "10-K", "accn": "a2"},
        {"end": "2026-01-31", "fy": 2025, "fp": "FY", "form": "10-K", "accn": "later"},
    ]}}}}}
    own = company_fiscal_years(facts, {"a1", "a2"})
    assert own == {"2024-02-03": 2023, "2025-02-01": 2024}
    observations = [{"metric": "revenue", "start": s, "end": e, "value": 1, "source_id": e} for s, e in
                    (("2023-01-29", "2024-02-03"), ("2024-02-04", "2025-02-01"))]
    metrics = [{"period": "2024-02-03"}, {"period": "2025-02-01"}]
    (tmp_path / "snapshot.json").write_text(json.dumps({"fiscal_years": own}), "utf-8")
    note = _own_years(tmp_path, metrics, observations)
    assert "称 2024 财年，本简报记为 FY2025" in note
    (tmp_path / "snapshot.json").write_text(json.dumps({"fiscal_years": {"2024-02-03": 2024, "2025-02-01": 2025}}), "utf-8")
    assert _own_years(tmp_path, metrics, observations) == ""


def test_a_filing_that_states_one_unit_for_all_amounts_is_read_in_it(tmp_path) -> None:
    (tmp_path / "observations.json").write_text("[]", "utf-8")
    (tmp_path / "evidence").mkdir()

    def folder(statement):
        (tmp_path / "evidence" / "a.json").write_text(json.dumps({"report_date": "2024-10-27", "sections": {"business": [
            {"id": "a#business-p1", "text": statement},
            {"id": "a#business-p2", "text": "PPA generated $20,834 net sales, and dividends of $5.88 per share."},
        ]}}), "utf-8")
        return References(tmp_path)

    stated = folder("All amounts are presented in millions of dollars, unless otherwise specified.")
    assert _wrong(stated, "PPA 净销售额 208.34 亿美元", "a#business-p2") == []
    assert _wrong(stated, "PPA 净销售额 218.34 亿美元", "a#business-p2")
    assert _wrong(folder("The company makes equipment."), "PPA 净销售额 208.34 亿美元", "a#business-p2")


def test_a_unit_on_a_line_of_its_own_counts_where_the_text_leaves_it_out(tmp_path) -> None:
    (tmp_path / "observations.json").write_text("[]", "utf-8")
    (tmp_path / "evidence").mkdir()

    def folder(*texts):
        (tmp_path / "evidence" / "a.json").write_text(json.dumps({"report_date": "2024-12-31", "sections": {"mdna": [
            {"id": f"a#mdna-p{n}", "text": text} for n, text in enumerate(texts, 1)]}}), "utf-8")
        return References(tmp_path)

    assert _wrong(folder("(In millions, except share data)", "We paid $300.0 cash at closing."), "首付 3.00 亿美元", "a#mdna-p2") == []
    unit, bare = "(Dollars in millions, except share and per share data)", "Impairment charges were $357.1 in 2024."
    assert _wrong(folder(unit, bare), "减值 3.571 亿美元", "a#mdna-p2") == []
    assert _wrong(folder(unit, bare), "减值 3.671 亿美元", "a#mdna-p2")
    # A filing that writes "million" in its text means its bare dollars as they stand.
    worded = folder(unit, "A fee of $500 is due.", "Sales were $12 million and costs $7 million.")
    assert _wrong(worded, "费用 5.00 亿美元", "a#mdna-p2")


def test_lines_placed_on_a_page_are_read_as_the_paragraph_they_form() -> None:
    def page(*lines):
        body = "".join(f'<div style="line-height:10pt;position:absolute;top:{top}pt"><span>{text}</span></div>' for top, text in lines)
        return parse_document(f"<html><body>{body}</body></html>".encode())[0]

    assert page((100, "Our Specialty generated $1,024.0"), (112, "million of fees, a year-"), (124, "over-year rise."), (146, "Costs rose.")) == [
        "Our Specialty generated $1,024.0 million of fees, a year-over-year rise.", "Costs rose."]
    # A bullet, an item heading and the top of the next page each start anew.
    assert page((100, "We offer:"), (112, "• brokerage"), (124, "Item 7. Discussion"), (136, "Overview of the year"), (90, "Next page")) == [
        "We offer:", "• brokerage", "Item 7. Discussion", "Overview of the year", "Next page"]


@pytest.mark.parametrize(("calc", "value"), [
    ("59.53 + 34.81 = 94.34 亿美元", 94.34e8),
    ("5,953 + 3,481 = 9,434", 9434e6),  # bare figures, in the unit of the filing
    ("(5953 + 3481) / 5953 = 158.5%", 1.58475),
    ("102.8% - 95.5% = 7.3个百分点", 0.073),
    ("59.53 + 34.81 = 95.34 亿美元", None),  # added up wrong
    ("59.53 + 44.81 = 104.34 亿美元", None),  # starts from a figure nobody cited
    ("0 - 59.53 = -59.53 亿美元", None),  # a sign turned, nothing worked out
    ("59.53 亿美元", None),
    ("59.53 / 34.81 - 1 = 71.0%", 0.7101),  # a 1 is part of the method
    ("5,953,000 千美元 - 3,481,000 千美元 = 2,472,000 千美元 ≈ 24.72 亿美元", 24.72e8),
    ("59.53 / 34.81 = 1.71（倍）", 1.7101),
    ("9.00 + 34.81 = 43.81 亿美元", 43.81e8),  # but a 9.00 is a figure
    ("6,150,104 / 5,353,189 - 1 = 14.9%", 0.14887),  # counts the cited text prints
    ("6,150,104 / 5,353,188 - 1 = 14.9%", None),
    ("__import__('os') = 1", None),
])
def test_a_calculation_counts_only_when_its_figures_are_cited_and_its_sum_is_right(calc, value) -> None:
    got = calculated([5953e6, 3481e6, 9e8, 1.028, 0.955], [calc], "6,150,104 total visits compared to 5,353,189")
    assert got == ([] if value is None else [pytest.approx(value, rel=1e-4)])


def test_a_figure_the_writer_worked_out_passes_with_its_calculation(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["", "2024", "2023"], ["Florida", "310", "300"], ["Georgia", "225", "220"], ["Total branches", "1,247", "1,250"]], heading="")
    claim = {"text": "两州分行约占全部的 42.9%", "sources": ["a#table-p1"]}
    calc = ["(310 + 225) / 1247 = 42.9%"]
    assert check_claims(refs, "business", [claim])
    assert check_claims(refs, "business", [{**claim, "calc": calc}]) == []
    assert check_claims(refs, "business", [{**claim, "text": "两州分行约占全部的 44.9%", "calc": calc}])
    assert check_claims(refs, "business", [{**claim, "calc": ["(310 + 245) / 1247 = 44.5%"], "text": "两州分行约占全部的 44.5%"}])


def test_figures_as_filings_print_them() -> None:
    assert 23374e6 in paragraph_numbers("to a net debt position of $23,374m at 31 December")
    fell = paragraph_numbers("up 2.5%, despite a $144.8 million, or 6.2%, decrease in average loans outstanding")
    assert -144.8e6 in fell and -0.062 in fell
    assert [n["value"] for n in text_numbers("截至 2025-11-30，98% 的地块")] == [pytest.approx(0.98)]
    assert [n["value"] for n in text_numbers("约 1，250 亿美元")] == [pytest.approx(1250e8)]
    page = "<table>" + "".join(f"<tr><td>{a}</td><td>{b}</td><td>{c}</td></tr>" for a, b, c in (
        ("Patient revenue", "(1.8", ")%"), ("Other revenue", "11.3", "%"), ("Provision", "(24.1", ")%"))) + "</table>"
    assert parse_document(f"<html><body>{page}</body></html>".encode())[1][0]["rows"][0] == ["Patient revenue", "(1.8)%"]


def test_every_item_of_a_list_of_decreases_fell() -> None:
    told = paragraph_numbers("including decreases of $536 million in after-tax investment gains and $339 million in underwriting profit, "
                             "partially offset by a $28 million increase in investment income.")
    assert {-536e6, -339e6} <= set(told) and -28e6 not in told
    assert -79e6 in paragraph_numbers("Our underwriting profit of $501 million was $79 million less than in 2024.")
    assert -24e6 not in paragraph_numbers("decreases of $657 million from gains, partially offset by an increase of $20 million from fees and $24 million from income")


def test_a_tax_charge_in_brackets_is_told_by_its_size_and_a_loss_is_not(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["(in millions)", "2026", "2025"], ["Income tax provision", "(117.6)", "(37.4)"], ["Loss before income taxes", "(50.2)", "(61.0)"],
                                  ["Deferred income taxes", "(17.1)", "(26.8)"]])
    assert _wrong(refs, "所得税费用从 0.374 亿美元升至 1.176 亿美元", "a#table-p1:r2c3", "a#table-p1:r2c2") == []
    assert _wrong(refs, "所得税费用为 1.276 亿美元", "a#table-p1:r2c2")
    assert _wrong(refs, "利润为 0.502 亿美元", "a#table-p1:r3c2")
    assert _wrong(refs, "递延所得税变动为 0.171 亿美元", "a#table-p1:r4c2")


def test_one_measure_is_added_up_over_the_years_cited(tmp_path) -> None:
    facts = [("dividends", f"{y}-12-31", v) for y, v in ((2023, 30.91e8), (2024, 13.02e8), (2025, 15.32e8))]
    facts += [("net_income", f"{y}-12-31", v) for y, v in ((2023, 9.33e8), (2024, 10.77e8), (2025, 16.45e8))]
    facts += [("assets", "2025-12-31", 1645.72e8), ("equity", "2025-12-31", 159.45e8), ("debt", "2025-12-31", 371.02e8)]
    refs = _folder(tmp_path, facts)
    ids = [f"a:{m}:{end}" for m, end, _ in facts]
    assert _wrong(refs, "2023 至 2025 年分红合计 59.25 亿美元，高于同期净利润 36.55 亿美元", *ids) == []
    assert _wrong(refs, "2023 至 2025 年分红合计 58.25 亿美元", *ids)


def test_a_calculation_stays_with_its_sentence_to_the_sealed_report() -> None:
    from ptc_agent.agent.middleware.background_subagent.workflow.research_host import _clean_claims, _clean_judgments

    calc = ["(310 + 225) / 1247 = 42.9%"]
    claims = _clean_claims([{"text": "两州占 42.9%", "sources": ["a"], "calc": calc}, {"text": "其他", "sources": ["a"], "calc": "bad"}])
    assert [c.get("calc") for c in claims] == [calc, None]
    assert filter_analysis({"business": claims}, {"a"})[0]["business"][0]["calc"] == calc
    drafts = _clean_judgments([{"statement": "两州占 42.9%", "sources": ["a"], "calc": calc}])
    assert filter_judgments(drafts, [], {"a"})[0][0]["calc"] == calc
    assert cited_line({"sources": ["a"], "calc": calc}) == "〔来源：a；算式：(310 + 225) / 1247 = 42.9%〕"
    assert cited_line({"sources": ["a"]}) == "〔来源：a〕"


def _read(text):
    return [(n["kind"], pytest.approx(n["value"])) for n in text_numbers(text)]


def test_a_unit_told_once_after_a_list_belongs_to_each_of_its_figures() -> None:
    assert _read("Q1 至 Q3 收入为 4.26、4.25、-4.31 亿美元") == [("amount", 4.26e8), ("amount", 4.25e8), ("amount", -4.31e8)]
    assert _read("市销率从 7.75 升至 8.60 倍") == [("multiple", 7.75), ("multiple", 8.60)]
    assert _read("现金 40.66→10.99亿美元") == [("amount", 40.66e8), ("amount", 10.99e8)]
    # A year or a rank has no decimal; words between two figures part them.
    assert _read("2024、2025 年收入 5.10 亿美元") == [("amount", 5.10e8)]
    assert _read("每股 1.30，收入 5.10 亿美元") == [("amount", 5.10e8)]


def test_basis_points_and_traditional_characters_are_read() -> None:
    assert _read("毛利率升 190 个基点") == [("ratio", 0.019)] and text_numbers("升 50基点")[0]["points"]
    assert _read("市值 1377.13億美元") == [("amount", 1377.13e8)]


def test_a_wrong_figure_in_a_list_is_found(tmp_path) -> None:
    refs = _folder(tmp_path, [("revenue", "2023-12-31", 426e6), ("revenue", "2024-12-31", 425e6), ("revenue", "2025-12-31", 431e6)])
    cited = [f"a:revenue:{y}-12-31" for y in (2023, 2024, 2025)]
    assert _wrong(refs, "收入依次为 4.26、4.25、4.31 亿美元", *cited) == []
    assert any("4.52" in p for p in _wrong(refs, "收入依次为 4.26、4.52、4.31 亿美元", *cited))


def test_the_number_of_things_must_stand_in_the_source(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["State", "Branches", "Employees (in thousands)"], ["Florida", "270", "17.9"], ["Tennessee", "194", "12.3"]])
    assert _wrong(refs, "佛罗里达 270 家、田纳西 194 家网点，约 1.79 万名员工", "a#table-p1") == []
    assert any("280 家" in p for p in _wrong(refs, "佛罗里达 280 家网点", "a#table-p1"))
    assert _wrong(refs, "佛罗里达 270 家网点", "a#table-p1:r2c2") == []
    # Few enough for the writer to have counted, or no things at all.
    assert _wrong(refs, "两州共 2 家子公司，3 家合资公司", "a#table-p1") == []
    claim = {"text": "两州合计 464 家网点", "sources": ["a#table-p1"], "calc": ["270 + 194 = 464"]}
    assert check_claims(refs, "trends", [claim]) == []


def test_a_sum_named_as_a_fact_is_the_calculated_one(tmp_path) -> None:
    quarters = [{"label": f"FY2025 Q{n}", "end": f"2025-0{3 * n}-30", "values": {"revenue": {"value": 1e8 * n, "sources": [f"q{n}"]}}} for n in (1, 2, 3)]
    aliases = fact_aliases([], {}, quarters)
    assert aliases["fact:revenue:FY2025Q1-Q3:sum"]["value"] == aliases["calc:revenue:FY2025Q1-Q3:sum"]["value"] == 6e8


def test_a_fall_told_once_holds_for_each_figure_after_it(tmp_path) -> None:
    told = "The decrease was driven by a decline in the commercial portfolio of $947 million and the consumer portfolio of $539 million, partially offset by an increase in investor loans of $605 million."
    found = paragraph_numbers(told)
    assert -947e6 in found and -539e6 in found and -605e6 not in found
    refs = _folder(tmp_path, rows=[["Region", "2025", "Change %"], ["APAC", "100", "(5.6)%"], ["Americas", "90", "(2.7)%"], ["EMEA", "80", "(4.4)%"]])
    assert _wrong(refs, "亚太、美洲和欧洲收入分别下降 5.6%、2.7% 和 4.4%", "a#table-p1") == []
    assert _wrong(refs, "亚太收入下降 5.6%，美洲增长 2.7%", "a#table-p1")


def test_a_rough_figure_does_not_meet_another_s_minus_by_chance(tmp_path) -> None:
    refs = _folder(tmp_path, [("operating_cashflow", "2025-12-31", -5.2e8)])
    refs.paragraphs["a#mdna-p1"], refs.kind_of["a#mdna-p1"] = "an upfront payment of $500.0 million", "paragraph:mdna"
    assert _wrong(refs, "收到 5 亿美元预付款", "a:operating_cashflow:2025-12-31", "a#mdna-p1") == []
    assert _wrong(refs, "经营现金流 5.20 亿美元", "a:operating_cashflow:2025-12-31")


def test_the_points_after_two_rates_are_their_difference(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["", "2023", "2025"], ["Debt ratio", "88.5%", "88.0%"]])
    assert _wrong(refs, "资产负债率由 88.5% 降至 88.0%（-0.5 个百分点）", "a#table-p1") == []
    assert _wrong(refs, "资产负债率由 88.5% 降至 88.0%（-1.5 个百分点）", "a#table-p1")


def test_the_figures_of_the_evidence_against_are_checked_too(tmp_path) -> None:
    from src.company_research.check import check_claims

    refs = _folder(tmp_path, [("debt", "2025-12-31", 5.0e9), ("cash", "2025-12-31", 2.0e9)])
    claim = {"text": "现金 20.00 亿美元", "sources": ["a:cash:2025-12-31"], "view": True}
    fine, wrong = ({**claim, "counter": {"text": f"债务 {n} 亿美元", "sources": ["a:debt:2025-12-31"]}} for n in ("50.00", "56.00"))
    assert check_claims(refs, "trends", [fine]) == []
    assert [i["field"] for i in check_claims(refs, "trends", [wrong])] == ["counter"]


@pytest.mark.parametrize(("text", "right"), [
    ("单季净利率 43.6%", "单季净利率 43.7%"),  # 43.66% cut off instead of rounded
    ("单季净利率 43.7%", "单季净利率 43.7%"),
    ("单季净利率超过 43.6%", "单季净利率超过 43.6%"),
    ("单季净利率 42.6%", "单季净利率 42.6%"),  # wrong by more: for the writer to put right
])
def test_a_percentage_cut_off_at_its_last_digit_is_rounded_by_the_program(tmp_path, text, right) -> None:
    refs = _folder(tmp_path, [("net_income", "2026-09-30", 163_376_000), ("revenue", "2026-09-30", 374_183_000)])
    claims = [{"text": text, "sources": ["a:net_income:2026-09-30", "a:revenue:2026-09-30"]}]
    _, fixes, after = check_and_repair(refs, "trends", claims)
    assert after[0]["text"] == right
    assert [f.get("text") for f in fixes] == ([right] if right != text else [])


@pytest.mark.parametrize(("text", "wrong"), [
    ("前九个月存货占用现金 1.91 亿美元（上年同期 0.73 亿）", False),
    ("前九个月存货占用现金 1.91 亿美元，上年同期为 0.73 亿", False),
    ("前九个月存货占用现金 1.91 亿美元（上年同期 0.74 亿）", True),
])
def test_the_year_before_is_told_the_way_of_the_figure_it_is_set_against(tmp_path, text, wrong) -> None:
    refs = _folder(tmp_path, rows=[["Cash flows from operating activities", "2024", "2023"], ["Inventories", "(191)", "(73)"]])
    assert bool(_wrong(refs, text, "a#table-p1:r2c2", "a#table-p1:r2c3")) is wrong


def test_an_item_the_table_always_prints_as_a_minus_is_told_by_its_size(tmp_path) -> None:
    refs = _folder(tmp_path, rows=[["", "2024", "2023"], ["Unallocated corporate items", "(410)", "(253)"], ["Segment income", "(300)", "(200)"]])
    assert _wrong(refs, "总部未分摊项目 4.10 亿美元（上年 2.53 亿）", "a#table-p1:r2c2", "a#table-p1:r2c3") == []
    assert _wrong(refs, "分部利润 3.00 亿美元", "a#table-p1:r3c2")


@pytest.mark.parametrize(("text", "value"), [
    ("During the nine months ended August 31, 2026 and 2025, cash used in operating activities totaled $822 million and $1.5 billion, respectively", -822e6),
    ("United decreased its interest-bearing deposit balance at the FRB by $668 million to $1.57 billion", -668e6),
])
def test_cash_used_and_a_balance_brought_down_are_a_minus_too(text, value) -> None:
    assert value in paragraph_numbers(text)


def test_cash_provided_is_no_minus() -> None:
    assert paragraph_numbers("cash provided by operating activities was $822 million, against cash used in investing of $90 million")[:1] == [822e6]
    assert -822e6 not in paragraph_numbers("cash provided by operating activities was $822 million")


def test_the_reader_is_told_which_item_a_part_lacks() -> None:
    rows = [{"label": "收入及其增长", "applicable": True, "covered": True}, {"label": "资产负债结构", "applicable": True, "covered": False},
            {"label": "赔付", "applicable": False, "covered": None}]
    assert _pending_name("trends", {"coverage": {"trends": rows}}) == "财务趋势（没写到：资产负债结构）"
    assert _pending_name("trends", {"coverage": {"trends": rows[1:]}}) == "财务趋势"
    assert _pending_name("judgments", {}) == "核心判断"


def test_a_rate_worked_out_of_rounded_amounts_is_put_right(tmp_path) -> None:
    refs = _folder(tmp_path, [("net_income", "2026-09-30", 384_281_000), ("net_income", "2025-09-30", 335_775_000)])
    claim = {"text": "前三季净利合计 3.84 亿，同比增 14.3%", "sources": ["a:net_income:2026-09-30", "a:net_income:2025-09-30"], "calc": ["3.84 / 3.36 - 1 = 14.3%"]}
    assert check_and_repair(refs, "trends", [claim])[2][0]["text"] == "前三季净利合计 3.84 亿，同比增 14.4%"


def test_a_move_between_two_equal_figures_is_sent_back() -> None:
    assert wrong_way("总资产收益率从 1.0% 升至 1.0%")
    assert not wrong_way("总资产收益率从 0.97% 升至 1.04%")
