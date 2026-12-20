"""Program checks on analysis drafts: citations, numbers and coverage.

Runs between the analysts' first drafts and the verifier, and again on the
revised drafts. It never calls a model. Each problem is reported against one
claim (``section``, ``claim`` index) with a concrete fix, so the writer can
correct it instead of the claim being dropped:

- citation: every cited ID exists; an unknown ID gets the closest real one as
  the suggested fix (same fact tag at the nearest period, or the filing).
- number: every amount, percentage and multiple in the text matches a value
  the claim cites, or a ratio, change or difference of two cited values (a
  sum of two when the sentence says it adds them up),
  within the rounding the text shows.
- coverage: each section covers what its checklist asks for (``briefs/
  coverage.json``); items the data cannot cover are "not applicable".
"""

from __future__ import annotations

import json
import re
from itertools import combinations, permutations
from pathlib import Path

from .core import ANALYSIS_SECTIONS, DURATION_METRICS, OPTIONAL_SECTIONS

REL_TOLERANCE = 0.005
MAX_VALUES = 24  # cited values per claim considered for ratios and changes

# Chinese amounts and ratios as the analysts write them.
_CN_NUMBER = re.compile(
    r"(?P<sign>[-−负])?\s*(?P<num>\d[\d,，]*(?:\.\d+)?)\s*(?P<unit>万亿美元|万亿|亿美元|亿|百万美元|万美元|美元|%|％|个百分点|倍|x|X)"
)
# English amounts inside evidence paragraphs: "$94.9 billion", "12%".
_EN_NUMBER = re.compile(
    r"\(?\$?\s*(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>trillion|billion|million|%|percent)?",
    re.IGNORECASE,
)
_CN_SCALE = {"万亿美元": 1e12, "万亿": 1e12, "亿美元": 1e8, "亿": 1e8, "百万美元": 1e6, "万美元": 1e4, "美元": 1.0}
_EN_SCALE = {"trillion": 1e12, "billion": 1e9, "million": 1e6}


def _load(root: Path, name: str, default=None):
    path = root / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except (OSError, ValueError):
        return default


# --- numbers in text --------------------------------------------------------


def text_numbers(text: str) -> list[dict]:
    """Amounts (USD), ratios (fractions) and multiples written in a claim."""
    found = []
    for match in _CN_NUMBER.finditer(text or ""):
        raw = match.group("num").replace(",", "").replace("，", "")
        try:
            value = float(raw)
        except ValueError:
            continue
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        unit = match.group("unit")
        prefix = text[max(0, match.start() - 8):match.start()].rstrip()
        negative = bool(match.group("sign")) or bool(re.search(r"(?:下降|下滑|减少|降低|回落|亏损)(?:约|了|达)?$", prefix))
        if unit in _CN_SCALE:
            kind, scale = "amount", _CN_SCALE[unit]
        elif unit in ("%", "％", "个百分点"):
            kind, scale = "ratio", 0.01
        else:
            kind, scale = "multiple", 1.0
        found.append(
            {
                "text": match.group(0).strip(),
                "context": re.split(r"[。；;\n]", text[:match.start()])[-1][-100:],
                "kind": kind,
                "value": (-value if negative else value) * scale,
                # Half a unit of the last digit written, in the value's scale.
                "precision": 0.5 * 10 ** (-decimals) * scale,
                "points": unit == "个百分点",
            }
        )
    return found


def paragraph_numbers(text: str) -> list[float]:
    """Values an English evidence paragraph states, scaled to USD or fractions."""
    values = []
    for match in _EN_NUMBER.finditer(text or ""):
        unit = (match.group("unit") or "").lower()
        if not unit:
            continue
        try:
            value = float(match.group("num").replace(",", ""))
        except ValueError:
            continue
        if unit in ("%", "percent"):
            values.append(value / 100)
        else:
            values.append(value * _EN_SCALE[unit])
    return values


_TABLE_NUMBER = re.compile(r"\(?-?[\d,]*\d(?:\.\d+)?\)?%?")


def table_scale(caption: str) -> float:
    """The unit a filing table states in its caption; SEC tables default to millions."""
    text = caption.lower()
    if "in thousands" in text:
        return 1e3
    if "in billions" in text:
        return 1e9
    return 1e6


def table_numbers(text: str, scale: float) -> list[float]:
    """Amounts (scaled to USD) and percentages in a table's cells.

    Bare years are skipped; a number in parentheses is negative.
    """
    values = []
    for cell in re.split(r"\s*\|\s*|\n", text or ""):
        cell = cell.strip()
        match = _TABLE_NUMBER.fullmatch(cell)
        if not match:
            continue
        negative = cell.startswith("(") or cell.startswith("-")
        raw = cell.strip("()%-").replace(",", "")
        try:
            value = float(raw)
        except ValueError:
            continue
        if cell.endswith("%") or cell.endswith("%)"):
            values.append((-value if negative else value) / 100)
            continue
        if re.fullmatch(r"(19|20)\d\d", raw):
            continue
        values.append((-value if negative else value) * scale)
    return values


# --- what an ID stands for --------------------------------------------------


# Measures calculated from a fiscal year's line items: a citation of any of
# that year's items may carry them.
DERIVED_KEYS = (
    "revenue_growth", "net_margin", "free_cashflow", "cash_conversion", "debt_ratio",
    "gross_profit", "gross_margin", "operating_margin", "ebitda", "net_debt", "roe",
    "shareholder_return", "payout_of_fcf", "sbc_ratio",
)


class References:
    """Every citable ID of a research folder, with the values it carries."""

    def __init__(self, root: Path):
        self.observations = _load(root, "observations.json", []) or []
        self.metrics = _load(root, "metrics.json", []) or []
        self.quarters = (_load(root, "quarters.json", {}) or {}).get("quarters") or []
        self.valuation = _load(root, "valuation.json") or {}
        self.peers = _load(root, "peers.json") or {}
        self.sources = _load(root, "sources.json", []) or []
        self.anomalies = _load(root, "anomalies.json", []) or []
        self.period_of: dict[str, str] = {}
        self.reported_flows = {}
        self.values: dict[str, list[float]] = {}
        self.metric_of: dict[str, str] = {}
        self.kind_of: dict[str, str] = {}
        self.paragraphs: dict[str, str] = {}
        self.paragraph_dates: dict[str, str] = {}
        self.table_scale: dict[str, float] = {}

        for o in self.observations:
            self._add(o["source_id"], o["value"], o["metric"], "annual")
            self.kind_of[o["source_id"]] = "annual"
            self.period_of[o["source_id"]] = o["end"]
        by_period = {row["period"]: row for row in self.metrics}
        for o in self.observations:
            row = by_period.get(o["end"])
            if row:
                for key in DERIVED_KEYS:
                    if row.get(key) is not None:
                        self.values.setdefault(o["source_id"], []).append(row[key])
        for quarter in self.quarters:
            for metric, value in (quarter.get("values") or {}).items():
                for source in value.get("sources") or []:
                    self._add(source, value.get("value"), metric, "quarter")
                    self.kind_of.setdefault(source, "quarter")
                # A derived quarter cites year-to-date facts: each also stands
                # for its own reported value (a six-month cash flow, say).
                for part in value.get("parts") or []:
                    if isinstance(part, dict) and part.get("source_id"):
                        self._add(part["source_id"], part.get("value"), metric, "quarter")
                        if part.get("start") and part.get("end") and part.get("value") is not None:
                            key = metric, part["start"], part["end"], part["source_id"]
                            self.reported_flows[key] = part["value"]
                        self.kind_of.setdefault(part["source_id"], "quarter")
        for row in self.valuation.get("rows") or []:
            for key in ("price", "market_cap", "pe", "ps", "fcf_yield", "shares", "ev", "ev_ebitda"):
                if row.get(key) is not None:
                    self.values.setdefault(row["id"], []).append(row[key])
            self.kind_of[row["id"]] = "valuation"
        for price in self.valuation.get("prices") or []:
            self._add(price["id"], price.get("close"), "price", "price")
            self.kind_of[price["id"]] = "price"
        for company in self.peers.get("companies") or []:
            values = [v for v in (company.get("values") or {}).values() if isinstance(v, (int, float))]
            market = company.get("valuation") or {}
            values += [market[k] for k in ("market_cap", "pe", "ps", "fcf_yield") if isinstance(market.get(k), (int, float))]
            for ids in (company.get("sources") or {}).values():
                for source in ids:
                    self.values.setdefault(source, []).extend(values)
                    self.kind_of.setdefault(source, "peer")
            for accession in (company.get("filings") or {}):
                self.kind_of.setdefault(accession, "filing")
        for source in self.sources:
            self.kind_of.setdefault(source["id"], "filing")
        folder = root / "evidence"
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                if path.name in ("index.json", "ids.json"):
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                for section, paragraphs in (data.get("sections") or {}).items():
                    for p in paragraphs:
                        self.paragraphs[p["id"]] = p["text"]
                        if section == "table":
                            self.table_scale[p["id"]] = table_scale(p.get("heading", "") + " " + p["text"][:300])
                        self.paragraph_dates[p["id"]] = data.get("report_date") or ""
                        self.kind_of[p["id"]] = "paragraph:" + section

    def _add(self, ref, value, metric, kind):
        if isinstance(value, (int, float)):
            self.values.setdefault(ref, []).append(float(value))
        self.metric_of.setdefault(ref, metric)

    def exists(self, ref: str) -> bool:
        return ref in self.kind_of

    def closest(self, ref: str) -> str | None:
        """The real ID nearest an unknown one: same accession and tag at the
        nearest period, the same paragraph number elsewhere, or the filing."""
        if "#" in ref:
            accession = ref.split("#", 1)[0]
            return accession if self.exists(accession) else None
        parts = ref.split(":")
        if len(parts) == 3:
            _accession, tag, end = parts
            same_tag = [r for r in self.kind_of if r.count(":") == 2 and r.split(":")[1] == tag]
            if same_tag:
                return min(same_tag, key=lambda r: (abs(_days(r.split(":")[2], end)), r))
        return None

    def cited_values(self, refs: list[str]) -> list[float]:
        """Every distinct value the cited IDs carry, each ID's own value first.

        A fact's own value leads, then the year's derived ratios and the
        numbers a paragraph states, so the pairs ``candidates`` forms from the
        first values are the cited facts themselves. Nothing is cut here: a
        claim citing many facts still matches each one directly.
        """
        primary, rest = [], []
        for ref in refs:
            own = list(self.values.get(ref, []))
            if own:
                primary.append(own[0])
                rest.extend(own[1:])
            if ref in self.paragraphs:
                if self.kind_of.get(ref) == "paragraph:table":
                    rest.extend(table_numbers(self.paragraphs[ref], self.table_scale.get(ref, 1e6)))
                else:
                    rest.extend(paragraph_numbers(self.paragraphs[ref]))
        seen, values = set(), []
        for value in primary + rest:
            if isinstance(value, (int, float)) and value not in seen:
                seen.add(value)
                values.append(value)
        return values


def _days(a: str, b: str) -> int:
    from datetime import date

    try:
        return (date.fromisoformat(a) - date.fromisoformat(b)).days
    except ValueError:
        return 10**6


def quarter_totals(refs, sources, text=""):
    """Only the issuer's own contiguous single-quarter USD flows, in one fiscal year."""
    cited = set(sources)
    duration = re.search(r"前([二两三四234])(?:个)?季度", text)
    years = re.findall(r"(?:FY\s*|(?=\d{4}财年))(\d{4})", text, re.I)
    year = int(years[-1]) if years else None
    if year and re.search(r"(?:上年|去年)同期", text.rsplit(years[-1], 1)[-1]):
        year -= 1
    metrics = {"营收": "revenue", "营业收入": "revenue", "收入": "revenue", "净利润": "net_income", "净利": "net_income"}
    metric_names = re.findall(r"营收|营业收入|收入|净利润|净利(?!率)", re.split(r"[,，、]", text)[-1])
    target = metrics[metric_names[-1]] if metric_names else None
    ordered = sorted(refs.quarters, key=lambda q: q.get("end", ""))
    for metric in DURATION_METRICS:
        if target and target != metric:
            continue
        window = []
        for q in ordered:
            cell = q.get("values", {}).get(metric) or {}
            ids = cell.get("sources")
            start, end, fy = q.get("start"), q.get("end"), q.get("fiscal_year_start")
            if not (ids and cited.issuperset(ids) and start and end and fy and 59 <= _days(end, start) <= 119
                    and isinstance(cell.get("value"), (float, int)) and cell.get("unit", "USD") == "USD"):
                window.clear()
                continue
            if window and (window[-1][0] != fy or _days(start, window[-1][1]) != 1):
                window.clear()
            window.append((fy, end, cell["value"], start, ids))
            for size in range(2, min(len(window), 4) + 1):
                parts = window[-size:]
                if duration:
                    count = {"二": 2, "两": 2, "三": 3, "四": 4}.get(duration[1], duration[1])
                    if size != int(count) or parts[0][3] != fy:
                        continue
                if year and q.get("label") and not q["label"].startswith(f"FY{year} "):
                    continue
                yield {"metric": metric, "start": parts[0][3], "end": end, "unit": "USD", "operation": "sum",
                       "parts": [{"end": p[1], "value": p[2], "sources": p[4]} for p in parts],
                       "value": sum(p[2] for p in parts)}


def _match_number(refs, known, number, values):
    """A duration fact and a single-quarter fact can share an accession/tag/end ID."""
    context = number["context"]
    direct = matches(number, values)
    if number["kind"] != "amount":
        return direct, None
    summed = bool(re.search(r"按季相加|单季相加|逐季求和|各季合计|季度加总", context))
    disclosed = bool(re.search(r"披露累计|申报累计|披露的累计|累计披露", context))
    if direct and not (summed or disclosed or "季度" in context or "累计" in context):
        return True, None
    applicable = False
    for total in quarter_totals(refs, known, context):
        reported = {source: refs.reported_flows[key] for source in known
                    if (key := (total["metric"], total["start"], total["end"], source)) in refs.reported_flows}
        applicable = True
        via_total = matches(number, [total["value"]])
        via_report = matches(number, list(reported.values()))
        if (summed and not via_total) or (disclosed and not via_report):
            continue
        if via_total or via_report:
            return True, {**total, "reported": reported, "basis": "reported" if via_report and not summed else "sum",
                          "display": number["text"], "precision_usd": number["precision"]}
    return direct and not (applicable and (summed or disclosed)), None


# A sentence that says it adds things up ("合计", "之和") may state the sum of
# two cited values. Without those words a sum is not accepted: two quarters
# added together are not "the first three quarters".
SUM_WORDS = re.compile(r"合计|共计|总计|之和|加总|加起来|合起来|两者相加|combined|in total", re.I)


def candidates(values: list[float], *, sums: bool = False) -> list[float]:
    """Values a sentence may state from its citations: each value, and the
    ratio, change and difference of any two of the first ``MAX_VALUES``; with
    ``sums``, also the sum of any two (two segments added together)."""
    every = [v for v in values if isinstance(v, (int, float))]
    base = every[:MAX_VALUES]
    out = list(every)
    for a, b in permutations(base, 2):
        if b:
            out.append(a / b)
            out.append(a / b - 1)
        out.append(a - b)
    if sums:
        out.extend(a + b for a, b in combinations(base, 2))
    return out


def matches(number: dict, values: list[float]) -> bool:
    target = number["value"]
    for value in values:
        tolerance = number["precision"]
        if number["kind"] != "amount":
            tolerance = max(tolerance, REL_TOLERANCE * abs(value))
        if abs(value - target) <= tolerance:
            return True
    return False


# --- coverage ---------------------------------------------------------------

COVERAGE = {
    "business": [("business_filing", "最新年报的业务描述（产品、分部、客户或地区）")],
    "trends": [
        ("revenue", "收入及其增长"),
        ("margin", "利润率（净利润与收入）"),
        ("operating_cashflow", "经营现金流"),
        ("capex", "资本开支或自由现金流"),
        ("balance", "资产负债结构"),
        ("quarters", "区间内最近几个季度"),
    ],
    "risks": [("risk_paragraphs", "申报里最重要的风险因素（至少三处不同的风险段落）")],
    "valuation": [("valuation_as_of", "截止日的估值倍数"), ("valuation_history", "区间内估值的变化")],
    "peers": [("each_peer", "每一家同业公司")],
    "changes": [("each_new_filing", "每一份新申报")],
}


def coverage_items(refs: References, section: str, *, new_filings=(), financial=False) -> list[dict]:
    """The checklist of one section, each item applicable or not."""
    items = []
    for key, label in COVERAGE.get(section, []):
        applicable = True
        if key == "quarters":
            applicable = bool(refs.quarters)
        elif key == "capex" and financial:
            applicable = False
        elif key in ("valuation_as_of", "valuation_history"):
            rows = refs.valuation.get("rows") or []
            applicable = bool(rows) if key == "valuation_as_of" else len(rows) > 1
        elif key == "each_peer":
            applicable = any(not c.get("primary") and not c.get("missing") for c in refs.peers.get("companies") or [])
        elif key == "each_new_filing":
            applicable = bool(new_filings)
        elif key == "business_filing":
            applicable = any(k == "paragraph:business" for k in refs.kind_of.values())
        elif key == "risk_paragraphs":
            applicable = any(k == "paragraph:risk" for k in refs.kind_of.values())
        items.append({"key": key, "label": label, "applicable": applicable})
    if section == "trends":
        for anomaly in refs.anomalies:
            label = METRIC_NAMES.get(anomaly["metric"], anomaly["metric"])
            items.append(
                {
                    "key": f"anomaly:{anomaly['metric']}:{anomaly['period']}",
                    "label": f"解释{label}在 {anomaly['period']} 财年的异常变动（{anomaly['change']:+.0%}），引用当期申报里说明原因的段落",
                    "applicable": True,
                }
            )
    return items


def _covered(key, cited: set[str], refs: References, *, new_filings=()) -> bool | list[str]:
    metrics = {refs.metric_of.get(r) for r in cited}
    kinds = [refs.kind_of.get(r, "") for r in cited]
    if key == "revenue":
        return "revenue" in metrics
    if key == "margin":
        return "net_income" in metrics and "revenue" in metrics
    if key == "operating_cashflow":
        return "operating_cashflow" in metrics
    if key == "capex":
        return "capex" in metrics
    if key == "balance":
        return bool(metrics & {"assets", "liabilities", "equity"})
    if key == "quarters":
        return "quarter" in kinds
    if key == "business_filing":
        return kinds.count("paragraph:business") >= 1
    if key == "risk_paragraphs":
        return len({r for r in cited if refs.kind_of.get(r) == "paragraph:risk"}) >= 3
    if key == "valuation_as_of":
        return "valuation:as_of" in cited
    if key == "valuation_history":
        return len({r for r in cited if refs.kind_of.get(r) == "valuation"}) >= 2
    if key == "each_peer":
        missing = []
        for company in refs.peers.get("companies") or []:
            if company.get("primary") or company.get("missing"):
                continue
            own = {s for ids in (company.get("sources") or {}).values() for s in ids} | set(company.get("filings") or {})
            if not own & cited:
                missing.append(company.get("name") or company.get("cik"))
        return missing or True
    if key.startswith("anomaly:"):
        _, metric, period = key.split(":", 2)
        inputs = ANOMALY_INPUTS.get(metric, (metric,))
        figure = any(refs.metric_of.get(r) in inputs and refs.period_of.get(r) == period for r in cited)
        # The reason comes from the filing: a paragraph of a filing of that year.
        reason = any(
            refs.kind_of.get(r, "").startswith("paragraph:") and _paragraph_year(refs, r, period)
            for r in cited
        )
        return True if figure and reason else [x for x, ok in (("数字", figure), ("申报原文的说明", reason)) if not ok]
    if key == "each_new_filing":
        missing = [a for a in new_filings if not any(r == a or r.startswith(a + "#") or r.startswith(a + ":") for r in cited)]
        return missing or True
    return True


METRIC_NAMES = {
    "net_income": "净利润",
    "operating_income": "营业利润",
    "operating_cashflow": "经营现金流",
    "free_cashflow": "自由现金流",
    "capex": "资本开支",
}
ANOMALY_INPUTS = {"free_cashflow": ("operating_cashflow", "capex")}


def _paragraph_year(refs: References, ref: str, period: str) -> bool:
    """Whether paragraph ``ref`` comes from a filing covering ``period``'s year or the next."""
    year = refs.paragraph_dates.get(ref, "")[:4]
    return bool(year) and year in (period[:4], str(int(period[:4]) + 1))


# --- the check --------------------------------------------------------------


def _fields(claim):
    if "base_id" in claim:
        yield "reason", claim.get("reason") or ""
        if claim.get("verdict") in ("mixed", "weaken") and claim.get("proposed_statement"):
            yield "proposed_statement", claim["proposed_statement"]
    else:
        yield "text", claim.get("text") or claim.get("statement") or ""


def check_claims(refs, section, claims):
    issues = []
    for index, claim in enumerate(claims or []):
        if not isinstance(claim, dict):
            issues.append({"claim": index, "problem": "格式不对", "fix": "按格式重写"})
            continue
        for field, text in _fields(claim):
            for issue in _check_text(refs, index, text, claim.get("sources") or []):
                issues.append({**issue, "field": field})
    return issues


def repair_citations(refs: References, claims) -> list[dict]:
    """Citations the program can correct on its own, without the writer.

    A fact ID that does not exist (``accession:tag:end``) is swapped for the
    real ID of the same tag at the nearest period, and only when, with every
    such swap made, each field of the claim passes the number and citation
    check. Paragraph IDs are never guessed. One entry per repaired claim:
    ``{"claim", "sources", "replaced": {old: new}}``.
    """
    fixes = []
    for index, claim in enumerate(claims or []):
        if not isinstance(claim, dict) or not isinstance(claim.get("sources"), list):
            continue
        sources = [s for s in claim["sources"] if isinstance(s, str)]
        unknown = [s for s in sources if not refs.exists(s)]
        if not unknown or any(s.count(":") != 2 for s in unknown):
            continue
        replaced = {s: refs.closest(s) for s in unknown}
        if not all(replaced.values()):
            continue
        repaired = list(dict.fromkeys(replaced.get(s, s) for s in sources))
        fixed = {**claim, "sources": repaired}
        if any(_check_text(refs, index, text, repaired) for _field, text in _fields(fixed)):
            continue
        fixes.append({"claim": index, "sources": repaired, "replaced": replaced})
    return fixes


def check_and_repair(refs: References, section, claims) -> tuple[list[dict], list[dict], list]:
    """(issues, fixes, claims): the check of the claims after the program's own repairs."""
    fixes = repair_citations(refs, claims)
    if fixes:
        claims = list(claims)
        for fix in fixes:
            claims[fix["claim"]] = {**claims[fix["claim"]], "sources": fix["sources"]}
    return check_claims(refs, section, claims), fixes, claims


def _check_text(refs: References, index, text, sources):
    issues = []
    sources = [s for s in sources if isinstance(s, str)]
    if not str(text).strip():
        issues.append({"claim": index, "problem": "内容为空", "fix": "删除或补写"})
        return issues
    if not sources:
        issues.append({"claim": index, "problem": "没有引用", "fix": "补上支撑这句话的段落或数值 ID"})
        return issues
    unknown = [s for s in sources if not refs.exists(s)]
    for ref in unknown:
        near = refs.closest(ref)
        issues.append(
            {
                "claim": index,
                "problem": f"引用 {ref} 不存在",
                "fix": f"改为 {near}（请确认它确实支撑这句话）" if near else "换成简报里列出的真实 ID，或删除这条引用",
            }
        )
    known = [s for s in sources if refs.exists(s)]
    values = candidates(refs.cited_values(known), sums=bool(SUM_WORDS.search(str(text))))
    numeric = any(refs.values.get(s) for s in known)
    for number in text_numbers(str(text)):
        if not values:
            if not numeric:
                issues.append(
                    {
                        "claim": index,
                        "problem": f"写了数字「{number['text']}」，但引用里没有数值来源",
                        "fix": "引用这个数字所在的数值 ID（年度、季度、估值或同业表）或写明它的申报段落",
                    }
                )
            continue
        matched, _ = _match_number(refs, known, number, values)
        if not matched:
            issues.append(
                {
                    "claim": index,
                    "problem": f"数字「{number['text']}」与所引用的数值对不上",
                    "fix": "按简报表格里的数值改正，或改引真正给出这个数字的来源",
                }
            )
    return issues


def coverage(refs: References, section: str, claims: list, *, new_filings=(), financial=False) -> dict:
    cited = {s for c in claims or [] if isinstance(c, dict) for s in c.get("sources") or [] if isinstance(s, str)}
    result = {"items": [], "missing": []}
    for item in coverage_items(refs, section, new_filings=new_filings, financial=financial):
        if not item["applicable"]:
            result["items"].append({**item, "covered": None})
            continue
        covered = _covered(item["key"], cited, refs, new_filings=new_filings)
        detail = covered if isinstance(covered, list) else None
        ok = covered is True
        result["items"].append({**item, "covered": ok, **({"missing": detail} if detail else {})})
        if not ok:
            label = item["label"] + (f"（缺：{'、'.join(map(str, detail))}）" if detail else "")
            result["missing"].append(label)
    return result


def run_check(root: Path, draft_payload=None) -> dict:
    """Check analysis/<section>.json and analysis/judgments.json drafts."""
    refs = References(root)
    comparison = _load(root, "comparison.json") or {}
    new_filings = [f.get("accession") or f.get("id") for f in comparison.get("new_filings") or [] if isinstance(f, dict)]
    snapshot = _load(root, "snapshot.json", {}) or {}
    from .core import is_financial

    financial = is_financial(snapshot.get("sic"))
    report = {"sections": {}, "judgments": {}, "numbers": {"checked": 0, "matched": 0}}
    for section in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS:
        draft = ({"claims": draft_payload.get("analysis", {}).get(section)} if draft_payload is not None else _load(root, f"analysis/{section}.json"))
        if not isinstance(draft, dict) or not isinstance(draft.get("claims"), list):
            continue
        issues, fixes, claims = check_and_repair(refs, section, draft["claims"])
        cover = coverage(refs, section, claims, new_filings=new_filings, financial=financial)
        for missing in cover["missing"]:
            issues.append({"claim": None, "problem": f"没有覆盖：{missing}", "fix": "补写一条带引用的分析"})
        report["sections"][section] = {"claims": len(claims), "issues": issues, "fixes": fixes, "coverage": cover["items"]}
        _count_numbers(report, refs, claims)
    judgments = (draft_payload.get("judgments") if draft_payload is not None else _load(root, "analysis/judgments.json")) or {}
    for kind in ("candidates", "reviews"):
        items = judgments.get(kind) or []
        if items:
            issues, fixes, items = check_and_repair(refs, kind, items)
            report["judgments"][kind] = {"items": len(items), "issues": issues, "fixes": fixes}
            _count_numbers(report, refs, items)
    return report


def _count_numbers(report, refs, claims):
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        text = claim.get("text") or ""
        known = [s for s in claim.get("sources") or [] if isinstance(s, str) and refs.exists(s)]
        for field, text in _fields(claim):
            values = candidates(refs.cited_values(known), sums=bool(SUM_WORDS.search(str(text))))
            for number in text_numbers(str(text)):
                report["numbers"]["checked"] += 1
                matched, calculation = _match_number(refs, known, number, values)
                if matched:
                    report["numbers"]["matched"] += 1
                if calculation:
                    report.setdefault("calculations", []).append({**calculation, "field": field})
