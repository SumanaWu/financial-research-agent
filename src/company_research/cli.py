"""Run inside the research sandbox: python -m company_research.cli ..."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .compare import compare
from .core import (
    company_fiscal_years,
    facts_profile,
    tag_table,
    ANALYSIS_SECTIONS,
    QUARTERLY_FORMS,
    OPTIONAL_SECTIONS,
    ResearchRequest,
    allowed_references,
    anomalies,
    calculate,
    cutoff,
    digest,
    filter_analysis,
    filter_judgments,
    fold_delivery,
    peer_reference_ids,
    reader_text,
    filer_kind,
    other_interests,
    research_industry,
    valuation_reference_ids,
    quarter_source_ids,
    quarterly_series,
    annual_periods,
    select_facts,
    validate_analysis,
    validate_bundle,
)
from .briefs import build_briefs, needs_path, supplement
from .check import run_check
from .memo import MEMO_WORK
from .statements import corrected, misread, name_lines, quarters_on_statements, read_statement, statement_pages, years_dated_as_quarters
from .evidence import build_evidence, evidence_ids, evidence_sources, exhibit_needed, paragraph_lookup

# A filing document larger than this is not read (its XBRL figures still are):
# a bank's 10-K can pass 20 MB; one oversized document must not stop a research.
MAX_FILING_BYTES = 60_000_000
# SEC asks automated clients to stay under 10 requests per second.
_MIN_INTERVAL = 0.15
_rate_lock = threading.Lock()
_last_request = [0.0]
# Peers are collected by parallel processes; they share one pace through this file.
_shared_pace = [None]
# Subdirectories whose files are sealed into the manifest alongside top-level files.
SEALED_DIRS = ("raw", "evidence", "analysis", "briefs", "memo")
UNSEALED = {"manifest.json", "scope.json", "progress.json", "run_ledger.json"}


def _check_identity(identity):
    if "@" not in identity or "example.com" in identity:
        raise ValueError("Provide a real SEC identity: name and contact email")


def _throttle():
    with _rate_lock:
        if _shared_pace[0] is not None:
            try:
                import fcntl

                with open(_shared_pace[0], "a+") as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX)
                    handle.seek(0)
                    last = float(handle.read() or 0)
                    wait = last + _MIN_INTERVAL - time.time()
                    if wait > 0:
                        time.sleep(min(wait, 1.0))
                    handle.seek(0)
                    handle.truncate()
                    handle.write(repr(time.time()))
                return
            except (OSError, ValueError, ImportError):
                pass
        wait = _last_request[0] + _MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request[0] = time.monotonic()


def fetch(url, identity, *, limit=None, attempts=4):
    """GET with SEC throttling and retries on network errors, 429 and 5xx."""
    _check_identity(identity)
    for attempt in range(attempts):
        _throttle()
        try:
            with urlopen(
                Request(url, headers={"User-Agent": identity}), timeout=30
            ) as response:
                return response.read() if limit is None else response.read(limit + 1)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise
        except OSError:
            if attempt == attempts - 1:
                raise
        time.sleep(min(2**attempt, 8))


def get_json(url, identity):
    return json.loads(fetch(url, identity))


def sec_cache_dir(root):
    """research/.cache: SEC responses shared by every research in the workspace."""
    for folder in [root, *root.parents]:
        if folder.name == "research":
            return folder / ".cache"
    return None


CACHE_LIMIT = 1024 * 1024 * 1024  # 1 GB of SEC responses per workspace


def prune_cache(cache_root, limit=CACHE_LIMIT):
    """Keep research/.cache under ``limit`` bytes: drop whole companies, least
    recently used first. A dropped company is fetched again when next needed."""
    import shutil

    if cache_root is None or not cache_root.is_dir():
        return {"removed": [], "bytes": 0}
    companies = []
    for folder in cache_root.iterdir():
        if not folder.is_dir():
            continue
        files = [p for p in folder.rglob("*") if p.is_file()]
        size = sum(p.stat().st_size for p in files)
        used = max((p.stat().st_mtime for p in files), default=0)
        companies.append((used, size, folder))
    total = sum(size for _, size, _ in companies)
    removed = []
    for used, size, folder in sorted(companies, key=lambda c: c[0]):
        if total <= limit:
            break
        shutil.rmtree(folder, ignore_errors=True)
        total -= size
        removed.append(folder.name)
    return {"removed": removed, "bytes": total}


def cached_json(url, identity, cache, name, cutoff_at):
    """GET ``url`` through the workspace cache. A cached copy fetched after the
    cutoff already holds every filing accepted before it, and facts are chosen
    by acceptance time, so it gives the same snapshot; an older copy is refetched."""
    if cache is not None:
        path, meta = cache / name, cache / (name + ".meta")
        try:
            fetched = datetime.fromisoformat(json.loads(meta.read_text())["fetched_at"])
            if fetched >= cutoff_at:
                data = json.loads(path.read_text())
                os.utime(meta)  # last use, which the cache cap keeps
                return data, True
        except (OSError, ValueError, KeyError):
            pass
    data = get_json(url, identity)
    if cache is not None:
        try:
            cache.mkdir(parents=True, exist_ok=True)
            for target, body in ((path, data), (meta, {"fetched_at": datetime.now(UTC).isoformat(), "url": url})):
                temporary = target.with_suffix(target.suffix + f".{os.getpid()}.tmp")
                temporary.write_text(json.dumps(body))
                temporary.replace(target)
        except OSError:
            pass
    return data, False


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def quarter_filings(series):
    """The filings the quarterly figures were taken from."""
    return {part["accession"] for q in series["quarters"] for value in q["values"].values() for part in value["parts"]}


def read_statements(cik, accessions, identity, cache):
    """The lines of the primary statements of each filing, by accession.
    A filing never changes, so what was read is kept; one whose pages cannot be
    fetched is left out, and its figures stay as their tags give them."""
    def one(accession):
        kept = cache / f"statements-{accession}.json" if cache is not None else None
        try:
            return json.loads(kept.read_text())
        except (AttributeError, OSError, ValueError):
            pass
        folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
        try:
            pages = statement_pages(fetch(folder + "FilingSummary.xml", identity).decode("utf-8", "replace"))
            lines = [{**line, "kind": kind} for name, kind in pages
                     for line in read_statement(fetch(folder + name, identity).decode("utf-8", "replace"))]
        except (OSError, ValueError):
            return []
        if kept is not None and lines:
            try:
                kept.write_text(json.dumps(lines))
            except OSError:
                pass
        return lines

    with ThreadPoolExecutor(max_workers=4) as pool:
        return {a: lines for a, lines in zip(accessions, pool.map(one, accessions)) if lines}


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def collect(spec, root, identity, *, documents=True):
    """Snapshot SEC data for ``spec`` into ``root``; ``documents`` also saves
    the filing documents (peers need only the financial data)."""
    root.mkdir(parents=True, exist_ok=True)
    if (root / "scope.json").is_file():
        spec = ResearchRequest(**json.loads((root / "scope.json").read_text()))
    request = spec.model_dump(mode="json")
    if (root / "request.json").exists():
        stored = json.loads((root / "request.json").read_text())
        if spec.cutoff_at is None:
            request["cutoff_at"] = stored.get("cutoff_at")
        stored.setdefault("full_research", False)
        if stored != request:
            raise ValueError(
                "Existing snapshot has another request; use a new directory"
            )
        required = (
            "sources.json",
            "observations.json",
            "snapshot.json",
            "raw/companyfacts.json",
            "raw/submissions.json",
        )
        if not all((root / name).is_file() for name in required):
            raise ValueError(
                "Cached snapshot is incomplete; use a new research directory"
            )
        return {"action": "collect", "cached": True, "peers": spec.peers}
    spec.cutoff_at = cutoff(spec)
    request = spec.model_dump(mode="json")
    raw = root / "raw"
    raw.mkdir(exist_ok=True)
    cache = sec_cache_dir(root)
    if cache is not None:
        try:
            cache.mkdir(parents=True, exist_ok=True)
            _shared_pace[0] = cache / "pace"
        except OSError:
            pass
    cache = cache / spec.cik if cache is not None else None
    hits = []
    submissions, hit = cached_json(
        f"https://data.sec.gov/submissions/CIK{spec.cik}.json", identity, cache, "submissions.json", spec.cutoff_at
    )
    hits.append(hit)
    write(raw / "submissions.json", submissions)
    recent = submissions["filings"]["recent"]
    tables = [recent]
    for item in submissions["filings"].get("files", []):
        if item.get("filingFrom", "") <= spec.as_of.isoformat():
            table, hit = cached_json(
                "https://data.sec.gov/submissions/" + item["name"], identity, cache, item["name"], spec.cutoff_at
            )
            hits.append(hit)
            write(raw / item["name"], table)
            tables.append(table)
    filings = [
        dict(zip(table, values)) for table in tables for values in zip(*table.values())
    ]
    facts, hit = cached_json(
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{spec.cik}.json", identity, cache, "companyfacts.json", spec.cutoff_at
    )
    hits.append(hit)
    write(raw / "companyfacts.json", facts)
    facts_sha256 = digest(facts)
    observations = select_facts(facts, filings, cutoff(spec))
    periods = annual_periods(observations, spec.start)
    observations = [o for o in observations if o["end"] in periods]
    # A tag can sit on another line than the one it names: each figure is held
    # against the statements themselves, the latest report alone for a peer.
    annual = sorted({o["accession"] for o in observations}, key=lambda a: max(o["end"] for o in observations if o["accession"] == a))
    statements = read_statements(spec.cik, annual if documents else annual[-1:], identity, cache)
    taxonomy = facts_profile(facts)["taxonomy"]
    facts, redated = years_dated_as_quarters(facts, taxonomy, tag_table(taxonomy), statements)
    if redated:
        observations = [o for o in select_facts(facts, filings, cutoff(spec)) if o["end"] in periods]
    corrections = misread(observations, statements, tag_table(taxonomy))
    if corrections:
        facts = corrected(facts, taxonomy, tag_table(taxonomy), corrections)
        observations = [o for o in select_facts(facts, filings, cutoff(spec)) if o["end"] in periods]
    lines = name_lines(observations, statements, tag_table(taxonomy))
    # So are the quarterly figures, against the quarterly reports as well. A
    # company that files none (a foreign one) has no such report to read.
    def series_of(held):
        return quarterly_series(held, filings, cutoff(spec), start=spec.start)

    forms = {f["accessionNumber"]: f.get("form") for f in filings}
    series, by_quarter = series_of(facts), {}
    reports = sorted(a for a in quarter_filings(series) if forms.get(a) in QUARTERLY_FORMS) if documents else []
    interim = read_statements(spec.cik, reports, identity, cache)
    if interim:
        series, by_quarter = quarters_on_statements(facts, series_of, {**statements, **interim}, tag_table(taxonomy))
        by_quarter |= {"read": sorted(interim), "unread": sorted(set(reports) - set(interim))}
    quarterly = select_facts(facts, filings, cutoff(spec), annual=False)
    latest_quarter = max((o["end"] for o in quarterly), default=None)
    quarterly = [o for o in quarterly if o["end"] == latest_quarter]
    write(root / "quarters.json", series)
    accessions = {o["accession"] for o in observations + quarterly} | quarter_filings(series)
    sources = []
    for accession in sorted(accessions):
        filing = next(f for f in filings if f["accessionNumber"] == accession)
        base = f"https://www.sec.gov/Archives/edgar/data/{int(spec.cik)}/{accession.replace('-', '')}/"
        sources.append(
            {"id": accession, "url": base + filing.get("primaryDocument", ""), **filing}
        )

    skipped = []

    def download(source):
        content = fetch(source["url"], identity, limit=MAX_FILING_BYTES)
        if len(content) > MAX_FILING_BYTES:
            # Its text is not read; the research goes on with the rest.
            source["skipped"] = "too_large"
            skipped.append(source["id"])
            return
        (raw / (source["id"] + ".html")).write_bytes(content)
        source["sha256"] = hashlib.sha256(content).hexdigest()
        # Some annual reports say "see exhibit 15.1" where their text should be.
        named = exhibit_needed(content, source.get("form") or "") if source["id"] in read else None
        exhibit = named and next((name for kind, name in exhibits_of(source["url"].rsplit("/", 1)[0] + "/", source["id"], identity)
                                  if re.match(rf"EX-{named.split('.')[0]}(?!\d)", kind.upper())), None)
        if exhibit:
            source["exhibit_url"] = source["url"].rsplit("/", 1)[0] + "/" + exhibit
            attached = fetch(source["exhibit_url"], identity, limit=MAX_FILING_BYTES)
            if len(attached) <= MAX_FILING_BYTES:
                (raw / (source["id"] + ".exhibit.html")).write_bytes(attached)
                source["exhibit_sha256"] = hashlib.sha256(attached).hexdigest()

    if documents:
        read = {s["id"] for s in evidence_sources(sources)}
        sources.extend(press_releases(spec, filings, identity, periods))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(download, sources))
    snapshot_market(raw, spec, submissions, facts, filings, periods)
    write(root / "sources.json", sources)
    write(root / "observations.json", observations)
    write(
        root / "snapshot.json",
        {
            "fetched_at": datetime.now(UTC).isoformat(),
            "sec_cache": "hit" if all(hits) else "partial" if any(hits) else "miss",
            "company": submissions.get("name"),
            "sic": submissions.get("sic"),
            "sic_description": submissions.get("sicDescription"),
            "filer": filer_kind(submissions),
            "fiscal_years": company_fiscal_years(facts, {f["accessionNumber"] for f in filings}),
            "skipped_documents": sorted(skipped),
            "statements": {**lines, "read": sorted(statements), "unread": sorted(set(annual if documents else annual[-1:]) - set(statements)), "corrected": corrections, "redated": redated,
                           **({"quarters": by_quarter} if by_quarter else {})},
            "facts_sha256": facts_sha256,
        },
    )
    write(root / "request.json", request)  # commit marker after all snapshot files
    try:
        prune_cache(sec_cache_dir(root))
    except OSError:
        pass  # a cache that cannot be pruned now is pruned on the next collect
    return {
        "action": "collect",
        "cached": False,
        "sec_cache": "hit" if all(hits) else "partial" if any(hits) else "miss",
        "company": submissions.get("name"),
        "sources": len(sources),
        "observations": len(observations),
        "quarterly": len(quarterly),
        "quarters": len(series["quarters"]),
        "peers": spec.peers,
    }


# The extra line items, in the workbook's Financials columns J-R.
EXTRA_FIELDS = (
    "cost_of_revenue",
    "gross_profit",
    "operating_income",
    "d_and_a",
    "cash",
    "debt",
    "buybacks",
    "dividends",
    "sbc",
)


PEER_FIELDS = (
    "revenue",
    "net_income",
    "operating_cashflow",
    "free_cashflow",
    "net_margin",
    "revenue_growth",
    "debt_ratio",
    "cash_conversion",
    "gross_margin",
    "operating_margin",
    "roe",
)
BASE_METRICS = {"revenue", "net_income", "operating_cashflow", "capex", "assets", "liabilities", "equity"}
# The inputs each derived peer field is built from, for its citations.
FIELD_INPUTS = {
    "free_cashflow": ("operating_cashflow", "capex"),
    "net_margin": ("net_income", "revenue"),
    "revenue_growth": ("revenue",),
    "debt_ratio": ("liabilities", "assets"),
    "cash_conversion": ("operating_cashflow", "net_income"),
    "gross_margin": ("gross_profit", "revenue", "cost_of_revenue"),
    "operating_margin": ("operating_income", "revenue"),
    "roe": ("net_income", "equity"),
}


MAX_PRESS_RELEASES = 4


def exhibits_of(folder, accession, identity):
    """(type, file name) of each web page in a filing; none when its list cannot be read."""
    try:
        headers = fetch(f"{folder}{accession}-index-headers.html", identity, limit=2_000_000).decode("utf-8", "replace")
    except (OSError, ValueError):
        return []
    listed = re.findall(r"&lt;TYPE&gt;([^\s&<]+)[\s\S]*?&lt;FILENAME&gt;([^\s&<]+)", headers)
    return [(kind, name) for kind, name in listed if name.lower().endswith((".htm", ".html"))]


def press_releases(spec, filings, identity, periods):
    """Earnings releases (8-K Item 2.02, Exhibit 99.1) accepted in the research
    range before the cutoff, newest first. A release that cannot be found is
    skipped: the periodic filings already carry the numbers."""
    end = cutoff(spec)
    first = str(spec.start) if spec.start else (min(periods) if periods else "")
    found = []
    for filing in sorted(filings, key=lambda f: f.get("acceptanceDateTime") or "", reverse=True):
        if len(found) >= MAX_PRESS_RELEASES:
            break
        if filing.get("form") != "8-K" or "2.02" not in str(filing.get("items") or ""):
            continue
        accepted = filing.get("acceptanceDateTime") or ""
        stamp = datetime.fromisoformat(accepted.replace("Z", "+00:00")) if accepted else None
        if not stamp or stamp > end or (filing.get("filingDate") or "") < first:
            continue
        folder = f"https://www.sec.gov/Archives/edgar/data/{int(spec.cik)}/{filing['accessionNumber'].replace('-', '')}/"
        accession = filing["accessionNumber"]
        exhibit = next((name for kind, name in exhibits_of(folder, accession, identity) if kind.upper() in ("EX-99.1", "EX-99")), None)
        if not exhibit:
            continue
        found.append({"id": filing["accessionNumber"], "url": folder + exhibit, **filing, "primaryDocument": exhibit})
    return found


def snapshot_market(raw, spec, submissions, facts, filings, periods):
    """raw/market.json: daily prices around the research dates and cover-page
    share counts, for valuation.json. A failure is recorded, not raised."""
    from .valuation import fetch_chart, share_counts

    tickers = submissions.get("tickers") or []
    market = {"fetched_at": datetime.now(UTC).isoformat(), "ticker": tickers[0] if tickers else None}
    try:
        market["shares"] = share_counts(facts, filings, cutoff(spec))
        if not tickers:
            raise ValueError("no exchange ticker")
        first = min(periods) if periods else spec.as_of.isoformat()
        start = date.fromisoformat(first) - timedelta(days=10)
        market["url"], market["chart"] = fetch_chart(tickers[0], start, spec.as_of)
    except (OSError, ValueError, KeyError) as error:
        market["error"] = str(error) or type(error).__name__
    write(raw / "market.json", market)


def value_table(root, spec, rows, observations):
    """valuation.json from raw/market.json."""
    from .valuation import build_valuation

    market = json.loads((root / "raw" / "market.json").read_text())
    from .core import FOREIGN_VALUATION

    submissions_path = root / "raw" / "submissions.json"
    foreign = submissions_path.is_file() and filer_kind(json.loads(submissions_path.read_text())) == "foreign"
    currencies = {o.get("unit") for o in observations}
    if foreign or currencies - {"USD"}:
        # A quote per ADS against ordinary shares, or amounts in another
        # currency: no multiple without a disclosed ratio and a dated rate.
        valuation = {"rows": [], "prices": [], "reason": FOREIGN_VALUATION}
    elif market.get("error") or not market.get("chart"):
        valuation = {"rows": [], "prices": [], "reason": "market data unavailable (" + (market.get("error") or "no prices") + ")"}
    else:
        valuation = build_valuation(
            ticker=market["ticker"],
            chart=market["chart"],
            chart_url=market["url"],
            metrics=rows,
            observations=observations,
            counts=market.get("shares") or [],
            as_of=spec.as_of,
            cutoff_day=(spec.cutoff_at or cutoff(spec)).astimezone(ZoneInfo("America/New_York")).date(),
        )
    write(root / "valuation.json", valuation)
    return valuation


def research_spec(root):
    """The locked scope of a research folder (scope.json, else request.json)."""
    for name in ("scope.json", "request.json"):
        if (root / name).is_file():
            return ResearchRequest(**json.loads((root / name).read_text()))
    raise ValueError("Research folder has no scope")


def collect_peer(root, cik, identity):
    """Snapshot one peer's SEC financial data into peers/<cik>/, same range and cutoff."""
    started = time.monotonic()
    spec = research_spec(root)
    cik = cik.zfill(10)
    if cik not in spec.peers:
        raise ValueError("Not a peer of this research")
    peer = ResearchRequest(
        cik=cik,
        as_of=spec.as_of,
        start=spec.start,
        cutoff_at=spec.cutoff_at or cutoff(spec),
    )
    folder = root / "peers" / cik
    result = collect(peer, folder, identity, documents=False)
    observations = json.loads((folder / "observations.json").read_text())
    write(folder / "metrics.json", calculate(observations, peer.start))
    return {**result, "action": "collect_peer", "cik": cik, "duration_s": round(time.monotonic() - started, 1)}


def peer_table(root, spec):
    """peers.json: the company and its peers side by side, same metric definitions."""
    companies, gaps = [], []
    for cik in [spec.cik, *spec.peers]:
        folder = root if cik == spec.cik else root / "peers" / cik
        if not (folder / "observations.json").is_file():
            companies.append({"cik": cik, "missing": True})
            gaps.append(f"Peer data unavailable: {cik}")
            continue
        observations = json.loads((folder / "observations.json").read_text())
        rows = calculate(observations, spec.start)
        snapshot = json.loads((folder / "snapshot.json").read_text()) if (folder / "snapshot.json").is_file() else {}
        sources = json.loads((folder / "sources.json").read_text()) if (folder / "sources.json").is_file() else []
        latest = rows[-1] if rows else {}
        period = latest.get("period")
        previous = rows[-2]["period"] if len(rows) > 1 else None

        def cite(metrics, end):
            return [o["source_id"] for o in observations if o["end"] == end and o["metric"] in metrics]

        values, refs = {}, {}
        for field in PEER_FIELDS:
            values[field] = latest.get(field)
            inputs = FIELD_INPUTS.get(field, (field,))
            refs[field] = cite(inputs, period) + (cite(("revenue",), previous) if field == "revenue_growth" and previous else [])
        market = peer_multiples(folder, spec, rows, observations)
        series = load_quarters(folder) or {}
        quarters = series.get("quarters") or []
        companies.append(
            {
                "cik": cik,
                "name": snapshot.get("company") or f"CIK {cik}",
                "primary": cik == spec.cik,
                "period": period,
                "years": len(rows),
                "quarters": len(quarters),
                "latest_quarter": quarters[-1]["label"] if quarters else None,
                "values": values,
                # A peer reporting in another currency: amounts not comparable
                # without a conversion the table does not make.
                "currency": next((o.get("unit") for o in observations if o.get("unit")), "USD"),
                "sources": refs,
                "valuation": market,
                "filings": {s["id"]: s.get("url") for s in sources},
            }
        )
    table = {
        "as_of": str(spec.as_of),
        "start": str(spec.start) if spec.start else None,
        "fields": list(PEER_FIELDS),
        "companies": companies,
        "gaps": gaps,
    }
    write(root / "peers.json", table)
    return table


def peer_multiples(folder, spec, rows, observations):
    """One company's multiples on the as-of date, from its raw/market.json."""
    from .valuation import build_valuation

    if not rows:
        return None
    market = json.loads((folder / "raw" / "market.json").read_text())
    if market.get("error") or not market.get("chart"):
        return None
    table = build_valuation(
        ticker=market["ticker"], chart=market["chart"], chart_url=market["url"], metrics=rows,
        observations=observations, counts=market.get("shares") or [], as_of=spec.as_of,
        cutoff_day=(spec.cutoff_at or cutoff(spec)).astimezone(ZoneInfo("America/New_York")).date(),
    )
    row = next((r for r in table["rows"] if r["id"] == "valuation:as_of"), None)
    if not row:
        return None
    return {
        "ticker": market["ticker"],
        "price_date": row["price_date"],
        "market_cap": row["market_cap"],
        "pe": row["pe"],
        "ps": row["ps"],
        "fcf_yield": row["fcf_yield"],
        # A price is cited by its ID; the share count by its filing.
        "sources": [s for s in row["sources"] if not s.startswith("price:")][:3],
    }


def load_peers(root):
    path = root / "peers.json"
    return json.loads(path.read_text()) if path.is_file() else None


def load_valuation(root):
    path = root / "valuation.json"
    return json.loads(path.read_text()) if path.is_file() else None


def load_quarters(root):
    return json.loads((root / "quarters.json").read_text())


def analysis_references(root, observations, sources):
    return allowed_references(
        observations,
        sources,
        evidence_ids(root)
        | quarter_source_ids(load_quarters(root))
        | peer_reference_ids(load_peers(root))
        | valuation_reference_ids(load_valuation(root)),
    )


QUARTER_LABELS = {
    "revenue": "Revenue",
    "net_income": "Net income",
    "operating_cashflow": "Operating cash flow",
    "capex": "Capital expenditure",
    "assets": "Total assets",
    "liabilities": "Total liabilities",
    "equity": "Shareholders' equity",
}


def quarter_sheet(wb, series):
    """Quarterly sheet: reported facts as sourced inputs, quarters as formulas."""
    from openpyxl.comments import Comment

    ws = wb.create_sheet("Quarterly")
    quarters = series["quarters"]
    ws.append(["Metric", *[q["label"] + " (" + q["end"] + ")" for q in quarters]])
    grid_first = 2
    inputs_header = grid_first + len(QUARTER_LABELS) + 2
    rows = {}
    input_rows = []
    for q in quarters:
        for value in q["values"].values():
            for part in value["parts"]:
                if part["source_id"] + str(part["start"]) not in rows:
                    rows[part["source_id"] + str(part["start"])] = None
                    input_rows.append(part)
    for offset, part in enumerate(input_rows):
        rows[part["source_id"] + str(part["start"])] = inputs_header + 1 + offset
    for r, (metric, label) in enumerate(QUARTER_LABELS.items(), grid_first):
        ws.cell(r, 1, label)
        for c, q in enumerate(quarters, 2):
            value = q["values"].get(metric)
            if not value:
                continue
            refs = [f"E{rows[p['source_id'] + str(p['start'])]}" for p in value["parts"]]
            cell = ws.cell(r, c, "=" + "-".join(refs))
            cell.comment = Comment(
                ("Derived: year-to-date minus prior year-to-date\n" if value["basis"] == "derived" else "")
                + "\n".join(value["sources"]),
                "Source",
            )
    ws.cell(inputs_header, 1, "Reported fact")
    for c, title in enumerate(["Metric", "Start", "End", "Value (USD)"], 2):
        ws.cell(inputs_header, c, title)
    metric_of = {}
    for q in quarters:
        for metric, value in q["values"].items():
            for part in value["parts"]:
                metric_of[part["source_id"]] = metric
    for part in input_rows:
        r = rows[part["source_id"] + str(part["start"])]
        ws.cell(r, 1, part["source_id"])
        ws.cell(r, 2, metric_of.get(part["source_id"], ""))
        ws.cell(r, 3, part["start"] or "")
        ws.cell(r, 4, part["end"])
        cell = ws.cell(r, 5, part["value"])
        cell.comment = Comment(part["source_id"], "Source")
    return ws


# The Industry sheet: line items (inputs, B-G) and ratios (formulas, H-L) for
# banks, lenders, brokers and insurers; columns a kind does not use stay blank.
INDUSTRY_COLUMNS = ("net_interest_income", "noninterest_income", "noninterest_expense", "provision", "deposits", "loans", "premiums", "claims")


def industry_sheet(wb, root, rows, observations):
    from openpyxl.comments import Comment

    from .core import INDUSTRY_METRICS

    kind = research_industry(root)
    if kind == "general" or not rows:
        return None
    wanted = [k for k in INDUSTRY_COLUMNS if k in INDUSTRY_METRICS[kind]]
    ws = wb.create_sheet("Industry")
    names = {"net_interest_income": "Net interest income", "noninterest_income": "Noninterest income",
             "noninterest_expense": "Noninterest expense", "provision": "Provision for credit losses",
             "deposits": "Deposits (year end)", "loans": "Loans before allowance (year end)",
             "premiums": "Premiums earned", "claims": "Claims and benefits"}
    ratios = {
        "Efficiency ratio": ("noninterest_expense", "revenue"),
        "Loan-to-deposit": ("loans", "deposits"),
        "Provision / loans": ("provision", "loans"),
        "ROA": ("net_income", "assets"),
        "Loss ratio": ("claims", "premiums"),
    }
    ws.append(["Period", "Revenue", "Net income", "Total assets", *(names[k] for k in wanted),
               *(r for r, (a, b) in ratios.items() if all(x in ("revenue", "net_income", "assets", *wanted) for x in (a, b)))])
    column = {"revenue": "B", "net_income": "C", "assets": "D"}
    for j, key in enumerate(wanted):
        column[key] = chr(ord("E") + j)
    shown = [(r, a, b) for r, (a, b) in ratios.items() if a in column and b in column]
    for i, row in enumerate(rows, 2):
        values = [row.get("revenue"), row.get("net_income"), row.get("assets"), *(row.get(k) for k in wanted)]
        formulas = [f'=IF(OR({column[a]}{i}="",{column[b]}{i}="",{column[b]}{i}=0),"",{column[a]}{i}/{column[b]}{i})' for _, a, b in shown]
        if row.get("net_revenue") is not None:  # no total stated: over the two lines that make it
            formulas = [f'={column[a]}{i}/({column["net_interest_income"]}{i}+{column["noninterest_income"]}{i})'
                        if r == "Efficiency ratio" and row.get(a) is not None and row["net_revenue"] else formula
                        for (r, a, _), formula in zip(shown, formulas, strict=True)]
        ws.append([row["period"], *values, *formulas])
        for j, key in enumerate(["revenue", "net_income", "assets", *wanted], 2):
            refs = [o["source_id"] for o in observations if o["end"] == row["period"] and o["metric"] == key]
            if refs:
                ws.cell(i, j).comment = Comment("\n".join(refs), "Source")
    first_ratio = 5 + len(wanted)
    for row in ws.iter_rows(min_row=2, min_col=first_ratio):
        for cell in row:
            cell.number_format = "0.00%"
    return ws


def adjustments_sheet(wb, root):
    """Every reconciliation read from the filings, as printed, with a formula
    that adds its lines up again."""
    from openpyxl.comments import Comment
    from openpyxl.utils import get_column_letter

    from .adjustments import UNIT_WORDS, load as load_adjustments

    data = load_adjustments(root)
    if not data.get("items"):
        return None
    ws = wb.create_sheet("Adjustments")
    ws.append(["Company's own non-GAAP reconciliations, as printed in its filings. The program adds nothing back; 'Check' repeats the sum."])
    for item in data["items"]:
        ws.append([])
        ws.append([f"{item['from']} -> {item['to']}", f"{item['form']} {item.get('report_date') or ''}", *[c["heading"] or c["measure"] for c in item["columns"]]])
        ws.append(["Unit", "", *["per share" if c["unit"] == "per_share" else {"千": "thousands", "百万": "millions", "十亿": "billions"}.get(UNIT_WORDS.get(c["scale"], ""), "") for c in item["columns"]]])
        ws.append(["Measure", "Sign", *[c["measure"] + (f" ({c['part']})" if c["part"] else "") for c in item["columns"]]])
        first = ws.max_row + 1
        for line in item["lines"]:
            sign = line["sign"] if line["role"] == "adjustment" else 1 if line["role"] == "start" else 0
            ws.append([line["label"], sign, *line["values"]])
            for i, cell in enumerate(line["cells"]):
                if cell:
                    ws.cell(ws.max_row, i + 3).comment = Comment(cell, "Source")
        last = ws.max_row
        ws.append(["Check (sum - adjusted figure; rounding only)", "", *[
            f"=ROUND(SUMPRODUCT($B{first}:$B{last - 1},{get_column_letter(i + 3)}{first}:{get_column_letter(i + 3)}{last - 1})-{get_column_letter(i + 3)}{last},4)"
            for i in range(len(item["columns"]))]])
    return ws


def backtest_sheet(wb, root):
    """Judgment backtest: how later filings treated the company's earlier
    judgments, per window after each was proposed (server-computed history
    up to the base version, analysis/judgment_history.json)."""
    path = root / "analysis" / "judgment_history.json"
    if not path.is_file():
        return None
    try:
        history = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    stats = history.get("stats") or {}
    ws = wb.create_sheet("Judgment backtest")
    ws.append(["Window after proposal", "Supported", "Weakened", "Mixed", "Insufficient", "Pending", "Decided", "Support rate"])
    for row in [*(stats.get("windows") or []), {"window": "All", **(stats.get("total") or {})}]:
        ws.append([row.get("window"), row.get("support"), row.get("weaken"), row.get("mixed"), row.get("insufficient"),
                   row.get("pending"), row.get("decided"), row.get("support_rate") if row.get("decided") else "No decided sample"])
    ws.append([])
    ws.append(["Judgments", stats.get("judgments"), "Never reviewed", stats.get("never_reviewed")])
    ws.append(["Note", "Support by later filings, not investment returns or a forecast hit rate."])
    ws.append([])
    ws.append(["Judgment", "Statement", "Events (as of: verdict)"])
    for line in history.get("judgments") or []:
        events = "; ".join(
            f"{e.get('as_of')}: {e.get('verdict') or e.get('kind')}" for e in line.get("events") or [])
        ws.append([line.get("id"), line.get("statement"), events])
    for row in ws.iter_rows(min_row=2, min_col=8, max_col=8):
        for cell in row:
            if isinstance(cell.value, float):
                cell.number_format = "0.0%"
    return ws


def build(root, *, preserve_workbook=False):
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    spec = ResearchRequest(**json.loads((root / "request.json").read_text()))
    observations = json.loads((root / "observations.json").read_text())
    from .core import CURRENCY

    currency = next((o.get("unit") for o in observations if o.get("unit")), "USD")
    CURRENCY.set(currency)
    rows = calculate(observations, spec.start)
    checks = validate_bundle(spec, observations, rows)
    write(root / "metrics.json", rows)
    write(root / "anomalies.json", anomalies(rows))
    if not preserve_workbook:
        value_table(root, spec, rows, observations)
    write(root / "validation.json", checks)
    sources = json.loads((root / "sources.json").read_text())
    snapshot_path = root / "snapshot.json"
    company = (
        json.loads(snapshot_path.read_text()).get("company")
        if snapshot_path.exists()
        else None
    ) or f"CIK {spec.cik}"
    apply_delivery_checks(root, checks, rebuilt_workbook=not preserve_workbook)
    write(root / "validation.json", checks)
    fields = [
        "revenue",
        "net_income",
        "assets",
        "liabilities",
        "equity",
        "operating_cashflow",
        "capex",
        "free_cashflow",
        "net_margin",
        "revenue_growth",
        "debt_ratio",
        "cash_conversion",
    ]
    analysis = (
        json.loads((root / "analysis.json").read_text())
        if (root / "analysis.json").exists()
        else {}
    )
    known_paragraphs = (
        evidence_ids(root)
        | quarter_source_ids(load_quarters(root))
        | peer_reference_ids(load_peers(root))
        | valuation_reference_ids(load_valuation(root))
    )
    if validate_analysis(analysis, observations, sources, known_paragraphs):
        raise ValueError(
            "Analysis claim references missing evidence or invalid content"
        )
    if not preserve_workbook:
        wb = Workbook()
        overview = wb.active
        overview.title = "Overview"
        overview.append(["Company", company])
        overview.append(["CIK", spec.cik])
        overview.append(["As of", str(spec.as_of)])
        if spec.start is not None:
            overview.append(["Research range", f"{spec.start} – {spec.as_of}"])
        overview.append(["Delivery", checks["state"]])
        financials = wb.create_sheet("Financials")
        # Column I: minority and redeemable interests, which the balance check counts with equity.
        # Columns J-R: the extra line items, blank where the company does not tag them.
        financials.append(["Period", *fields[:7], "noncontrolling_interest", *EXTRA_FIELDS])
        metrics = wb.create_sheet("Metrics")
        metrics.append(
            [
                "Period",
                "Free cashflow",
                "Net margin",
                "Revenue growth",
                "Debt ratio",
                "Cash conversion",
                "Gross margin",
                "Operating margin",
                "EBITDA",
                "Net debt",
                "ROE",
                "Shareholder return / FCF",
                "Stock comp / revenue",
            ]
        )
        all_rows = list(rows)
        periods = annual_periods(observations, spec.start)
        earlier = [p for p in periods if rows and p < rows[0]["period"]]
        if earlier:
            # The year before the first shown one: base of its revenue growth.
            base = {
                o["metric"]: o["value"] for o in observations if o["end"] == earlier[-1]
            }
            all_rows = [{"period": earlier[-1], **base}, *rows]
        if all_rows:
            latest = len(all_rows) + 1
            overview.append(["Latest fiscal period", f"=Financials!A{latest}"])
            overview.append([f"Revenue ({currency})", f"=Financials!B{latest}"])
            overview.append([f"Net income ({currency})", f"=Financials!C{latest}"])
            overview.append([f"Free cashflow ({currency})", f"=Metrics!B{latest}"])
            overview.append(["Net margin", f"=Metrics!C{latest}"])
            overview.cell(overview.max_row, 2).number_format = "0.00%"
        for gap in checks["gaps"]:
            overview.append(["Data gap", gap])
        for i, row in enumerate(all_rows, 2):
            extra = [
                None if k == "gross_profit" and row.get("gross_profit_derived") else row.get(k)
                for k in EXTRA_FIELDS
            ]
            financials.append([row["period"], *(row.get(k) for k in fields[:7]), other_interests(row) or None, *extra])
            # J cost of revenue, K gross profit, L operating income, M D&A,
            # N cash, O debt, P buybacks, Q dividends, R stock compensation.
            for column, formula in enumerate(
                (
                    f'=IF(OR(Financials!B{i}="",Financials!B{i}=0),"",IF(Financials!K{i}<>"",Financials!K{i}/Financials!B{i},IF(Financials!J{i}="","",(Financials!B{i}-Financials!J{i})/Financials!B{i})))',
                    f'=IF(OR(Financials!B{i}="",Financials!B{i}=0,Financials!L{i}=""),"",Financials!L{i}/Financials!B{i})',
                    f'=IF(OR(Financials!L{i}="",Financials!M{i}=""),"",Financials!L{i}+Financials!M{i})',
                    f'=IF(OR(Financials!O{i}="",Financials!N{i}=""),"",Financials!O{i}-Financials!N{i})',
                    f'=IF(OR(Financials!F{i}="",Financials!C{i}=""),"",IF(Financials!F{i}<=0,"",Financials!C{i}/Financials!F{i}))',
                    f'=IF(OR(AND(Financials!P{i}="",Financials!Q{i}=""),Financials!G{i}="",Financials!H{i}=""),"",IF(Financials!G{i}-Financials!H{i}<=0,"",(N(Financials!P{i})+N(Financials!Q{i}))/(Financials!G{i}-Financials!H{i})))',
                    f'=IF(OR(Financials!B{i}="",Financials!B{i}=0,Financials!R{i}=""),"",Financials!R{i}/Financials!B{i})',
                ),
                7,
            ):
                metrics.cell(i, column, formula)
            metrics.append(
                [
                    row["period"],
                    f'=IF(OR(Financials!G{i}="",Financials!H{i}="",Financials!H{i}<0),"",Financials!G{i}-Financials!H{i})',
                    f'=IF(OR(Financials!B{i}="",Financials!B{i}=0,Financials!C{i}=""),"",Financials!C{i}/Financials!B{i})',
                    ""
                    if i == 2
                    else f'=IF(OR(Financials!B{i}="",Financials!B{i - 1}="",Financials!B{i - 1}<=0),"",Financials!B{i}/Financials!B{i - 1}-1)',
                ]
            )
            metrics.cell(
                i,
                5,
                f'=IF(OR(Financials!E{i}="",Financials!D{i}="",Financials!D{i}=0),"",Financials!E{i}/Financials!D{i})',
            )
            metrics.cell(
                i,
                6,
                f'=IF(OR(Financials!G{i}="",Financials!C{i}="",Financials!C{i}=0),"",Financials!G{i}/Financials!C{i})',
            )
            for j, key in [*enumerate(fields[:7], 2), *enumerate(EXTRA_FIELDS, 10)]:
                refs = [
                    o["source_id"]
                    for o in observations
                    if o["end"] == row["period"] and o["metric"] == key
                ]
                if refs or j < 10:
                    financials.cell(i, j).comment = Comment(
                        "\n".join(refs) or "Missing", "Source"
                    )
        industry_sheet(wb, root, all_rows, observations)
        backtest_sheet(wb, root)
        ws = wb.create_sheet("Sources")
        ws.append(["Accession", "URL", "Published"])
        for s in sources:
            ws.append([s["id"], s["url"], s["acceptanceDateTime"]])
        series = load_quarters(root)
        quarter_sheet(wb, series)
        adjustments_sheet(wb, root)
        comparison = load_comparison(root)
        if comparison is not None:
            changes_sheet(wb, comparison)
        peers = load_peers(root)
        if peers:
            peers_sheet(wb, peers)
        valuation = load_valuation(root)
        if valuation and valuation.get("rows"):
            valuation_sheet(wb, valuation)
        ws = wb.create_sheet("Checks")
        ws.append(["State", checks["state"]])
        for gap in checks["gaps"]:
            ws.append(["Gap", gap])
        ws.append([])
        ws.append(["Hard check", "Difference", "Verdict"])
        first_check = ws.max_row + 1
        for i, row in enumerate(all_rows, 2):
            check_row = ws.max_row + 1
            ws.append(
                [
                    "Balance sheet " + row["period"],
                    f'=IF(COUNT(Financials!D{i}:F{i})=3,Financials!D{i}-Financials!E{i}-Financials!F{i}-N(Financials!I{i}),"" )',
                    f'=IF(B{check_row}="","MISSING",IF(ABS(B{check_row})<=MAX(1,ABS(Financials!D{i})*0.000001),"OK","FAIL"))',
                ]
            )
            check_row = ws.max_row + 1
            ws.append(
                [
                    "Free cashflow " + row["period"],
                    f'=IF(COUNT(Financials!G{i}:H{i})=2,Metrics!B{i}-(Financials!G{i}-Financials!H{i}),"" )',
                    f'=IF(B{check_row}="","MISSING",IF(ABS(B{check_row})<=1,"OK","FAIL"))',
                ]
            )
        last_check = ws.max_row
        verdicts = f"C{first_check}:C{last_check}"
        ws.append(
            [
                "Overall",
                f'=COUNTIF({verdicts},"FAIL")' if all_rows else None,
                f'=IF(COUNTIF({verdicts},"FAIL")>0,"FAIL",IF(COUNTIF({verdicts},"MISSING")>0,"MISSING","OK"))'
                if all_rows
                else "MISSING",
            ]
        )
        for sheet in wb:
            sheet.sheet_view.showGridLines = False
            sheet.sheet_properties.pageSetUpPr.fitToPage = True
            sheet.page_setup.orientation = "landscape"
            sheet.page_setup.paperSize = sheet.PAPERSIZE_A3
            sheet.page_setup.fitToWidth = 1
            sheet.page_setup.fitToHeight = 0
            sheet.print_title_rows = "1:1"
            sheet.print_options.horizontalCentered = True
            sheet.freeze_panes = "B2"
            for column in sheet.columns:
                sheet.column_dimensions[column[0].column_letter].width = 24
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="243746")
            for row in sheet:
                for cell in row:
                    cell.alignment = Alignment(vertical="center", wrap_text=True)
                    cell.border = Border(bottom=Side(style="hair", color="D9D9D9"))
                    if isinstance(cell.value, (int, float)):
                        cell.number_format = "#,##0.00"
                    elif cell.data_type == "f":
                        cell.font = Font(
                            color="008000" if "!" in cell.value else "000000"
                        )
                        if cell.number_format == "General":
                            cell.number_format = '#,##0;(#,##0);"-"'
            if sheet.title in ("Metrics", "Checks"):
                for row in sheet.iter_rows(min_row=2, min_col=2, max_col=2):
                    row[0].number_format = '#,##0;(#,##0);"-"'
            if sheet.title == "Metrics":
                for row in sheet.iter_rows(min_row=2, min_col=3):
                    for cell in row:
                        # I and J (EBITDA, net debt) are amounts; the rest are ratios.
                        cell.number_format = '#,##0;(#,##0);"-"' if cell.column_letter in ("I", "J") else "0.00%"
            if sheet.title == "Financials":
                for row in sheet.iter_rows(min_row=2, min_col=2):
                    for cell in row:
                        cell.font = Font(color="0000FF")
            if sheet.title == "Quarterly":
                # Reported facts are declared inputs (blue); quarters are formulas.
                for row in sheet.iter_rows(min_row=2):
                    for cell in row:
                        if isinstance(cell.value, (int, float)) and not isinstance(cell.value, bool):
                            cell.font = Font(color="0000FF")
                            cell.number_format = "#,##0"
        overview.column_dimensions["A"].width = 30
        overview.column_dimensions["B"].width = 75
        for row in overview:
            overview.row_dimensions[row[0].row].height = 32
        for row in wb["Sources"].iter_rows(min_row=2):
            wb["Sources"].row_dimensions[row[0].row].height = 65
        wb["Sources"].column_dimensions["B"].width = 70
        wb["Quarterly"].column_dimensions["A"].width = 48
        wb["Quarterly"].freeze_panes = "B2"
        wb.save(root / "research.xlsx")
    from .report import render as render_report

    body = render_report(
        root,
        spec=spec,
        company=company,
        rows=rows,
        observations=observations,
        sources_list=sources,
        checks=checks,
        analysis=analysis,
        quarters=load_quarters(root),
        peers=load_peers(root),
        valuation=load_valuation(root),
        judgments=load_judgments(root),
        comparison=load_comparison(root),
        paragraphs=paragraph_lookup(root),
    )
    (root / "report.html").write_text(body, encoding="utf-8")
    (root / "calculate.py").write_text(
        'import json\nfrom pathlib import Path\nfrom research_core import calculate\np=Path(__file__).parent\nstart=json.loads((p/"request.json").read_text()).get("start")\nprint(json.dumps(calculate(json.loads((p/"observations.json").read_text()), start), indent=2))\n'
    )
    (root / "requirements.txt").write_text("pydantic>=2,<3\n")
    (root / "research_core.py").write_text(
        Path(__file__).with_name("core.py").read_text()
    )
    seal(root)
    return checks


def load_judgments(root):
    path = root / "judgments.json"
    return json.loads(path.read_text()) if path.exists() else None


def load_comparison(root):
    path = root / "comparison.json"
    return json.loads(path.read_text()) if path.exists() else None


_RATIOS = {"net_margin", "revenue_growth", "debt_ratio", "cash_conversion"}


def peers_sheet(wb, peers):
    ws = wb.create_sheet("Peers")
    fields = peers["fields"]
    ws.append(["Company", "CIK", "Fiscal year end", *fields, "P/E", "P/S", "Market cap"])
    for company in peers["companies"]:
        if company.get("missing"):
            ws.append([f"CIK {company['cik']}", company["cik"], "unavailable"])
            continue
        market = company.get("valuation") or {}
        ws.append(
            [company["name"], company["cik"], company.get("period"), *(company["values"].get(f) for f in fields),
             market.get("pe"), market.get("ps"), market.get("market_cap")]
        )
    for row in ws.iter_rows(min_row=2):
        for cell, field in zip(row[3:3 + len(fields)], fields):
            if field in _RATIOS and isinstance(cell.value, float):
                cell.number_format = "0.00%"
    return ws


def valuation_sheet(wb, valuation):
    ws = wb.create_sheet("Valuation")
    ws.append(["Point", "Basis fiscal year", "Price date", "Price (USD)", "Shares", "Market cap", "P/E", "P/S", "FCF yield", "Sources"])
    for row in valuation["rows"]:
        ws.append(
            [row["label"], row["basis_period"], row["price_date"], row["price"], row["shares"], row["market_cap"],
             row.get("pe"), row.get("ps"), row.get("fcf_yield"), "\n".join(row["sources"])]
        )
    ws.append([])
    ws.append(["Method", valuation.get("method")])
    return ws


def changes_sheet(wb, comparison):
    ws = wb.create_sheet("Changes")
    ws.append(["Kind", "Scope", "Metric", "Period", "Base value", "New value", "Sources / reason"])
    for change in comparison["changes"]:
        ws.append(
            [
                change["kind"],
                change["scope"],
                change["metric"],
                change["end"],
                change.get("from"),
                change.get("to"),
                change.get("reason") or "\n".join(change.get("sources", [])),
            ]
        )
    ws.append([])
    ws.append(["New filing", "Form", "Report date", "Accepted", "URL"])
    for filing in comparison["new_filings"]:
        ws.append([filing["id"], filing["form"], filing["report_date"], filing["accepted"], filing["url"]])
    return ws


def seal(root):
    """Hash every delivered file, including raw evidence, into manifest.json."""
    entries = {
        p.name: file_sha256(p)
        for p in sorted(root.iterdir())
        if p.is_file() and p.name not in UNSEALED
    }
    for folder in SEALED_DIRS:
        if (root / folder).is_dir():
            for p in sorted((root / folder).iterdir()):
                if p.is_file() and not (folder == "memo" and p.name in MEMO_WORK):
                    entries[f"{folder}/{p.name}"] = file_sha256(p)
    write(root / "manifest.json", entries)


def apply_delivery_checks(root, checks, *, rebuilt_workbook=False):
    """Fold workbook recalculation and narrative status into validation checks."""
    workbook_file = root / "workbook_check.json"
    if rebuilt_workbook and workbook_file.exists():
        workbook_file.unlink()  # the check belonged to the previous workbook
    analysis_file = root / "analysis.json"
    return fold_delivery(
        checks,
        quarters=load_quarters(root),
        peers=load_peers(root),
        valuation=load_valuation(root),
        workbook=json.loads(workbook_file.read_text()) if workbook_file.exists() else None,
        analysis=json.loads(analysis_file.read_text()) if analysis_file.exists() else None,
        snapshot=json.loads((root / "snapshot.json").read_text()) if (root / "snapshot.json").exists() else None,
    )


def _run_json(command, timeout):
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"status": "error", "message": str(error)}
    try:
        return json.loads(done.stdout)
    except json.JSONDecodeError:
        return {"status": "error", "message": (done.stderr or done.stdout)[-500:]}


def check_workbook(root, scripts):
    """Recalculate and audit research.xlsx with the xlsx skill's scripts."""
    folder = Path(scripts) if scripts else None
    recalc, audit = (folder / "recalc.py", folder / "audit.py") if folder else (None, None)
    if not recalc or not recalc.is_file():
        result = {"recalc": "unavailable"}
    else:
        report = _run_json([sys.executable, str(recalc), str(root / "research.xlsx"), "120"], 180)
        result = {
            "recalc": report.get("status"),
            "engine": report.get("engine"),
            "total_formulas": report.get("total_formulas"),
            "total_errors": report.get("total_errors"),
            "errors": (report.get("errors") or [])[:10],
        }
        if audit.is_file():
            audited = _run_json([sys.executable, str(audit), str(root / "research.xlsx")], 120)
            result["audit"] = audited.get("status")
    write(root / "workbook_check.json", result)
    return result


def business_reuse(root, base_root, spec, comparison):
    """A prior draft is only a writing shortcut. The verifier always runs."""
    if spec.full_research or not comparison:
        return {"reason": "手动完整研究" if spec.full_research else "首次研究"}
    if any(comparison["summary"].values()):
        return {"reason": "申报或财务期间变化"}
    base = Path(base_root)
    old = research_spec(base)
    if (old.cik, old.focus, old.peers, old.start) != (spec.cik, spec.focus, spec.peers, spec.start):
        return {"reason": "研究范围变化"}
    manifest = base / "manifest.json"
    if not manifest.is_file():
        return {"reason": "无基准回执"}
    entries = json.loads(manifest.read_text())
    for name in ["analysis.json", "quality.json", "briefs/business.md", "sources.json"]:
        if not (base / name).is_file() or entries.get(name) != file_sha256(base / name):
            return {"reason": "基准缺少可核实资料"}
        if name in ("briefs/business.md", "sources.json") and entries[name] != file_sha256(root / name):
            return {"reason": "业务证据变化"}
    quality = json.loads((base / "quality.json").read_text())
    if quality.get("schema") != 5 or quality.get("pending") or quality.get("support_rate") != 1:
        return {"reason": "基准核验不完整或规则已变化"}
    claims = json.loads((base / "analysis.json").read_text()).get("business")
    return {"reason": "业务证据一致，重核原稿", "claims": claims}


def prepare(root, *, xlsx_scripts=None, base_root=None):
    """Deterministic preparation: evidence pack, old-vs-new comparison against a
    base version, metrics, report, workbook recalculation and audit."""
    started = time.monotonic()
    evidence = build_evidence(root)
    spec = research_spec(root)
    peers = peer_table(root, spec) if spec.peers else None
    comparison = compare(root, Path(base_root)) if base_root else None
    checks = build(root)
    workbook = check_workbook(root, xlsx_scripts)
    checks = build(root, preserve_workbook=True)
    request = json.loads((root / "request.json").read_text())
    snapshot = root / "snapshot.json"
    sections = analysis_sections(root, spec, comparison)
    base_file = root / "analysis" / "base_judgments.json"
    base_judgments = json.loads(base_file.read_text()) if base_file.is_file() else []
    briefs = build_briefs(root, sections=sections, base_judgments=base_judgments)
    seal(root)  # the briefs are part of the sealed delivery
    return {
        "action": "prepare",
        "reuse": business_reuse(root, base_root, spec, comparison),
        "fingerprint": digest([5, request, base_judgments, {
            p.name: file_sha256(p) for p in sorted((root / "briefs").glob("*.md"))
        }, file_sha256(root / "sources.json")]),
        "company": json.loads(snapshot.read_text()).get("company") if snapshot.exists() else None,
        "industry": research_industry(root),
        "as_of": request.get("as_of"),
        "start": request.get("start"),
        "focus": request.get("focus") or "",
        "state": checks["state"],
        "errors": checks["errors"],
        "gaps": checks["gaps"],
        "evidence": evidence,
        "workbook": {k: workbook.get(k) for k in ("recalc", "engine", "total_formulas", "total_errors", "audit")},
        "comparison": comparison["summary"] if comparison else None,
        "valuation": bool((load_valuation(root) or {}).get("rows")),
        "peers": [
            {"cik": c["cik"], "name": c.get("name"), "missing": c.get("missing", False)}
            for c in peers["companies"]
        ]
        if peers
        else None,
        "sections": sections,
        "briefs": briefs,
        "duration_s": round(time.monotonic() - started, 1),
    }


def analysis_sections(root, spec, comparison):
    """The analysis sections this research writes, in report order. The
    workflow dispatches one writer per section from this list."""
    sections = list(ANALYSIS_SECTIONS)
    if (load_valuation(root) or {}).get("rows"):
        sections.append("valuation")
    if spec.peers:
        sections.append("peers")
    if comparison:
        sections.append("changes")
    return sections


def finalize(root):
    """Merge analysis/<section>.json drafts, keep supported claims, render and seal."""
    started = time.monotonic()
    observations = json.loads((root / "observations.json").read_text())
    sources = json.loads((root / "sources.json").read_text())
    allowed = analysis_references(root, observations, sources)
    drafts, missing = {}, []
    for section in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS:
        path = root / "analysis" / f"{section}.json"
        data = json.loads(path.read_text()) if path.is_file() else None
        claims = data.get("claims") if isinstance(data, dict) else None
        if isinstance(claims, list):
            claims = [{**c, "text": reader_text(c.get("text"))} if isinstance(c, dict) else c for c in claims]
        if section in OPTIONAL_SECTIONS:
            if isinstance(claims, list):
                drafts[section] = claims
            continue
        if not isinstance(claims, list):
            missing.append(section)
            claims = []
        drafts[section] = claims
    judgment_draft = root / "analysis" / "judgments.json"
    if judgment_draft.is_file():
        draft = json.loads(judgment_draft.read_text())
        base_file = root / "analysis" / "base_judgments.json"
        base_judgments = json.loads(base_file.read_text()) if base_file.is_file() else []
        def plain(entry, *keys):
            return {**entry, **{k: reader_text(entry[k]) for k in keys if k in entry}} if isinstance(entry, dict) else entry

        items, judgment_dropped = filter_judgments(
            [plain(c, "statement") for c in draft.get("candidates") or []],
            [plain(r, "reason", "proposed_statement") for r in draft.get("reviews") or []],
            allowed,
            base_judgments,
        )
        write(
            root / "judgments.json",
            {"items": items, "dropped": judgment_dropped, "base_judgments": base_judgments},
        )
    if len(missing) == len(ANALYSIS_SECTIONS) and (root / "analysis.json").exists():
        # No new drafts: keep the reviewed narrative already in place.
        kept = json.loads((root / "analysis.json").read_text())
    else:
        kept, dropped = filter_analysis(drafts, allowed)
        kept["dropped"] = dropped
        kept["missing_sections"] = missing
        write(root / "analysis.json", kept)
    quality = write_quality(root)
    checks = build(root, preserve_workbook=True)
    return {
        "quality": quality,
        "delivery": {"pending": (quality or {}).get("pending"), "verdicts": (quality or {}).get("verdicts"),
                     "summary": (kept.get("focus") or kept.get("summary") or [])[:1]} if checks["state"] == "partial" else None,
        "action": "finalize",
        "state": checks["state"],
        "errors": checks["errors"],
        "gaps": checks["gaps"],
        "claims": {s: len(kept.get(s, [])) for s in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS if s in kept},
        "judgments": len(load_judgments(root)["items"]) if load_judgments(root) else 0,
        "dropped": kept.get("dropped", 0),
        "duration_s": round(time.monotonic() - started, 1),
    }


def write_quality(root):
    """quality.json: the program check on the delivered text, plus what the
    workflow's checks, revisions and editor did (analysis/quality_inputs.json)."""
    inputs_path = root / "analysis" / "quality_inputs.json"
    if not inputs_path.is_file() or not (root / "analysis.json").is_file():
        return None
    inputs = json.loads(inputs_path.read_text())
    report = run_final_check(root)
    numbers = report["numbers"]
    items = [i for s in report["sections"].values() for i in s["coverage"] if i["covered"] is not None]
    claims = sum(s["claims"] for s in report["sections"].values())
    unresolved = sum(1 for s in report["sections"].values() for i in s["issues"] if i["claim"] is not None)
    editor = inputs.get("editor") or {}
    verified = inputs.get("verified") or {}
    analysis = json.loads((root / "analysis.json").read_text())
    judgments = (load_judgments(root) or {}).get("items") or []
    receipts = []
    def record(section, index, text, refs, *, review=None):
        bad = {i["claim"] for i in (report["sections"].get(section) or report["judgments"].get(section) or {}).get("issues", [])}
        def same(row):
            if list(dict.fromkeys(row[-1])) != refs:
                return False
            if review:
                unchanged = review["proposed_statement"] == review["statement"]
                return row[0] == review["base_id"] and reader_text(row[1]) == text and (
                    review["verdict"] not in ("mixed", "weaken")
                    or (unchanged and row[2] in (None, "", review["statement"]))
                    or (row[2] is not None and reader_text(row[2]) == review["proposed_statement"]))
            return reader_text(row[0]) == text
        checked = any(same(row) for row in verified.get(section, []))
        status = "failed" if index in bad else "supported" if checked else "unchecked"
        receipts.append({"section": section, "index": index, "status": status})
        if review and review["verdict"] in ("mixed", "weaken") and review["proposed_statement"] != review["statement"]:
            receipts.append({"section": section, "index": index, "field": "proposed_statement", "status": status})

    for section in report["sections"]:
        for index, row in enumerate(analysis[section]):
            record(section, index, row["text"], row["sources"])
    for index, row in enumerate(j for j in judgments if j["kind"] == "new"):
        record("candidates", index, row["statement"], row["sources"])
    for index, row in enumerate(j for j in judgments if j["kind"] == "review" and j.get("sources")):
        record("reviews", index, row["reason"], row["sources"], review=row)
    supported = sum(r["status"] == "supported" for r in receipts)
    pending = list(dict.fromkeys([*(inputs.get("pending_reviews") or []), *(inputs.get("unchecked") or []),
                                  *(inputs.get("uncovered") or {}), *(r["section"] for r in receipts if r["status"] != "supported")]))
    for section, details in report["sections"].items():
        if any(i["claim"] is None for i in details["issues"]) and section not in pending:
            pending.append(section)
    # A removed analysis sentence leaves nothing unchecked in the delivered
    # text (it is listed under removed). A removed review keeps its judgment
    # as it was, and a removed summary or focus answer leaves the reader's
    # question open: those still wait for a check.
    # Only while it is still missing: a summary, focus answer or review the
    # same run filled in afterwards (the fill-in round) is delivered.
    reviewed = {j.get("base_id") for j in judgments if j.get("kind") == "review" and j.get("sources")}
    for row in inputs.get("removed") or []:
        key = row.get("base_id") or (row.get("section") if row.get("section") in ("summary", "focus") else None)
        if not key or key in pending:
            continue
        if key in ("summary", "focus") and analysis.get(key):
            continue
        if key == "focus" and not (json.loads((root / "request.json").read_text()).get("focus") if (root / "request.json").is_file() else ""):
            continue  # no research focus was asked: nothing is owed
        if row.get("base_id") and key in reviewed:
            continue
        pending.append(key)
    verdicts = {}
    for row in judgments:
        if row["kind"] == "review":
            key = row["verdict"] if row["sources"] else "pending"
            verdicts[key] = verdicts.get(key, 0) + 1
    quality = {
        "stage_hashes": {
            p.stem: file_sha256(p)
            for p in sorted((root / "analysis/stages").glob("done-*.json"))
        },
        "schema": 5, "receipts": receipts, "pending": pending, "verdicts": verdicts,
        "schedule": inputs.get("schedule", []), "fingerprint": inputs.get("fingerprint"),
        "calculations": report.get("calculations", []),
        "claims": claims,
        "numbers": numbers,
        "number_rate": round(numbers["matched"] / numbers["checked"], 4) if numbers["checked"] else None,
        "citation_issues": unresolved,
        "coverage_rate": round(sum(1 for i in items if i["covered"]) / len(items), 4) if items else None,
        "coverage": {k: s["coverage"] for k, s in report["sections"].items()},
        "first_issues": inputs.get("first_issues"),
        "program_issues": inputs.get("program_issues"),
        "verifier_issues": inputs.get("verifier_issues"),
        "revised": inputs.get("revised") or [],
        "removed": inputs.get("removed") or [],
        "withdrawn": inputs.get("withdrawn") or [],
        "autofixed": inputs.get("autofixed") or [],
        "unchecked": inputs.get("unchecked") or [],
        "uncovered": inputs.get("uncovered") or {},
        "open_questions": inputs.get("open_questions") or {},
        "editor": editor,
        "fill_in": inputs.get("fill_in") or None,
        "contradictions": sum(r.get("kind") == "conflict" for r in editor.get("drop") or []),
        "judgment_conflicts": len(editor.get("judgment_conflicts") or []),
        "support_rate": round(supported / len(receipts), 4) if receipts and verified else None,
    }
    if inputs.get("timeline"):
        quality["timeline"] = inputs["timeline"]
    write(root / "quality.json", quality)
    return {k: quality[k] for k in ("pending", "verdicts", "claims", "number_rate", "coverage_rate", "support_rate", "first_issues", "contradictions", "judgment_conflicts")} | {"removed": len(quality["removed"])}


def run_final_check(root):
    """The program check on analysis.json and judgments.json as delivered."""
    import shutil
    import tempfile

    analysis = json.loads((root / "analysis.json").read_text())
    with tempfile.TemporaryDirectory() as scratch:
        # run_check reads drafts from analysis/<section>.json; point it at the
        # delivered text without touching the folder's own drafts.
        view = Path(scratch) / "view"
        view.mkdir()
        for name in ("observations.json", "metrics.json", "quarters.json", "valuation.json", "peers.json", "sources.json", "comparison.json", "snapshot.json"):
            if (root / name).is_file():
                shutil.copy(root / name, view / name)
        if (root / "evidence").is_dir():
            (view / "evidence").symlink_to((root / "evidence").resolve())
        (view / "analysis").mkdir()
        for section, claims in analysis.items():
            if isinstance(claims, list):
                write(view / "analysis" / f"{section}.json", {"claims": claims})
        judgments = load_judgments(root) or {}
        items = judgments.get("items") or []
        write(
            view / "analysis" / "judgments.json",
            {
                "candidates": [i for i in items if i.get("kind") == "new"],
                "reviews": [i for i in items if i.get("kind") == "review" and i.get("sources")],
            },
        )
        return run_check(view)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["collect", "collect_peer", "build", "render", "seal", "prepare", "check", "supplement", "finalize", "question", "check_answer", "answer", "memo_brief", "check_memo", "memo", "convert_memo", "cache_clean"]
    )
    parser.add_argument("--root", required=True)
    parser.add_argument("--request-json")
    parser.add_argument("--cik")
    parser.add_argument("--as-of")
    parser.add_argument("--identity")
    parser.add_argument("--identity-file")
    parser.add_argument("--xlsx-scripts")
    parser.add_argument("--base-root")
    parser.add_argument("--task")
    parser.add_argument("--qid")
    parser.add_argument("--format")
    parser.add_argument("--limit-mb", type=int)
    args = parser.parse_args()
    root = Path(args.root)
    if args.action == "collect":
        identity = args.identity or os.environ.get("SEC_IDENTITY", "")
        if args.identity_file:
            identity = Path(args.identity_file).read_text().strip()
        if args.request_json:
            spec = ResearchRequest(**json.loads(args.request_json))
        elif args.cik:
            spec = ResearchRequest(cik=args.cik, as_of=args.as_of)
        else:
            spec = ResearchRequest(**json.loads((root / "scope.json").read_text()))
        print(json.dumps(collect(spec, root, identity), ensure_ascii=False))
    elif args.action == "collect_peer":
        identity = args.identity or os.environ.get("SEC_IDENTITY", "")
        print(json.dumps(collect_peer(root, args.cik or "", identity), ensure_ascii=False))
    elif args.action == "prepare":
        print(
            json.dumps(
                prepare(root, xlsx_scripts=args.xlsx_scripts, base_root=args.base_root),
                ensure_ascii=False,
            )
        )
    elif args.action == "check":
        payload = None
        if args.task:
            if not args.task.isalnum():
                raise ValueError("Invalid check task")
            payload = json.loads((root / "analysis" / "stages" / f"check-{args.task}.json").read_text())
        print(json.dumps(run_check(root, payload), ensure_ascii=False))
    elif args.action == "supplement":
        # The needs come from the host, written where only drafts live.
        needs = json.loads((root / needs_path(args.task or "")).read_text(encoding="utf-8"))
        print(json.dumps(supplement(root, args.task or "", needs), ensure_ascii=False))
    elif args.action in ("question", "check_answer", "answer"):
        from .question import check_answer, question_brief, render_answer

        run = {"question": question_brief, "check_answer": check_answer, "answer": render_answer}[args.action]
        print(json.dumps(run(root, args.qid or ""), ensure_ascii=False))
    elif args.action == "convert_memo":
        from .memo import convert_memo
        print(json.dumps(convert_memo(root, args.format), ensure_ascii=False))
    elif args.action == "cache_clean":
        # --root is the workspace's research/ folder (or its .cache).
        cache = root if root.name == ".cache" else root / ".cache"
        limit = CACHE_LIMIT if args.limit_mb is None else args.limit_mb * 1024 * 1024
        print(json.dumps(prune_cache(cache, limit), ensure_ascii=False))
    elif args.action in ("memo_brief", "check_memo", "memo"):
        from .memo import check_memo, memo_brief, render_memo

        if args.action == "memo":
            print(json.dumps(render_memo(root, args.format or ""), ensure_ascii=False))
        else:
            print(json.dumps((memo_brief if args.action == "memo_brief" else check_memo)(root), ensure_ascii=False))
    elif args.action == "finalize":
        print(json.dumps(finalize(root), ensure_ascii=False))
    elif args.action == "render":
        print(json.dumps(build(root, preserve_workbook=True), ensure_ascii=False))
    elif args.action == "build":
        print(json.dumps(build(root), ensure_ascii=False))
    else:
        seal(root)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:  # noqa: BLE001 - one readable JSON line for the workflow host
        print(json.dumps({"error": f"{type(error).__name__}: {error}"}, ensure_ascii=False))
        sys.exit(1)
