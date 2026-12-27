"""A source that keeps failing rests; Alpaca's quotes read like the others'."""

from datetime import UTC, datetime

import pytest

from src.data_client import health
from src.data_client.alpaca.data_source import snapshot_row
from src.data_client.health import FAILURES, SourceHealth
from src.data_client.market_data_provider import MarketDataProvider, ProviderEntry

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(health.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(health, "_redis", lambda: None)
    return now


async def test_a_rest_gets_longer_until_the_source_answers(clock):
    source = SourceHealth("x")
    for _ in range(FAILURES - 1):
        await source.failed("timeout")
    assert not source.resting
    await source.failed("timeout")
    assert source.resting
    clock[0] += 61
    assert not source.resting
    await source.failed("timeout")  # the probe after the rest failed too
    clock[0] += 61
    assert source.resting
    clock[0] += 60
    await source.answered()
    await source.failed("timeout")
    assert not source.resting


async def test_a_refusal_of_ours_does_not_rest_the_source():
    source = SourceHealth("x")
    for _ in range(9):
        await source.failed("HTTP 403", down=False)
    assert not source.resting


class _Quotes:
    def __init__(self, error=None):
        self.error, self.asked = error, 0

    async def get_snapshots(self, symbols, asset_type="stocks", user_id=None):
        self.asked += 1
        if self.error:
            raise self.error
        return [{"symbol": s, "price": 1.0} for s in symbols]


@pytest.mark.parametrize(("error", "asked"), [(TimeoutError(), FAILURES), (ValueError("not a symbol here"), FAILURES + 3)])
async def test_the_chain_skips_a_resting_source(error, asked):
    first, second = _Quotes(error), _Quotes()
    chain = MarketDataProvider([ProviderEntry("a", first), ProviderEntry("b", second)])
    for _ in range(FAILURES + 3):
        [row] = await chain.get_snapshots(["AAPL"])
        assert row["source"] == "b"
    assert first.asked == asked


async def test_a_chain_whose_sources_all_rest_still_asks():
    only = _Quotes(TimeoutError())
    chain = MarketDataProvider([ProviderEntry("a", only)])
    for _ in range(FAILURES + 2):
        with pytest.raises(TimeoutError):
            await chain.get_snapshots(["AAPL"])
    assert only.asked == FAILURES + 2


QUOTE = {"price": 103.0, "as_of": "2026-12-22T20:30:00.123456789Z", "venue": "IEX, live", "open": 101.0, "high": 104.0, "low": 100.5,
         "volume": 5, "close": 102.5, "session": "2026-12-22", "previous_close": 100.0}


async def test_a_quote_is_the_regular_session_s():
    during = snapshot_row("KO", QUOTE, datetime(2026, 12, 22, 20, 30, tzinfo=UTC))
    assert during["price"] == 103.0 and round(during["change_percent"], 6) == 3.0 and during["tier"] == "realtime"
    # The free tape is 15 minutes late, so the close is not known yet.
    assert snapshot_row("KO", QUOTE, datetime(2026, 12, 22, 21, 5, tzinfo=UTC)) is None
    after = snapshot_row("KO", {**QUOTE, "as_of": "2026-12-22T22:00:00Z", "price": 104.55}, datetime(2026, 12, 22, 22, 0, tzinfo=UTC))
    assert after["price"] == 102.5 and after["late_trading_change_percent"] == pytest.approx(2.0)
    assert after["as_of"] == int(datetime(2026, 12, 22, 21, tzinfo=UTC).timestamp() * 1000)


async def test_a_split_is_left_to_a_source_that_adjusts_for_it():
    assert snapshot_row("KO", {**QUOTE, "previous_close": 1010.0}, datetime(2026, 12, 22, 20, 30, tzinfo=UTC)) is None
