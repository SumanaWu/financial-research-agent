"""US macro data from FRED: a series as it stands or as it stood on a day,
the Treasury curve, and when the main figures come out next.

"As it stood" matters: GDP and payrolls are revised for years, and a judgment
about a past day may only use what had been published by then."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import date, timedelta
from typing import Any

from src.server.services.open_data.source import Source, SourceError, day, remembered

SOURCE = Source("FRED", interval_s=0.05, hosts=frozenset({"api.stlouisfed.org"}))
FED = Source("Federal Reserve", hosts=frozenset({"www.federalreserve.gov"}))
_BASE = "https://api.stlouisfed.org/fred"
HOUR_S = 3600
MAX_ROWS = 2000

#: The names the macro tools document, as FRED series.
SERIES = {
    "GDP": "GDP", "CPI": "CPIAUCSL", "unemploymentRate": "UNRATE", "federalFundsRate": "FEDFUNDS", "inflationRate": "T10YIE",
    "retailSales": "RSXFS", "consumerSentiment": "UMCSENT", "nonFarmPayrolls": "PAYEMS",
}
_TENORS = {
    "month1": "DGS1MO", "month3": "DGS3MO", "month6": "DGS6MO", "year1": "DGS1", "year2": "DGS2", "year3": "DGS3", "year5": "DGS5",
    "year7": "DGS7", "year10": "DGS10", "year20": "DGS20", "year30": "DGS30",
}
#: Release id -> (name, the hour it usually comes out, New York time).
_RELEASES = {
    10: ("Consumer Price Index", "08:30"), 50: ("Employment Situation (payrolls, unemployment rate)", "08:30"), 53: ("Gross Domestic Product", "08:30"),
    54: ("Personal Income and Outlays (PCE inflation)", "08:30"), 9: ("Retail Sales, advance", "08:30"), 46: ("Producer Price Index", "08:30"),
    180: ("Weekly unemployment claims", "08:30"), 192: ("Job Openings and Labor Turnover (JOLTS)", "10:00"), 13: ("Industrial Production", "09:15"),
    27: ("Housing starts and permits", "08:30"), 91: ("University of Michigan consumer sentiment", "10:00"),
}


def configured() -> bool:
    return bool(os.getenv("FRED_API_KEY"))


async def _fred(path: str, **params: Any) -> dict[str, Any]:
    key = os.getenv("FRED_API_KEY")
    if not key:
        raise SourceError("client_unavailable", "FRED_API_KEY is not set on the server")
    return await SOURCE.json(f"{_BASE}/{path}", params={**params, "api_key": key, "file_type": "json"})


async def _observations(series: str, *, start: str | None, end: str | None, limit: int, as_of: str | None) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"series_id": series, "sort_order": "desc", "limit": limit}
    params |= {"observation_start": start} if start else {}
    params |= {"observation_end": end} if end else {}
    params |= {"realtime_start": as_of, "realtime_end": as_of} if as_of else {}

    async def make() -> list[dict[str, Any]]:
        rows = (await _fred("series/observations", **params))["observations"]
        return [{"date": r["date"], "value": float(r["value"])} for r in rows if r["value"] != "."]

    return await remembered("fred", f"obs:{series}:{start}:{end}:{limit}:{as_of}", HOUR_S, make)


async def series(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    name = str(args.get("name") or "").strip()
    code = SERIES.get(name, name.upper())
    if not re.fullmatch(r"[A-Z0-9_]{1,40}", code):
        raise SourceError("invalid_argument", f"name must be one of {', '.join(SERIES)}, or a FRED series id such as BAMLH0A0HYM2")
    limit = args.get("limit", 50)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ROWS:
        raise SourceError("invalid_argument", f"limit must be a whole number from 1 to {MAX_ROWS}")
    as_of = day(args.get("as_of"), "as_of")

    async def make() -> dict[str, Any]:
        found = (await _fred("series", series_id=code))["seriess"][0]
        return {
            "id": found["id"], "description": found["title"], "country": "US", "unit": found["units"], "frequency": found["frequency"].lower(),
            "adjustment": found["seasonal_adjustment"].lower(), "last_updated": found["last_updated"],
        }

    try:
        about, rows = await asyncio.gather(
            remembered("fred", f"about:{code}", HOUR_S, make),
            _observations(code, start=None, end=None, limit=limit, as_of=as_of),
        )
    except SourceError as error:
        if error.code != "invalid_argument":
            raise
        when = f" that had been published by {as_of}" if as_of else ""
        raise SourceError("not_found", f"FRED has no series {code}{when}") from None
    return {"data": rows, "indicator": name, "series": about, **({"as_of": as_of} if as_of else {})}


async def curve(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    end = day(args.get("to_date"), "to_date") or date.today().isoformat()
    start = day(args.get("from_date"), "from_date") or (date.fromisoformat(end) - timedelta(days=90)).isoformat()
    if start > end:
        raise SourceError("invalid_argument", "from_date is after to_date")
    held = await asyncio.gather(*(_observations(code, start=start, end=end, limit=MAX_ROWS, as_of=None) for code in _TENORS.values()))
    days: dict[str, dict[str, Any]] = {}
    for tenor, rows in zip(_TENORS, held, strict=True):
        for row in rows:
            days.setdefault(row["date"], {"date": row["date"]})[tenor] = row["value"]
    return {"data": [days[d] for d in sorted(days, reverse=True)], "from_date": start, "to_date": end}


def _meetings(page: str) -> list[str]:
    """The day each scheduled FOMC meeting ends and its decision is announced."""
    months = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
    out, year, month = [], 0, 0
    for found in re.finditer(r"(20\d\d) FOMC Meetings|fomc-meeting__month[^>]*>(?:<strong>)?([A-Za-z/]+)|fomc-meeting__date[^>]*>([^<]+)", page):
        if found[1]:
            year = int(found[1])
        elif found[2]:
            # "Apr/May" is a meeting that ends in the second month.
            month = months.get(found[2].split("/")[-1][:3].lower(), 0)
        elif year and month and (days := re.fullmatch(r"\s*\d+-(\d+)\*?\s*", found[3])):
            out.append(date(year, month, int(days[1])).isoformat())
    return sorted(set(out))


async def calendar(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    start = day(args.get("from_date"), "from_date") or date.today().isoformat()
    end = day(args.get("to_date"), "to_date") or (date.fromisoformat(start) + timedelta(days=14)).isoformat()
    if start > end:
        raise SourceError("invalid_argument", "from_date is after to_date")

    async def release(number: int) -> list[str]:
        async def make() -> list[str]:
            rows = await _fred("release/dates", release_id=number, include_release_dates_with_no_data="true", sort_order="desc", limit=60)
            return [r["date"] for r in rows["release_dates"]]

        return await remembered("fred", f"release:{number}", 6 * HOUR_S, make)

    async def meetings() -> list[str]:
        async def make() -> list[str]:
            page = await FED.get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm")
            return _meetings(page.decode("utf-8", "replace"))

        try:
            return await remembered("fred", "fomc", 24 * HOUR_S, make)
        except SourceError:
            return []

    *dates, fomc = await asyncio.gather(*(release(n) for n in _RELEASES), meetings())
    rows = [
        {"date": d, "country": "US", "event": event, "usual_time_new_york": hour}
        for (event, hour), held in zip(_RELEASES.values(), dates, strict=True) for d in held if start <= d <= end
    ]
    rows += [{"date": d, "country": "US", "event": "FOMC rate decision", "usual_time_new_york": "14:00"} for d in fomc if start <= d <= end]
    # FRED learns a year's dates late: a release without a coming one is named,
    # so an empty stretch does not read as a quiet one.
    today = date.today().isoformat()
    undated = [event for (event, _), held in zip(_RELEASES.values(), dates, strict=True) if not any(d >= today for d in held)]
    undated += [] if any(d >= today for d in fomc) else ["FOMC rate decision"]
    return {
        "data": sorted(rows, key=lambda r: (r["date"], r["usual_time_new_york"])), "from_date": start, "to_date": end,
        **({"next_date_unknown": undated} if undated and end >= today else {}),
    }
