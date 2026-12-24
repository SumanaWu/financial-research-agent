"""A company's own non-GAAP reconciliations, read from its filings' tables.

Two layouts are read: line by line ("Net income, plus interest, plus tax =
EBITDA") and side by side ("Reported | Adjustment | Adjusted"). Only what adds
up is kept: the starting figure and every line between it and the adjusted
figure must give the adjusted figure, within the rounding of the figures
shown, and the starting figure must be the one the company tagged in XBRL when
it tagged one. A column that does not is listed with the reason, never
repaired. The program adds back nothing itself, and names every line in the
company's words: share-based pay or amortization recurs every year, so none of
it is called one-off here.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .check import table_scale

FILE = "adjustments.json"
MAX_TABLES = 40  # reconciliations kept, newest filing first

_NUMBER = re.compile(r"^\(?-?\s*[$€£¥]?\s*\(?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*\)?$")
_DASH = re.compile(r"^[$€£¥]?\s*[-−–—]+\s*$")
_YEAR = re.compile(r"^(?:FY\s*)?(?:19|20)\d\d$")
# A figure the company calls adjusted. Lines that are themselves the
# adjustment ("Items Impacting Comparability (Non-GAAP)") are not.
_ADJUSTED = re.compile(
    r"\bnon-?\s?(?:gaap|ifrs)\b|\badjusted\b|\bcomparable\b|\bebit(?:da)?(?:re|x|r)?\b|\bcore\b|\bunderlying\b|\bpro forma\b|\bfree cash flow\b"
    r"|\b(?:income|earnings|profit|revenues?|sales|expenses?|eps|cash flow)\b.{0,60}\bexcluding\b|\bnormali[sz]ed\b|\b(?:ffo|funds from operations|affo)\b|\bnet debt\b", re.I)
_NOT_A_RESULT = re.compile(
    r"^\W*(?:%|items?\b|adjustments?\b|adjusted for\b|impacts?\b|(?:income )?tax(?:es)? (?:effect|impact|on)|total (?:non-?gaap )?adjustments?\b|less\b|add\b|plus\b"
    r"|excluding\b|effects? of\b|other adjust)|\badjustments?\W*$|\bmargin\b|\brate\b|\bratio\b|\bgrowth\b|% ", re.I)
_REPORTED = re.compile(
    r"\bgaap\b|\bifrs\b|\bas reported\b|^\W*reported\b|\bnet (?:income|loss|earnings|sales|revenues?)\b|\boperating (?:income|profit|loss|earnings|cash flows?)\b|\b(?:income|loss) from operations\b"
    r"|\bnet cash\b|\bcash (?:flows?|provided)\b.*\boperat|\bearnings per\b|\bper (?:diluted )?share\b|\bgross (?:profit|margin)\b|\brevenues?\b|\bexpenses?\b|\btotal debt\b|\bdebt\b", re.I)
_SUBTOTAL = re.compile(r"\btotal\b|\bsubtotal\b", re.I)
_PERIOD = re.compile(
    r"\bended\b|\b(?:three|six|nine|twelve|thirteen|twenty|thirty|\d+)[- ](?:month|week)s?\b|\b(?:first|second|third|fourth) quarter\b|\b[1-4]Q\s?\d\d\b|\bQ[1-4]\b|\bfiscal (?:year )?20\d\d\b|\bFY\s?\d\d|\b20\d\d\b", re.I)
_FORWARD = re.compile(r"\bguidance\b|\boutlook\b|\bforecast|\bprojected\b|\bprojection|\btargets?\b|\bestimated\b|\blow end\b|\bhigh end\b|\bexpect", re.I)
_PER_SHARE = re.compile(r"\bper\b.{0,45}\b(?:shares?|units?|ads)\b|\bEPS\b", re.I)
_SHARE_COUNT = re.compile(r"\bshares\b(?!.*\bper\b)|\bshares outstanding\b", re.I)
_MINUS = re.compile(r"^\W*(?:less|deduct|subtract|minus)\b", re.I)
_PLUS = re.compile(r"^\W*(?:add|plus|adjust(?:ments?|ed)?|adding|items?)\b", re.I)
_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1)}
_MONTHS |= {name[:n]: i for name, i in list(_MONTHS.items()) for n in (3, 4) if len(name) > n}
_COUNTS = {"three": 3, "six": 6, "nine": 9, "twelve": 12, "thirteen": 3, "fourteen": 3, "twenty-six": 6, "twenty-seven": 6, "thirty-nine": 9,
           "forty": 9, "fifty-two": 12, "fifty-three": 12, "12": 3, "13": 3, "14": 3, "16": 4, "26": 6, "39": 9, "52": 12, "53": 12}


_FAMILIES = [
    (re.compile(r"\bcash flow\b", re.I), re.compile(r"\bcash\b", re.I)),
    (re.compile(r"\bdebt\b", re.I), re.compile(r"\bdebt\b|\bborrowings\b", re.I)),
    (re.compile(r"\bebit|\bincome\b|\bearnings\b|\bprofit\b|\bloss\b|\bffo\b|\bfunds from\b|\beps\b|\bper share\b", re.I),
     re.compile(r"\bincome\b|\bloss\b|\bearnings\b|\bprofit\b|\bebit|\beps\b|\bffo\b|\bfunds from\b|\bper share\b", re.I)),
]
# The usual names of a GAAP result, with nothing said to be left out of it.
_PLAIN_RESULT = re.compile(
    r"(?:total |consolidated |net |gross |operating |pre-?tax )*(?:income|loss|income \(loss\)|earnings|profit|revenues?|sales|expenses?|income from operations)"
    r"(?: before (?:income )?taxes| per (?:diluted |basic )?share)?", re.I)
_GENERIC = re.compile(r"^\W*(?:as )?(?:reported|gaap|ifrs)\b(?!.*\b(?:income|loss|earnings|profit|revenues?|sales|cash|debt|expenses?|eps)\b)", re.I)


def _fits(start: str, end: str) -> bool:
    """Whether a figure can lead to the other: cash to a cash flow, earnings
    to earnings, a per-share figure to a per-share figure."""
    if _GENERIC.search(start) or _GENERIC.search(end):
        return True
    if _ADJUSTED.search(start) and _ADJUSTED.search(end) and not re.search(r"\bebit", start, re.I):
        return False  # one adjusted figure split into parts, not a reconciliation
    if _PLAIN_RESULT.fullmatch(end) and not _ADJUSTED.search(start):
        return False  # a subtotal of the income statement leading to the next
    if bool(_PER_SHARE.search(start)) != bool(_PER_SHARE.search(end)):
        return False
    for of_end, of_start in _FAMILIES:
        if of_end.search(end):
            return bool(of_start.search(start))
    words = {w for w in re.findall(r"[a-z]{5,}", start.lower())}
    return bool(words & set(re.findall(r"[a-z]{5,}", end.lower())))


def number(cell: str) -> float | None:
    """The figure in a cell; a dash is nought. None for words, years, ratios."""
    cell = str(cell).strip()
    if _DASH.match(cell):
        return 0.0
    match = _NUMBER.match(cell)
    if not match or _YEAR.match(cell):
        return None
    value = float(match[1].replace(",", ""))
    return -value if "(" in cell or cell.lstrip("$€£¥ ").startswith("-") else value


def _step(cell: str) -> float:
    """The last digit a figure shows: what rounding can hide is half of it."""
    match = _NUMBER.match(str(cell).strip())
    decimals = len(match[1].partition(".")[2]) if match else 0
    return 10.0**-decimals


def plain(label: str) -> str:
    """A row's name without its footnote marks."""
    text = re.sub(r"\s*\((?:\d{1,2}|[a-z])\)\s*", " ", str(label))
    text = re.sub(r"(?<=[A-Za-z)])\d{1,2}(?=\s|$)|\*+", "", text)
    text = re.sub(r"^\s*\((?:in )?(?:USD|EUR|CHF|[$€£])?\s*(?:thousands|millions|billions)[^)]*\)\s*", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip(" :")


def _tidy_header(text: str) -> str:
    text = re.sub(r"(\d{1,2}),?\s*(20\d\d)", r"\1, \2", text)  # "March 262025": a line break lost in the cell
    return re.sub(r"\s+", " ", re.sub(r"(?<=[a-z])(?=(?:January|February|March|April|May|June|July|August|September|October|November|December)\b)", " ", text)).strip()


def period_of(text: str) -> dict:
    """{"end", "months"} a heading states, as far as it does."""
    low = _tidy_header(text).lower()
    found = {}
    date = re.search(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\.? (\d{1,2}),?(?:.*?)\b(20\d\d)\b", low)
    if date and 1 <= int(date[2]) <= 31:
        found["end"] = f"{date[3]}-{_MONTHS[date[1]]:02d}-{int(date[2]):02d}"
    length = re.search(r"\b((?:twenty|thirty|fifty)[- ](?:six|seven|nine|two|three)|[a-z]+|\d+)[- ](month|week)s?\b", low)
    if length:
        words = length[1].replace(" ", "-")
        months = (int(words) if words.isdigit() else _COUNTS.get(words)) if length[2] == "month" else _COUNTS.get(words)
        if months:
            found["months"] = months
    elif re.search(r"\byears? ended\b|\bfiscal year\b|\bfull[- ]year\b", low):
        found["months"] = 12
    elif re.search(r"\bquarters? ended\b", low):
        found["months"] = 3
    return found


class _Grid:
    """A table with each cell's place: which column a figure stands in."""

    def __init__(self, table: dict, limit: int):
        self.rows = table["rows"][:limit]
        self.spans = table["spans"][:limit]
        self._figures = [[c for c, cell in enumerate(row) if (c or len(row) == 1) and number(cell) is not None] for row in self.rows]
        # A footnote mark in a cell of its own ("2 | 2,381") is no figure.
        usual = Counter(len(f) for f in self._figures if f).most_common(1)[0][0] if any(self._figures) else 0
        for r, figures in enumerate(self._figures):
            marks = [c for c in figures[:-1] if re.fullmatch(r"\(?\d\)?", self.rows[r][c].strip())]
            if 1 < usual < len(figures) == usual + len(marks):
                self._figures[r] = [c for c in figures if c not in marks]
        # Every cell after the row's name, rates among them: what a column's
        # order is counted by.
        self._values = [[c for c in range(1 if len(row) > 1 else 0, len(row)) if not (figures and c not in figures and number(row[c]) is not None)]
                        for row, figures in zip(self.rows, self._figures)]
        # Where the figures begin; what ends before it is the column of names.
        self.first = min((self.spans[r][c][0] for r in range(len(self.rows)) for c in self.figures(r)), default=0)

    def label(self, r: int) -> str:
        row = self.rows[r]
        return plain(row[0]) if row and number(row[0]) is None else ""

    def column(self, r: int, c: int) -> tuple[int, int, int, int]:
        """The column a figure of row ``r`` stands in: its place, and which of
        the row's cells it is."""
        values = self._values[r]
        return (*self.spans[r][c], values.index(c), len(values))

    def at(self, r: int, span: tuple[int, int, int, int]) -> int | None:
        """The cell of row ``r`` in a column: the same cell in order when the
        row has as many (merged cells shift places), else the one it overlaps."""
        cells = self._values[r]
        if not self._figures[r] and len(self.rows[r]) > 1 and self.spans[r][0][1] > self.first:
            cells = [0, *cells]  # a row of headings that has none for the names
        if len(cells) == span[3] and len(self.rows[r]) > 1:
            return cells[span[2]]
        if not self._figures[r] and 1 < len(cells) < span[3] and span[3] % len(cells) == 0:
            widths = [self.spans[r][c][1] - self.spans[r][c][0] for c in cells]
            if max(widths) - min(widths) <= 1:  # headings of equal width share the columns out evenly
                return cells[span[2] * len(cells) // span[3]]
        return next((c for c, (start, end) in enumerate(self.spans[r]) if start < span[1] and end > span[0]), None)

    def figures(self, r: int) -> list[int]:
        return self._figures[r]


def _is_header(grid: _Grid, r: int) -> bool:
    row = grid.rows[r]
    if grid.figures(r):
        return False
    words = [c for c in row if c.strip()]
    if len(row) >= 2 and all(re.search(r"%", c) and re.search(r"\d", c) for c in row[1:]):
        return False  # a row of percentages
    return len(words) >= 2 or bool(_PERIOD.search(" ".join(words)))


def _headings(grid: _Grid, header: list[int], span) -> str:
    parts = []
    for r in header:
        row = grid.rows[r]
        if len(row) == 1:
            if _PERIOD.search(row[0]):
                parts.append(row[0])
            continue
        c = grid.at(r, span)
        if c != 0 and grid.spans[r][0][1] <= grid.first and _PERIOD.search(row[0]):
            parts.append(row[0])  # the period stands where the row names do
        if c is not None:
            parts.append(row[c])
    return _tidy_header(" ".join(parts))


def _column(grid: _Grid, header: list[int], span) -> dict:
    """What a column holds: its period, and the measure its heading names."""
    text = _headings(grid, header, span)
    names = [plain(t) for r in header for c in [grid.at(r, span)] if c is not None and len(grid.rows[r]) > 1
             for t in [_tidy_header(grid.rows[r][c])] if not _PERIOD.search(t) and not re.fullmatch(r"[\W\d]*", t)]
    return {"heading": text, "name": " ".join(names), **period_of(text)}


def _agreed(grid: _Grid, header: list[int], span, lines) -> dict:
    """The column as its last row places it; ``unsure`` when its first row
    would put it under another heading (merged cells shifted the places)."""
    column = _column(grid, header, span)
    other = _headings(grid, header, grid.column(lines[0]["row"], lines[0]["cell"]))
    return column if other == column["heading"] else {**column, "unsure": f"{column['heading']} / {other}"[:120]}


_CHANGE = re.compile(r"\bchanges?\b|\bvariance\b|\bvs\.?\b|\bversus\b|%|\bgrowth\b|\bincrease\b|\bO/\(?U\b|\bbasis points?\b|\bpercent", re.I)


def _signs(grid: _Grid, start: int, end: int) -> dict[int, int]:
    """The sign of each line between: a "Less:" heading holds until "Add:"."""
    sign, out = 1, {}
    for r in range(start + 1, end):
        label = grid.label(r)
        if not grid.figures(r):
            sign = -1 if _MINUS.match(label) else 1 if _PLUS.match(label) else sign
            continue
        out[r] = -1 if _MINUS.match(label) else 1 if _PLUS.match(label) else sign
        if _ADJUSTED.search(label) and not _NOT_A_RESULT.search(label):
            sign = 1  # a subtotal ends what "Less:" covered
    return out


def _add_up(grid: _Grid, span, start: int, end: int, signs) -> list[dict] | None:
    """The column's lines when they lead from its start to its end."""
    first, last = grid.at(start, span), grid.at(end, span)
    if first is None or last is None:
        return None
    opening, closing = number(grid.rows[start][first]), number(grid.rows[end][last])
    if opening is None or closing is None or (not opening and not closing):
        return None
    lines = [{"row": start, "cell": first, "value": opening, "role": "start"}]
    total, since, step, count = opening, 0.0, _step(grid.rows[start][first]), 0
    for r, sign in signs.items():
        c = grid.at(r, span)
        value = number(grid.rows[r][c]) if c is not None else None
        if value is None:
            continue
        slack = step * (count + 2) / 2 + 1e-9
        label = grid.label(r)
        is_result = _ADJUSTED.search(label) and not _NOT_A_RESULT.search(label)
        if count and value and (abs(value - total) <= slack and is_result or _SUBTOTAL.search(label) and (abs(value - total) <= slack or abs(value - since) <= slack)):
            lines.append({"row": r, "cell": c, "value": value, "role": "subtotal"})
            since = 0.0
            continue
        total += sign * value
        since += sign * value
        count += bool(value)
        step = max(step, _step(grid.rows[r][c])) if value else step
        lines.append({"row": r, "cell": c, "value": value, "sign": sign, "role": "adjustment"})
    if not count or abs(total - closing) > step * (count + 2) / 2 + 1e-9:
        return None
    lines.append({"row": end, "cell": last, "value": closing, "role": "end"})
    return lines


def _down(grid: _Grid, named: str) -> tuple[list[dict], list[dict]]:
    """Line-by-line reconciliations, and the adjusted figures nothing led to."""
    found, failed = [], []
    header: list[int] = []
    fresh = False  # the header rows being read belong together
    block = 0  # where the current block's figures may start
    for r in range(len(grid.rows)):
        if _is_header(grid, r):
            header = header if fresh else []
            header.append(r)
            fresh, block = True, r + 1
            continue
        figures = grid.figures(r)
        if not figures:
            continue
        fresh = False
        label = grid.label(r)
        clean = plain(label).lower()
        starts = [s for s in range(block, r) if grid.figures(s)]
        is_end = bool(clean) and not _NOT_A_RESULT.search(label) and (
            bool(_ADJUSTED.search(label)) or (len(clean.split()) >= 2 and clean in named) or
            (bool(_REPORTED.search(label)) and any(_ADJUSTED.search(grid.label(s)) and not _NOT_A_RESULT.search(grid.label(s)) for s in starts[:1])))
        if not is_end or not starts:
            continue
        spans = [col for c in figures for col in [grid.column(r, c)] if not _CHANGE.search(_headings(grid, header, col))]
        best = None
        for s in starts:
            if not (_REPORTED.search(grid.label(s)) or _ADJUSTED.search(grid.label(s))) or _NOT_A_RESULT.search(grid.label(s)) or not _fits(grid.label(s), label):
                continue
            signs = _signs(grid, s, r)
            for tried in (signs, {k: 1 for k in signs}):
                columns = [(span, lines) for span in spans for lines in [_add_up(grid, span, s, r, tried)] if lines]
                if columns and (best is None or len(columns) > len(best[1])):
                    best = (s, columns)
        if best is None:
            if any(_fits(grid.label(s), label) for s in starts):
                failed.append({"end": r, "label": label})
            continue
        start, columns = best
        matched = {span for span, _ in columns}

        def unchanged(span):  # nothing was adjusted in this column
            a, b = grid.at(start, span), grid.at(r, span)
            return a is None or b is None or number(grid.rows[start][a]) == number(grid.rows[r][b])
        found.append({"start": start, "end": r, "header": list(header), "columns": columns,
                      "left_out": [_headings(grid, header, s) or "一列" for s in spans if s not in matched and not unchanged(s)]})
        # A later figure may go on from here ("EBITDA" to "Adjusted EBITDA") or start afresh.
    # The longest walk to a later figure holds the shorter ones as subtotals.
    kept = [f for f in found if not any(
        g is not f and g["start"] == f["start"] and g["end"] > f["end"] and {s for s, _ in f["columns"]} <= {s for s, _ in g["columns"]} for g in found)]
    return kept, failed


def _across(grid: _Grid) -> list[dict]:
    """Side-by-side tables: Reported | adjustments | Adjusted."""
    found = []
    header: list[int] = []
    fresh = False
    for r in range(len(grid.rows)):
        if _is_header(grid, r):
            header = header if fresh else []
            header.append(r)
            fresh = True
            continue
        figures = grid.figures(r)
        if not figures:
            continue
        fresh = False
        names = [_headings(grid, header, grid.column(r, c)) for c in figures]
        first = next((i for i, n in enumerate(names) if re.search(r"\breported\b|\b(?:gaap|ifrs)\b", n, re.I) and not re.search(r"non-?\s?(?:gaap|ifrs)", n, re.I)), None)
        if first is None:
            continue
        for last in range(first + 2, len(figures)):
            if not _ADJUSTED.search(names[last]) or re.search(r"\badjustments?\b|\bitems\b", names[last], re.I):
                continue
            cells = [grid.rows[r][c] for c in figures[first:last + 1]]
            values = [number(c) for c in cells]
            step = max(_step(c) for c in cells)
            count = sum(1 for v in values[1:-1] if v)
            for sign in (1, -1):
                if count and abs(values[0] + sign * sum(values[1:-1]) - values[-1]) <= step * (count + 2) / 2 + 1e-9:
                    roles = ["start", *["adjustment"] * (len(values) - 2), "end"]
                    lines = [{"row": r, "cell": c, "value": v, "role": role, "label": plain(re.sub(_PERIOD, "", n)) or plain(n), **({"sign": sign} if role == "adjustment" else {})}
                             for c, v, role, n in zip(figures[first:last + 1], values, roles, names[first:last + 1])]
                    # Rows under the same headings are one table's measures.
                    same = next((f for f in found if f["header"] == header and [x["label"] for x in f["rows"][0]] == [x["label"] for x in lines]
                                 and [x.get("sign") for x in f["rows"][0]] == [x.get("sign") for x in lines]), None)
                    if same:
                        same["rows"].append(lines)
                    else:
                        found.append({"header": list(header), "rows": [lines]})
                    break
            break
    return found


def _tagged(facts: dict, column: dict, value: float, unit: str) -> dict:
    """Whether the company tagged the starting figure in XBRL for that period.

    "differs" only when the figure's own measure is tagged for the period with
    other values; a measure the tags do not name is not compared.
    """
    if not column.get("end") or not column.get("months"):
        return {"status": "not_compared"}
    tags = facts.get((column["end"], column["months"]))
    if not tags:
        return {"status": "not_compared"}
    kind = "USD/shares" if unit == "per_share" else "money"
    label = column["measure"]
    names = next((named for rx, named in _MEASURE_TAGS if rx.search(label)), None)
    # The tag must be named like the figure: another line that happens to
    # hold the value (a column read under the wrong heading) proves nothing.
    stems = {w[:5] for w in re.findall(r"[a-z]{4,}", label.lower())}
    same = [tag for tag, k, v in tags if k == kind and abs(v - value) < 0.5 * 10 ** (0 if kind == "money" else -4)
            and (tag in names if names else stems & {w[:5].lower() for w in re.findall(r"[A-Z][a-z]{3,}", tag)})]
    if same:
        return {"status": "agrees", "tag": same[0]}
    # A named part of the company ("North America") is not the tagged total.
    own = [v for tag, k, v in tags if names and k == kind and tag in names]
    if own and not column.get("part"):
        return {"status": "differs", "tagged": sorted(set(own))[:3]}
    return {"status": "not_compared"}


_MEASURE_TAGS = [
    (re.compile(r"\b(?:earnings|income|loss|eps)\b.*\bper\b|\bper\b.*\bshare", re.I), ("EarningsPerShareDiluted", "EarningsPerShareBasic", "EarningsPerShareBasicAndDiluted")),
    (re.compile(r"\bnet (?:income|loss|earnings)\b", re.I), ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")),
    (re.compile(r"\boperating (?:income|profit|loss)\b|\b(?:income|loss) from operations\b", re.I), ("OperatingIncomeLoss",)),
    (re.compile(r"\bnet cash\b.*\boperating\b|\boperating cash flow", re.I), ("NetCashProvidedByUsedInOperatingActivities",)),
]


def tagged_facts(root: Path) -> dict:
    """{(end, months): [(tag, unit kind, value)]} filed by the cutoff."""
    path = root / "raw" / "companyfacts.json"
    try:
        facts = json.loads(path.read_text(encoding="utf-8")).get("facts") or {}
        cutoff = str(json.loads((root / "request.json").read_text(encoding="utf-8")).get("as_of") or "9999")
    except (OSError, ValueError):
        return {}
    out: dict = {}
    from datetime import date

    for taxonomy in ("us-gaap", "ifrs-full"):
        for tag, concept in (facts.get(taxonomy) or {}).items():
            for unit, rows in (concept.get("units") or {}).items():
                kind = "USD/shares" if "/" in unit else "money" if len(unit) == 3 else None
                if not kind:
                    continue
                for row in rows:
                    if not row.get("start") or str(row.get("filed") or "9999") > cutoff:
                        continue
                    try:
                        days = (date.fromisoformat(row["end"]) - date.fromisoformat(row["start"])).days
                    except ValueError:
                        continue
                    out.setdefault((row["end"], round(days / 30.4)), []).append((tag, kind, float(row["val"])))
    return out


def read_table(table: dict, *, source: str, heading: str, facts: dict, limit: int = 80) -> tuple[list[dict], list[dict]]:
    """The reconciliations of one table that add up, and what did not."""
    rows = table["rows"][:limit]
    first = " ".join(" ".join(r) for r in rows[:4])
    title = f"{heading} {first}"
    if _FORWARD.search(heading + " " + " ".join(" ".join(r) for r in rows if len(r) <= 2)[:600]) or not table.get("spans"):
        return [], []
    grid = _Grid(table, limit)
    scale = table_scale(title)
    stated = bool(re.search(r"\bin (?:thousands|millions|billions)\b|\bmillions\b|\bthousands\b", title, re.I))
    if not re.search(r"\bin (?:thousands|millions|billions)\b", title, re.I):
        word = re.search(r"\b(thousands|millions|billions)\b", title, re.I)
        scale = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}[word[1].lower()] if word else scale
    named = heading.lower() if re.search(r"reconcil", heading, re.I) else ""
    out, missed = [], []

    def cell_id(line):
        """The figure's own citation; a dash has none."""
        shown = str(grid.rows[line["row"]][line["cell"]])
        return None if _DASH.match(shown) else f"{source}:r{line['row'] + 1}c{line['cell'] + 1}"

    def add(start_label, end_label, columns, lines_of, left_out):
        kept, reasons = [], [f"{name}：各行相加不等于调整后数值" for name in left_out]
        for column, lines in columns:
            if column.get("unsure"):
                reasons.append(f"{column['unsure']}：表头对不上列")
                continue
            generic = _GENERIC.search(start_label)
            measure = column["name"] if generic and column["name"] else plain(start_label)
            part = "" if generic else column["name"]
            per_share = bool(_PER_SHARE.search(measure) or _PER_SHARE.search(end_label) or _PER_SHARE.search(column["name"]))
            if _SHARE_COUNT.search(measure) and not per_share:
                continue
            if not per_share and not stated or per_share and all(float(x["value"]).is_integer() for x in lines):
                reasons.append("原表没有写明金额单位")  # often a table of growth rates
                continue
            unit = "per_share" if per_share else "money"
            factor = 1.0 if unit != "money" else scale
            column = {**column, "measure": measure, "part": part, "unit": unit}
            column["xbrl"] = _tagged(facts, column, lines[0]["value"] * factor, unit)
            if column["xbrl"]["status"] == "differs":
                reasons.append(f"{column['heading'] or measure}：起始数值与 XBRL 申报值不一致")
                continue
            kept.append(({**column, "scale": factor}, lines))
        if kept:
            out.append({"source": source, "heading": heading, "from": plain(start_label), "to": plain(end_label),
                        **lines_of(kept), "left_out": reasons})
        elif reasons:
            missed.append({"source": source, "heading": heading, "measure": plain(end_label), "reason": "；".join(dict.fromkeys(reasons))[:300]})

    down, failed = _down(grid, named)
    for block in down:
        def lines_of(kept, block=block):
            by_row: dict[int, dict] = {}
            for i, (_, lines) in enumerate(kept):
                for line in lines:
                    entry = by_row.setdefault(line["row"], {"label": grid.label(line["row"]), "role": line["role"], "sign": line.get("sign", 1), "values": [None] * len(kept), "cells": [None] * len(kept)})
                    entry["values"][i] = line["value"]
                    entry["cells"][i] = cell_id(line)
            return {"columns": [c for c, _ in kept], "lines": [by_row[r] for r in sorted(by_row)]}
        add(grid.label(block["start"]), grid.label(block["end"]),
            [(_agreed(grid, block["header"], span, lines), lines) for span, lines in block["columns"]], lines_of, block["left_out"])
    if not down:
        for block in _across(grid):
            columns = [({**_column(grid, block["header"], grid.column(lines[0]["row"], lines[0]["cell"])), "name": grid.label(lines[0]["row"])}, lines)
                       for lines in block["rows"]]

            def lines_across(kept):
                return {"columns": [c for c, _ in kept], "lines": [
                    {"label": x["label"], "role": x["role"], "sign": x.get("sign", 1), "values": [lines[i]["value"] for _, lines in kept],
                     "cells": [cell_id(lines[i]) for _, lines in kept]}
                    for i, x in enumerate(kept[0][1])]}
            first_row = block["rows"][0]
            add(first_row[0]["label"], first_row[-1]["label"], columns, lines_across, [])
    if not out:
        missed += [{"source": source, "heading": heading, "measure": f["label"], "reason": "没有从报告数值逐行加到它的行"} for f in failed]
    return out, missed


def is_candidate(table: dict, heading: str) -> bool:
    """Whether a table is worth reading as a reconciliation."""
    text = heading + " " + " ".join(r[0] for r in table["rows"] if r) + " " + " ".join(" ".join(r) for r in table["rows"][:4])
    return bool(_ADJUSTED.search(text) or re.search(r"reconcil", heading, re.I))


def build(root: Path, filings: list[dict]) -> dict:
    """``adjustments.json`` from the filings' tables (evidence paragraphs with
    their ``spans`` and ``context``), releases first, each figure once."""
    facts = tagged_facts(root)
    kept, missed, seen, read = [], [], set(), 0
    order = sorted(filings, key=lambda f: (f.get("report_date") or "", f["form"].startswith("8-K")), reverse=True)
    for filing in order:
        for paragraph in filing["tables"]:
            context = paragraph.get("context") or paragraph.get("heading") or ""
            if not is_candidate(paragraph, context):
                continue
            read += 1
            found, failed = read_table(paragraph, source=paragraph["id"], heading=context, facts=facts)
            for item in found:
                fresh = []
                for i, column in enumerate(item["columns"]):
                    key = (item["to"].lower(), column["measure"].lower(), column["part"].lower(), column.get("end") or column["heading"], column.get("months"),
                           item["lines"][0]["values"][i], item["lines"][-1]["values"][i])
                    if key not in seen:
                        seen.add(key)
                        fresh.append(i)
                if not fresh:
                    continue
                item["columns"] = [item["columns"][i] for i in fresh]
                for line in item["lines"]:
                    line["values"] = [line["values"][i] for i in fresh]
                    line["cells"] = [line["cells"][i] for i in fresh]
                kept.append({"id": f"adj-{len(kept) + 1}", "accession": filing["accession"], "form": filing["form"], "report_date": filing.get("report_date"), **item})
            if re.search(r"reconcil|non-?gaap", context + " " + " ".join(" ".join(r) for r in paragraph["rows"][:4]), re.I):
                missed += [{"accession": filing["accession"], **m} for m in failed if _ADJUSTED.search(m["measure"])]
    data = {"tables_read": read, "items": kept[:MAX_TABLES], "dropped": max(0, len(kept) - MAX_TABLES), "unmatched": missed[:20]}
    (root / FILE).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


UNIT_WORDS = {1e3: "千", 1e6: "百万", 1e9: "十亿"}


def shown(value: float | None, column: dict) -> str:
    """A figure as the filing prints it."""
    if value is None:
        return ""
    if column["unit"] == "per_share":
        return f"{value:,.2f}"
    return f"{value:,.0f}" if float(value).is_integer() else f"{value:,.1f}"


def unit_of(column: dict, currency: str) -> str:
    return f"{currency}/股" if column["unit"] == "per_share" else f"{UNIT_WORDS.get(column['scale'], '')}{currency}"


_KEY = [re.compile(p, re.I) for p in (
    r"\bnet (?:income|loss|earnings)\b", r"\bper\b.*\bshare|\beps\b", r"\boperating (?:income|profit)\b|\bfrom operations\b", r"\bebit", r"\bcash\b")]


def main_ones(data: dict, limit: int = 6) -> list[dict]:
    """The reconciliations a reader needs first: the company as a whole, the
    newest of each adjusted figure and length of period."""
    ranked, seen = [], set()
    for item in data.get("items") or []:
        whole = [c for c in item["columns"] if not c["part"]] or item["columns"]
        words = " ".join(f"{c['measure']} {item['to']}" for c in whole)
        rank = next((i for i, rx in enumerate(_KEY) if rx.search(words)), len(_KEY))
        key = (item["to"].lower(), whole[0].get("months"), rank)
        if key in seen:
            continue
        seen.add(key)
        ranked.append((rank == len(_KEY) or not whole[0].get("end"), len(ranked), item))
    return [item for _, _, item in sorted(ranked, key=lambda x: x[:2])[:limit]]


def load(root: Path) -> dict:
    try:
        return json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
