"""Old-vs-new comparison between a research version and its base."""

import json
from datetime import UTC, datetime

from openpyxl import load_workbook
from test_quarters import FILINGS, Q2, Q3, Q4, facts

from snapshot_files import complete
from src.company_research.cli import prepare, write
from src.company_research.core import quarterly_series


def obs(metric, end, value, accn, tag="Revenues"):
    return {
        "metric": metric,
        "value": value,
        "end": end,
        "tag": tag,
        "accession": accn,
        "source_id": f"{accn}:{tag}:{end}",
        "unit": "USD",
        "published_at": "2024-01-01T00:00:00Z",
    }


def folder(root, as_of, sources, observations, series):
    root.mkdir()
    write(root / "request.json", {"cik": "0000320193", "as_of": as_of, "focus": ""})
    write(root / "sources.json", sources)
    write(root / "observations.json", observations)
    write(root / "quarters.json", series)
    complete(root)


def src(accn, form="10-Q"):
    return {"id": accn, "url": f"https://www.sec.gov/{accn}", "acceptanceDateTime": "2024-01-01T00:00:00Z", "form": form, "reportDate": "2024-01-01"}


def test_comparison_lists_new_filings_revisions_new_periods_and_tag_changes(tmp_path):
    base_series = quarterly_series(facts(), FILINGS[:2], datetime(2024, 5, 31, tzinfo=UTC))
    new_series = quarterly_series(facts(), FILINGS, datetime(2024, 12, 31, tzinfo=UTC))
    folder(
        tmp_path / "base",
        "2024-05-31",
        [src("q1"), src("q2")],
        [obs("revenue", "2023-09-30", 380, "k0"), obs("net_income", "2023-09-30", 90, "k0", "NetIncomeLoss")],
        base_series,
    )
    folder(
        tmp_path / "new",
        "2024-12-31",
        [src("q1"), src("q2"), src("q3"), src("k", "10-K")],
        [
            obs("revenue", "2023-09-30", 383, "k"),
            obs("net_income", "2023-09-30", 90, "k", "ProfitLoss"),
            obs("revenue", Q4, 400, "k"),
        ],
        new_series,
    )
    result = prepare(tmp_path / "new", base_root=str(tmp_path / "base"))
    summary = result["comparison"]
    comparison = json.loads((tmp_path / "new" / "comparison.json").read_text())
    assert [f["id"] for f in comparison["new_filings"]] == ["q3", "k"]
    kinds = {(c["kind"], c["scope"], c["metric"], c["end"]) for c in comparison["changes"]}
    assert ("revision", "annual", "revenue", "2023-09-30") in kinds
    assert ("incomparable", "annual", "net_income", "2023-09-30") in kinds
    assert ("new_period", "annual", "revenue", Q4) in kinds
    assert ("revision", "quarterly", "revenue", Q2) in kinds  # 90 restated to 95 by the 10-K
    assert ("new_period", "quarterly", "revenue", Q3) in kinds
    assert summary["new_filings"] == 2 and summary["revisions"] >= 2
    report = (tmp_path / "new" / "report.html").read_text()
    assert "本次变化" in report and "2024-05-31" in report
    assert "Changes" in load_workbook(tmp_path / "new" / "research.xlsx").sheetnames


def test_base_of_another_company_is_refused(tmp_path):
    import pytest

    folder(tmp_path / "base", "2024-05-31", [], [], None)
    write(tmp_path / "base" / "request.json", {"cik": "0000000001", "as_of": "2024-05-31"})
    folder(tmp_path / "new", "2024-12-31", [], [], None)
    with pytest.raises(ValueError, match="different company"):
        prepare(tmp_path / "new", base_root=str(tmp_path / "base"))
