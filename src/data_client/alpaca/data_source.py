"""US stock quotes from Alpaca's free plan, one request for the whole batch.

Quotes only: its free bars are one exchange's, or 15 minutes late, so the
chart's sources stay as they are."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from market_protocol.calendars import get_calendar

from src.data_client.base import IntervalNotSupported
from src.data_client.normalize import change_from

#: A session's close is final on the free tape once its delay has passed.
_SETTLED_AFTER = timedelta(minutes=17)


def _split_like(before: float, opened: float) -> bool:
    """An overnight move this large is more often a split, whose closes this
    feed does not adjust. The next source, which does, answers instead."""
    return not 0.6 < opened / before < 1.6


def snapshot_row(asked: str, quote: dict[str, Any], now: datetime) -> dict[str, Any] | None:
    from src.server.services.open_data.alpaca import at

    calendar = get_calendar("XNYS")
    day = datetime.fromisoformat(quote["session"]).date()
    closed_ms = calendar.session_close_ms(day)
    before = quote.get("previous_close")
    if closed_ms is None or not before or not quote.get("open") or _split_like(before, quote["open"]):
        return None
    closes = datetime.fromtimestamp(closed_ms / 1000, tz=UTC)
    printed = at(quote["as_of"])
    if now < closes:
        price, stamp, extended = quote["price"], printed, None
    elif now < closes + _SETTLED_AFTER:
        return None
    else:
        price, stamp, extended = quote["close"], closes, quote["price"] if printed > closes else None
    change, percent = change_from(price, before)
    outside = change_from(extended, price)[1] if extended is not None else None
    return {
        "symbol": asked,
        "name": None,
        "price": price,
        "change": change,
        "change_percent": percent,
        "previous_close": before,
        "open": quote["open"],
        "high": quote["high"],
        "low": quote["low"],
        "volume": int(quote["volume"]),
        "market_status": None,
        "early_trading_change_percent": outside if outside is not None and printed.date() > day else None,
        "late_trading_change_percent": outside if outside is not None and printed.date() == day else None,
        "as_of": int(stamp.timestamp() * 1000),
        "regular_only": True,
        "tier": "realtime" if quote["venue"].startswith("IEX") else "delayed_15m",
    }


class AlpacaDataSource:
    async def get_snapshots(self, symbols: list[str], asset_type: str = "stocks", user_id: str | None = None) -> list[dict[str, Any]]:
        from src.server.services.open_data import alpaca

        asked = {} if asset_type == "indices" else {alpaca.spelled(s): s for s in symbols if alpaca.is_us_symbol(s)}
        out, now, names = [], datetime.now(UTC), list(asked)
        for i in range(0, len(names), alpaca.MAX_SYMBOLS):
            quotes = await alpaca.snapshots(names[i:i + alpaca.MAX_SYMBOLS])
            out += [row for symbol, quote in quotes.items() if symbol in asked and (row := snapshot_row(asked[symbol], quote, now))]
        return out

    async def get_intraday(self, symbol: str, interval: str, **_: Any) -> list[dict[str, Any]]:
        raise IntervalNotSupported("Alpaca serves quotes only")

    async def get_daily(self, symbol: str, **_: Any) -> list[dict[str, Any]]:
        raise IntervalNotSupported("Alpaca serves quotes only")

    async def close(self) -> None:
        return None
