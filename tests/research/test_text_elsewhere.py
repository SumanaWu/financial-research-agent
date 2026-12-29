"""Annual reports whose items only say where their text is.

Of 402 filings kept from live runs, UBS and AstraZeneca gave the pointers
themselves as the risk factors and the discussion; of 13 US companies that
file their annual report as exhibit 13, none had its discussion read.
"""

import pytest

from src.company_research import cli
from src.company_research.evidence import (
    _from_lines, _headings, exhibit_needed, numbered_pages, parse_document, parse_pages, split_sections, unread_sections,
)

PROSE = [f"Sentence {n} explains in enough words why the figure of the year moved." for n in range(80)]


def _pages(first, *pages):
    """Printed pages, each with its number at the foot, and the blocks they start at."""
    blocks, breaks = [], []
    for number, page in enumerate(pages, first):
        breaks.append(len(blocks))
        blocks += [*page, f"Annual Report 2025 | {number}"]
    return blocks, breaks[1:]


def _bound_report(pointer, title="Risk factors"):
    """A 20-F whose item 3 points to a page of the report bound with it."""
    filler = [["Our strategy", *PROSE[:5]] for _ in range(6)]
    return _pages(1, ["Item 3. Key Information", pointer, "Item 4. Information on the Company", *PROSE, "Item 9. The Offer"],
                  *filler, [title, *[f"Risk: {p}" for p in PROSE]], *filler)


def test_an_item_that_names_a_page_is_read_there():
    blocks, breaks = _bound_report("Please see Annual Report, Risk factors (8).")
    sections = split_sections(blocks, "20-F", [], breaks)
    assert len(sections["risk"]) == 80 and all(p["text"].startswith("Risk: ") and p["from"] == "pages" for p in sections["risk"])
    assert len(sections["business"]) == 80


def test_a_page_without_the_title_named_is_not_taken():
    blocks, breaks = _bound_report("Please see Annual Report, Risk factors (8).", title="Our people")
    sections = split_sections(blocks, "20-F", [], breaks)
    assert "risk" not in sections and "risk" in unread_sections("20-F", sections)


def test_a_negative_figure_is_no_page():
    blocks = ["Item 7. Management's Discussion and Analysis", *PROSE, "Net change in the annual report (45)", "Item 8. Financial Statements", *PROSE]
    assert len(split_sections(blocks, "10-K", [], [])["mdna"]) == 80


def test_two_runs_of_page_numbers_are_kept_apart():
    front, a = _pages(1, *[["Front matter"]] * 6)
    report, b = _pages(1, *[["The report"]] * 8)
    runs = numbered_pages(front + report, [*a, len(front), *[len(front) + n for n in b]])
    assert [len(run) for run in runs] == [8, 6]
    assert runs[0]["1"] == (12, 14) and runs[1]["1"] == (0, 2)


def _ten_k(said):
    return "".join(f"<p>{b}</p>" for b in ["Item 1. Business", *PROSE, "Item 7. Management's Discussion and Analysis", said,
                                           "Item 8. Financial Statements", said, "Item 9. Changes in Accountants"])


REPORT = ["Letter to our shareholders", "MANAGEMENT'S DISCUSSION AND ANALYSIS OF FINANCIAL CONDITION", *[f"Discussion: {p}" for p in PROSE],
          "Report of Independent Registered Public Accounting Firm", "We have audited the statements of the company named above.",
          "NOTES TO CONSOLIDATED FINANCIAL STATEMENTS", *[f"Note: {p}" for p in PROSE]]
TOLD = "The information is incorporated herein by reference to the section “Management’s Discussion and Analysis” in the Annual Report."


@pytest.mark.parametrize(("said", "named"), [
    (TOLD, "13"),
    (TOLD.replace("Report.", "Report, filed as Exhibit 13.1."), "13.1"),
    (" ".join(PROSE) + " See our annual report.", None),
])
def test_the_exhibit_is_asked_for_only_when_the_text_is_not_in_the_filing(said, named):
    assert exhibit_needed(_ten_k(said).encode(), "10-K") == named
    assert exhibit_needed(_ten_k(said).encode(), "10-Q") is None


def test_the_discussion_is_read_in_the_annual_report_filed_as_an_exhibit():
    blocks, tables, breaks = parse_pages(_ten_k(TOLD).encode())
    without = split_sections(blocks, "10-K", tables, breaks)
    assert "mdna" not in without and unread_sections("10-K", without) == ["mdna", "notes"]
    exhibit = parse_pages("".join(f"<p>{b}</p>" for b in REPORT).encode(), page_text=True)
    sections = split_sections(blocks, "10-K", tables, breaks, exhibit)
    assert sum(p["text"].startswith("Discussion: ") for p in sections["mdna"]) == 80
    assert sum(p["text"].startswith("Note: ") for p in sections["notes"]) == 80
    assert {p["from"] for p in sections["mdna"] + sections["notes"]} == {"exhibit"} and "from" not in sections["business"][0]


def test_the_exhibit_s_address_comes_from_the_filing_s_own_list(monkeypatch):
    listed = b"&lt;TYPE&gt;10-K\n&lt;FILENAME&gt;a.htm\n&lt;TYPE&gt;EX-13.1\n&lt;FILENAME&gt;b.htm\n&lt;TYPE&gt;EX-13.2\n&lt;FILENAME&gt;c.pdf\n"
    monkeypatch.setattr(cli, "fetch", lambda url, identity, limit=0: listed)
    assert cli.exhibits_of("https://www.sec.gov/x/", "1-2-3", "") == [("10-K", "a.htm"), ("EX-13.1", "b.htm")]

    def refuse(*_args, **_kwargs):
        raise OSError("not there")
    monkeypatch.setattr(cli, "fetch", refuse)
    assert cli.exhibits_of("https://www.sec.gov/x/", "1-2-3", "") == []


@pytest.mark.parametrize("text", ["Item 3 of this Note", "Item 7 above", "Item 18 ☐", "Item 17 ¨ Item 18 þ"])
def test_a_mention_or_a_box_to_tick_is_no_heading(text):
    assert _headings([text]) == []


def test_lines_placed_in_pixels_make_paragraphs():
    line = '<div style="position:absolute;top:{}px;font-size:10px">{}</div>'
    page = line.format(100, "The bank earned more in the year") + line.format(112, "because its fees grew.") + line.format(150, "A new paragraph stands apart.")
    assert parse_document(page.encode())[0] == ["The bank earned more in the year because its fees grew.", "A new paragraph stands apart."]


def test_a_page_filed_as_a_picture_is_read_from_the_lines_beneath_it():
    page = ("Revenue grew by nine per cent as volumes rose in every region we serve\nand prices held, which left the margin where it stood a year ago.\n"
            "Outlook\nWe expect growth to go on at about the same pace through the coming year\nas the new plants open.\nTotal 1,234 2,345 3,456")
    assert _from_lines(page) == [
        "Revenue grew by nine per cent as volumes rose in every region we serve and prices held, which left the margin where it stood a year ago.",
        "Outlook", "We expect growth to go on at about the same pace through the coming year as the new plants open.", "Total 1,234 2,345 3,456"]


def test_a_20_f_s_list_of_exhibits_is_not_its_notes():
    blocks = ["Item 18. Financial Statements", "See Item 19.", "Item 19. Exhibits", *["An exhibit filed with an earlier report of the company."] * 30,
              "Report of Independent Registered Public Accounting Firm", *[f"Note: {p}" for p in PROSE]]
    assert not any("exhibit" in p["text"] for p in split_sections(blocks, "20-F", [], [])["notes"])
    assert "notes" not in split_sections(blocks[:33], "20-F", [], [])


def test_a_report_without_items_is_read_past_its_cross_reference_table():
    table = ["Form 20-F cross reference table", "Risk factors", "Our risks and how we manage them, pages 40 to 52, and the notes named there", "Operating and Financial Review", "100-104, 193-197"]
    blocks = [*table, "Letter", "x" * 450, "y" * 450, "Risk factors", *[f"Risk: {p}" for p in PROSE], "Our business and financial results may be affected.", *PROSE]
    sections = split_sections(blocks, "20-F", [], [])
    assert sections["risk"][0]["text"].startswith("Risk: ") and "mdna" not in sections and "business" not in sections


def test_a_title_on_every_page_is_one_section():
    pages = [b for n in range(5) for b in ("Notes to consolidated financial statements", *PROSE[n * 10:n * 10 + 10])]
    assert sum(p["text"].startswith("Sentence") for p in split_sections(pages, "40-F", [], [])["notes"]) == 50


def test_a_segment_s_own_heading_is_not_the_business_section():
    blocks = [b for n in range(4) for b in ("Our business", *PROSE[:20])]
    assert "business" not in split_sections(blocks, "40-F", [], [])
