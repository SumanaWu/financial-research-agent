"""Extra line items, the measures built on them, and the anomalies the analysis must explain."""

import json

from openpyxl import load_workbook

from test_pipeline import ACC, RECALC_ENGINE, XLSX_SCRIPTS, bundle
from src.company_research.check import References, coverage, coverage_items
from src.company_research.cli import prepare, write
from src.company_research.core import anomalies, calculate


def obs(metric, value, end="2024-09-28", acc=ACC):
    return {"metric": metric, "value": value, "end": end, "source_id": f"{acc}:Tag:{metric}:{end}",
            "accession": acc, "unit": "USD", "published_at": "2024-11-01T12:00:00Z", "tag": "Tag"}


def test_measures_from_the_extra_line_items():
    values = {"revenue": 400, "net_income": 100, "equity": 50, "operating_cashflow": 120, "capex": 20,
              "cost_of_revenue": 220, "operating_income": 120, "d_and_a": 10, "cash": 60, "debt": 100,
              "buybacks": 70, "sbc": 12}
    row = calculate([obs(m, v) for m, v in values.items()])[0]
    assert row["gross_profit"] == 180 and row["gross_profit_derived"] is True
    assert row["gross_margin"] == 0.45
    assert row["operating_margin"] == 0.3
    assert row["ebitda"] == 130
    assert row["net_debt"] == 40
    assert row["roe"] == 2.0
    # No dividend tag: buybacks alone are returned.
    assert row["shareholder_return"] == 70 and row["payout_of_fcf"] == 0.7
    assert row["sbc_ratio"] == 0.03


def test_missing_items_leave_their_measures_empty_and_are_not_gaps():
    row = calculate([obs("revenue", 100), obs("net_income", 10)])[0]
    for key in ("gross_margin", "operating_margin", "ebitda", "net_debt", "payout_of_fcf", "sbc_ratio"):
        assert row[key] is None


def test_anomalies_need_a_large_swing_that_matters_to_revenue():
    rows = [
        {"period": "2023-12-31", "revenue": 1000, "operating_cashflow": 100, "net_income": 100, "capex": 10},
        {"period": "2024-12-31", "revenue": 1000, "operating_cashflow": 40, "net_income": 120, "capex": 18},
    ]
    found = anomalies(rows)
    assert [(a["metric"], a["period"], a["change"]) for a in found] == [("operating_cashflow", "2024-12-31", -0.6)]


def test_an_anomaly_is_on_the_trends_checklist_until_figure_and_reason_are_cited(tmp_path):
    bundle(tmp_path)
    prepare(tmp_path, xlsx_scripts=None)
    write(tmp_path / "anomalies.json", [{"metric": "operating_cashflow", "period": "2024-09-28", "previous_period": "2023-09-30",
                                         "value": 25, "previous": 60, "change": -0.58}])
    refs = References(tmp_path)
    keys = [i["key"] for i in coverage_items(refs, "trends")]
    assert "anomaly:operating_cashflow:2024-09-28" in keys
    figure = f"{ACC}:Tag:operating_cashflow"
    only_figure = coverage(refs, "trends", [{"text": "x", "sources": [figure]}])
    assert any("异常变动" in m for m in only_figure["missing"])
    both = coverage(refs, "trends", [{"text": "x", "sources": [figure, f"{ACC}#mdna-p1"]}])
    assert not any("异常变动" in m for m in both["missing"])


def test_the_workbook_carries_the_new_measures_as_formulas(tmp_path):
    bundle(tmp_path)
    data = json.loads((tmp_path / "observations.json").read_text())
    data += [obs("cost_of_revenue", 55, acc=ACC) | {"source_id": f"{ACC}:Tag:cost_of_revenue"},
             obs("operating_income", 30) | {"source_id": f"{ACC}:Tag:operating_income"},
             obs("d_and_a", 4) | {"source_id": f"{ACC}:Tag:d_and_a"}]
    write(tmp_path / "observations.json", data)
    result = prepare(tmp_path, xlsx_scripts=str(XLSX_SCRIPTS) if RECALC_ENGINE else None)
    sheet = load_workbook(tmp_path / "research.xlsx")["Metrics"]
    assert [c.value for c in sheet[1]][6:9] == ["Gross margin", "Operating margin", "EBITDA"]
    assert str(sheet["G2"].value).startswith("=IF(") and str(sheet["I2"].value).startswith("=IF(")
    if RECALC_ENGINE:
        assert result["workbook"]["recalc"] == "success"
        assert not result["workbook"].get("total_errors")
        values = load_workbook(tmp_path / "research.xlsx", data_only=True)["Metrics"]
        assert abs(values["G2"].value - 0.45) < 1e-9 and values["I2"].value == 34


TABLE_FILING = b"""<html><body><p>Item 7. Management's Discussion and Analysis</p>
<p>Net sales by category were as follows (in millions):</p>
<table><tr><td></td><td>2024</td><td>Change</td><td>2023</td></tr>
<tr><td>iPhone</td><td>$</td><td>201,183</td><td>&#8212;</td><td>%</td><td>$</td><td>200,583</td></tr>
<tr><td>Services</td><td>$</td><td>96,169</td><td>13</td><td>%</td><td>$</td><td>85,200</td></tr>
<tr><td>Total net sales</td><td>$</td><td>391,035</td><td>2</td><td>%</td><td>$</td><td>383,285</td></tr></table>
<table><tr><td>Item 8.</td><td>Financial Statements</td></tr><tr><td>Item 9.</td><td>Changes</td></tr><tr><td>Item 9A.</td><td>Controls</td></tr></table>
<p>Services net sales increased during 2024 compared to 2023 primarily due to higher advertising revenue.</p>
<p>Item 8. Financial Statements</p></body></html>"""


def test_data_tables_are_kept_beside_unchanged_paragraphs():
    from src.company_research.evidence import parse_document, split_sections, text_blocks

    blocks, tables = parse_document(TABLE_FILING)
    assert blocks == text_blocks(TABLE_FILING)  # paragraph IDs do not move
    sections = split_sections(blocks, "10-K", tables)
    assert [p["text"][:8] for p in sections["mdna"]] == ["Net sale"]  # the layout table holds Item 8
    (table,) = sections["table"]
    assert table["within"] == "mdna" and "in millions" in table["heading"]
    assert table["rows"][2] == ["Services", "96,169", "13%", "85,200"]


def test_a_number_cited_from_a_table_is_checked_against_it(tmp_path):
    from src.company_research.check import References, check_claims

    bundle(tmp_path)
    (tmp_path / "raw" / f"{ACC}.html").write_bytes(TABLE_FILING)
    prepare(tmp_path, xlsx_scripts=None)
    trends = (tmp_path / "briefs" / "trends.md").read_text()
    assert f"[{ACC}#table-p1] 表格" in trends
    refs = References(tmp_path)
    good = check_claims(refs, "trends", [{"text": "服务收入 961.69 亿美元，增长 13%。", "sources": [f"{ACC}#table-p1"]}])
    assert not [i for i in good if "对不上" in i["problem"]]
    bad = check_claims(refs, "trends", [{"text": "服务收入 990 亿美元。", "sources": [f"{ACC}#table-p1"]}])
    assert any("990" in i["problem"] for i in bad)


def test_a_question_gets_a_brief_a_check_and_a_numbered_answer(tmp_path):
    from src.company_research.question import check_answer, question_brief, question_terms, render_answer

    assert {"services", "gross margin"} <= set(question_terms("服务业务的毛利率怎么变的？"))
    bundle(tmp_path)
    prepare(tmp_path, xlsx_scripts=None)
    folder = tmp_path / "answers" / "q1734567890123"
    folder.mkdir(parents=True)
    write(folder / "question.json", {"question": "服务收入为什么增长？"})
    brief = question_brief(tmp_path, "q1734567890123")
    text = (folder / "brief.md").read_text()
    assert brief["paragraphs"] >= 1 and f"[{ACC}#mdna-p1]" in text and "研究简报" in text
    write(folder / "draft.json", {"claims": [
        {"text": "服务收入增长带动净销售额上升。", "sources": [f"{ACC}#mdna-p1"]},
        {"text": "收入 3 亿美元。", "sources": [f"{ACC}:Tag:revenue"]},
    ]})
    issues = check_answer(tmp_path, "q1734567890123")["issues"]
    assert [i["claim"] for i in issues] == [1]
    write(folder / "notes.json", {"checked": True, "unverified": ["收入 3 亿美元。"]})
    write(folder / "draft.json", {"claims": [{"text": "服务收入增长带动净销售额上升。", "sources": [f"{ACC}#mdna-p1"]}]})
    answer = render_answer(tmp_path, "q1734567890123")
    assert answer["markdown"].startswith("服务收入增长带动净销售额上升。[1]")
    assert "[1] " in answer["markdown"] and "未能核实" in answer["markdown"]
    assert (folder / "answer.md").is_file()
