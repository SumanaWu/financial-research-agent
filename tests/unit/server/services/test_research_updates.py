"""Earnings update check: filings accepted after a research's cutoff."""

from datetime import UTC, datetime

from src.server.services.company_research import filings_after


def test_only_periodic_filings_after_the_cutoff_count() -> None:
    submissions = {
        "filings": {
            "recent": {
                "accessionNumber": ["a", "b", "c", "d"],
                "form": ["10-Q", "8-K", "10-K", "10-Q"],
                "reportDate": ["2024-12-28", "2025-01-30", "2024-09-28", "2025-03-29"],
                "acceptanceDateTime": [
                    "2025-01-31T18:01:00.000Z",
                    "2025-01-30T16:30:00.000Z",
                    "2024-11-01T18:00:00.000Z",
                    "2025-05-02T18:00:00.000Z",
                ],
            }
        }
    }
    found = filings_after(submissions, datetime(2024, 12, 31, 23, 59, tzinfo=UTC))
    assert [f["accession"] for f in found] == ["a", "d"]
    assert found[-1]["accepted_date"] == "2025-05-02"
