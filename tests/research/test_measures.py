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
