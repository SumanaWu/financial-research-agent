"""Eight-quarter series: reported quarters, derived Q4 and cash flows, revisions."""

from datetime import UTC, datetime

from snapshot_files import complete
from src.company_research.core import quarter_source_ids, quarterly_series

FY = "2023-10-01"
Q1, Q2, Q3, Q4 = "2023-12-30", "2024-03-30", "2024-06-29", "2024-09-28"


def filing(accn, form, accepted, report):
    return {"accessionNumber": accn, "form": form, "acceptanceDateTime": accepted, "reportDate": report}


FILINGS = [
    filing("q1", "10-Q", "2024-02-02T18:00:00Z", Q1),
    filing("q2", "10-Q", "2024-05-03T18:00:00Z", Q2),
    filing("q3", "10-Q", "2024-08-02T18:00:00Z", Q3),
    filing("k", "10-K", "2024-11-01T18:00:00Z", Q4),
    filing("late", "10-Q", "2025-02-01T18:00:00Z", "2024-12-28"),
]


def fact(start, end, val, accn):
    return {"start": start, "end": end, "val": val, "accn": accn} if start else {"end": end, "val": val, "accn": accn}


def facts():
    revenue = [
        fact(FY, Q1, 100, "q1"),
        fact("2023-12-31", Q2, 90, "q2"),
        fact(FY, Q2, 190, "q2"),
        fact("2024-03-31", Q3, 80, "q3"),
        fact(FY, Q3, 270, "q3"),
        fact(FY, Q4, 400, "k"),
        # A later filing (after the cutoff) restates Q1; it must not be seen.
        fact(FY, Q1, 999, "late"),
        # The 10-K restates Q2 before the cutoff: kept, and listed as a revision.
        fact("2023-12-31", Q2, 95, "k"),
    ]
    cash = [
        fact(FY, Q1, 30, "q1"),
        fact(FY, Q2, 50, "q2"),
        fact(FY, Q3, 75, "q3"),
        fact(FY, Q4, 110, "k"),
    ]
    assets = [fact(None, Q1, 500, "q1"), fact(None, Q2, 510, "q2"), fact(None, Q3, 520, "q3"), fact(None, Q4, 530, "k")]
    return {
        "facts": {
            "us-gaap": {
                "RevenueFromContractWithCustomerExcludingAssessedTax": {"units": {"USD": revenue}},
                "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": cash}},
                "Assets": {"units": {"USD": assets}},
            }
        }
    }


def series():
    return quarterly_series(facts(), FILINGS, datetime(2024, 12, 31, tzinfo=UTC))


def test_quarters_are_labelled_by_fiscal_year():
    found = series()["quarters"]
    assert [q["end"] for q in found] == [Q1, Q2, Q3, Q4]
    assert [q["label"] for q in found] == ["FY2024 Q1", "FY2024 Q2", "FY2024 Q3", "FY2024 Q4"]


def test_reported_quarters_and_derived_q4_revenue():
    found = {q["end"]: q["values"]["revenue"] for q in series()["quarters"]}
    assert found[Q1]["value"] == 100 and found[Q1]["basis"] == "reported"
    assert found[Q2]["value"] == 95  # the 10-K's restatement wins
    assert found[Q4]["value"] == 400 - 270 and found[Q4]["basis"] == "derived"
    assert found[Q4]["sources"] == ["k:RevenueFromContractWithCustomerExcludingAssessedTax:" + Q4, "q3:RevenueFromContractWithCustomerExcludingAssessedTax:" + Q3]


def test_cash_flow_quarters_come_from_year_to_date_differences():
    found = {q["end"]: q["values"]["operating_cashflow"] for q in series()["quarters"]}
    assert found[Q1] == {**found[Q1], "value": 30, "basis": "reported"}
    assert [found[e]["value"] for e in (Q2, Q3, Q4)] == [20, 25, 35]
    assert all(found[e]["basis"] == "derived" for e in (Q2, Q3, Q4))


def test_revisions_and_gaps_are_listed():
    result = series()
    assert result["revisions"] == [
        {
            "metric": "revenue",
            "start": "2023-12-31",
            "end": Q2,
            "from": 90,
            "to": 95,
            "from_source": "q2:RevenueFromContractWithCustomerExcludingAssessedTax:" + Q2,
            "to_source": "k:RevenueFromContractWithCustomerExcludingAssessedTax:" + Q2,
        }
    ]
    assert f"{Q1}:net_income" in result["gaps"]
    assert f"{Q4}:liabilities" in result["gaps"]


def test_quarter_sources_are_citable():
    ids = quarter_source_ids(series())
    assert "k:NetCashProvidedByUsedInOperatingActivities:" + Q4 in ids


def test_workbook_quarters_are_formulas_over_sourced_inputs(tmp_path):
    from openpyxl import load_workbook

    from src.company_research.cli import build, write

    write(tmp_path / "request.json", {"cik": "320193", "as_of": "2024-12-31"})
    write(tmp_path / "sources.json", [
        {"id": a, "url": f"https://www.sec.gov/{a}", "acceptanceDateTime": "2024-01-01T00:00:00Z"} for a in ("q1", "q2", "q3", "k")
    ])
    write(tmp_path / "observations.json", [])
    write(tmp_path / "quarters.json", series())
    complete(tmp_path)
    result = build(tmp_path)
    ws = load_workbook(tmp_path / "research.xlsx")["Quarterly"]
    assert ws.cell(1, 5).value == f"FY2024 Q4 ({Q4})"
    revenue_q4 = ws.cell(2, 5).value
    assert revenue_q4.startswith("=E") and "-E" in revenue_q4
    report = (tmp_path / "report.html").read_text()
    assert "FY2024 Q4" in report and "†" in report and "修订" in report
    assert "Only 4 fiscal quarters available before the cutoff" in result["gaps"]


def test_trailing_year_figures_do_not_move_the_fiscal_year():
    """A company that also reports trailing twelve months every quarter has a
    cumulative period of a year ending at each; its quarters keep their names."""
    from datetime import UTC, datetime

    ends = [("2025-01-01", "2025-03-31"), ("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30")]
    trailing = [("2024-04-01", "2025-03-31"), ("2024-07-01", "2025-06-30"), ("2024-10-01", "2025-09-30")]
    filings = [{"accessionNumber": "a0", "form": "10-K", "acceptanceDateTime": "2025-02-01T12:00:00Z", "filingDate": "2025-02-01", "reportDate": "2024-12-31"}] + [
        {"accessionNumber": f"q{i}", "form": "10-Q", "acceptanceDateTime": f"{e}T12:00:00Z".replace("-31T", "-28T"), "filingDate": e, "reportDate": e} for i, (_, e) in enumerate(ends)
    ]
    facts = [{"start": "2024-01-01", "end": "2024-12-31", "val": 400, "accn": "a0"}]
    for i, ((s, e), (ts, te)) in enumerate(zip(ends, trailing)):
        facts += [{"start": s, "end": e, "val": 100 + i, "accn": f"q{i}"}, {"start": ts, "end": te, "val": 400 + i, "accn": f"q{i}"}]
    company = {"facts": {"us-gaap": {"Revenues": {"units": {"USD": facts}}, "OperatingIncomeLoss": {"units": {"USD": [{"start": s, "end": e, "val": 9, "accn": f"q{i}"} for i, (s, e) in enumerate(ends)]}}}}}
    series = quarterly_series(company, filings, datetime(2025, 12, 1, tzinfo=UTC), count=3, extra=("operating_income",))
    assert [q["label"] for q in series["quarters"]] == ["FY2025 Q1", "FY2025 Q2", "FY2025 Q3"]
    assert [q["values"]["operating_income"]["value"] for q in series["quarters"]] == [9, 9, 9]


def test_two_lines_of_one_filing_are_not_a_revision():
    data = facts()
    group = data["facts"]["us-gaap"]
    group["LongTermDebtNoncurrent"] = {"units": {"USD": [fact(None, Q2, 312, "q2")]}}
    group["LongTermDebt"] = {"units": {"USD": [fact(None, Q2, 373, "q2")]}}
    result = quarterly_series(data, FILINGS, datetime(2024, 12, 31, tzinfo=UTC))
    assert {r["metric"] for r in result["revisions"]} == {"revenue"}
