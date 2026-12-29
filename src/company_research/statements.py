"""The company's own primary statements, as the SEC renders them for each filing.

Tagged facts name a figure by its tag alone: a segment table's total can carry
the tag of a company's revenue. The statement pages say which line of the
balance sheet, income statement or cash flow statement a figure stands on, and
what the company calls that line.
"""

import html
import re

from .core import CONTRACT_REVENUE, RESTRICTED_CASH
from datetime import date, datetime

_LEFT_OUT = re.compile(r"parenthe|(?:changes in|statements? of).*(?:equity|capital|deficit|net assets)", re.I)
_BALANCE = re.compile(r"balance sheet|financial (?:position|condition)|assets and liabilities", re.I)
_CASH = re.compile(r"cash flow", re.I)


def statement_pages(summary: str) -> list[tuple[str, str]]:
    """(file, kind) of the primary statements listed in FilingSummary.xml; kind is
    ``balance``, ``cash`` or ``income``."""
    out = []
    for report in re.findall(r"<Report\b.*?</Report>", summary, re.S):
        def field(name, report=report):
            found = re.search(rf"<{name}>(.*?)</{name}>", report, re.S)
            return html.unescape(found[1]).strip() if found else ""

        name, title = field("HtmlFileName"), field("ShortName")
        if field("MenuCategory") != "Statements" or not name:
            continue
        kind = "cash" if _CASH.search(title) else "balance" if _BALANCE.search(title) else "income"
        if "parenthe" in title.lower() or (kind == "income" and _LEFT_OUT.search(title)):
            continue
        out.append((name, kind))
    return out


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _day(text: str) -> str | None:
    found = re.search(r"([A-Z][a-z]{2})[a-z]*\.? (\d{1,2}), (\d{4})", text)
    try:
        return datetime.strptime(" ".join(found.groups()), "%b %d %Y").date().isoformat() if found else None
    except ValueError:
        return None


def read_statement(page: str) -> list[dict]:
    """The lines of one statement page: tag, label and {period end: value} of the
    whole-year columns or, on a balance sheet, of the day. What shorter columns
    hold stands apart, under ``shorter``: {months: {period end: value}}."""
    table = re.search(r'<table class="report".*?</table>', page, re.S)
    if not table:
        return []
    rows = re.findall(r"<tr\b.*?</tr>", table[0], re.S)
    # Footnote marks take cells of their own, counted in the header's colspans.
    title, spans, columns, places = "", [], [], [0]
    for row in rows[:3]:
        for attrs, cell in re.findall(r"<th\b([^>]*)>(.*?)</th>", row, re.S):
            wide = int((re.search(r'colspan="(\d+)"', attrs) or [0, 1])[1])
            text = _text(cell)
            if 'class="tl"' in attrs:
                title = text
            elif _day(text):
                columns.append(_day(text))
                places.append(places[-1] + wide)
            else:
                spans += [text] * wide
    months = [int(m[1]) if (m := re.match(r"(\d+) Months?", s)) else None for s in spans]
    months = [months[at] if at < len(months) else None for at in places[:-1]]
    scale = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}.get((re.search(r"\$?[^,]*? in (Thousands|Millions|Billions)", re.sub(r"shares in \w+", "", title, flags=re.I), re.I) or [0, ""])[1].lower(), 1)
    out = []
    for row in rows:
        tag = re.search(r"defref_([A-Za-z\-]+)_(\w+)", row)
        label, *cells = re.findall(r"<td\b([^>]*)>(.*?)</td>", row, re.S) or [("", "")]
        cells = [c for c in cells if re.search(r'class="(?:nump?|text)"', c[0])]
        if not tag or len(cells) != len(columns):
            continue
        values, shorter = {}, {}
        for k, (attrs, cell) in enumerate(cells):
            text = _text(cell)
            number = re.search(r"\d[\d,]*(?:\.\d+)?", text)
            if 'class="nump"' not in attrs and 'class="num"' not in attrs or not number:
                continue
            value = float(number[0].replace(",", "")) * scale
            held = values if months[k] is None or months[k] >= 11 else shorter.setdefault(str(months[k]), {})
            held.setdefault(columns[k], -value if "(" in text else value)
        if values or shorter:
            out.append({"tag": tag[2], "standard": tag[1] in ("us-gaap", "ifrs-full"), "label": _text(label[1]), "values": values, **({"shorter": shorter} if shorter else {})})
    return out


def _months(start: str, end: str) -> int:
    return round((date.fromisoformat(end) - date.fromisoformat(start)).days / 30.4)


def over(lines: list[dict], months: int) -> list[dict]:
    """The lines as they stand for a period of about ``months``: quarters of
    twelve or sixteen weeks are headed by the months they come closest to."""
    out = []
    for line in lines:
        if line["kind"] != "balance":
            near = min(line.get("shorter") or {}, key=lambda m: abs(int(m) - months), default=None)
            line = {**line, "values": line["shorter"][near] if near and abs(int(near) - months) <= 1 else {}}
        if line["values"]:
            out.append(line)
    return out


# What a company calls the line, on the statement the figure belongs to. Only
# items whose tags are known to miss or mislead; the rest is found by tag.
LINE_NAMES = {
    "cash": ("balance", r"^(?:total )?cash(?:,? cash equivalents| and (?:cash )?equivalents| and due from banks)?(?:,? (?:including|of which|\().*)?$", r"held|segregated|restricted cash$"),
    "capex": ("cash", r"^capital expenditure|(?:purchase|acquisition|addition|payment|investment|expenditure|property)s?\b.*(?:propert|premises|fixed assets|equipment|plant\b|building)",
              r"proceeds|sale|accru|payable|unpaid|non-?cash|leas(?!ehold)|business|net of cash|deposit|operating propert|real estate|securit"),
    "dividends": ("cash", r"\bdividends?\b|distributions?\b.*(?:stock|share|unit)", r"received|declared|accrued|payable|unpaid|non-?controlling|minority|subsidiar|preferred|reinvest|from |equity method|affiliate"),
    "buybacks": ("cash", r"(?:repurchase|purchase|acquisition|acquired|redemption|buyback)s?\b.*(?:stock|share)|^(?:stock|share) repurchase", r"proceeds|non-?controlling|minority|subsidiar|accru|unpaid|excise|preferred|plan\b|investment|withh|tax"),
    "operating_income": ("income", r"^(?:total )?(?:operating (?:income|profit|earnings|\(?loss)|(?:\(?loss\)?|income|earnings|profit)[^,]* from operations\b)", r"before|discontinued|continuing|other|non-?operating|per share"),
}


_OTHER_OWNERS = re.compile(r"non-?controlling|minority|attributable", re.I)
_REVENUE_NAME = re.compile(r"revenue|sales|turnover", re.I)


def _is_named(metric: str, line: dict) -> bool:
    kind, wanted, unwanted = LINE_NAMES[metric]
    return line["kind"] == kind and bool(re.search(wanted, line["label"], re.I)) and not re.search(unwanted, line["label"], re.I)


def named_line(metric: str, lines: list[dict], end: str) -> dict | None:
    """The one line of the statement that says it is ``metric``; None when none or several do."""
    found = {line["tag"]: line for line in lines if end in line["values"] and _is_named(metric, line)}
    return next(iter(found.values())) if len(found) == 1 else None


def _on(lines, kind, tag, end):
    return next((line for line in lines if line["kind"] == kind and line["tag"] == tag and end in line["values"]), None)


def top_line(lines: list[dict], end: str) -> dict | None:
    """The first figure of the income statement."""
    return next((line for line in lines if line["kind"] == "income" and end in line["values"]), None)


def misread(observations: list[dict], statements: dict[str, list[dict]], tags: dict[str, list[str]]) -> dict[str, list[str]]:
    """Metric -> the tags of the lines that are it on the company's statements,
    where the figure chosen by tag is another one. An empty list: the company
    states no such line, and what carries the tag is something else.

    ``statements`` holds the lines of each annual filing read, by accession."""
    chosen = {(o["accession"], o["end"], o["metric"]): o for o in observations}
    present = {(o["end"], o["metric"]) for o in observations}
    found: dict[str, list[str]] = {}
    for accession, end in sorted({(o["accession"], o["end"]) for o in observations if o["accession"] in statements}, key=lambda x: x[1], reverse=True):
        lines = statements[accession]
        revenue, first = chosen.get((accession, end, "revenue")), top_line(lines, end)
        # Only the first line of all: further down, a bank's fees carry a
        # revenue tag too. And only where the chosen total is not on the page.
        if (revenue and first and first["tag"] in tags["revenue"] and first["tag"] != revenue["tag"] and _REVENUE_NAME.search(first["label"])
                and not _on(lines, "income", revenue["tag"], end) and not _same(first["values"][end], revenue["value"])):
            found.setdefault("revenue", []).append(first["tag"])
        # Two tags also hold a part or a wider sum given in a note: a bank's fees
        # from customers, cash with what is restricted. Off the statement they
        # are not the metric, and its other tags are read.
        for metric, kind, elsewhere in (("revenue", "income", CONTRACT_REVENUE), ("cash", "balance", (RESTRICTED_CASH,))):
            own = chosen.get((accession, end, metric))
            if (own and own["tag"] in elsewhere and metric not in found and any(line["kind"] == kind for line in lines)
                    and not any(line["kind"] == kind and _same(line["values"].get(end, 0), own["value"]) for line in lines)):
                named = named_line(metric, lines, end) if metric in LINE_NAMES else None
                found[metric] = [named["tag"]] if named and named["standard"] else [tag for tag in tags[metric] if tag not in elsewhere]
        # Net income tagged only with minority owners' share in it, on a
        # statement that gives them no line of their own: it is the company's.
        income = [line for line in lines if line["kind"] == "income" and end in line["values"]]
        if ((end, "net_income") not in present and _on(lines, "income", "ProfitLoss", end)
                and not any(_OTHER_OWNERS.search(line["label"]) or line["tag"].startswith("NetIncomeLossAttributable") for line in income)):
            found.setdefault("net_income", []).append("ProfitLoss")
        for metric in ("capex", "dividends", "buybacks"):
            own, named = chosen.get((accession, end, metric)), named_line(metric, lines, end)
            stated = own and _on(lines, "cash", own["tag"], end)
            # A tag of the company's own is in no public data set.
            if not named or not named["standard"] or (stated and _is_named(metric, stated)):
                continue
            # Dividends and capital spending no known tag holds are filled in;
            # share purchases are only put right, for many are not the company's.
            missing = metric != "buybacks" and (end, metric) not in present and named["values"][end]
            if missing or (own and not _same(named["values"][end], own["value"])):
                found.setdefault(metric, []).append(named["tag"])
        # A note's total debt may leave out the leases the balance sheet's line
        # holds; one far below that line is a single loan's.
        own = chosen.get((accession, end, "debt"))
        shown = next((line for line in lines if line["kind"] == "balance" and line["tag"] in tags["debt"] and end in line["values"]), None)
        if own and shown and own["value"] < shown["values"][end] * 0.8 and not _on(lines, "balance", own["tag"], end):
            found.setdefault("debt", []).append(shown["tag"])
        own = chosen.get((accession, end, "operating_income"))
        if own and income:
            stated = _on(lines, "income", own["tag"], end)
            if not stated or re.search(r"before\b.*\btax", stated["label"], re.I):
                named = named_line("operating_income", lines, end)
                found.setdefault("operating_income", []).extend([named["tag"]] if named and named["standard"] else [])
    return {metric: list(dict.fromkeys(tags)) for metric, tags in found.items()}


def _same(a: float, b: float) -> bool:
    return abs(abs(a) - abs(b)) <= max(2, abs(b) * 2e-3)


def corrected(companyfacts: dict, taxonomy: str, tags: dict[str, list[str]], corrections: dict[str, list[str]]) -> dict:
    """The facts with each corrected metric read from its own line: the lines'
    facts stand under the metric's first tag, naming the tag they came from,
    and the metric's other tags are left out."""
    if not corrections:
        return companyfacts
    group = dict((companyfacts.get("facts") or {}).get(taxonomy) or {})
    source = dict(group)
    for metric, lines in corrections.items():
        for tag in tags.get(metric, []):
            group.pop(tag, None)
        units: dict[str, list] = {}
        for tag in lines:
            for unit, facts in ((source.get(tag) or {}).get("units") or {}).items():
                units.setdefault(unit, []).extend({**fact, "tag": fact.get("tag", tag)} for fact in facts)
        if units:
            group[tags[metric][0]] = {"units": units}
    return {**companyfacts, "facts": {**companyfacts["facts"], taxonomy: group}}


def years_dated_as_quarters(companyfacts: dict, taxonomy: str, tags: dict[str, list[str]], statements: dict[str, list[dict]]) -> tuple[dict, list[str]]:
    """The facts with a year's figure that an annual report dated as its last
    quarter given the year's dates, and what was put right. It shows on the
    statement: the line has its other years, and a blank for this one, which is
    filled in ``statements``."""
    group, moved = (companyfacts.get("facts") or {}).get(taxonomy) or {}, []
    years = {
        (fact.get("accn"), fact["end"]): fact["start"]
        for held in group.values() for rows in (held.get("units") or {}).values() for fact in rows
        if fact.get("accn") in statements and fact.get("start") and 11 <= _months(fact["start"], fact["end"]) <= 13
    }
    dated = {}
    for metric, known in tags.items():
        for tag in known:
            for unit, rows in ((group.get(tag) or {}).get("units") or {}).items():
                for at, fact in enumerate(rows):
                    accession, end = fact.get("accn"), fact.get("end")
                    if not fact.get("start") or (accession, end) not in years or _months(fact["start"], end) > 4:
                        continue
                    # The first of them: further down stand the parts.
                    line = next((x for x in statements[accession] if x["kind"] != "balance" and x["tag"] == tag and x["values"]), None)
                    before = line and max((day for day in line["values"] if day < end), default=None)
                    # Near the size of a year, and not a quarter told in a note.
                    if (not before or end in line["values"] or abs(fact["val"]) < abs(line["values"][before]) / 2
                            or any(f is not fact and (f.get("accn"), f.get("end")) == (accession, end) for f in rows)):
                        continue
                    dated[(tag, unit, at)] = years[(accession, end)]
                    line["values"][end] = fact["val"]
                    moved.append(f"{metric}:{end}")
    if not dated:
        return companyfacts, []
    facts = {
        tag: {**held, "units": {unit: [{**f, "start": dated[(tag, unit, at)]} if (tag, unit, at) in dated else f for at, f in enumerate(rows)] for unit, rows in held["units"].items()}}
        if any(key[0] == tag for key in dated) else held
        for tag, held in group.items()
    }
    return {**companyfacts, "facts": {**companyfacts["facts"], taxonomy: facts}}, list(dict.fromkeys(moved))


def _stands(metric: str, value: dict, statements: dict[str, list[dict]], tags: dict[str, list[str]]) -> list[bool] | None:
    """Which parts of a quarterly figure stand on a statement read; None where
    that cannot be told. Any report will do: a later one repeats a past quarter
    in its statement of equity only, the quarter's own has the line."""
    if any(part["accession"] not in statements or part.get("derived") for part in value["parts"]):
        return None
    out = []
    for part in value["parts"]:
        months = _months(part["start"], part["end"]) if part["start"] else 0
        seen = [{**part, "metric": metric, "tag": part["source_id"].split(":")[1]}]
        out.append(any(name_lines(seen, {part["accession"]: lines if months >= 11 else over(lines, months)}, tags)["stated"] for lines in statements.values()))
    return out


def quarters_on_statements(facts: dict, series_of, statements: dict[str, list[dict]], tags: dict[str, list[str]]) -> tuple[dict, dict]:
    """The quarterly series, and how much of it stands on the statements. A
    figure on none of them gives way to one that is, if there is any: a filing
    can tag a segment's sum, or the whole year, as the company's quarter. Equity
    stays: a later report restates it in the statement of equity, not read here.
    ``series_of`` builds the series from facts."""
    def stands(metric, value):
        parts = _stands(metric, value, statements, tags)
        return None if parts is None else all(parts)

    series, left, replaced = series_of(facts), facts, []
    again = series
    for _ in range(3):  # a second tag may be off the statements too
        off = {
            (part["accession"], part["source_id"].split(":")[1], part["start"], part["end"])
            for quarter in again["quarters"] for metric, value in quarter["values"].items()
            for part, on in zip(value["parts"], _stands(metric, value, statements, tags) or (), strict=False) if not on
        }
        if not off:
            break
        left = _without(left, off)
        again = series_of(left)
        others = {(quarter["start"], quarter["end"]): quarter["values"] for quarter in again["quarters"]}
        for quarter in series["quarters"]:
            for metric, value in quarter["values"].items():
                other = others.get((quarter["start"], quarter["end"]), {}).get(metric)
                if metric != "equity" and other and stands(metric, value) is False and stands(metric, other):
                    quarter["values"][metric] = other
                    replaced.append(f"{metric}:{quarter['end']}")
    # What gave way was no later version of the figure.
    series["revisions"] = [x for x in series.get("revisions", []) if f"{x['metric']}:{x['end']}" not in replaced]
    told = {f"{metric}:{quarter['end']}": stands(metric, value) for quarter in series["quarters"] for metric, value in quarter["values"].items()}
    return series, {"stated": sum(x is True for x in told.values()), "noted": [key for key, x in told.items() if x is False], "replaced": replaced}


def _without(companyfacts: dict, dropped: set[tuple]) -> dict:
    """The facts less those of these filings, tags and periods."""
    facts = {
        taxonomy: {
            tag: {**held, "units": {unit: [f for f in rows if (f.get("accn"), f.get("tag", tag), f.get("start"), f.get("end")) not in dropped] for unit, rows in held["units"].items()}}
            if held.get("units") else held
            for tag, held in group.items()
        }
        for taxonomy, group in companyfacts["facts"].items()
    }
    return {**companyfacts, "facts": facts}


def name_lines(observations: list[dict], statements: dict[str, list[dict]], tags: dict[str, list[str]]) -> dict:
    """Write on each observation the company's own name for its line; one read
    from a filing's notes gets an empty name. A figure tagged twice is on the
    statement under the other tag. Returns what was found."""
    stated, noted = 0, []
    for o in observations:
        lines = statements.get(o["accession"])
        if not lines or o.get("derived"):
            continue
        same = [line for line in lines if (line["kind"] == "balance") == (not o.get("start")) and o["end"] in line["values"] and _same(line["values"][o["end"]], o["value"])]
        line = next((x for x in same if x["tag"] == o["tag"]), None)
        line = line or next((x for x in same if o["value"] and (x["tag"] in tags.get(o["metric"], []) or (o["metric"] in LINE_NAMES and _is_named(o["metric"], x)))), None)
        o["line"] = line["label"] if line else ""
        stated += bool(line)
        if not line:
            noted.append(f"{o['metric']}:{o['end']}")
    return {"stated": stated, "noted": noted}
