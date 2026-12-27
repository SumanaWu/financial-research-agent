"""Who stands behind the news, what followed before, what a portfolio risks."""

from datetime import date, timedelta

import pytest

from src.server.services import open_data
from src.server.services.open_data import checks

pytestmark = pytest.mark.asyncio
DAYS = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(400)]


def _prices(steps):
    """A price path from a repeating list of daily moves."""
    price, out = 100.0, {}
    for i, d in enumerate(DAYS):
        price *= 1 + (steps[i % len(steps)] if i else 0)
        out[d] = price
    return out


@pytest.fixture
def market(monkeypatch):
    held = {"SPY": _prices([0.01, -0.008]), "TWIN": _prices([0.02, -0.016]), "FLAT": _prices([0.001, 0.001, -0.002]), "NEW": dict(list(_prices([0.01]).items())[-30:])}

    async def closes(symbol, since):
        if symbol not in held:
            raise checks.SourceError("not_found", f"no daily prices for {symbol}")
        return held[symbol]

    monkeypatch.setattr(checks, "closes", closes)

    async def profiles(symbols):
        from src.server.services.cache.profile_cache_service import Profiles

        return Profiles(found={"TWIN": {"sector": "Technology"}})

    monkeypatch.setattr("src.server.services.cache.profile_cache_service.get_profiles", profiles)
    return held


async def test_a_portfolio_s_risk_is_measured_against_the_market(market):
    out = await open_data.call("portfolio_risk", {"holdings": [{"symbol": "twin", "value": 60}, {"symbol": "FLAT", "value": 20}], "cash": 20}, None)
    twin, flat = out["data"]
    assert (twin["symbol"], twin["weight"], twin["sector"]) == ("TWIN", 0.6, "Technology") and twin["beta"] == pytest.approx(2.0, abs=0.01)
    assert out["cash_weight"] == 0.2 and out["largest"] == 0.6 and out["sectors"] == {"Technology": 0.6, "Unknown": 0.2}
    assert out["beta"] == pytest.approx(1.2, abs=0.05) and out["if_market_falls"]["20%"] == pytest.approx(-0.2 * out["beta"], abs=0.001)
    assert twin["share_of_risk"] + flat["share_of_risk"] == pytest.approx(1.0, abs=0.001) and out["max_drawdown"] < 0


async def test_a_new_listing_is_left_out_and_said_not_to_be_measured(market):
    out = await open_data.call("portfolio_risk", {"holdings": [{"symbol": "TWIN", "value": 50}, {"symbol": "NEW", "value": 30}, {"symbol": "GONE", "value": 20}]}, None)
    assert out["not_measured"] == ["NEW", "GONE"] and out["days"] == len(DAYS) and [r["symbol"] for r in out["data"]] == ["TWIN"]
    assert (await open_data.call("portfolio_risk", {"holdings": [{"symbol": "TWIN", "value": -1}]}, None))["error"] == "invalid_argument"


async def test_what_followed_an_event_is_counted_beyond_the_market(market):
    market["DROP"] = {d: (100.0 if i < 50 else 80.0 if i < 60 else 120.0) for i, d in enumerate(DAYS)}
    out = await open_data.call("event_study", {"symbol": "DROP", "event": "drop", "move": 0.1, "horizons": [5, 20]}, None)
    [row] = out["data"]
    assert row["date"] == DAYS[50] and row["move"] == -0.2 and row["return_5d"] == 0 and row["return_20d"] == 0.5
    assert out["few_cases"] and out["summary"]["20d"]["cases"] == 1 and out["summary"]["20d"]["beat_benchmark"] == 1.0
    assert (await open_data.call("event_study", {"symbol": "DROP", "event": "gain"}, None))["error"] == "invalid_argument"


@pytest.mark.parametrize(("accepted", "session"), [
    ("2026-11-02T13:30:00.000Z", "2026-11-02"),  # 08:30 in New York
    ("2026-11-02T21:05:00.000Z", "2026-11-03"),  # after the close
    ("2026-11-03T01:00:00.000Z", "2026-11-03"),  # 20:00 the evening before
])
async def test_an_event_belongs_to_the_session_it_could_move(accepted, session):
    assert checks._market_day({"accepted_at": accepted}) == session


async def test_news_is_one_row_a_story_under_whoever_stands_closest(monkeypatch):
    pages = [
        ("Acme names Jane Roe chief financial officer", "https://finance.yahoo.com/a"),
        ("Acme names Jane Roe chief financial officer", "https://www.prnewswire.com/a"),
        ("Acme hires Roe from Beta as finance chief, shares of officer rise", "https://www.example-news.com/b"),
        ("Ten recipes for the holidays", "https://www.example-food.com/c"),
    ]

    async def search(query):
        return [{"title": t, "url": u, "published_at": None, "summary": ""} for t, u in pages]

    async def events(args, user_id):
        raise checks.SourceError("upstream_error", "down")

    monkeypatch.setattr(checks, "_searched", search)
    monkeypatch.setattr(checks.alpaca, "configured", lambda: False)
    monkeypatch.setattr(checks.sec, "events", events)
    out = await open_data.call("verify_news", {"claim": "Acme names Jane Roe chief financial officer", "symbols": ["ACME"]}, None)
    assert out["data"][0]["kind"] == "issuer" and out["data"][0]["also"] == ["yahoo.com"]
    assert not any("recipes" in r["title"] for r in out["data"]) and out["not_searched"] == ["sec filings"]
