"""Evidence briefs and the program check."""

import json

from test_pipeline import ACC, bundle
from src.company_research.briefs import fit, focus_terms, select_paragraphs
from src.company_research.check import References, check_claims, matches, run_check, text_numbers
from src.company_research.cli import finalize, prepare, write

REV = f"{ACC}:Tag:revenue"
NI = f"{ACC}:Tag:net_income"


def prepared(tmp_path, **request):
    bundle(tmp_path)
    if request:
        data = json.loads((tmp_path / "request.json").read_text())
        write(tmp_path / "request.json", {**data, **request})
    result = prepare(tmp_path, xlsx_scripts=None)
    (tmp_path / "analysis").mkdir(exist_ok=True)
    return result


def test_prepare_writes_briefs_and_returns_the_section_list(tmp_path):
    result = prepared(tmp_path)
    assert result["sections"] == ["business", "trends", "risks"]
    files = sorted(p.name for p in (tmp_path / "briefs").glob("*.md"))
    assert files == ["business.md", "common.md", "judgments.md", "risks.md", "trends.md"]
    common = (tmp_path / "briefs" / "common.md").read_text()
    assert REV in common and "1.00" not in common.split(REV)[0][-5:]
    assert "收入" in common and ACC in common
    risks = (tmp_path / "briefs" / "risks.md").read_text()
    assert f"[{ACC}#risk-p1]" in risks and "intense competition" in risks
    assert "本段必须覆盖" in risks
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    assert "briefs/common.md" in manifest


def test_briefs_are_deterministic(tmp_path):
    prepared(tmp_path)
    first = {p.name: p.read_text() for p in (tmp_path / "briefs").glob("*")}
    prepare(tmp_path, xlsx_scripts=None)
    second = {p.name: p.read_text() for p in (tmp_path / "briefs").glob("*")}
    assert first == second


def test_review_briefs_carry_the_cited_paragraphs(tmp_path):
    bundle(tmp_path)
    (tmp_path / "analysis").mkdir()
    write(tmp_path / "analysis" / "base_judgments.json", [{"id": "J2", "statement": "Competition hurts.", "sources": [f"{ACC}#risk-p2"]}])
    prepare(tmp_path, xlsx_scripts=None)
    brief = (tmp_path / "briefs" / "review-J2.md").read_text()
    assert "Competition hurts." in brief and f"[{ACC}#risk-p2]" in brief
    assert not (tmp_path / "briefs" / "judgments.md").exists()


def test_focus_terms_move_matching_paragraphs_first():
    filings = [{"accession": "a", "form": "10-K", "report_date": "2024-09-28", "sections": {"mdna": [
        {"id": "a#mdna-p1", "heading": "", "text": "Products revenue fell."},
        {"id": "a#mdna-p2", "heading": "", "text": "Services revenue grew strongly."},
    ]}}]
    terms = focus_terms("服务能否弥补 iPhone 放缓 Services")
    assert terms == ["iphone", "services"]
    ordered = select_paragraphs(filings, "trends", terms=terms)
    assert [p["id"] for p in ordered] == ["a#mdna-p2", "a#mdna-p1"]


def test_fit_lists_what_does_not_fit():
    paragraphs = [{"id": f"a#mdna-p{i}", "text": "x" * 100, "heading": ""} for i in range(1, 6)]
    kept, left = fit(paragraphs, budget=400)
    assert len(kept) == 2 and [p["id"] for p in left] == ["a#mdna-p3", "a#mdna-p4", "a#mdna-p5"]


def test_text_numbers_read_chinese_amounts_ratios_and_multiples():
    found = text_numbers("收入 3,910.35 亿美元，同比增长 2.0%，净利率下降 1.5 个百分点，市盈率 40.4 倍，亏损负 12 亿")
    values = [(n["kind"], round(n["value"], 6)) for n in found]
    assert values == [("amount", 391035000000.0), ("ratio", 0.02), ("ratio", -0.015), ("multiple", 40.4), ("amount", -1200000000.0)]


def test_matches_allows_the_rounding_the_text_shows():
    number = text_numbers("增长 2%")[0]
    assert matches(number, [0.024])  # rounds to 2%
    assert not matches(number, [0.04])
    # One digit wrong in the last place is wrong, however large the figure.
    assert not matches(text_numbers("净利率 -474.54%")[0], [-4.7434])


def figures_of(tmp_path, observations, table=None):
    """A folder of plain figures, for what may be worked out of which."""
    write(tmp_path / "observations.json", [
        {"source_id": f"a:{m}:{end}", "metric": m, "end": end, "value": v, "unit": "USD"} for m, end, v in observations
    ])
    if table:
        (tmp_path / "evidence").mkdir()
        rows = "\n".join(" | ".join(r) for r in table)
        write(tmp_path / "evidence" / "a.json", {"report_date": "2024-12-31", "sections": {"table": [
            {"id": "a#table-p1", "heading": "Net sales (in millions)", "text": rows, "rows": table},
        ]}})
    return References(tmp_path)


def wrong(refs, text, *sources):
    return [i["problem"] for i in check_claims(refs, "trends", [{"text": text, "sources": list(sources)}])]


YEARS = [("revenue", "2024-12-31", 50.0e9), ("revenue", "2023-12-31", 40.0e9), ("net_income", "2024-12-31", 9.0e9),
         ("net_income", "2023-12-31", -3.0e9), ("capex", "2023-12-31", 3.8e9)]


def test_a_figure_is_worked_out_only_of_two_that_belong_together(tmp_path):
    refs = figures_of(tmp_path, YEARS)
    r24, r23, n24, n23, c23 = (f"a:{m}:{end}" for m, end, _ in YEARS)
    assert wrong(refs, "收入同比增长 25%，净利率 18%", r24, r23, n24) == []
    # 9.0 / 40.0: this year's profit over last year's revenue is nobody's margin.
    assert "22.5%" in wrong(refs, "净利率 22.5%", r24, r23, n24)[0]
    assert wrong(refs, "净利率 18.1%", r24, n24)  # one digit off
    # A loss is written as a size and filed as a minus.
    assert wrong(refs, "净亏损 30 亿美元", n23) == []
    # A sum needs the word that says so.
    assert wrong(refs, "收入与资本开支合计 438 亿美元", r23, c23) == []
    assert wrong(refs, "收入为 438 亿美元", r23, c23)


def test_a_table_s_figure_brings_its_row_and_column(tmp_path):
    refs = figures_of(tmp_path, [], [["", "2024", "2023", "% change"], ["Alpha", "7,822", "6,035", "30"], ["Beta", "3,033", "2,080", "46"], ["Total", "50,317", "45,440", "11"]])
    said = "Alpha 销售额 78.22 亿美元（同比 +30%），占总额的 15.5%"
    assert wrong(refs, said, "a#table-p1") == []
    assert wrong(refs, said.replace("30%", "46%"), "a#table-p1")  # Beta's
    assert wrong(refs, said.replace("15.5%", "15.7%"), "a#table-p1")


def test_check_flags_unknown_ids_with_a_fix_and_wrong_numbers(tmp_path):
    prepared(tmp_path)
    refs = References(tmp_path)
    issues = check_claims(refs, "trends", [
        {"text": "收入 2 亿美元。", "sources": [REV]},  # the fact is 100 USD
        {"text": "净利率 20%。", "sources": [REV, NI]},
        {"text": "收入 100 美元。", "sources": [f"{ACC}:Tag:2023-01-01"]},
        {"text": "没有引用。", "sources": []},
    ])
    problems = {(i["claim"], i["problem"][:6]) for i in issues}
    assert (0, "数字「2 亿") in problems
    assert not any(i["claim"] == 1 for i in issues)
    assert any(i["claim"] == 2 and "不存在" in i["problem"] for i in issues)
    assert (3, "没有引用") in problems


def test_run_check_reports_coverage(tmp_path):
    prepared(tmp_path)
    write(tmp_path / "analysis" / "trends.json", {"claims": [{"text": "收入 100 美元。", "sources": [REV]}]})
    report = run_check(tmp_path)
    missing = [i["problem"] for i in report["sections"]["trends"]["issues"] if i["claim"] is None]
    assert any("利润率" in m for m in missing) and any("经营现金流" in m for m in missing)
    assert not any("收入及其增长" in m for m in missing)
    assert report["numbers"] == {"checked": 1, "matched": 1}


def test_finalize_writes_quality_and_the_report_explains_the_checks(tmp_path):
    prepared(tmp_path)
    write(tmp_path / "analysis" / "business.json", {"claims": [{"text": "设计手机。", "sources": [f"{ACC}#business-p1"]}]})
    write(tmp_path / "analysis" / "summary.json", {"claims": [{"text": "摘要。", "sources": [f"{ACC}#business-p1"]}]})
    write(
        tmp_path / "analysis" / "quality_inputs.json",
        {
            "first_issues": 3, "program_issues": 2, "verifier_issues": 1, "revised": ["trends"],
            "removed": [{"section": "valuation", "text": "坏句子", "reason": "不支撑"}], "unchecked": [],
            "editor": {"ran": True, "drop": [], "judgment_conflicts": []},
        },
    )
    result = finalize(tmp_path)
    assert result["quality"]["first_issues"] == 3 and result["quality"]["removed"] == 1
    quality = json.loads((tmp_path / "quality.json").read_text())
    assert quality["support_rate"] is None and quality["coverage_rate"] is not None
    # A removed analysis sentence is listed, not left "pending": nothing unchecked was delivered.
    assert "valuation" not in quality["pending"]
    report = (tmp_path / "report.html").read_text()
    assert "执行摘要" in report and "核对说明" in report and "坏句子" in report


def test_supplement_brings_paragraphs_the_brief_did_not_carry(tmp_path):
    from src.company_research.briefs import supplement

    prepared(tmp_path)
    brief = (tmp_path / "briefs" / "business.md").read_text()
    result = supplement(tmp_path, "business", ["competition risk"])
    assert result["paragraphs"] >= 1
    ids = [line.split("]")[0][1:] for line in result["text"].splitlines() if line.startswith("[")]
    assert ids and all(f"[{i}]" not in brief for i in ids)
    assert any("competition" in line.lower() for line in result["text"].splitlines() if line.startswith("["))


def test_a_table_is_shown_with_numbered_rows_wherever_a_writer_reads_it():
    from src.company_research.briefs import MAX_BRIEF_ROWS, evidence_entry

    table = {"id": "a#table-p1", "heading": "Assets", "text": "x", "rows": [["In billions", "2025"], ["Total", "472"]]}
    assert evidence_entry(table, "10-K 2025-12-31 ").splitlines()[1:] == ["r1: In billions | c2: 2025", "r2: Total | c2: 472"]
    long = evidence_entry({**table, "rows": [["a", "1"]] * (MAX_BRIEF_ROWS + 4)})
    assert "还有 4 行" in long.splitlines()[-1]
    assert evidence_entry({"id": "a#mdna-p1", "text": "Sales grew."}) == "[a#mdna-p1] Sales grew."


def test_supplement_says_so_when_nothing_matches(tmp_path):
    from src.company_research.briefs import supplement

    prepared(tmp_path)
    result = supplement(tmp_path, "risks", ["zzzz unobtainium"])
    assert result["paragraphs"] == 0 and "找不到" in result["text"]


def test_price_ids_exist_and_every_cited_fact_is_matched(tmp_path):
    """Price IDs are citable, and a claim citing many facts matches each one,
    not only the first few (AAPL smoke run: 969.95 亿 flagged against its own fact)."""
    ends = ["2022-09-24", "2023-09-30", "2024-09-28"]
    observations = [
        {"source_id": f"{ACC}:{tag}:{end}", "metric": tag, "end": end, "value": value}
        for end, base in zip(ends, (1.0, 1.1, 1.2))
        for tag, value in (("revenue", 3943e8 * base), ("net_income", 998e8 * base), ("liabilities", 3020e8 * base),
                           ("assets", 3527e8 * base), ("equity", 506e8 * base), ("operating_cashflow", 1221e8 * base))
    ]
    metrics = [{"period": end, "revenue_growth": 0.01 * i, "net_margin": 0.25, "free_cashflow": 1e11 + i,
                "cash_conversion": 1.2, "debt_ratio": 0.8} for i, end in enumerate(ends)]
    write(tmp_path / "observations.json", observations)
    write(tmp_path / "metrics.json", metrics)
    write(tmp_path / "valuation.json", {"rows": [{"id": "valuation:as_of", "price": 250.42, "market_cap": 3.785e12, "pe": 40.38}],
                                        "prices": [{"id": "price:AAPL:2024-12-31", "close": 250.42}]})
    refs = References(tmp_path)
    last = observations[-2]  # the last year's equity: far past the first values
    text = f"截止日收盘价 250.42 美元，P/E 40.38 倍；股东权益 {last['value'] / 1e8:.2f} 亿美元。"
    issues = check_claims(refs, "valuation", [
        {"text": text, "sources": ["valuation:as_of", "price:AAPL:2024-12-31", *[o["source_id"] for o in observations]]},
    ])
    assert issues == []


def test_a_year_to_date_fact_behind_a_derived_quarter_keeps_its_own_value(tmp_path):
    """AAPL review: the six-month operating cash flow (538.87 亿) was flagged
    because its ID only carried the derived single-quarter value."""
    ytd = "acc2:NetCashProvidedByUsedInOperatingActivities:2025-03-29"
    q1 = "acc1:NetCashProvidedByUsedInOperatingActivities:2024-12-28"
    write(tmp_path / "quarters.json", {"quarters": [{"label": "FY2025 Q2", "values": {"operating_cashflow": {
        "value": 23952000000, "basis": "derived", "sources": [ytd, q1],
        "parts": [{"source_id": ytd, "value": 53887000000}, {"source_id": q1, "value": 29935000000}],
    }}}]})
    refs = References(tmp_path)
    assert check_claims(refs, "trends", [{"text": "上半年经营现金流 538.87 亿美元。", "sources": [ytd]}]) == []


def test_program_repairs_a_wrong_period_fact_id_only_when_the_numbers_then_match(tmp_path):
    from src.company_research.check import check_and_repair

    prepared(tmp_path)
    observations = json.loads((tmp_path / "observations.json").read_text())
    for end, value in (("2024-09-28", 100), ("2023-09-30", 80)):
        observations.append({"metric": "revenue", "value": value, "end": end, "source_id": f"{ACC}:Revenues:{end}",
                             "accession": ACC, "unit": "USD", "published_at": "2024-11-01T12:00:00Z"})
    write(tmp_path / "observations.json", observations)
    refs = References(tmp_path)
    claims = [
        {"text": "收入 100 美元。", "sources": [f"{ACC}:Revenues:2024-09-29"]},  # nearest real ID holds 100
        {"text": "收入 100 美元。", "sources": [f"{ACC}:Revenues:2023-10-01"]},  # nearest holds 80: not repaired
        {"text": "收入增长。", "sources": [f"{ACC}#mdna-p99"]},  # paragraph IDs are never guessed
    ]
    issues, fixes, repaired = check_and_repair(refs, "trends", claims)
    assert fixes == [{"claim": 0, "sources": [f"{ACC}:Revenues:2024-09-28"],
                      "replaced": {f"{ACC}:Revenues:2024-09-29": f"{ACC}:Revenues:2024-09-28"}}]
    assert repaired[0]["sources"] == [f"{ACC}:Revenues:2024-09-28"] and repaired[1] == claims[1]
    assert not any(i["claim"] == 0 for i in issues)
    assert any(i["claim"] == 1 for i in issues) and any(i["claim"] == 2 for i in issues)
