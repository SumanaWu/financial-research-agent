"""Where a filing puts its sections: combined items, and text after Item 15.

Live runs: of 154 filings of 14 companies, 52 gave a few lines or nothing for
the management discussion or the notes, and the reports were thin for it.
"""

import pytest

from src.company_research.evidence import _headings, split_sections

PROSE = [f"Sentence {n} explains in enough words why the figure of the year moved." for n in range(80)]
STUB = ["The text appears on the pages that follow and is incorporated by reference."]


def _table(at):
    return {"at": at, "rows": [["Cash", "1,234", "1,100"], ["Debt", "9,876", "9,000"]]}


@pytest.mark.parametrize(("heading", "item"), [
    ("Items 1. and 2. Business and Properties.", "1"),
    ("Items 7. and 7A. Management's Discussion and Analysis", "7"),
    ("Item 2.Management's Discussion and Analysis", "2"),
    ("Item 1A.Risk Factors", "1A"),
    ("ITEM 8 — Financial Statements", "8"),
])
def test_an_item_s_heading_is_read_however_it_is_set(heading, item):
    assert _headings([heading]) == [(0, item)]


@pytest.mark.parametrize("text", ["items4", "Items sold in 2025", "Itemized deductions"])
def test_other_words_are_no_heading(text):
    assert _headings([text]) == []


def test_text_after_the_last_item_is_found_under_its_title():
    blocks = [
        "Item 1. Business", *PROSE,
        "Item 7. Management's Discussion and Analysis of Financial Condition and Results of Operations", *STUB,
        "Item 8. Financial Statements and Supplementary Data", *STUB,
        "Item 15. Exhibits, Financial Statement Schedules", "Consolidated Balance Sheets", "Notes to Consolidated Financial Statements", *["An exhibit filed with an earlier report of the company."] * 30,
        "Item 16. Form 10-K Summary",
        "MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION", *[f"Discussion: {p}" for p in PROSE],
        "Report of Independent Registered Public Accounting Firm", *["We have audited the statements of the company named above."] * 5,
        "CONSOLIDATED BALANCE SHEETS", "Cash", "1,234", "NOTES TO CONSOLIDATED FINANCIAL STATEMENTS", *[f"Note: {p}" for p in PROSE],
    ]
    at = blocks.index("CONSOLIDATED BALANCE SHEETS") + 1
    sections = split_sections(blocks, "10-K", [_table(at)])
    assert len(sections["mdna"]) == 80 and all(p["text"].startswith("Discussion: ") for p in sections["mdna"])
    assert not any("exhibit" in p["text"] for p in sections["notes"]) and sum(p["text"].startswith("Note: ") for p in sections["notes"]) == 80
    assert len(sections["notetable"]) == 1 and len(sections["business"]) == 80


def test_an_item_that_holds_its_own_text_keeps_it():
    blocks = [
        "Item 7. Management's Discussion and Analysis", *PROSE, "Item 8. Financial Statements", *PROSE, "Item 9. Changes in Accountants",
        "Management's Discussion and Analysis", *PROSE, *PROSE,
    ]
    assert len(split_sections(blocks, "10-K")["mdna"]) == 80
