"""Run inside the research sandbox: python -m company_research.cli ..."""

import argparse
import hashlib
import html
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .compare import compare
from .core import (
    ANALYSIS_SECTIONS,
    OPTIONAL_SECTIONS,
    ResearchRequest,
    allowed_references,
    calculate,
    cutoff,
    digest,
    filter_analysis,
    filter_judgments,
    fold_delivery,
    peer_reference_ids,
    valuation_reference_ids,
    quarter_source_ids,
    quarterly_series,
    annual_periods,
    select_facts,
    validate_analysis,
    validate_bundle,
)
from .evidence import build_evidence, evidence_ids, paragraph_lookup

MAX_FILING_BYTES = 20_000_000
# SEC asks automated clients to stay under 10 requests per second.
_MIN_INTERVAL = 0.15
_rate_lock = threading.Lock()
_last_request = [0.0]
# Subdirectories whose files are sealed into the manifest alongside top-level files.
SEALED_DIRS = ("raw", "evidence", "analysis")
UNSEALED = {"manifest.json", "scope.json", "progress.json"}


def _check_identity(identity):
    if "@" not in identity or "example.com" in identity:
        raise ValueError("Provide a real SEC identity: name and contact email")


def _throttle():
    with _rate_lock:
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


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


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
    submissions = get_json(
        f"https://data.sec.gov/submissions/CIK{spec.cik}.json", identity
    )
    write(raw / "submissions.json", submissions)
    recent = submissions["filings"]["recent"]
    tables = [recent]
    for item in submissions["filings"].get("files", []):
        if item.get("filingFrom", "") <= spec.as_of.isoformat():
            time.sleep(0.25)
            table = get_json(
                "https://data.sec.gov/submissions/" + item["name"], identity
            )
            write(raw / item["name"], table)
            tables.append(table)
    filings = [
        dict(zip(table, values)) for table in tables for values in zip(*table.values())
    ]
    facts = get_json(
        f"https://data.sec.gov/api/xbrl/companyfacts/CIK{spec.cik}.json", identity
    )
    write(raw / "companyfacts.json", facts)
    observations = select_facts(facts, filings, cutoff(spec))
    periods = annual_periods(observations, spec.start)
    observations = [o for o in observations if o["end"] in periods]
    quarterly = select_facts(facts, filings, cutoff(spec), annual=False)
    latest_quarter = max((o["end"] for o in quarterly), default=None)
    quarterly = [o for o in quarterly if o["end"] == latest_quarter]
    write(root / "quarterly.json", quarterly)
    series = quarterly_series(facts, filings, cutoff(spec), start=spec.start)
    write(root / "quarters.json", series)
    accessions = {o["accession"] for o in observations + quarterly} | {
        part["accession"]
        for q in series["quarters"]
        for value in q["values"].values()
        for part in value["parts"]
    }
    sources = []
    for accession in sorted(accessions):
        filing = next(f for f in filings if f["accessionNumber"] == accession)
        base = f"https://www.sec.gov/Archives/edgar/data/{int(spec.cik)}/{accession.replace('-', '')}/"
        sources.append(
            {"id": accession, "url": base + filing.get("primaryDocument", ""), **filing}
        )

    def download(source):
        content = fetch(source["url"], identity, limit=MAX_FILING_BYTES)
        if len(content) > MAX_FILING_BYTES:
            raise ValueError("Filing exceeds 20 MB limit")
        (raw / (source["id"] + ".html")).write_bytes(content)
        source["sha256"] = hashlib.sha256(content).hexdigest()

    if documents:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(download, sources))
    write(root / "sources.json", sources)
    write(root / "observations.json", observations)
    write(
        root / "snapshot.json",
        {
            "fetched_at": datetime.now(UTC).isoformat(),
            "company": submissions.get("name"),
            "facts_sha256": digest(facts),
        },
    )
    write(root / "request.json", request)  # commit marker after all snapshot files
    return {
        "action": "collect",
        "cached": False,
        "company": submissions.get("name"),
        "sources": len(sources),
        "observations": len(observations),
        "quarterly": len(quarterly),
        "quarters": len(series["quarters"]),
        "peers": spec.peers,
    }


PEER_FIELDS = (
    "revenue",
    "net_income",
    "operating_cashflow",
    "free_cashflow",
    "net_margin",
    "revenue_growth",
    "debt_ratio",
    "cash_conversion",
)
BASE_METRICS = {"revenue", "net_income", "operating_cashflow", "capex", "assets", "liabilities", "equity"}
# The inputs each derived peer field is built from, for its citations.
FIELD_INPUTS = {
    "free_cashflow": ("operating_cashflow", "capex"),
    "net_margin": ("net_income", "revenue"),
    "revenue_growth": ("revenue",),
    "debt_ratio": ("liabilities", "assets"),
    "cash_conversion": ("operating_cashflow", "net_income"),
}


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
                "sources": refs,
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


def load_peers(root):
    path = root / "peers.json"
    return json.loads(path.read_text()) if path.is_file() else None


def load_valuation(root):
    path = root / "valuation.json"
    return json.loads(path.read_text()) if path.is_file() else None


def load_quarters(root):
    path = root / "quarters.json"
    return json.loads(path.read_text()) if path.exists() else None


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


def build(root, *, preserve_workbook=False):
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    spec = ResearchRequest(**json.loads((root / "request.json").read_text()))
    observations = json.loads((root / "observations.json").read_text())
    rows = calculate(observations, spec.start)
    checks = validate_bundle(spec, observations, rows)
    write(root / "metrics.json", rows)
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
    known_paragraphs = evidence_ids(root) | quarter_source_ids(load_quarters(root))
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
        financials.append(["Period", *fields[:7]])
        metrics = wb.create_sheet("Metrics")
        metrics.append(
            [
                "Period",
                "Free cashflow",
                "Net margin",
                "Revenue growth",
                "Debt ratio",
                "Cash conversion",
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
            overview.append(["Revenue (USD)", f"=Financials!B{latest}"])
            overview.append(["Net income (USD)", f"=Financials!C{latest}"])
            overview.append(["Free cashflow (USD)", f"=Metrics!B{latest}"])
            overview.append(["Net margin", f"=Metrics!C{latest}"])
            overview.cell(overview.max_row, 2).number_format = "0.00%"
        for gap in checks["gaps"]:
            overview.append(["Data gap", gap])
        for i, row in enumerate(all_rows, 2):
            financials.append([row["period"], *(row.get(k) for k in fields[:7])])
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
            for j, key in enumerate(fields[:7], 2):
                refs = [
                    o["source_id"]
                    for o in observations
                    if o["end"] == row["period"] and o["metric"] == key
                ]
                financials.cell(i, j).comment = Comment(
                    "\n".join(refs) or "Missing", "Source"
                )
        ws = wb.create_sheet("Sources")
        ws.append(["Accession", "URL", "Published"])
        for s in sources:
            ws.append([s["id"], s["url"], s["acceptanceDateTime"]])
        series = load_quarters(root)
        if series is not None:
            quarter_sheet(wb, series)
        else:
            legacy = wb.create_sheet("Quarterly")
            legacy.append(["Period", "Metric", "Value", "Source"])
            quarter_path = root / "quarterly.json"
            for item in (
                json.loads(quarter_path.read_text()) if quarter_path.exists() else []
            ):
                legacy.append(
                    [item["end"], item["metric"], item["value"], item["source_id"]]
                )
        comparison = load_comparison(root)
        if comparison is not None:
            changes_sheet(wb, comparison)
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
                    f'=IF(COUNT(Financials!D{i}:F{i})=3,Financials!D{i}-Financials!E{i}-Financials!F{i},"" )',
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
                        cell.number_format = "0.00%"
            if sheet.title == "Financials":
                for row in sheet.iter_rows(min_row=2, min_col=2):
                    for cell in row:
                        cell.font = Font(color="0000FF")
            if sheet.title == "Quarterly" and series is not None:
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
        if series is None:
            for row in wb["Quarterly"].iter_rows(min_row=2):
                wb["Quarterly"].row_dimensions[row[0].row].height = 60
                row[2].font = Font(color="0000FF")
                row[2].comment = Comment(str(row[3].value), "Source")
            wb["Quarterly"].column_dimensions["D"].width = 70
        else:
            quarterly_ws = wb["Quarterly"]
            quarterly_ws.column_dimensions["A"].width = 48
            quarterly_ws.freeze_panes = "B2"
        wb.save(root / "research.xlsx")
    esc = html.escape
    body = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>公司研究</title><style>body{max-width:1100px;margin:40px auto;font:16px system-ui;padding:16px}table{border-collapse:collapse;width:100%}p{overflow-wrap:anywhere}td,th{border:1px solid #ccc;padding:8px}a{overflow-wrap:anywhere}</style>'
    body += f"<h1>{esc(company)} · 公司财务研究</h1><p>CIK {spec.cik}；{"研究区间：" + str(spec.start) + " 至 " if spec.start else "截止日："}{spec.as_of}；币种 USD；交付状态：{checks['state']}</p>"
    labels = {
        "revenue": "营业收入",
        "net_income": "净利润",
        "assets": "总资产",
        "liabilities": "总负债",
        "equity": "股东权益",
        "operating_cashflow": "经营现金流",
        "capex": "资本开支",
        "free_cashflow": "自由现金流",
        "net_margin": "净利率",
        "revenue_growth": "收入增长率",
        "debt_ratio": "资产负债率",
        "cash_conversion": "现金流转化率",
    }
    ratios = {"net_margin", "revenue_growth", "debt_ratio", "cash_conversion"}
    body += (
        "<h2>已公开财务数据</h2><p>金额单位：百万 USD；比率以百分比展示。点击原始指标数字可查看来源。</p><table><tr><th>指标</th>"
        + "".join("<th>" + row["period"] + "</th>" for row in rows)
        + "</tr>"
    )
    source_urls = {source["id"]: source["url"] for source in sources}
    for key in fields:
        body += "<tr><th>" + labels[key] + "</th>"
        for row in rows:
            value = row.get(key)
            text = (
                "缺失"
                if value is None
                else (f"{value:.2%}" if key in ratios else f"{value / 1e6:,.2f}")
            )
            refs = [
                o
                for o in observations
                if o["end"] == row["period"] and o["metric"] == key
            ]
            if refs:
                text = (
                    '<a href="'
                    + esc(source_urls[refs[0]["accession"]], quote=True)
                    + '" title="'
                    + esc(refs[0]["source_id"], quote=True)
                    + '">'
                    + text
                    + "</a>"
                )
            body += "<td>" + text + "</td>"
        body += "</tr>"
    body += "</table>"
    quarter_file = root / "quarterly.json"
    quarterly = json.loads(quarter_file.read_text()) if quarter_file.exists() else []
    citation_urls = dict(source_urls)
    citation_titles = {}
    for item in [*observations, *quarterly]:
        citation_urls[item["source_id"]] = source_urls[item["accession"]]
    for ref, paragraph in paragraph_lookup(root).items():
        citation_urls[ref] = paragraph["url"] or source_urls.get(ref.split("#")[0], "")
        citation_titles[ref] = paragraph["text"][:300]
    series = load_quarters(root)
    if series is not None:
        for q in series["quarters"]:
            for value in q["values"].values():
                for part in value["parts"]:
                    citation_urls[part["source_id"]] = source_urls.get(part["accession"], "")
        body += render_quarters(series, source_urls, esc)
        quarterly = []
    else:
        body += "<h2>最近 10-Q 的独立季度字段</h2>"
    if series is None and not quarterly:
        body += "<p>缺少可核实的独立季度数据，累计期间未当作单季使用。</p>"
    for item in quarterly:
        body += (
            "<p>"
            + esc(
                item["end"]
                + " "
                + item["metric"]
                + ": "
                + str(item["value"])
                + " USD ["
                + item["source_id"]
                + "]"
            )
            + "</p>"
        )
    comparison = load_comparison(root)
    if comparison is not None:
        body += render_comparison(comparison, esc)
    judgments = load_judgments(root)
    sections = [("business", "业务分析"), ("trends", "财务趋势"), ("risks", "风险")]
    if "changes" in analysis:
        sections.insert(0, ("changes", "本次变化摘要"))
    if judgments is not None:
        body += render_judgments(judgments, citation_urls, esc)
    for section, label in sections:
        body += "<h2>" + label + "</h2>"
        for claim in analysis.get(section, []):
            body += (
                "<p>"
                + esc(claim["text"])
                + " ["
                + ", ".join(
                    f'<a href="{esc(citation_urls[ref], quote=True)}" title="{esc(citation_titles.get(ref, ref), quote=True)}">{esc(ref)}</a>'
                    for ref in claim["sources"]
                )
                + "]</p>"
            )
        if not analysis.get(section):
            body += "<p>缺少已验证的分析材料。</p>"
    body += (
        "<h2>资料缺口</h2><ul>"
        + "".join("<li>" + esc(g) + "</li>" for g in checks["gaps"])
        + "</ul><h2>来源</h2><ul>"
    )
    body += (
        "".join(
            f'<li><a href="{esc(s["url"], quote=True)}">{esc(s["id"])}</a> {esc(s["acceptanceDateTime"])}</li>'
            for s in sources
        )
        + "</ul>"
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


VERDICT_NAMES = {"support": "支持", "weaken": "削弱", "mixed": "混合", "insufficient": "证据不足"}


def render_judgments(judgments, citation_urls, esc):
    def cites(refs):
        return ", ".join(
            f'<a href="{esc(citation_urls.get(r, ""), quote=True)}">{esc(r)}</a>' for r in refs
        )

    items = judgments["items"]
    out = "<h2>核心判断</h2>"
    if not items:
        return out + "<p>本次没有形成有证据支持的核心判断。</p>"
    out += "<p>以下为 Agent 提出的建议，需你在结果卡片中逐条采纳后才成为正式判断。</p><ol>"
    for item in items:
        if item["kind"] == "new":
            out += f"<li>{esc(item['statement'])} [{cites(item['sources'])}]</li>"
        else:
            out += (
                f"<li><b>{VERDICT_NAMES[item['verdict']]}</b> · 原判断：{esc(item['statement'])}"
                f"<br>理由：{esc(item['reason'])} [{cites(item['sources'])}]"
            )
            if item["proposed_statement"] != item["statement"]:
                out += f"<br>建议改为：{esc(item['proposed_statement'])}"
            out += "</li>"
    return out + "</ol>"


def load_comparison(root):
    path = root / "comparison.json"
    return json.loads(path.read_text()) if path.exists() else None


CHANGE_KINDS = {"revision": "修订", "new_period": "新期间", "incomparable": "不可比"}
HEADLINE_NAMES = {
    "revenue": "营业收入",
    "net_income": "净利润",
    "operating_cashflow": "经营现金流",
    "free_cashflow": "自由现金流",
    "net_margin": "净利率",
    "revenue_growth": "收入增长率",
    "debt_ratio": "资产负债率",
    "cash_conversion": "现金流转化率",
}
_RATIOS = {"net_margin", "revenue_growth", "debt_ratio", "cash_conversion"}


def _fmt(key, value):
    if value is None:
        return "缺失"
    return f"{value:.2%}" if key in _RATIOS else f"{value / 1e6:,.2f}"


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


def render_comparison(comparison, esc):
    base = comparison["base"]
    summary = comparison["summary"]
    out = (
        f"<h2>新旧对照（基准：截止 {esc(str(base.get('as_of')))} 的版本）</h2>"
        f"<p>新增申报 {summary['new_filings']} 份；数值修订 {summary['revisions']} 项；"
        f"新期间数值 {summary['new_periods']} 项；不可比项目 {summary['incomparable']} 项。</p>"
    )
    if comparison["new_filings"]:
        out += "<p>新增申报：</p><ul>" + "".join(
            f'<li><a href="{esc(f["url"] or "", quote=True)}">{esc(f["form"] or "")} {esc(f["id"])}</a>'
            f"（报告期 {esc(str(f['report_date']))}，SEC 接受时间 {esc(str(f['accepted']))}）</li>"
            for f in comparison["new_filings"]
        ) + "</ul>"
    headline = comparison["headline"]
    out += (
        f"<table><tr><th>最新财年指标</th><th>基准版本（{esc(str(headline['base_period']))}）</th>"
        f"<th>本版本（{esc(str(headline['period']))}）</th></tr>"
    )
    for key, label in HEADLINE_NAMES.items():
        value = headline["values"].get(key, {})
        out += f"<tr><th>{label}</th><td>{_fmt(key, value.get('from'))}</td><td>{_fmt(key, value.get('to'))}</td></tr>"
    out += "</table>"
    listed = [c for c in comparison["changes"] if c["kind"] != "new_period"][:60]
    if listed:
        out += "<p>修订与不可比项目：</p><ul>"
        for change in listed:
            name = QUARTER_NAMES.get(change["metric"], change["metric"])
            text = f"{CHANGE_KINDS[change['kind']]} · {name} · {change['end']}（{'年度' if change['scope'] == 'annual' else '季度'}）"
            if "from" in change and change.get("from") is not None:
                text += f"：{change['from']:,}"
                if change.get("to") is not None:
                    text += f" → {change['to']:,}"
            if change.get("reason"):
                text += f"；{change['reason']}"
            out += "<li>" + esc(text) + "</li>"
        out += "</ul>"
    return out


QUARTER_NAMES = {
    "revenue": "营业收入",
    "net_income": "净利润",
    "operating_cashflow": "经营现金流",
    "capex": "资本开支",
    "assets": "总资产",
    "liabilities": "总负债",
    "equity": "股东权益",
}


def render_quarters(series, source_urls, esc):
    quarters = series["quarters"]
    if not quarters:
        return "<h2>季度数据</h2><p>截止日前没有可核实的季度数据。</p>"
    out = (
        "<h2>季度数据（最近 "
        + str(len(quarters))
        + " 个财季）</h2><p>金额单位：百万 USD。带 † 的数值由累计值相减推导（如 Q4 = 全年 − 前三季累计），"
        "其余为申报中的单季数值。点击数字可打开来源申报。</p><table><tr><th>指标</th>"
        + "".join(
            f"<th>{esc(q['label'])}<br><small>{esc(q['end'])}</small></th>" for q in quarters
        )
        + "</tr>"
    )
    for metric, label in QUARTER_NAMES.items():
        out += "<tr><th>" + label + "</th>"
        for q in quarters:
            value = q["values"].get(metric)
            if not value:
                out += "<td>缺失</td>"
                continue
            text = f"{value['value'] / 1e6:,.2f}" + (" †" if value["basis"] == "derived" else "")
            url = source_urls.get(value["accession"], "")
            out += (
                f'<td><a href="{esc(url, quote=True)}" title="{esc(" − ".join(value["sources"]), quote=True)}">{esc(text)}</a></td>'
                if url
                else f"<td>{esc(text)}</td>"
            )
        out += "</tr>"
    out += "</table>"
    notes = []
    for r in series.get("revisions", []):
        notes.append(
            f"{QUARTER_NAMES.get(r['metric'], r['metric'])} {r['end']}：后续申报将 {r['from']:,} 修订为 {r['to']:,}（{r['to_source']}）"
        )
    notes.extend(series.get("notes", []))
    if notes:
        out += "<p>修订与口径说明：</p><ul>" + "".join(f"<li>{esc(n)}</li>" for n in notes) + "</ul>"
    return out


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
                if p.is_file():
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
    return {
        "action": "prepare",
        "company": json.loads(snapshot.read_text()).get("company") if snapshot.exists() else None,
        "as_of": request.get("as_of"),
        "start": request.get("start"),
        "focus": request.get("focus") or "",
        "state": checks["state"],
        "errors": checks["errors"],
        "gaps": checks["gaps"],
        "evidence": evidence,
        "workbook": {k: workbook.get(k) for k in ("recalc", "engine", "total_formulas", "total_errors", "audit")},
        "comparison": comparison["summary"] if comparison else None,
        "peers": [
            {"cik": c["cik"], "name": c.get("name"), "missing": c.get("missing", False)}
            for c in peers["companies"]
        ]
        if peers
        else None,
        "duration_s": round(time.monotonic() - started, 1),
    }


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
        items, judgment_dropped = filter_judgments(
            draft.get("candidates"), draft.get("reviews"), allowed, base_judgments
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
    checks = build(root, preserve_workbook=True)
    return {
        "action": "finalize",
        "state": checks["state"],
        "errors": checks["errors"],
        "gaps": checks["gaps"],
        "claims": {s: len(kept.get(s, [])) for s in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS if s in kept},
        "judgments": len(load_judgments(root)["items"]) if load_judgments(root) else 0,
        "dropped": kept.get("dropped", 0),
        "duration_s": round(time.monotonic() - started, 1),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["collect", "collect_peer", "build", "render", "seal", "prepare", "finalize"]
    )
    parser.add_argument("--root", required=True)
    parser.add_argument("--request-json")
    parser.add_argument("--cik")
    parser.add_argument("--as-of")
    parser.add_argument("--identity")
    parser.add_argument("--identity-file")
    parser.add_argument("--xlsx-scripts")
    parser.add_argument("--base-root")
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
