"""Figures are held against the statements themselves: the line, not the tag, says what a figure is."""

from src.company_research.core import tag_table
from src.company_research.statements import corrected, misread, name_lines, read_statement, statement_pages

ACC, END, BEFORE = "0001-26-1", "2025-12-28", "2024-12-29"


def _row(tag, label, *cells):
    prefix = tag if ":" in tag else f"us-gaap:{tag}"
    tds = "".join('<td class="fn"></td>' if c is None else f'<td class="{"nump" if not c.startswith("(") else "num"}">{c}<span></span></td>' for c in cells)
    return f"""<tr class="re"><td class="pl"><a onclick="Show.showAR( this, 'defref_{prefix.replace(':', '_')}', window );">{label}</a></td>{tds}</tr>"""


def _page(title, *rows, head=None):
    head = head or ('<tr><th class="tl" colspan="1" rowspan="2"><div><strong>' + title + '</strong></div></th><th class="th" colspan="2">12 Months Ended</th></tr>'
                    '<tr><th class="th"><div>Dec. 28, 2025</div></th><th class="th"><div>Dec. 29, 2024</div></th></tr>')
    return f'<html><table class="report">{head}{"".join(rows)}</table></html>'


INCOME = _page("Operations - USD ($)<br> $ in Millions", _row("RevenueFromContractWithCustomerExcludingAssessedTax", "Net revenues", "$ 4,701.3", "$ 4,135.5"),
               _row("OperatingIncomeLoss", "Operating profit", "10.5", "690.0"), _row("NetIncomeLoss", "Net (loss) earnings", "(322.4)", "385.6"))
CASH = _page("Cash Flows - USD ($)<br> $ in Millions", _row("PaymentsForCapitalImprovements", "Capital expenditures", "(67.9)", "(47.0)"),
             _row("PaymentsToAcquireProductiveAssets", "Asset acquisitions", "(3.0)", "0.0"), _row("PaymentsToMinorityShareholders", "Cash dividends paid", "(561.2)", "(574.8)"))


def _lines(**pages):
    return [{**line, "kind": kind} for kind, page in pages.items() for line in read_statement(page)]


def _seen(metric, tag, value, end=END):
    return {"metric": metric, "tag": tag, "value": value, "end": end, "accession": ACC}


def test_a_page_gives_each_line_its_tag_name_and_values() -> None:
    revenue, _, loss = read_statement(INCOME)
    assert (revenue["tag"], revenue["label"]) == ("RevenueFromContractWithCustomerExcludingAssessedTax", "Net revenues")
    assert revenue["values"] == {END: 4701.3e6, BEFORE: 4135.5e6}
    assert loss["values"][END] == -322.4e6


def test_footnote_cells_and_quarter_columns_do_not_shift_the_years() -> None:
    head = ('<tr><th class="tl" colspan="1" rowspan="2"><strong>Income - USD ($)<br> $ in Thousands</strong></th><th class="th" colspan="1">3 Months Ended</th>'
            '<th class="th" colspan="3">12 Months Ended</th></tr><tr><th class="th"><div>Dec. 28, 2025</div></th><th class="th" colspan="2"><div>Dec. 28, 2025</div></th>'
            '<th class="th"><div>Dec. 29, 2024</div></th></tr>')
    line = read_statement(_page("", _row("Revenues", "Revenues", "9", "40", None, "30"), head=head))[0]
    assert line["values"] == {END: 40e3, BEFORE: 30e3}


def test_the_primary_statements_are_picked_from_the_list() -> None:
    def report(name, title, menu="Statements"):
        return f"<Report><HtmlFileName>{name}</HtmlFileName><ShortName>{title}</ShortName><MenuCategory>{menu}</MenuCategory></Report>"

    listed = "".join([report("R1.htm", "Cover", "Cover"), report("R2.htm", "Consolidated Balance Sheets"), report("R3.htm", "Consolidated Balance Sheets (Parenthetical)"),
                      report("R4.htm", "Consolidated Statements of Income and Comprehensive Income"), report("R5.htm", "Consolidated Statements of Changes in Equity"),
                      report("R6.htm", "Consolidated Statements of Cash Flows"), report("R9.htm", "Segments", "Details")])
    assert statement_pages(listed) == [("R2.htm", "balance"), ("R4.htm", "income"), ("R6.htm", "cash")]


REVENUE_TAGS = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"]
TAGS = tag_table("us-gaap")


def test_a_segment_total_under_the_revenue_tag_gives_way_to_the_top_line() -> None:
    lines = {ACC: _lines(income=INCOME)}
    assert misread([_seen("revenue", "Revenues", 5365.9e6)], lines, TAGS) == {"revenue": [REVENUE_TAGS[0]]}
    # Read right already, nothing to put right.
    assert misread([_seen("revenue", REVENUE_TAGS[0], 4701.3e6)], lines, TAGS) == {}


def test_a_banks_fee_line_is_not_its_revenue() -> None:
    page = _page("Income - USD ($)<br> $ in Millions", _row("InterestAndDividendIncomeOperating", "Interest income", "900", "800"),
                 _row(REVENUE_TAGS[0], "Card fees", "20", "18"))
    assert misread([_seen("revenue", "Revenues", 950e6)], {ACC: _lines(income=page)}, TAGS) == {}
    # Not even where it comes first: a trust bank earns interest below it.
    trust = _page("Income - USD ($)<br> $ in Millions", _row(REVENUE_TAGS[0], "Trust and servicing fees", "50", "48"), _row("InterestIncomeExpenseNet", "Net interest income", "24", "22"))
    assert misread([_seen("revenue", "Revenues", 81e6)], {ACC: _lines(income=trust)}, TAGS) == {}


def test_net_income_is_the_companys_own_where_no_minority_line_stands_beside_it() -> None:
    own = _row("ProfitLoss", "Net income", "30", "34") + _row("ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest", "Comprehensive income", "31", "33")
    others = _row("NetIncomeLossAttributableToNoncontrollingInterest", "Less: noncontrolling interests", "1", "1")
    title = "Income - USD ($)<br> $ in Millions"
    seen = [_seen("assets", "Assets", 9e6)]
    assert misread(seen, {ACC: _lines(income=_page(title, own))}, TAGS) == {"net_income": ["ProfitLoss"]}
    assert misread(seen, {ACC: _lines(income=_page(title, own, others))}, TAGS) == {}


def test_a_year_whose_cover_and_statements_differ_by_days_keeps_its_balance_sheet() -> None:
    from datetime import UTC, datetime

    from src.company_research.core import select_facts

    facts = {"facts": {"us-gaap": {"Assets": {"units": {"USD": [{"accn": ACC, "end": day, "val": 5} for day in ("2026-09-30", "2026-06-30")]}}}}}
    filing = {"accessionNumber": ACC, "form": "10-K", "reportDate": "2026-10-02", "acceptanceDateTime": "2026-11-18T21:00:00.000Z"}
    assert [(o["metric"], o["end"]) for o in select_facts(facts, [filing], datetime(2026, 12, 1, tzinfo=UTC))] == [("assets", "2026-09-30")]


def test_a_line_is_known_by_the_name_the_company_gives_it() -> None:
    lines = {ACC: _lines(cash=CASH)}
    assert misread([_seen("capex", "PaymentsToAcquireProductiveAssets", 3e6)], lines, TAGS) == {
        "capex": ["PaymentsForCapitalImprovements"], "dividends": ["PaymentsToMinorityShareholders"]}
    # A tag of the company's own is in no public data set: the figure stays.
    own = _page("Cash - USD ($)<br> $ in Millions", _row("amt:DividendsAndAwards", "Dividends paid", "(9)", "(8)"))
    assert misread([_seen("dividends", "PaymentsOfDividends", 7e6)], {ACC: _lines(cash=own)}, TAGS) == {}


def test_operating_income_the_company_does_not_state_is_left_out() -> None:
    page = _page("Earnings - USD ($)<br> $ in Millions", _row("PremiumsEarnedNet", "Net earned premiums", "70", "60"),
                 _row("OperatingIncomeLoss", "Earnings before income taxes", "10", "9"))
    assert misread([_seen("operating_income", "OperatingIncomeLoss", 10e6)], {ACC: _lines(income=page)}, TAGS) == {"operating_income": []}
    assert misread([_seen("operating_income", "OperatingIncomeLoss", 10.5e6)], {ACC: _lines(income=INCOME)}, TAGS) == {}


def test_corrected_facts_stand_under_the_metrics_tag_and_name_their_own() -> None:
    def fact(value):
        return {"units": {"USD": [{"accn": ACC, "end": END, "val": value}]}}

    facts = {"facts": {"us-gaap": {"PaymentsOfDividends": fact(1), "PaymentsToMinorityShareholders": fact(561), "OperatingIncomeLoss": fact(9), "Assets": fact(5)}}}
    tags = {"dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"], "operating_income": ["OperatingIncomeLoss"]}
    group = corrected(facts, "us-gaap", tags, {"dividends": ["PaymentsToMinorityShareholders"], "operating_income": []})["facts"]["us-gaap"]
    assert group["PaymentsOfDividends"]["units"]["USD"] == [{"accn": ACC, "end": END, "val": 561, "tag": "PaymentsToMinorityShareholders"}]
    assert "OperatingIncomeLoss" not in group and group["Assets"] == fact(5)
    assert "OperatingIncomeLoss" in facts["facts"]["us-gaap"]


def test_every_figure_carries_the_filings_name_or_says_it_is_from_the_notes() -> None:
    year = {"start": "2024-12-30"}
    seen = [{**_seen("capex", "PaymentsForCapitalImprovements", 67.9e6), **year}, {**_seen("sbc", "ShareBasedCompensation", 5e6), **year}, {**_seen("liabilities", "x", 1), "derived": "a − b"}]
    assert name_lines(seen, {ACC: _lines(cash=CASH)}, TAGS) == {"stated": 1, "noted": [f"sbc:{END}"]}
    # A balance that happens to equal a year's flow is not that line.
    debt = _seen("debt", "DebtLongtermAndShorttermCombinedAmount", 67.9e6)
    assert name_lines([debt], {ACC: _lines(cash=CASH)}, TAGS)["stated"] == 0 and debt["line"] == ""
    assert seen[0]["line"] == "Capital expenditures" and seen[1]["line"] == "" and "line" not in seen[2]


def test_the_brief_shows_the_companys_own_line_name() -> None:
    from src.company_research.briefs import annual_table

    seen = [{**_seen("capex", "PaymentsForCapitalImprovements", 67.9e6), "source_id": f"{ACC}:PaymentsForCapitalImprovements:{END}", "line": "Capital expenditures", "start": "2024-12-30"}]
    table = "\n".join(annual_table([{"period": END, "capex": 67.9e6, "payout_of_fcf": 0.25, "buybacks": 1.0}], seen)[0])
    assert "公司报表上的行名" in table and "| Capital expenditures |" in table
    assert "没有取到分红，未计入" in table


def test_total_debt_and_cash_say_what_they_hold() -> None:
    from src.company_research.briefs import annual_table
    from src.company_research.core import calculate

    parts = {"revenue": ("Revenues", 100e8), "debt": ("LongTermDebtNoncurrent", 27e8), "debt_current": ("LongTermDebtCurrent", 5e8),
             "cash": ("CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", 8e8)}
    seen = [{**_seen(m, tag, value), "source_id": f"{ACC}:{tag}:{END}", "start": "2024-12-30"} for m, (tag, value) in parts.items()]
    row = calculate(seen)[-1]
    assert (row["debt_total"], row["net_debt"]) == (32e8, 24e8)
    table = "\n".join(annual_table([row], seen)[0])
    assert "长期债务（不含一年内到期部分） | 27.00" in table and "债务合计（长期债务 + 一年内到期部分） | 32.00" in table
    assert "含受限现金" in table


def test_a_part_or_a_wider_sum_from_a_note_is_not_the_metric() -> None:
    title = "Income - USD ($)<br> $ in Millions"
    bank = _page(title, _row("InterestAndDividendIncomeOperating", "Total interest income", "4692", "4500"))
    assert misread([_seen("revenue", REVENUE_TAGS[0], 135e6)], {ACC: _lines(income=bank)}, TAGS)["revenue"] == [t for t in TAGS["revenue"] if "FromContract" not in t]
    # On the statement under another tag of the metric, it stands, and has that line's name.
    sales = _lines(income=_page(title, _row("Revenues", "Net sales", "20", "19")))
    seen = {**_seen("revenue", REVENUE_TAGS[0], 20e6), "start": "2024-12-30"}
    assert misread([seen], {ACC: sales}, TAGS) == {} and name_lines([seen], {ACC: sales}, TAGS)["stated"] == 1 and seen["line"] == "Net sales"
    restricted = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
    balance = _page("Balance - USD ($)<br> $ in Millions", _row("CashAndCashEquivalentsAtCarryingValue", "Cash", "9", "8"))
    assert misread([_seen("cash", restricted, 17e6)], {ACC: _lines(balance=balance)}, TAGS)["cash"] == ["CashAndCashEquivalentsAtCarryingValue"]
    unnamed = _page("Balance - USD ($)<br> $ in Millions", _row("Assets", "Total assets", "90", "80"))
    assert restricted not in misread([_seen("cash", restricted, 17e6)], {ACC: _lines(balance=unnamed)}, TAGS)["cash"]
    assert misread([_seen("cash", restricted, 9e6)], {ACC: _lines(balance=balance)}, TAGS) == {}


def test_capital_spending_under_an_unusual_tag_is_filled_in_but_share_purchases_are_not() -> None:
    page = _page("Cash - USD ($)<br> $ in Millions", _row("PaymentsForCapitalImprovements", "Additions to property, equipment and leasehold improvements", "(115)", "(99)"),
                 _row("PaymentsForRepurchaseOfRedeemableNoncontrollingInterest", "Purchase of shares", "(7)", "(6)"))
    assert misread([_seen("assets", "Assets", 9e6)], {ACC: _lines(cash=page)}, TAGS) == {"capex": ["PaymentsForCapitalImprovements"]}


def test_a_sheet_written_in_two_precisions_balances_within_its_rounding() -> None:
    from src.company_research.core import rounding

    # A bank's assets and liabilities in millions, its equity to a tenth of one.
    assert 0.4e6 < rounding(70862e6, 64784e6, 6078.4e6) < 5e6
    assert rounding(70862e6, 64784e6, 6078e6) == 3e6
    assert rounding(70862.123e6, 64784.456e6, 6078.111e6) == 3e3
    # A round figure of a small company is no licence.
    assert rounding(5e6, 3.2e6, 1.7e6) <= 3e5


def test_a_half_is_rounded_up_as_on_paper() -> None:
    from src.company_research.core import hundred_millions

    assert hundred_millions(500_500_000) == "5.01" and hundred_millions(-500_500_000) == "-5.01"
    assert hundred_millions(500_499_999) == "5.00" and hundred_millions(1.23456e12, 0) == "12,346"


def test_a_notes_debt_below_the_balance_sheets_is_one_loan() -> None:
    page = _page("Balance - USD ($)<br> $ in Millions", _row("LongTermDebtNoncurrent", "Long-term debt", "1,765", "1,832"))
    assert misread([_seen("debt", "LongTermDebt", 150e6)], {ACC: _lines(balance=page)}, TAGS) == {"debt": ["LongTermDebtNoncurrent"]}
    assert misread([_seen("debt", "LongTermDebt", 1600e6)], {ACC: _lines(balance=page)}, TAGS) == {}
