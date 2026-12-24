"""The company's own non-GAAP reconciliations: only what adds up is kept."""

import json

from company_research import adjustments
from company_research.evidence import build_evidence, parse_document


def _table(rows, title="Reconciliation of Net income to Adjusted EBITDA"):
    body = "".join("<tr>" + "".join(cell if cell.startswith("<td") else f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<p>{title}</p><p>(in millions, except per share amounts)</p><table>{body}</table>"


def _read(html, facts=None):
    blocks, tables = parse_document(html.encode())
    table = tables[0]
    heading = " / ".join(blocks[max(0, table["at"] - 3): table["at"]])
    return adjustments.read_table(table, source="a#presstable-p1", heading=heading, facts=facts or {})


BY_LINE = [
    ["", "Year Ended December 31, 2024", "Year Ended December 31, 2023"],
    ["Net income", "100", "80"],
    ["Interest expense", "10", "—"],
    ["Income tax expense(1)", "20", "15"],
    ["EBITDA", "130", "95"],
    ["Stock-based compensation", "7", "5"],
    ["Gain on sale", "(2)", "—"],
    ["Adjusted EBITDA", "135", "100"],
    ["Adjusted EBITDA margin", "13.5%", "12.0%"],
]


def test_a_walk_from_net_income_to_the_adjusted_figure_is_read_with_its_subtotal():
    (item,), missed = _read(_table(BY_LINE))
    assert (item["from"], item["to"], missed) == ("Net income", "Adjusted EBITDA", [])
    assert [line["role"] for line in item["lines"]] == ["start", "adjustment", "adjustment", "subtotal", "adjustment", "adjustment", "end"]
    assert item["lines"][2]["label"] == "Income tax expense"
    assert [(c["end"], c["months"], c["unit"], c["scale"]) for c in item["columns"]] == [("2024-12-31", 12, "money", 1e6), ("2023-12-31", 12, "money", 1e6)]
    assert item["lines"][0]["cells"] == ["a#presstable-p1:r2c2", "a#presstable-p1:r2c3"]
    assert item["lines"][1]["cells"][1] is None  # a dash cites nothing


def test_a_column_that_does_not_add_up_is_left_out_and_named():
    rows = [list(r) for r in BY_LINE]
    rows[7][2] = "109"
    (item, ebitda), _ = _read(_table(rows))
    assert item["to"] == "EBITDA" or ebitda["to"] == "EBITDA"
    whole = next(x for x in (item, ebitda) if x["to"] == "Adjusted EBITDA")
    assert len(whole["columns"]) == 1 and "2023" in whole["left_out"][0]


def test_less_holds_until_the_next_heading():
    (item,), _ = _read(_table([
        ["", "Three Months Ended March 31, 2025"], ["Income from operations", "10"], ["Less:"], ["Licensing revenue", "4"],
        ["Add:"], ["Depreciation", "6"], ["Pre-opening costs", "3"], ["Restaurant-level profit", "15"],
    ], "A reconciliation of Restaurant-level profit to Income from operations"))
    assert [(line["label"], line["sign"]) for line in item["lines"][1:-1]] == [("Licensing revenue", -1), ("Depreciation", 1), ("Pre-opening costs", 1)]


def test_measures_in_columns_keep_their_headings_when_a_cell_is_missing_or_hidden():
    hidden = '<td colspan="3" style="display:none"></td>'
    (item,), _ = _read(_table([
        ["", "Year Ended December 31, 2024"],
        ["", "Operating income", "Effective tax rate", "Net income"],
        ["Reported (GAAP)", "50", "20.0%", hidden, "40"],
        ["Restructuring", "5", "<td></td>", "4"],
        ["Comparable (Non-GAAP)", "55", "20.1%", hidden, "44"],
    ], "Reconciliation of GAAP and Non-GAAP Financial Measures"))
    assert [c["measure"] for c in item["columns"]] == ["Operating income", "Net income"]
    assert item["lines"][-1]["values"] == [55.0, 44.0]


def test_side_by_side_columns_are_read_as_one_table():
    (item,), _ = _read(_table([
        ["", "As reported", "Amortization", "Restructuring", "Adjusted"],
        ["Operating income", "50", "5", "2", "57"], ["Net income", "40", "4", "1", "45"],
    ], "Non-GAAP results, year ended December 31, 2024"))
    assert [c["measure"] for c in item["columns"]] == ["Operating income", "Net income"]
    assert [line["label"] for line in item["lines"]][1:3] == ["Amortization", "Restructuring"]


def test_the_starting_figure_must_be_the_tagged_one():
    facts = {("2024-12-31", 12): [("NetIncomeLoss", "money", 100e6), ("OtherThing", "money", 80e6)], ("2023-12-31", 12): [("NetIncomeLoss", "money", 81e6)]}
    (item,), _ = _read(_table(BY_LINE), facts)
    assert [c["xbrl"]["status"] for c in item["columns"]] == ["agrees"]
    assert "XBRL" in item["left_out"][0]


def test_a_tag_with_another_name_that_holds_the_value_proves_nothing():
    column = {"end": "2024-12-31", "months": 12, "measure": "Net income", "part": ""}
    assert adjustments._tagged({("2024-12-31", 12): [("InterestExpense", "money", 5.0)]}, column, 5.0, "money")["status"] == "not_compared"


def test_growth_rates_forecasts_and_parts_of_debt_are_no_reconciliation():
    assert _read(_table([["", "2024"], ["Reported Operating Income", "5"], ["Currency", "2"], ["Comparable Operating Income (Non-GAAP)", "7"]]).replace("(in millions, except per share amounts)", "Percent"))[0] == []
    assert _read(_table(BY_LINE, "Full-year 2025 guidance reconciliation"))[0] == []
    debt = [["", "2024", "2023"], ["Total long-term debt", "50", "40"], ["Less current portion", "5", "4"], ["Long-term debt, excluding current portion", "45", "36"]]
    assert _read(_table(debt, "Debt"))[0] == []


def test_a_release_with_many_tables_keeps_old_ids_and_its_late_reconciliation(tmp_path):
    plain = "<table>" + "".join(f"<tr><td>Row {i}</td><td>{i + 10}</td><td>{i + 20}</td></tr>" for i in range(4)) + "</table>"
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw/a-1.html").write_text("<p>Quarter</p>" + plain * 25 + _table(BY_LINE))
    (tmp_path / "sources.json").write_text(json.dumps([{"id": "a-1", "form": "8-K", "reportDate": "2025-02-01", "url": "u"}]))
    built = build_evidence(tmp_path)
    tables = json.loads((tmp_path / "evidence/a-1.json").read_text())["sections"]["presstable"]
    assert [t["id"] for t in tables][-2:] == ["a-1#presstable-p20", "a-1#presstable-p21"]
    assert not {"spans", "context"} & set(tables[-1])
    (item,) = adjustments.load(tmp_path)["items"]
    assert built["adjustments"] == 1 and item["source"] == "a-1#presstable-p21"
    ids = set(json.loads((tmp_path / "evidence/ids.json").read_text()))
    assert {c for line in item["lines"] for c in line["cells"] if c} <= ids


def test_the_report_and_the_brief_show_them_and_say_when_there_is_none(tmp_path):
    from company_research import report
    from company_research.briefs import adjusted_table

    test_a_release_with_many_tables_keeps_old_ids_and_its_late_reconciliation(tmp_path)
    data = adjustments.load(tmp_path)
    sources = report.Sources("Co", {"a-1": {"form": "8-K", "url": "u", "accepted": "2025-02-01"}}, {}, {}, {}, {})
    html = report.render_adjustments(data, sources)
    assert "Adjusted EBITDA" in html and "一次性" in html and "百万" in html and "135" in html
    assert "公司未披露" in report.render_adjustments({"items": [], "unmatched": []}, sources)
    lines, ids = adjusted_table(tmp_path)
    assert "a-1#presstable-p21:r8c2" in ids and any("非 GAAP" in line for line in lines)


def test_a_subtotal_of_the_income_statement_is_no_adjustment():
    """A real estate trust's income statement: every line is a GAAP figure."""
    rows = [["", "2023", "2022"], ["Rental revenues", "900", "800"], ["Operating income before gains on real estate transactions, net", "300", "250"],
            ["Gains on dispositions of land", "40", "30"], ["Operating income", "340", "280"]]
    found, _ = _read(_table(rows, "Reconciliation of segment results to operating income"))
    assert found == []


def test_thousands_parted_with_a_space_are_figures():
    rows = [["(USD millions)", "2023", "2022"], ["Operating income", "9 769", "7 946"], ["Depreciation", "916", "967"], ["Impairments", "(1 142)", "711"],
            ["EBITDA", "9 543", "9 624"]]
    (item,), _ = _read(_table(rows, "EBITDA"))
    assert item["to"] == "EBITDA" and [c["heading"] for c in item["columns"]] == ["2023", "2022"]
    assert [line["values"][0] for line in item["lines"]] == [9769, 916, -1142, 9543]


def test_a_sentence_is_checked_against_such_a_figure():
    from company_research.check import paragraph_numbers

    assert 1394e6 in paragraph_numbers("Net sales were USD 1 394 million (2022: USD 26 915 million).")
    assert 26915e6 in paragraph_numbers("Net sales were USD 1 394 million (2022: USD 26 915 million).")
    assert 941e6 in paragraph_numbers("In 2024 941 million doses were sold.")
