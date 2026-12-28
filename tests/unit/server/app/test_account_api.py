"""``/api/v1/account``: what runs cost by kind, and which data sources answer."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.server.app import account
from tests.conftest import create_test_app

pytestmark = pytest.mark.asyncio


def _said(value):
    async def answer(*_, **__):
        return value
    return answer


@pytest_asyncio.fixture
async def client(monkeypatch):
    monkeypatch.setattr(account, "get_user", _said({"timezone": "Asia/Shanghai"}))
    monkeypatch.setattr(account, "usd_cny", _said(7.0))
    monkeypatch.setattr(account, "last_model_answer", _said(None))
    async with AsyncClient(transport=ASGITransport(app=create_test_app(account.router)), base_url="http://test") as c:
        yield c


async def test_every_day_is_there_and_kinds_stay_apart(client, monkeypatch) -> None:
    today = datetime.now(timezone.utc).astimezone(account.ZoneInfo("Asia/Shanghai")).date()
    monkeypatch.setattr(account, "usage_by_day", _said([
        {"day": today, "kind": "own", "credits": 1000.0, "runs": 2}, {"day": today, "kind": "sim", "credits": 500.0, "runs": 1},
        {"day": date(2020, 1, 1), "kind": "own", "credits": 9.0, "runs": 1},
    ]))
    out = (await client.get("/api/v1/account/usage?days=7")).json()
    assert len(out["days"]) == 7 and out["timezone"] == "Asia/Shanghai"
    assert out["days"][-1] == {"day": today.isoformat(), "own": 7.0, "research": 0.0, "sim": 3.5, "automation": 0.0, "runs": 3}
    assert all(d["runs"] == 0 for d in out["days"][:-1])
    text = (await client.get("/api/v1/account/usage.csv")).text.splitlines()
    assert len(text) == 2 and text[0].startswith("day,own_cny,research_cny,sim_cny")


async def test_a_source_that_last_failed_says_so_and_one_without_a_key_is_unset(client, monkeypatch) -> None:
    held = {"SEC EDGAR": {"ok_at": 10, "failed_at": 5, "problem": None}, "Alpaca": {"ok_at": 5, "failed_at": 10, "problem": "HTTP 401"}, "yfinance": {}}

    async def health(name):
        return held.get(name, {})

    monkeypatch.setattr(account, "health", health)
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    found = {s["source"]: s for s in (await client.get("/api/v1/account/sources")).json()["sources"]}
    assert {k: v["state"] for k, v in found.items()} == {"deepseek": "unused", "sec": "ok", "alpaca": "failing", "yahoo": "unused", "fred": "unset"}
    assert found["alpaca"]["problem"] == "HTTP 401"
