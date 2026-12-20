"""Filing watch: when it runs, what it announces, and only once per filing."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.server.services import filing_watch as fw

SPEC = {"cik": "0000320193", "as_of": "2024-12-31"}


def _submissions(*filings):
    keys = ("accessionNumber", "form", "reportDate", "acceptanceDateTime")
    return {"filings": {"recent": {k: [f[i] for f in filings] for i, k in enumerate(keys)}}}


Q1 = ("0000320193-25-000008", "10-Q", "2024-12-28", "2025-01-31T18:01:00.000Z")
K8 = ("0000320193-24-000123", "10-K", "2024-09-28", "2024-11-01T18:01:00.000Z")
Q2 = ("0000320193-25-000057", "10-Q", "2025-03-29", "2025-05-02T18:01:00.000Z")


def test_it_runs_once_per_new_york_trading_day_after_six():
    friday_17 = datetime(2025, 1, 31, 22, 0, tzinfo=timezone.utc)  # 17:00 New York
    friday_18 = datetime(2025, 1, 31, 23, 30, tzinfo=timezone.utc)
    saturday = datetime(2025, 2, 1, 23, 30, tzinfo=timezone.utc)
    assert fw.due(friday_17, None) is None
    assert fw.due(friday_18, None) == "2025-01-31"
    assert fw.due(friday_18, "2025-01-31") is None
    assert fw.due(saturday, None) is None


def test_a_filing_is_announced_once():
    now = datetime(2025, 5, 2, 23, 0, tzinfo=timezone.utc)
    first = fw.new_alert({}, [{"accession": "a", "accepted_date": "2025-01-31"}], now)
    assert first["new"] == ["a"] and first["suggested_as_of"] == "2025-01-31" and not first["dismissed"]
    assert fw.new_alert({fw.ALERTS_KEY: first}, [{"accession": "a", "accepted_date": "2025-01-31"}], now) is None
    later = fw.new_alert({fw.ALERTS_KEY: {**first, "dismissed": True}}, [{"accession": "a", "accepted_date": "2025-01-31"}, {"accession": "b", "accepted_date": "2025-05-02"}], now)
    assert later["new"] == ["b"] and later["seen"] == ["a", "b"] and later["suggested_as_of"] == "2025-05-02"


@pytest.mark.asyncio
async def test_a_run_reads_sec_once_per_company_and_skips_users_who_turned_it_off(monkeypatch):
    rows = [
        {"user_id": "u1", "thread_id": "t1", "workspace_id": "w1", "title": "AAPL", "metadata": {"company_research": SPEC, "company_research_identity": "x"}},
        {"user_id": "u2", "thread_id": "t2", "workspace_id": "w2", "title": "AAPL", "metadata": {"company_research": SPEC, "company_research_identity": "y"}},
        {"user_id": "u3", "thread_id": "t3", "workspace_id": "w3", "title": "AAPL", "metadata": {"company_research": SPEC, "company_research_identity": "z"}},
    ]

    async def latest(user_id=None):
        return rows

    async def prefs(user_id):
        return {"other_preference": {"filing_watch": user_id != "u3"}}

    written, fetched = {}, []

    async def set_key(thread_id, key, value):
        written[thread_id] = value
        return True

    async def fetch(cik, identity):
        fetched.append(cik)
        return _submissions(K8, Q1, Q2)

    monkeypatch.setattr("src.server.database.conversation.threads_read.latest_research_threads", latest)
    monkeypatch.setattr("src.server.database.user.get_user_preferences", prefs)
    monkeypatch.setattr("src.server.database.conversation.threads_write.set_thread_metadata_key", set_key)
    result = await fw.run_once(datetime(2025, 5, 2, 23, 0, tzinfo=timezone.utc), fetch=fetch)
    assert fetched == ["0000320193"] and result["checked"] == 2
    assert set(written) == {"t1", "t2"}
    assert written["t1"]["new"] == [Q1[0], Q2[0]] and written["t1"]["suggested_as_of"] == "2025-05-02"
    assert [a["user_id"] for a in result["announced"]] == ["u1", "u2"]
    # The next day nothing new: nothing announced again.
    rows[0]["metadata"][fw.ALERTS_KEY] = written["t1"]
    rows[1]["metadata"][fw.ALERTS_KEY] = written["t2"]
    written.clear()
    again = await fw.run_once(datetime(2025, 5, 5, 23, 0, tzinfo=timezone.utc), fetch=fetch)
    assert again["announced"] == [] and written == {}
