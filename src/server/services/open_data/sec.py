"""SEC EDGAR for agents' code: statements, segments, filings and their text.

The figures are chosen by the same program the company research uses
(``company_research.core``): tied to the filing that reported them, in the
company's own taxonomy and currency, never the API's "latest frame" values.
Requests carry the identity the user saved with a research; without one only
SEC's API host answers, not the filing archive.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from xml.etree import ElementTree

from src.company_research import core, statements
from src.server.services.open_data.source import Source, SourceError, day, remembered
from src.tools.sec.identity import NO_IDENTITY, saved_identity

ARCHIVE = "https://www.sec.gov"
API = "https://data.sec.gov"
SOURCE = Source("SEC EDGAR", interval_s=0.13, hosts=frozenset({"www.sec.gov", "data.sec.gov"}))

MAX_SYMBOLS = 20
MAX_PERIODS = 10
DAY_S = 24 * 3600
#: Quarterly figures are held against each report's statements, some six pages a
#: report. What is not read by then is given as filed, and said to be.
_CHECK_WITHIN_S = 40
#: Said to be missing when a company does not tag it, so a hole in a table is
#: known for what it is. Others are left out in silence: a bank has no margin.
#: Beside what a research reads per quarter.
_QUARTER_EXTRA = ("cost_of_revenue", "gross_profit", "operating_income")
_CORE_METRICS = ("revenue", "gross_profit", "operating_income", "net_income", "operating_cashflow", "capex", "assets", "equity")
_ANNUAL = frozenset(core.ANNUAL_FORMS)

_EVENT_ITEMS = {
    "1.01": "Material agreement", "1.02": "Agreement terminated", "1.03": "Bankruptcy", "1.05": "Cybersecurity incident",
    "2.01": "Acquisition or disposal completed", "2.02": "Results of operations", "2.03": "New debt or obligation",
    "2.04": "Debt accelerated", "2.05": "Restructuring or exit costs", "2.06": "Impairment", "3.01": "Delisting notice",
    "3.02": "Unregistered share sale", "3.03": "Shareholder rights changed", "4.01": "Auditor changed",
    "4.02": "Earlier financials not to be relied on", "5.01": "Change of control", "5.02": "Directors or officers changed",
    "5.03": "Charter or bylaws changed", "5.07": "Shareholder vote", "7.01": "Regulation FD disclosure",
    "8.01": "Other event", "9.01": "Exhibits",
}


# --- reading ------------------------------------------------------------------


async def _headers(user_id: str | None, *, archive: bool = False) -> dict[str, str]:
    identity = await saved_identity(user_id)
    if archive and not identity:
        raise SourceError(
            "client_unavailable",
            "SEC's filing archive answers only a caller who gives a name and email. Save them once with a company research; "
            "get_financials works without.",
        )
    return {"User-Agent": identity or NO_IDENTITY}


async def _companies(user_id: str | None) -> dict[str, list[Any]]:
    """Ticker -> [cik, name]."""

    async def make() -> dict[str, list[Any]]:
        rows = await SOURCE.json(f"{ARCHIVE}/files/company_tickers.json", headers={"User-Agent": await saved_identity(user_id) or NO_IDENTITY})
        return {r["ticker"].upper(): [f"{int(r['cik_str']):010d}", r["title"]] for r in rows.values()}

    return await remembered("sec", "tickers", DAY_S, make)


async def _company(symbol: str, user_id: str | None) -> tuple[str, str]:
    wanted = symbol.strip().upper().removesuffix(".US")
    if wanted.isdigit():
        return wanted.zfill(10), ""
    known = await _companies(user_id)
    found = known.get(wanted) or known.get(wanted.replace(".", "-"))
    if not found:
        raise SourceError("not_found", f"{symbol} is not a company that files with the SEC")
    return found[0], found[1]


def _filing_rows(listed: dict[str, list[Any]]) -> list[dict[str, Any]]:
    keys = ("accessionNumber", "form", "filingDate", "acceptanceDateTime", "reportDate", "items", "primaryDocument", "primaryDocDescription")
    return [dict(zip(keys, row, strict=True)) for row in zip(*(listed.get(k) or [""] * len(listed["form"]) for k in keys), strict=True)]


async def _filings(cik: str, user_id: str | None) -> dict[str, Any]:
    async def make() -> dict[str, Any]:
        data = await SOURCE.json(f"{API}/submissions/CIK{cik}.json", headers=await _headers(user_id))
        older = [f["name"] for f in data["filings"].get("files") or []]
        return {"name": data.get("name"), "sic": data.get("sicDescription"), "filings": _filing_rows(data["filings"]["recent"]), "older": older}

    return await remembered("sec", f"filings:v2:{cik}", 600, make)


async def _older_filing(listed: dict[str, Any], accession: str, user_id: str | None) -> dict[str, Any] | None:
    """A filing from before the list SEC sends first, which for a heavy filer
    goes back only a few years."""
    for name in listed["older"]:

        async def make(name: str = name) -> list[dict[str, Any]]:
            return _filing_rows(await SOURCE.json(f"{API}/submissions/{name}", headers=await _headers(user_id)))

        rows = await remembered("sec", f"older:{name}", DAY_S, make)
        if match := next((f for f in rows if f["accessionNumber"] == accession), None):
            return match
    return None


def _url(cik: str, accession: str, name: str = "") -> str:
    return f"{ARCHIVE}/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{name}"


def _count(value: Any, most: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
        raise SourceError("invalid_argument", f"{what} must be a whole number from 1 to {most}")
    return value


# --- statements ---------------------------------------------------------------


def _statement_rows(facts: dict[str, Any], filings: list[dict[str, Any]], count: int, series: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], str]:
    """The last ``count`` periods, oldest first, and the reporting currency:
    the quarters of ``series``, or years."""
    now = datetime.now(UTC)
    profile = core.facts_profile(facts)
    years = _fiscal_years(facts, filings)
    if series is not None:
        rows = []
        for q in series["quarters"]:
            values = {m: v["value"] for m, v in q["values"].items()}
            row = {"period_end": q["end"], "period_start": q["start"], "fiscal_label": q["label"], **{k: v for k, v in values.items() if not k.startswith("_")}}
            revenue, operating = values.get("revenue"), values.get("operating_income")
            cost = values.pop("cost_of_revenue", None)
            row.pop("cost_of_revenue", None)
            if "gross_profit" not in values and revenue is not None and cost is not None:
                row["gross_profit"] = revenue - cost
            row["gross_margin"] = core._ratio(row.get("gross_profit"), revenue)
            row["net_margin"] = core._ratio(values.get("net_income"), revenue)
            row["operating_margin"] = core._ratio(operating, revenue)
            cfo, capex = values.get("operating_cashflow"), values.get("capex")
            row["free_cashflow"] = cfo - capex if cfo is not None and capex is not None and capex >= 0 else None
            row["derived"] = sorted(m for m, v in q["values"].items() if v["basis"] == "derived")
            row["accession"] = next((q["values"][m]["accession"] for m in ("revenue", "net_income", "assets") if m in q["values"]), None)
            rows.append(row)
        return rows, profile["currency"]
    observations = core.select_facts(facts, filings, now, profile=profile)
    ends = sorted({o["end"] for o in observations if o["metric"] in ("revenue", "net_income", "assets")})[-(count + 1):]
    observations = [o for o in observations if o["end"] in ends]
    first = ends[-count] if len(ends) >= count else (ends[0] if ends else None)
    rows = []
    for row in core.calculate(observations, start=first) if first else []:
        used = {o["metric"]: o for o in observations if o["end"] == row["period"]}
        anchor = used.get("revenue") or used.get("net_income") or used.get("assets") or {}
        fiscal = years.get(row["period"])
        out = {
            "period_end": row["period"], "period_start": anchor.get("start"), "fiscal_label": f"FY{fiscal}" if fiscal else None,
            **{k: v for k, v in row.items() if k != "period" and v is not None},
            "tags": {m: o["tag"] for m, o in used.items() if not m.startswith("_")}, "accession": anchor.get("accession"),
        }
        out["fcf_margin"] = core._ratio(row.get("free_cashflow"), row.get("revenue"))
        rows.append(out)
    return rows, profile["currency"]


def _fiscal_years(facts: dict[str, Any], filings: list[dict[str, Any]]) -> dict[str, int]:
    """Fiscal year by period end, as each company names its own: the one its
    annual report for that period states."""
    ends = {f["accessionNumber"]: f.get("reportDate") for f in filings if f.get("form") in _ANNUAL}
    out: dict[str, int] = {}
    for group in (facts.get("facts") or {}).values():
        for tag in ("Assets", "NetIncomeLoss", "ProfitLoss", "StockholdersEquity", "Equity"):
            for rows in ((group.get(tag) or {}).get("units") or {}).values():
                for fact in rows:
                    end = ends.get(fact.get("accn"))
                    if end and fact.get("fy") and fact.get("end") == end:
                        out.setdefault(end, fact["fy"])
    # A year whose own report is no longer in the recent list is named the way
    # the others are: some companies call the year after its start.
    if out:
        last = max(out)
        ahead = out[last] - int(last[:4])
        for end in {f["end"] for g in (facts.get("facts") or {}).values() for t in ("NetIncomeLoss", "ProfitLoss") for u in ((g.get(t) or {}).get("units") or {}).values() for f in u}:
            out.setdefault(end, int(end[:4]) + ahead)
    return out


def _latest_annual(facts: dict[str, Any], filings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the latest annual report gives, as the tags have it."""
    observations = core.select_facts(facts, filings, datetime.now(UTC))
    last = max((o["end"] for o in observations if o["metric"] in ("revenue", "net_income", "assets")), default=None)
    return [o for o in observations if o["end"] == last]


async def _lines(cik: str, accession: str, user_id: str | None) -> list[dict[str, Any]]:
    """The lines of a filing's primary statements."""

    async def make() -> list[dict[str, Any]]:
        headers = await _headers(user_id, archive=True)
        listed = (await SOURCE.get(_url(cik, accession, "FilingSummary.xml"), headers=headers)).decode("utf-8", "replace")
        pages = statements.statement_pages(listed)
        bodies = await asyncio.gather(*(SOURCE.get(_url(cik, accession, name), headers=headers) for name, _ in pages))
        return [{**line, "kind": kind} for (_, kind), body in zip(pages, bodies, strict=True) for line in statements.read_statement(body.decode("utf-8", "replace"))]

    return await remembered("sec", f"lines:v2:{accession}", 7 * DAY_S, make)


async def _quarters(cik: str, facts: dict[str, Any], filings: list[dict[str, Any]], count: int, user_id: str | None, until: float) -> tuple[dict[str, Any], bool]:
    """The quarterly series, a figure on no statement replaced by the one that
    is on one, and whether every report behind it was read in time."""

    def series_of(held: dict[str, Any]) -> dict[str, Any]:
        return core.quarterly_series(held, filings, datetime.now(UTC), count=count, extra=_QUARTER_EXTRA)

    series = await asyncio.to_thread(series_of, facts)
    reports = {part["accession"] for q in series["quarters"] for v in q["values"].values() for part in v["parts"]}
    if not reports or not await saved_identity(user_id):
        return series, not reports
    reading = {asyncio.create_task(_lines(cik, accession, user_id)): accession for accession in sorted(reports)}
    try:
        done, _ = await asyncio.wait(reading, timeout=max(0.0, until - time.monotonic()))
    finally:
        for task in reading:
            task.cancel()
    read = {}
    for task in done:
        if error := task.exception():
            if not isinstance(error, SourceError):
                raise error
        elif lines := task.result():
            read[reading[task]] = lines
    if read:
        tags = core.tag_table(core.facts_profile(facts)["taxonomy"])
        series, _ = await asyncio.to_thread(statements.quarters_on_statements, facts, series_of, read, tags)
    return series, len(read) == len(reports)


async def _on_their_lines(cik: str, facts: dict[str, Any], filings: list[dict[str, Any]], user_id: str | None) -> dict[str, Any]:
    """The facts with a metric whose tag sits on another line read from its own
    (``company_research.statements``). Without the filing's pages, as they are."""
    seen = await asyncio.to_thread(_latest_annual, facts, filings)
    if not seen or not await saved_identity(user_id):
        return facts
    accession = max(seen, key=lambda o: o["published_at"])["accession"]

    try:
        lines = await _lines(cik, accession, user_id)
    except SourceError:
        return facts
    taxonomy = core.facts_profile(facts)["taxonomy"]
    tags = core.tag_table(taxonomy)
    facts, redated = statements.years_dated_as_quarters(facts, taxonomy, tags, {accession: lines})
    if redated:
        seen = await asyncio.to_thread(_latest_annual, facts, filings)
    return statements.corrected(facts, taxonomy, tags, statements.misread(seen, {accession: lines}, tags))


async def financials(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbols = args.get("symbols")
    symbols = [symbols] if isinstance(symbols, str) else symbols
    if not isinstance(symbols, list) or not symbols or not all(isinstance(s, str) and s.strip() for s in symbols):
        raise SourceError("invalid_argument", "symbols must be a list of tickers")
    if len(symbols) > MAX_SYMBOLS:
        raise SourceError("invalid_argument", f"at most {MAX_SYMBOLS} symbols a call")
    period = args.get("period") or "annual"
    if period not in ("annual", "quarter"):
        raise SourceError("invalid_argument", "period must be annual or quarter")
    count = _count(args.get("count", 4), MAX_PERIODS, "count")
    until = time.monotonic() + _CHECK_WITHIN_S

    async def one(symbol: str) -> dict[str, Any]:
        cik, name = await _company(symbol, user_id)

        async def make() -> dict[str, Any]:
            listed = await _filings(cik, user_id)
            facts = await SOURCE.json(f"{API}/api/xbrl/companyfacts/CIK{cik}.json", headers=await _headers(user_id))
            facts = await _on_their_lines(cik, facts, listed["filings"], user_id)
            series, checked = await _quarters(cik, facts, listed["filings"], count, user_id, until) if period == "quarter" else (None, True)
            rows, currency = await asyncio.to_thread(_statement_rows, facts, listed["filings"], count, series)
            return {"rows": rows, "currency": currency, "checked": checked}

        kept = await remembered("sec", f"statements:v3:{cik}:{period}:{count}", 1800, make)
        rows = [{"symbol": symbol.strip().upper(), "currency": kept["currency"], **{k: v for k, v in r.items() if v is not None},
                 "source_url": _url(cik, r["accession"]) if r.get("accession") else None} for r in kept["rows"]]
        if not rows:
            raise SourceError("not_found", f"{symbol} has no tagged {period} statements")
        return {"rows": rows, "name": name, "checked": kept["checked"], "missing": [m for m in _CORE_METRICS if all(m not in r for r in rows)]}

    results = await asyncio.gather(*(one(s) for s in symbols), return_exceptions=True)
    data, failed, missing, unchecked = [], {}, {}, []
    for symbol, result in zip(symbols, results, strict=True):
        key = symbol.strip().upper()
        if isinstance(result, SourceError):
            failed[key] = result.detail
        elif isinstance(result, BaseException):
            raise result
        else:
            data += result["rows"]
            if result["missing"]:
                missing[key] = result["missing"]
            if not result["checked"]:
                unchecked.append(key)
    if not data:
        first = next(r for r in results if isinstance(r, SourceError))
        raise SourceError(first.code, "; ".join(dict.fromkeys(failed.values())))
    return {"data": data, "period": period, **({"not_tagged": missing} if missing else {}), **({"not_checked": unchecked} if unchecked else {}), **({"failed": failed} if failed else {})}


# --- segments -----------------------------------------------------------------

_XBRLI = "{http://www.xbrl.org/2003/instance}"
_XBRLDI = "{http://xbrl.org/2006/xbrldi}"
_AXES = {
    "StatementBusinessSegmentsAxis": "segment", "SubsegmentsAxis": "subsegment", "StatementGeographicalAxis": "geography", "ProductOrServiceAxis": "product",
    # The same three in the IFRS taxonomy.
    "SegmentsAxis": "segment", "GeographicalAreasAxis": "geography", "ProductsAndServicesAxis": "product",
}
_AXIS_ORDER = ["total", *dict.fromkeys(_AXES.values())]
_METRIC_OF_TAG = {tag: metric for metric in ("revenue", "cost_of_revenue", "gross_profit", "operating_income", "net_income", "assets", "capex", "d_and_a")
                  for tag in {**core.TAGS, **core.EXTRA_TAGS}.get(metric, []) + core.IFRS_TAGS.get(metric, [])}
_MAX_SEGMENT_TAGS = 25
_MAX_SEGMENT_ROWS = 900


_LINK = "{http://www.xbrl.org/2003/linkbase}"
_XLINK = "{http://www.w3.org/1999/xlink}"


def _member_labels(body: bytes) -> dict[str, str]:
    """What the company calls each member, from the filing's label file."""
    at, texts, arcs = {}, {}, []
    for item in ElementTree.fromstring(body).iter():
        label = item.get(f"{_XLINK}label") or ""
        if item.tag == f"{_LINK}loc":
            at[label] = (item.get(f"{_XLINK}href") or "").split("#")[-1].split("_")[-1]
        elif item.tag == f"{_LINK}label" and (item.get(f"{_XLINK}role") or "").endswith("/role/label") and item.text:
            texts[label] = item.text
        elif item.tag == f"{_LINK}labelArc":
            arcs.append((item.get(f"{_XLINK}from"), item.get(f"{_XLINK}to")))
    return {
        at[a]: re.sub(r"\s*\[member\]$|\s+Segment$|\s*\(Segment\)$", "", texts[b].strip(), flags=re.IGNORECASE)
        for a, b in arcs if a in at and b in texts and at[a].endswith("Member")
    }


def _member_name(member: str) -> str:
    base = re.sub(r"(Reportable)?(Segment|Segments)?Member$", "", member) or member
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", base).strip()


def _segment_rows(body: bytes, period: str, count: int, names: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Figures by segment, geography and product from one XBRL instance, with
    the company's own totals beside them so a sum can be checked."""
    root = ElementTree.fromstring(body)
    low, high = (330, 380) if period == "annual" else (60, 120)
    contexts: dict[str, tuple[str, str, str, str, bool]] = {}
    for context in root.iter(f"{_XBRLI}context"):
        dims = {d.get("dimension", "").split(":")[-1]: (d.text or "").strip().split(":")[-1] for d in context.iter(f"{_XBRLDI}explicitMember")}
        if next(context.iter(f"{_XBRLDI}typedMember"), None) is not None:
            continue
        operating = dims.pop("ConsolidationItemsAxis", None) or dims.pop("SegmentConsolidationItemsAxis", None)
        if operating not in (None, "OperatingSegmentsMember") or len(dims) > 2 or not set(dims) <= set(_AXES):
            continue
        when = context.find(f"{_XBRLI}period")
        start, end, instant = (when.findtext(f"{_XBRLI}{n}") if when is not None else None for n in ("startDate", "endDate", "instant"))
        if instant:
            span = ("", instant.strip()[:10])
        elif start and end and low <= (date.fromisoformat(end.strip()[:10]) - date.fromisoformat(start.strip()[:10])).days <= high:
            span = (start.strip()[:10], end.strip()[:10])
        else:
            continue
        if not dims and operating:
            continue
        # Two at once is a part of a part ("Greater China" of the brand), named
        # by both and kept apart from the plain breakdowns, whose sums it is in.
        parts = sorted(((_AXES[a], m) for a, m in dims.items()), key=lambda p: _AXIS_ORDER.index(p[0]))
        contexts[context.get("id", "")] = (*span, " / ".join(a for a, _ in parts) or "total", "/".join(m for _, m in parts), bool(operating))
    units = {u.get("id"): (u.findtext(f"{_XBRLI}measure") or "").split(":")[-1] for u in root.iter(f"{_XBRLI}unit")}
    # A member's own figure, before what it sold to other segments is taken
    # out, is the one tagged as an operating segment's; it wins over the other.
    found: dict[tuple[str, str, str, str, str], tuple[bool, float, str]] = {}
    for fact in root:
        where = contexts.get(fact.get("contextRef", ""))
        if where is None or not fact.get("unitRef") or not (fact.text or "").strip():
            continue
        try:
            value = float(fact.text)
        except ValueError:
            continue
        start, end, axis, member, operating = where
        key = (axis, member, fact.tag.split("}")[-1], start, end)
        if key not in found or operating > found[key][0]:
            found[key] = (operating, value, units.get(fact.get("unitRef")) or "")
    # Only what is told for two members or more is a breakdown.
    members: dict[tuple[str, str], set[str]] = defaultdict(set)
    for axis, member, tag, _, _ in found:
        members[(axis, tag)].add(member)
    kept = {k for k, v in members.items() if k[0] != "total" and len(v) >= 2}
    plain = {t for a, t in kept if "/" not in a}
    kept = {(a, t) for a, t in kept if "/" not in a or t in plain}
    for axis in {a for a, _ in kept}:
        tags = sorted((t for a, t in kept if a == axis), key=lambda t: (t not in _METRIC_OF_TAG, -len(members[(axis, t)]), t))
        kept -= {(axis, t) for t in tags[_MAX_SEGMENT_TAGS:]}
    broken_down = {t for _, t in kept}
    ends = sorted({end for (axis, _, tag, start, end) in found if (axis, tag) in kept and start}) or sorted({k[4] for k in found})
    ends = set(ends[-count:])
    # One line per measure: where two tags mean the same one, the first choice.
    choice = {tag: i for i, tag in enumerate(_METRIC_OF_TAG)}
    best: dict[tuple[str, str, str, str, str], str] = {}
    for axis, member, tag, start, end in sorted(found, key=lambda k: choice.get(k[2], 0)):
        best.setdefault((axis, member, _METRIC_OF_TAG.get(tag, tag), start, end), tag)
    rows = [
        {
            "axis": axis, "member": " / ".join((names or {}).get(m) or _member_name(m) for m in member.split("/")) if member else "Total company", "metric": _METRIC_OF_TAG.get(tag, tag), "tag": tag,
            **({"period_start": start} if start else {}), "period_end": end, "value": int(value) if value.is_integer() else value, "unit": unit,
        }
        for (axis, member, tag, start, end), (_, value, unit) in found.items()
        if end in ends and best[(axis, member, _METRIC_OF_TAG.get(tag, tag), start, end)] == tag and ((axis, tag) in kept or (axis == "total" and tag in broken_down))
    ]
    rows.sort(key=lambda r: ("/" in r["axis"], _AXIS_ORDER.index(r["axis"].split(" / ")[0]), r["axis"], r["metric"], r["member"], r["period_end"]))
    return rows[:_MAX_SEGMENT_ROWS]


async def segments(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbol = str(args.get("symbol") or "")
    period = args.get("period") or "annual"
    if period not in ("annual", "quarter"):
        raise SourceError("invalid_argument", "period must be annual or quarter")
    count = _count(args.get("count", 3), 3, "count")
    cik, _ = await _company(symbol, user_id)
    forms = ("10-K", "20-F", "40-F") if period == "annual" else ("10-Q",)
    listed = await _filings(cik, user_id)
    filing = next((f for f in listed["filings"] if f["form"] in forms), None)
    if filing is None:
        raise SourceError("not_found", f"{symbol} has no recent {' or '.join(forms)}")
    accession = filing["accessionNumber"]

    async def make() -> list[dict[str, Any]]:
        headers = await _headers(user_id, archive=True)
        index = await SOURCE.json(_url(cik, accession, "index.json"), headers=headers)
        names = [item["name"] for item in index["directory"]["item"]]
        instance = next((n for n in names if n.endswith("_htm.xml")), None)
        if instance is None:
            raise SourceError("not_found", f"{symbol}'s {filing['form']} carries no tagged data")
        body = await SOURCE.get(_url(cik, accession, instance), headers=headers)
        labels: dict[str, str] = {}
        if named := next((n for n in names if n.endswith("_lab.xml")), None):
            try:
                labels = await asyncio.to_thread(_member_labels, await SOURCE.get(_url(cik, accession, named), headers=headers))
            except (SourceError, ElementTree.ParseError):
                pass  # the tag's own name will do
        return await asyncio.to_thread(_segment_rows, body, period, count, labels)

    rows = await remembered("sec", f"segments:{accession}:{period}:{count}", 7 * DAY_S, make)
    if not any(r["axis"] != "total" for r in rows):
        raise SourceError("not_found", f"{symbol}'s {filing['form']} breaks no figure down by segment, geography or product")
    return {"symbol": symbol.strip().upper(), "data": rows, "form": filing["form"], "filed": filing["filingDate"], "source_url": _url(cik, accession, filing["primaryDocument"])}


# --- filings and events -------------------------------------------------------

_GROUPS = {
    "event": ("8-K", "8-K/A", "6-K"), "report": ("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F"),
    "insider": ("3", "4", "4/A", "5", "144"), "holder": ("SC 13D", "SC 13D/A", "SC 13G", "SC 13G/A", "SCHEDULE 13D", "SCHEDULE 13D/A", "SCHEDULE 13G", "SCHEDULE 13G/A"),
    "offering": ("S-1", "S-1/A", "S-3", "S-3ASR", "F-3", "F-3ASR", "424B2", "424B3", "424B4", "424B5"), "merger": ("S-4", "S-4/A", "DEFM14A", "SC TO-T", "SC TO-I", "SC 14D9"),
    "proxy": ("DEF 14A", "DEFA14A"),
}
_GROUP_OF = {form: group for group, forms in _GROUPS.items() for form in forms}


async def events(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbols = args.get("symbols")
    symbols = [symbols] if isinstance(symbols, str) else symbols
    if not isinstance(symbols, list) or not symbols or len(symbols) > MAX_SYMBOLS:
        raise SourceError("invalid_argument", f"symbols must be a list of 1 to {MAX_SYMBOLS} tickers")
    kinds = args.get("kinds") or ["event", "report", "holder", "offering", "merger"]
    if not isinstance(kinds, list) or not set(kinds) <= set(_GROUPS):
        raise SourceError("invalid_argument", f"kinds must be from {', '.join(_GROUPS)}")
    since = day(args.get("since"), "since") or (date.today() - timedelta(days=90)).isoformat()
    rows, failed = [], {}
    for symbol in symbols:
        try:
            cik, _ = await _company(str(symbol), user_id)
            listed = await _filings(cik, user_id)
        except SourceError as error:
            failed[str(symbol).upper()] = error.detail
            continue
        for filing in listed["filings"]:
            kind = _GROUP_OF.get(filing["form"])
            if filing["filingDate"] < since or kind not in kinds:
                continue
            items = [i.strip() for i in (filing.get("items") or "").split(",") if i.strip()]
            rows.append({
                "symbol": str(symbol).strip().upper(), "filed": filing["filingDate"], "accepted_at": filing["acceptanceDateTime"], "kind": kind, "form": filing["form"],
                **({"period_end": filing["reportDate"]} if filing.get("reportDate") else {}),
                **({"items": [f"{i} {_EVENT_ITEMS[i]}" if i in _EVENT_ITEMS else i for i in items]} if items else {}),
                "accession": filing["accessionNumber"], "url": _url(cik, filing["accessionNumber"], filing["primaryDocument"]),
            })
    if failed and len(failed) == len(symbols):
        raise SourceError("not_found", "; ".join(failed.values()))
    rows.sort(key=lambda r: r["accepted_at"])
    return {"data": rows[-300:], "since": since, **({"truncated": True} if len(rows) > 300 else {}), **({"failed": failed} if failed else {})}


# --- the text of a filing -----------------------------------------------------


def _plain_text(body: bytes) -> str:
    """A filing's text, each table row on one line with its cells apart."""
    from lxml import html

    tree = html.fromstring(body)
    for bad in tree.xpath("//script|//style|//*[local-name()='header'][ancestor::*[local-name()='header']]|//*[contains(@style,'display:none')]"):
        bad.drop_tree()
    for row in tree.iter("tr"):
        cells = [" ".join(c.text_content().split()) for c in row.iter("td", "th")]
        # "$", "(" and "%" stand in cells of their own beside their figure.
        line = re.sub(r"\(\s*\|\s*", "(", " | ".join(c for c in cells if c))
        line = re.sub(r"\$ \| ", "$", line)
        line = re.sub(r" \| ([)%])", r"\1", line)
        for child in list(row):
            row.remove(child)
        row.text = f"\n{line}\n"
    for block in tree.iter("p", "div", "br", "li", "h1", "h2", "h3", "h4"):
        block.tail = "\n" + (block.tail or "")
    lines = (" ".join(line.split()) for line in tree.text_content().splitlines())
    return "\n".join(line for line in lines if line)


def _passages(text: str, query: str, most: int = 8, size: int = 1500) -> list[dict[str, Any]]:
    """The stretches of ``text`` that hold most of the query's words."""
    words = [w for w in dict.fromkeys(re.findall(r"[\w%.-]+", query.lower())) if len(w) > 2 or w.isdigit()]
    if not words:
        return []
    chunks, start = [], 0
    while start < len(text):
        end = text.rfind("\n", start, start + size)
        end = end if end > start else min(start + size, len(text))
        chunks.append((start, text[start:end]))
        start = end + 1
    low = [(at, chunk, chunk.lower()) for at, chunk in chunks]
    rarity = {w: 1 / max(1, sum(w in c for _, _, c in low)) for w in words}
    scored = [(sum(w in c for w in words) + sum(rarity[w] for w in words if w in c), at, chunk) for at, chunk, c in low]
    best = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], s[1]))[:most]
    return [{"at": at, "text": chunk.strip()} for _, at, chunk in sorted(best, key=lambda s: s[1])]


#: What each statement is called, whoever files it. A company that has both an
#: income statement and one of comprehensive income means the first.
_STATEMENTS = {
    "income": r"operations|income|earnings|profit|loss",
    "balance": r"balance sheet|financial (?:position|condition)",
    "cash_flow": r"cash flow",
}


def _statement_file(summary: bytes, statement: str) -> str | None:
    """The page of a filing's own index (FilingSummary.xml) that holds a statement."""
    named = []
    for report in ElementTree.fromstring(summary).iter("Report"):
        name, file = (report.findtext("ShortName") or "").lower(), report.findtext("HtmlFileName")
        if report.findtext("MenuCategory") == "Statements" and file and "parenthetical" not in name:
            named.append((name, file))
    other = [w for k, w in _STATEMENTS.items() if k != statement]
    fits = [(n, f) for n, f in named if re.search(_STATEMENTS[statement], n)
            and not (statement == "income" and re.search("|".join([*other, "equity"]), n))]
    return min(fits, key=lambda x: "comprehensive" in x[0], default=("", None))[1]


def _statement_text(body: bytes) -> str:
    """The table alone: SEC's page goes on to define every tag in it."""
    from lxml import etree, html

    table = next(iter(html.fromstring(body).xpath("//table[contains(@class,'report')]")), None)
    return _plain_text(etree.tostring(table, method="html", with_tail=False)) if table is not None else ""


async def _press_exhibits(cik: str, accession: str, headers: dict[str, str]) -> list[tuple[str, str]]:
    """(type, file) of the releases a current report brings: its own page only
    says that they are attached."""
    index = (await SOURCE.get(_url(cik, accession, f"{accession}-index-headers.html"), headers=headers)).decode("utf-8", "replace")
    files = re.findall(r"&lt;TYPE&gt;([^\s&<]+)[\s\S]*?&lt;FILENAME&gt;([^\s&<]+)", index)
    return [(kind, name) for kind, name in files if kind.upper().startswith("EX-99") and name.lower().endswith((".htm", ".html"))][:4]


async def filing_text(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbol, accession, statement = str(args.get("symbol") or ""), args.get("accession"), args.get("statement")
    if statement and statement not in _STATEMENTS:
        raise SourceError("invalid_argument", f"statement must be one of {', '.join(_STATEMENTS)}")
    form = str(args.get("form") or "10-K").upper()
    query = str(args.get("query") or "").strip()[:300]
    cik, _ = await _company(symbol, user_id)
    listed = await _filings(cik, user_id)
    match = next((f for f in listed["filings"] if (f["accessionNumber"] == accession if accession else f["form"] == form)), None)
    if match is None and accession:
        match = await _older_filing(listed, str(accession), user_id)
    if match is None:
        raise SourceError("not_found", f"{symbol} has no filing {accession or form}")
    current = match["form"] in _GROUPS["event"]
    url = _url(cik, match["accessionNumber"], match["primaryDocument"])

    async def make() -> str:
        headers = await _headers(user_id, archive=True)
        parts = [await asyncio.to_thread(_plain_text, await SOURCE.get(url, headers=headers))]
        if current:
            for kind, name in await _press_exhibits(cik, match["accessionNumber"], headers):
                body = await SOURCE.get(_url(cik, match["accessionNumber"], name), headers=headers)
                parts.append(f"[{kind}: {_url(cik, match['accessionNumber'], name)}]\n{await asyncio.to_thread(_plain_text, body)}")
        return "\n\n".join(parts)

    async def make_statement() -> str:
        headers = await _headers(user_id, archive=True)
        summary = await SOURCE.get(_url(cik, match["accessionNumber"], "FilingSummary.xml"), headers=headers)
        file = _statement_file(summary, statement)
        text = _statement_text(await SOURCE.get(_url(cik, match["accessionNumber"], file), headers=headers)) if file else ""
        if not text:
            raise SourceError("not_found", f"{symbol}'s {match['form']} carries no {statement} statement; read its text instead")
        return text

    about = {"symbol": symbol.strip().upper(), "form": match["form"], "filed": match["filingDate"], "period_end": match.get("reportDate"), "accession": match["accessionNumber"], "source_url": url}
    if statement:
        text = await remembered("sec", f"statement:{match['accessionNumber']}:{statement}", 7 * DAY_S, make_statement)
        return {**about, "data": [{"at": 0, "text": text}], "chars": len(text)}
    text = await remembered("sec", f"text:{'exhibits:' if current else ''}{match['accessionNumber']}", 7 * DAY_S, make)
    if query:
        return {**about, "data": _passages(text, query), "chars": len(text)}
    return {**about, "data": [{"at": 0, "text": text}], "chars": len(text)}


# --- insiders -----------------------------------------------------------------

_CODES = {"P": "bought on the market", "S": "sold on the market", "A": "granted", "M": "options exercised", "F": "withheld for tax", "G": "gift", "D": "returned to the company", "C": "converted"}
_MAX_FORMS = 40


def _insider_rows(body: bytes) -> list[dict[str, Any]]:
    start = body.find(b"<ownershipDocument")
    end = body.find(b"</ownershipDocument>")
    if start < 0 or end < 0:
        return []
    root = ElementTree.fromstring(body[start:end + len(b"</ownershipDocument>")])
    owner = root.find("reportingOwner")
    role = owner.find("reportingOwnerRelationship") if owner is not None else None
    title = (role.findtext("officerTitle") or "").strip() if role is not None else ""
    if role is not None and not title:
        title = "Director" if (role.findtext("isDirector") or "") in ("1", "true") else "10% owner" if (role.findtext("isTenPercentOwner") or "") in ("1", "true") else ""
    plan = (root.findtext("aff10b5One") or "") in ("1", "true")
    rows = []
    for t in root.iter("nonDerivativeTransaction"):

        def read(path: str, t: Any = t) -> str:
            return (t.findtext(f"{path}/value") or "").strip()

        shares, price = read("transactionAmounts/transactionShares"), read("transactionAmounts/transactionPricePerShare")
        code = (t.findtext("transactionCoding/transactionCode") or "").strip()
        rows.append({
            "date": read("transactionDate")[:10], "owner": (owner.findtext("reportingOwnerId/rptOwnerName") or "").strip() if owner is not None else "", "title": title,
            "code": code, "what": _CODES.get(code, "other"), "acquired": read("transactionAmounts/transactionAcquiredDisposedCode") == "A",
            "shares": float(shares) if shares else None, "price": float(price) if price else None,
            "value": round(float(shares) * float(price), 2) if shares and price else None,
            "shares_after": float(read("postTransactionAmounts/sharesOwnedFollowingTransaction") or 0) or None, "planned_10b5_1": plan,
        })
    return rows


async def insiders(args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    symbol = str(args.get("symbol") or "")
    days = _count(args.get("days", 90), 365, "days")
    cik, _ = await _company(symbol, user_id)
    since = (date.today() - timedelta(days=days)).isoformat()
    forms = [f for f in (await _filings(cik, user_id))["filings"] if f["form"] == "4" and f["filingDate"] >= since]
    headers = await _headers(user_id, archive=True)

    async def one(filing: dict[str, Any]) -> list[dict[str, Any]]:
        # The listed document is the styled page; the data is the same name without the style folder.
        name = filing["primaryDocument"].split("/")[-1]
        url = _url(cik, filing["accessionNumber"], name)

        async def make() -> list[dict[str, Any]]:
            return _insider_rows(await SOURCE.get(url, headers=headers))

        rows = await remembered("sec", f"form4:{filing['accessionNumber']}", 7 * DAY_S, make)
        return [{**r, "filed": filing["filingDate"], "url": url} for r in rows]

    rows = [r for part in await asyncio.gather(*(one(f) for f in forms[:_MAX_FORMS])) for r in part]
    rows.sort(key=lambda r: r["date"])
    return {"symbol": symbol.strip().upper(), "data": rows, "currency": "USD", "since": since, **({"truncated": True} if len(forms) > _MAX_FORMS else {})}
