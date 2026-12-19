"""A chosen research range: start date validation, quarters, years, evidence."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from src.company_research.core import (
    ResearchRequest,
    annual_periods,
    calculate,
    fold_delivery,
    quarterly_series,
    validate_bundle,
)
from src.company_research.evidence import evidence_sources

from test_quarters import FILINGS, Q1, Q2, Q3, Q4, facts


def test_no_start_keeps_the_original_request_shape() -> None:
    spec = ResearchRequest(cik="320193", as_of=date(2024, 12, 31))
    assert spec.start is None
    assert "start" not in spec.model_dump(mode="json")
    stored = {"cik": "0000320193", "as_of": "2024-12-31", "cutoff_at": None, "focus": ""}
    assert spec.model_dump(mode="json") == stored


def test_a_start_is_kept_in_the_request() -> None:
    spec = ResearchRequest(cik="320193", as_of=date(2024, 12, 31), start=date(2023, 10, 1))
    assert spec.model_dump(mode="json")["start"] == "2023-10-01"


@pytest.mark.parametrize(
    "start",
    [date(2025, 1, 1), date(2024, 12, 31), date(2024, 6, 30), date(2014, 12, 30)],
)
def test_ranges_outside_one_to_ten_years_are_refused(start) -> None:
    with pytest.raises(ValidationError):
        ResearchRequest(cik="320193", as_of=date(2024, 12, 31), start=start)


def test_range_limits_are_inclusive() -> None:
    ResearchRequest(cik="1", as_of=date(2024, 12, 31), start=date(2023, 12, 31))
    ResearchRequest(cik="1", as_of=date(2024, 12, 31), start=date(2014, 12, 31))
    ResearchRequest(cik="1", as_of=date(2024, 2, 29), start=date(2023, 2, 28))


def test_quarters_are_those_ending_inside_the_range() -> None:
    cutoff = datetime(2024, 12, 31, tzinfo=UTC)
    found = quarterly_series(facts(), FILINGS, cutoff, start=date(2024, 3, 1))
    assert [q["end"] for q in found["quarters"]] == [Q2, Q3, Q4]
    assert found["window"] == {"start": "2024-03-01", "end": "2024-12-31"}
    # Q4 is still derived from the year total, whose base is outside the range.
    q4 = found["quarters"][-1]["values"]["revenue"]
    assert q4["basis"] == "derived" and q4["value"] == 130


def test_without_a_start_the_series_has_no_window() -> None:
    found = quarterly_series(facts(), FILINGS, datetime(2024, 12, 31, tzinfo=UTC))
    assert "window" not in found
    assert [q["end"] for q in found["quarters"]] == [Q1, Q2, Q3, Q4]


def observation(metric, end, value):
    return {
        "metric": metric,
        "value": value,
        "unit": "USD",
        "start": None,
        "end": end,
        "tag": "T",
        "accession": "a",
        "published_at": "2024-11-01T18:00:00+00:00",
        "source_id": f"a:T:{end}",
    }


YEARS = ["2019-09-28", "2020-09-26", "2021-09-25", "2022-09-24", "2023-09-30", "2024-09-28"]
OBS = [observation("revenue", end, 100 + 10 * i) for i, end in enumerate(YEARS)]


def test_years_in_range_keep_the_prior_year_only_as_growth_base() -> None:
    assert annual_periods(OBS, "2021-01-01") == YEARS[1:]
    rows = calculate(OBS, "2021-01-01")
    assert [r["period"] for r in rows] == YEARS[2:]
    assert rows[0]["revenue_growth"] == pytest.approx(120 / 110 - 1)


def test_default_years_are_unchanged() -> None:
    assert [r["period"] for r in calculate(OBS)] == YEARS[-3:]


def test_short_range_reports_a_gap_instead_of_three_years() -> None:
    spec = ResearchRequest(
        cik="1", as_of=date(2024, 12, 31), start=date(2023, 10, 1),
        cutoff_at=datetime(2024, 12, 31, 12, tzinfo=UTC),
    )
    rows = calculate(OBS, spec.start)
    checks = validate_bundle(spec, OBS, rows)
    assert "Fewer than two fiscal years in the research range" in checks["gaps"]
    assert "Fewer than three fiscal years available" not in checks["gaps"]


def test_quarter_coverage_gap_follows_the_range() -> None:
    cutoff = datetime(2024, 12, 31, tzinfo=UTC)
    inside = quarterly_series(facts(), FILINGS, cutoff, start=date(2023, 10, 1))
    checks = {"gaps": [], "errors": [], "state": "partial"}
    fold_delivery(checks, quarters=inside)
    assert not any("quarters" in g.lower() for g in checks["gaps"])
    early = quarterly_series(facts(), FILINGS, cutoff, start=date(2022, 1, 1))
    checks = {"gaps": [], "errors": [], "state": "partial"}
    fold_delivery(checks, quarters=early)
    assert any(g.startswith("Quarterly data starts after the research start") for g in checks["gaps"])


def test_evidence_comes_from_the_newest_filings_of_each_form() -> None:
    sources = [
        {"id": f"k{y}", "form": "10-K", "reportDate": f"{y}-09-30"} for y in range(2015, 2025)
    ] + [
        {"id": f"q{y}{m}", "form": "10-Q", "reportDate": f"{y}-{m:02d}-30"}
        for y in range(2020, 2025) for m in (3, 6)
    ] + [{"id": "amend", "form": "10-K/A", "reportDate": "2024-09-30"}]
    kept = [s["id"] for s in evidence_sources(sources)]
    assert [k for k in kept if k.startswith("k") or k == "amend"][:3] != []
    assert sum(1 for s in evidence_sources(sources) if s["form"].startswith("10-K")) == 3
    assert sum(1 for s in evidence_sources(sources) if s["form"] == "10-Q") == 6
    assert "k2015" not in kept
