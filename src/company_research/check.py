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

import ast
import json
import re
from itertools import combinations, permutations
from pathlib import Path

from .core import _INSTANT, ANALYSIS_SECTIONS, CURRENCY_NAMES, OPTIONAL_SECTIONS, fiscal_year, hundred_millions, measure_inputs, money_unit

# How far a percentage or multiple may sit from what it is checked against
# beyond its own rounding: the inputs were rounded too.
REL_TOLERANCE = 0.0005
MAX_CALCS = 8  # written calculations read of one claim
MAX_SHOWN = 6  # amounts of one sentence paired with each other

# Chinese amounts and ratios as the analysts write them, in any currency a
# research can report in.
_CURRENCY = "(?:" + "|".join(sorted(map(re.escape, set(CURRENCY_NAMES.values()) | {"元"}), key=len, reverse=True)) + ")"
_CN_NUMBER = re.compile(
    r"(?P<sign>(?<![\d%％亿万元倍])[-−负])?\s*(?P<num>\d[\d,]*(?:，\d{3}(?!\d))*(?:\.\d+)?)\s*(?P<unit>(?P<scale>万亿|亿)" + _CURRENCY + r"?|(?P<scale2>十亿|百万|千|万)?" + _CURRENCY
    # Without a currency a million may count people or tons: read only where no noun follows.
    + r"|(?P<scale3>十亿|百万)(?=\s*(?:[，。、；：,;（(）)和与及升降增减至]|$))"
    + r"|%|％|个百分点|个?基点|倍(?!数)|x|X)"
)
# "收入为 4.26、4.25、4.31 亿美元", "从 7.75 升至 8.60 倍": the unit is told once,
# after the last. Only figures with a decimal: a whole number there may be a
# year, a quarter or a rank.
_CN_LISTED = re.compile(
    r"(?<![\d.,])(?P<sign>[-−])?(?P<num>\d[\d,]*\.\d+)(?=\s*(?:[、→/~～–—-]|和|及|与|至|到|(?:再|又|并|小幅|大幅)?(?:回升|回落|上升|下降|升|降|增|减|扩大|收窄|提高|提升|增加|减少|上涨|下跌)(?:至|到))\s*[-−]?\d)")
# English amounts inside evidence paragraphs: "$94.9 billion", "12%".
_EN_NUMBER = re.compile(
    r"\(?\$?\s*(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>trillion|billion|million|%|percentage points?|percent|basis points?|bps|points?)?",
    re.IGNORECASE,
)
# "one percentage point", "two percent": a number in words, only before a percent.
_EN_WORD_RATIO = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)[ -](?:percent(?:age)?)\b", re.IGNORECASE)
_EN_WORDS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}
_EN_FALL = re.compile(r"decreas|declin|down\b|fell\b|lower|reduc|drop", re.IGNORECASE)
_EN_RISE = re.compile(r"increas|grew|grow|rose|rise|higher|\bup\b|improv|gain|expan|offset|loss|unfavorabl|outflow|used in", re.IGNORECASE)
_EN_RANGE = re.compile(
    r"(?P<first>\$?\d[\d,]*(?:\.\d+)?)(?P<to>\s*(?:-|–|—|to|and)\s*)(?P<second>\$?\d[\d,]*(?:\.\d+)?)\s*(?P<unit>trillion|billion|million|%)", re.IGNORECASE)
# "a decrease in accounts payable and other liabilities of $691 million"
_EN_FALL_OF = re.compile(r"\b(?:decrease|decline|reduction)s? in [^.;,$]{1,90} of\s*$", re.IGNORECASE)
# "decreases of $536 million in gains and losses and $339 million in underwriting
# profit": each of the list fell, up to the word that turns it.
_EN_FALL_LIST = re.compile(r"\b(?:decrease|decline|reduction)s? of (?:(?!increas|offset|higher|improv|\brose\b|\bgrew\b)[^;]){1,160}\band\s*$", re.IGNORECASE)
_EN_SHORT_UNIT = re.compile(r"((?:[$€£]|\b[A-Z]{3}\s?)\d[\d,]*(?:\.\d+)?)\s?(mn?|bn)\b")
# "despite a $144.8 million, or 6.2%, decrease in average loans": told after its size and rate.
_EN_USED = re.compile(r"\bcash (?:flows? )?used (?:in|for|by)\b(?!.*\bprovided\b)[^;]*$", re.IGNORECASE)
_EN_FALL_NEXT = re.compile(r"^(?:,? or \(?\d[\d.]*\s?%\)?)?,? (?:decrease|decline|reduction|drop)\b", re.IGNORECASE)
_EN_LESS = re.compile(r"^\s*(?:less|lower|fewer) than\b", re.IGNORECASE)
_CN_SCALE = {"万亿": 1e12, "十亿": 1e9, "亿": 1e8, "百万": 1e6, "万": 1e4, "千": 1e3, None: 1.0}
_EN_SCALE = {"trillion": 1e12, "billion": 1e9, "million": 1e6}


def _load(root: Path, name: str, default=None):
    path = root / name
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default
    except (OSError, ValueError):
        return default


# --- numbers in text --------------------------------------------------------


# "5.7% 的下滑": the fall named after its size.
_FALL_AFTER = re.compile(r"\s*的(?:同比|环比)?(?:下降|下滑|降幅|跌幅|减少|回落|收缩|萎缩)")


def text_numbers(text: str) -> list[dict]:
    """Amounts (USD), ratios (fractions) and multiples written in a claim."""
    found = []
    text = (text or "").translate(_SIMPLIFIED)
    for match in _CN_NUMBER.finditer(text):
        raw = match.group("num").replace(",", "").replace("，", "")
        try:
            value = float(raw)
        except ValueError:
            continue
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        unit = match.group("unit")
        prefix = text[max(0, match.start() - 8):match.start()].rstrip()
        negative = (bool(match.group("sign")) or bool(re.search(r"(?:下降|下滑|减少|降低|回落|亏损|收缩|萎缩|缩减|缩水|下跌|跌|降|减|(?<![至不])少)(?:约|了|达)?$", prefix))
                    or bool(_FALL_AFTER.match(text, match.end())))
        if unit in ("%", "％", "个百分点"):
            kind, scale = "ratio", 0.01
        elif unit in ("基点", "个基点"):
            kind, scale = "ratio", 0.0001
        elif unit in ("倍", "x", "X"):
            kind, scale = "multiple", 1.0
        else:
            kind, scale = "amount", _CN_SCALE[match.group("scale") or match.group("scale2") or match.group("scale3")]
        found.append(
            {
                "text": match.group(0).strip(),
                "context": re.split(r"[。；;\n]", text[:match.start()])[-1][-100:],
                "after": re.split(r"[，。；、,;（(\n]", text[match.end(): match.end() + 9])[0],
                "named": re.split(r"[，。；、,;（(\n\d]", text[match.end(): match.end() + 20])[0],
                "kind": kind,
                "value": (-value if negative else value) * scale,
                # Half a unit of the last digit written, in the value's scale.
                "precision": 0.5 * 10 ** (-decimals) * scale * (1 + 1e-6),
                "points": unit in ("个百分点", "基点", "个基点"),
                "at": match.span(),
                "scale": scale,
                "fell": negative and not match.group("sign"),
            }
        )
    return _with_listed(text, found)


_SIMPLIFIED = str.maketrans("億萬個", "亿万个")


def _listed(number: dict) -> bool:
    """Sorts the figures of a list behind those that carry their own unit."""
    return bool(number.get("listed"))


def _with_listed(text: str, found: list[dict]) -> list[dict]:
    """``found`` with the figures that take their unit from the one after them."""
    at = {n["at"][0]: n for n in found}
    starts = sorted(at)
    for match in reversed(list(_CN_LISTED.finditer(text))):
        if any(n["at"][0] <= match.start("num") < n["at"][1] for n in at.values()):
            continue
        after = next((s for s in starts if s >= match.end()), None)
        # Nothing but the word between them.
        if after is None or re.search(r"\d|[，。；,;（(]", text[match.end():after]):
            continue
        unit = at[after]
        raw = match["num"].replace(",", "")
        decimals = len(raw.split(".")[1])
        at[match.start()] = {
            **unit, "listed": True, "text": match[0], "context": re.split(r"[。；;\n]", text[:match.start()])[-1][-100:],
            "after": re.split(r"[，。；、,;（(\n]", text[match.end(): match.end() + 9])[0], "named": "",
            "value": (-1 if match["sign"] else 1) * float(raw) * unit["scale"],
            "precision": 0.5 * 10 ** (-decimals) * unit["scale"] * (1 + 1e-6), "at": match.span(),
        }
        starts = sorted(at)
    return [at[s] for s in starts]


# "2,474 家门店", "17.9 万人": how many there are of something. A small whole
# number is left alone: the writer may have counted ("3 家子公司").
_COUNT = re.compile(r"(?<![\d.,A-Za-z-])(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>亿|百万|万|千)?\s*(?:多|余)?(?:家|人|名|户|套|辆|台|架|艘|间|座|口|吨|所|桶|件|股(?![权东价息本份票市利])|例)")
MIN_COUNT = 100


def counts(text: str) -> list[dict]:
    """The numbers of things a claim gives: shops, people, cars."""
    found = []
    for match in _COUNT.finditer((text or "").translate(_SIMPLIFIED)):
        raw = match["num"].replace(",", "")
        scale = _CN_SCALE[match["scale"]]
        value = float(raw) * scale
        if value >= MIN_COUNT:
            decimals = len(raw.split(".")[1]) if "." in raw else 0
            found.append({"text": match[0], "kind": "amount", "value": value, "precision": 0.5 * 10 ** (-decimals) * scale * (1 + 1e-6)})
    return found


_PLAIN_NUMBER = re.compile(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?:\s*(thousand|million|billion|mn|bn|[km])\b)?", re.I)
_PLAIN_SCALE = {"thousand": 1e3, "k": 1e3, "million": 1e6, "mn": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9}


def plain_numbers(text: str, scale: float = 1.0) -> list[float]:
    """Every number as the filing prints it; ``scale`` is the unit of those
    with none beside them: a table says once that its shares are in thousands."""
    return [float(m[1].replace(",", "") + (m[2] or "")) * (_PLAIN_SCALE[m[3].lower()] if m[3] else scale) for m in _PLAIN_NUMBER.finditer(text or "")]


def paragraph_numbers(text: str, told: bool = False, bare: float = 0) -> list[float]:
    """Values an English evidence paragraph states, scaled to USD or fractions.
    A figure beside a word of decline ("decreased 8%", "decreasing $275
    million") is also a change of minus that much, and with ``told`` only that,
    unless a word of increase stands there too. ``bare``: the unit of a dollar
    figure with none beside it, where the filing states one for all."""
    # "USD 1 394 million": thousands parted with a space, as some foreign issuers write.
    text = re.sub(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?=[ \u00a0](?:million|billion|thousand)\b)",
                  lambda m: re.sub(r"\D", "", m[0]), text or "")

    # "$(56.0) million": the bracket is a minus, set after the currency sign.
    text = re.sub(r"\$\s?\((\d[\d,]*(?:\.\d+)?)\)(?=\s*(?:trillion|billion|million)\b)", r"$-\1", text)
    # "net debt of $23,374m": how British and European issuers write millions.
    text = _EN_SHORT_UNIT.sub(lambda m: f"{m[1]} {'billion' if m[2] == 'bn' else 'million'}", text)
    # "between $10.325 and $10.365 billion": the unit is told once, after both.
    text = _EN_RANGE.sub(lambda m: f"{m['first']} {m['unit']}{m['to']}{m['second']} {m['unit']}", text)

    def add(value: float, start: int, end: int) -> None:
        around = re.split(r"[.;]\s", text[max(0, start - 40): start])[-1] + " " + re.split(r"[.;,]", text[end: end + 16])[0]
        # "a decline in loans of $947 million and deposits of $539 million": one word for both.
        clause = re.split(r"[.;]\s", text[max(0, start - 240): start])[-1]
        last_fall, last_rise = (max((m.start() for m in p.finditer(clause)), default=-1) for p in (_EN_FALL, _EN_RISE))
        fell = value > 0 and (last_fall > last_rise and re.search(r"\band\b|,", clause[last_fall:]) or _EN_FALL.search(around) or _EN_FALL_OF.search(text[max(0, start - 120): start])
                              or _EN_FALL_LIST.search(re.split(r"[.;]\s", text[max(0, start - 200): start])[-1]) or _EN_LESS.match(text[end:]) or _EN_FALL_NEXT.match(text[end:]))
        # "cash used in operating activities was $271.9 million", "decreased its balance at the bank by $668 million"
        fell = fell or value > 0 and bool(_EN_USED.search(clause) or last_fall > last_rise and re.search(r"\bby(?: approximately| about)?\s*$", clause))
        if not (told and fell and not _EN_RISE.search(text[max(0, start - 120): end + 60])):
            values.append(value)
        if fell:
            values.append(-value)

    values = []
    # A slide says its unit once, "($M)", and sets its figures bare.
    slide = {m[1].upper()[0] for m in _SLIDE_UNIT.finditer(text)}
    if len(slide) == 1:
        scale = {"M": 1e6, "B": 1e9, "K": 1e3, "T": 1e3}[slide.pop()]
        values += [(-1 if m[1] else 1) * float(m[2].replace(",", "")) * scale for m in _SLIDE_FIGURE.finditer(text)
                   if not re.fullmatch(r"(?:19|20)\d\d", m[2])]
    for match in _EN_NUMBER.finditer(text or ""):
        unit = (match.group("unit") or "").lower()
        if not unit:
            if "$" in match[0]:  # "annual premiums of $19,000"
                amount = float(match.group("num").replace(",", "").rstrip("."))
                add(amount, match.start(), match.end())
                if bare and not re.match(r"\s*(?:per\b|a share\b)", text[match.end():]):
                    add(amount * bare, match.start(), match.end())
            continue
        try:
            value = float(match.group("num").replace(",", ""))
        except ValueError:
            continue
        if unit in _EN_SCALE:
            minus = text[max(0, match.start() - 2): match.start()] == "$-"
            add(value * _EN_SCALE[unit] * (-1 if minus else 1), match.start(), match.end())
        else:
            add(value / (1e4 if unit.startswith(("basis", "bps")) else 100), match.start(), match.end())
    # "midpoint growth rates of (3.0)%": a minus set in brackets, in prose too.
    values += [-float(m[1]) / 100 for m in re.finditer(r"\((\d{1,3}(?:\.\d+)?)\)\s?%", text)]
    # "a 2.2x net leverage ratio", "6.0 times", "4.75 to 1.00", "0.67:1"
    values += [float(m[1]) for m in _EN_MULTIPLE.finditer(text)]
    for match in _EN_WORD_RATIO.finditer(text):
        add(_EN_WORDS[match.group(1).lower()] / 100, match.start(), match.end())
    return values


# "All amounts are presented in millions of dollars, unless otherwise specified."
_ALL_AMOUNTS = re.compile(r"\ball (?:dollar )?amounts (?:are |is )?(?:\w+ )?in (millions?|thousands?) of (?:U\.?S\.? )?dollars", re.I)
# Others put it on a line of its own, "(Dollars in millions, except per share data)".
_UNIT_ALONE = re.compile(r"\W*(?:(?:U\.?S\.? )?dollars (?:are )?)?in (millions?|thousands?)\b[^.]{0,80}$", re.I)
_BARE_DOLLARS = re.compile(r"\$\s?\d[\d,]*(?:\.\d)?(?![\d,.]*\d)(?!\s*(?:million|billion|thousand|per\b|a share))", re.I)
_WORDED_DOLLARS = re.compile(r"\$\s?[\d.,]+\s*(?:million|billion|thousand)", re.I)


def _written_bare(prose: list[dict]) -> bool:
    """Whether a filing's text mostly gives its dollars with no unit word."""
    texts = [p["text"] for p in prose]
    return sum(len(_BARE_DOLLARS.findall(t)) for t in texts) > sum(len(_WORDED_DOLLARS.findall(t)) for t in texts)
_EN_MULTIPLE = re.compile(r"(?<![\w.,$])(\d{1,3}(?:\.\d+)?)\s?(?:[x×](?!\w)|(?:times|turns)\b|(?:\s?to\s|\s?:\s?)1(?:\.0+)?(?![\d.,:]*\d|\w))")
_SLIDE_UNIT = re.compile(r"\(\s*(?:US)?\$\s*(?:in\s+)?(MM?|B|K|millions?|billions?|thousands?)\s*(?:,\s*except[^()]{0,60})?\)", re.I)
_SLIDE_FIGURE = re.compile(r"(?<![\w.,/-])(\()?\$?\s?(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)(?![\w,%/-]|\.\d| (?:million|billion|bps|basis))")
_DASH = re.compile(r"[$€]?\s*[—–-]\s*%?")
_NUMERIC_CELL = re.compile(r"^[\(\-−—+$€£]*\s*[\d,]+(\.\d+)?\s*(?:[%\)]*|[x×])$")
# "$3,448", "(6.1%)", "(6.1)%", "$(95)": some filings keep the sign in the cell.
_TABLE_NUMBER = re.compile(r"[$€£]?\s*[(\-−+]?\s*[$€£]?\s*[\d,]*\d(?:\.\d+)?\s*(?:%?\)?%{0,2}|[x×])")


def printed_scale(tables: list[list[list[str]]], known: list[float]) -> float:
    """The unit a filing prints its amounts in, for tables that leave it to the
    page's head: the one its already known figures are found in. A revenue of
    9,217 million is printed 9,217 in one filing and 9,217,000 in another."""
    cells = {str(cell).strip().strip("$() ") for rows in tables for row in rows for cell in row}
    found = {scale: sum(f"{abs(v) / scale:,.0f}" in cells for v in known if abs(v) >= 1e8 and v % scale == 0 and (scale == 1e6 or v % 1e6))
             for scale in (1e6, 1e3)}
    return 1e3 if found[1e3] > found[1e6] else 1e6


def table_scale(caption: str, usual: float = 1e6) -> float:
    """The unit a filing table states for its amounts, or its filing's usual one.

    A caption may give a second unit for share counts ("In millions, except
    number of shares, which are reflected in thousands"), before or after the
    one for amounts.
    """
    found = list(_UNIT_WORD.finditer(caption))
    for match in found:
        # The words of the same clause: "(shares in thousands, dollars in millions)".
        clause = re.split(r"[(,;:]", caption[: match.start()])[-1]
        if not re.search(r"\bshares?\b", clause, re.I):
            return _UNIT_SCALE[match.group(1).lower()]
    return _UNIT_SCALE[found[0].group(1).lower()] if found else usual


_UNIT_WORD = re.compile(r"\bin (thousands|millions|billions)\b", re.I)
_UNIT_SCALE = {"thousands": 1e3, "millions": 1e6, "billions": 1e9}
_SHARES_IN = re.compile(r"\bshares?\b[^()]{0,40}?\bin (thousands|millions|billions)\b", re.I)
_SHARE_ROW = re.compile(r"\bshares (?:used|outstanding)|\bweighted.average.*\bshares\b|\bnumber of shares\b|^(?:diluted |basic )?shares\b", re.I)
_PER_SHARE_ROW = re.compile(r"\bper\b.{0,40}\b(?:shares?|units?|ads|adss)\b|/\s*share\b|\bEPS\b", re.I)
# "Average sales price per ton": what one of something costs is written in full.
_PER_UNIT_ROW = re.compile(r"\b(?:price|cost|revenue|rent|yield|margin|profit)s?\b.{0,60}?\bper\s+(?!cent\b|annum\b|year\b|quarter\b|month\b|day\b)[a-z]", re.I)
# "Adjusted net income and adjusted EPS": the row holds amounts, and prices beside them.
_BOTH_ROW = re.compile(r"\b(?:income|earnings|loss|profit)\b(?! per\b)(?!.{0,12}\bper share and\b).*\band\b.*(?:\bper\b|\bEPS\b)", re.I)
_BASIC_OR_DILUTED = re.compile(r"\b(?:basic|dilut)", re.I)


def share_scale(caption: str, scale: float) -> float:
    """The unit of a table's share counts, which its caption may state apart."""
    stated = _SHARES_IN.search(caption)
    if stated:
        return _UNIT_SCALE[stated.group(1).lower()]
    # "except share and per share data": the counts are written in full.
    return 1.0 if re.search(r"except (?:for )?(?:number of )?shares?\b", caption, re.I) else scale


# "In billions" or "Dollars in millions, except per share data": a row that
# only says the unit of what follows.
_ONLY_A_UNIT = re.compile(r"^\W*(?:(?:u\.?s\.? )?dollars |amounts |\$ )?in (?:thousands|millions|billions)\b(?:$|\W*$|\W+except\b)", re.I)


def row_scales(rows: list[list[str]], scale: float, shares: float) -> list[float]:
    """Each row's unit: per-share amounts are never scaled, share counts have
    their own unit, and "Basic"/"Diluted" rows read under the heading above.

    A table may change its unit on the way. A row that is only a unit holds
    until the next one, a heading that names one holds for its own block (and
    the headings right under it), and a row that names one beside its figures
    speaks for itself."""
    scales, heading, block, under = [], "", None, False
    for row in rows:
        label = str(row[0]).strip() if row else ""
        alone = len([c for c in row if str(c).strip()]) <= 1
        stated = _UNIT_WORD.search(label)
        unit = _UNIT_SCALE[stated.group(1).lower()] if stated else None
        bare = bool(_ONLY_A_UNIT.match(label))
        # "Weighted average shares outstanding (in thousands):", in one row or two.
        of_shares = bool(_SHARES_IN.search(label) or _SHARE_ROW.search(heading if bare else label))
        if unit and bare and not (alone and of_shares):
            scale, block, unit = unit, None, None
        elif alone and label:
            # "Gross profit per pound of copper:" heads the unit costs under it.
            block = None if of_shares else unit or (1.0 if _PER_UNIT_ROW.search(label) else block if under else None)
            shares = unit if unit and of_shares else shares
        under = alone and block is not None
        if alone and not bare:
            heading = label
        name = heading if _BASIC_OR_DILUTED.search(label) and not (_SHARE_ROW.search(label) or _PER_SHARE_ROW.search(label)) else label
        if _PER_SHARE_ROW.search(name) and not _SHARE_ROW.search(name) and not _BOTH_ROW.search(name):
            scales.append(1.0)
        elif unit and not alone:
            scales.append(unit)
        elif _PER_UNIT_ROW.search(name):
            scales.append(1.0)
        else:
            scales.append(shares if _SHARE_ROW.search(name) else block or scale)
    return scales


def table_rows(text: str) -> list[list[str]]:
    return [[c.strip() for c in line.split("|")] for line in (text or "").split("\n")]


def table_values(text: str, scale: float, shares: float) -> list[float]:
    """Every number of a table's text, each row in its own unit, and those told
    in words: a row's name ("Notes and debentures, 2.2% to 7.1% due 2072"), or
    the highlights a release sets beside its figures."""
    rows = table_rows(text)
    # "Interest Expense, Net" over every column names what a "Total" row holds.
    head = next((row[0] for row in rows[:4] if len(set(row)) == 1 and _COST_ROW.search(row[0])), "") if any(len(row) > 1 for row in rows) else ""
    values = [v for row, unit, rates in zip(rows, row_scales(rows, scale, shares), unsigned_rates(rows)) for cell, rate in zip(row, rates)
              for v in with_magnitude([f"{head} {row[0]}", *row[1:]] if head and re.match(r"\W*total\b", row[0], re.I) else row, table_numbers(cell, unit) + rate)]
    if has_price_column(rows):
        values += [v for row in rows for cell in row if not cell.endswith(("%", "%)")) for v in table_numbers(cell, 1.0)]
    return values + price_cells(rows) + [v for row in rows for cell in row if not _NUMERIC_CELL.match(cell)
                                         for v in paragraph_numbers(cell)]


# A row whose own name says money goes out or something is taken off. Results
# that may be of either sign ("Net income (loss)") are not here: their sign is
# the finding.
_OUTFLOW_ROW = re.compile(
    r"\b(?:re)?payments?\b|\bretirements?\b|\b(?:re)?purchases?\b|\bexpenditures?\b|\bused (?:in|for|by)\b|\bdividends?\b"
    r"|\bdistributions? to\b|\bacquisitions?\b|\binvestments? (?:in|of)\b|\badditions? to\b|\bless\b|\bcapital spending\b|\bsold or repaid\b", re.I)
# Any other item is told by its size only where the table prints it as a minus in every period: a cost, money
# paid for a business, a segment's unallocated items. A result, a balance, a change or a total may come out either way.
_EITHER_WAY = re.compile(r"income|loss|earnings|profit|ebitda|margin|equity|surplus|deficit|\bcash (?:provided|flow)|\bnet cash\b|change|increase|decrease"
                         r"|effect|results?\b|\breturn|adjust|payable|liabilit|receivable|inventor|assets?\b|\bloans?\b|deposits?\b|borrowing|\bdebt\b|\btotal\b|\bnet$", re.I)
_COST_ROW = re.compile(r"\b(?:costs?|expenses?|charges?|eliminations?|provisions?|tax(?:es)?|reductions? of)\b", re.I)
_RESULT_ROW = re.compile(r"\bproceeds\b|\bdeferred\b|\bgains?\b|\bbefore\b|\bincome\b(?! tax)|\bprofit\b|\bearnings\b|\bnet (?:change|decrease|increase)\b", re.I)


def with_magnitude(row: list[str], values: list[float]) -> list[float]:
    """A filing writes an outflow in parentheses; a sentence that names it
    ("capital spending of 7,992") writes the amount alone."""
    label = str(row[0])
    figures = [str(c).strip() for c in row[1:] if _NUMERIC_CELL.match(str(c).strip()) and re.search(r"\d", str(c))]
    named = _COST_ROW.search(label) or re.search(r"[A-Za-z]{3}", label) and not _EITHER_WAY.search(label.strip())
    cost = named and len(figures) > 1 and all(c.lstrip("$ ").startswith(("(", "-")) for c in figures)
    # A cash flow statement takes a gain back out of net income: "Gain on sale | (627)".
    if not re.match(r"\W*(?:net )?gains? (?:on|from)\b", label, re.I) and (
            not (cost or _OUTFLOW_ROW.search(label)) or _RESULT_ROW.search(label)):
        return values
    return values + [-v for v in values if v < 0]


# A row named for a rate may leave its percent sign out, in a table of millions
# too ("Common equity tier 1 (CET1) capital ratio | 9.8 | 9.9").
_RATIO_ROW = re.compile(r"\b(?:ratio|margin|yield|efficiency|return on|rate|percent(?:age)?)\b|\bto total\b|%", re.I)
_BARE_RATE = re.compile(r"\(?-?\d{1,3}(?:\.\d+)?\)?")
_RATE_COLUMN = re.compile(r"(?:%|\bpercent(?:age)?)\s*(?:of\s+)?(?:change|increase|inc\b|chg)|\b(?:change|increase|chg)\W*(?:%|percent)|percentchange", re.I)


def _corner(row: list[str]) -> bool:
    """Whether a heading row starts with the table's corner, not its first column."""
    return bool(re.search(r"\b(?:in )?(?:thousands|millions|billions)\b|\bexcept\b", str(row[0]), re.I)) or not str(row[0]).strip()


def unsigned_rates(rows: list[list[str]], headed: bool = False) -> list[list[list[float]]]:
    """What each cell without a unit says as a percentage, beside its amount.
    Filings print the sign on the first row of a column and leave it out below
    ("Comparable sales change | (3.8)%", "Number of transactions | (2.4)"); an
    amount written as one ("$", thousands) ends that. A column headed "Percent
    change" leaves it out all the way down (``headed``: read for a cell cited
    on its own, as a whole table holds too many of them to tell a wrong one);
    rows that lack a cell are not read so, since their columns cannot be told."""
    out, signed, changes, width = [], {}, set(), 0
    for at, row in enumerate(rows):
        heads = {c for c, cell in enumerate(row) if _RATE_COLUMN.search(str(cell)) and len(str(cell)) < 40}
        if len(row) > 1 and heads and not any(_NUMERIC_CELL.match(str(c).strip()) and not re.fullmatch(r"(19|20)\d\d", str(c).strip()) for c in row):
            # The corner above the row names names them or the unit, or is empty
            # and dropped: then the rows under it are one cell longer.
            below = max((len(under) for under in rows[at + 1: at + 40]), default=0)
            corner = 0 if _corner(row) or below == len(row) else 1
            changes, width = {c + corner for c in heads}, len(row) + corner
        named, read = bool(_RATIO_ROW.search(str(row[0]))) if row else False, []
        for c, cell in enumerate(row):
            text = str(cell).strip()
            if c and re.fullmatch(r"[—–-]\s*%", text):
                signed[c] = True
            in_points = str(row[c + 1]).strip().lower() in ("bp", "bps", "pts") if c + 1 < len(row) else False
            if c and _NUMERIC_CELL.match(text):
                if "%" in text:
                    signed[c] = True
                elif "$" in text or "," in text:
                    signed[c] = False
            value = float(text.strip("()-")) if c and (named or signed.get(c) or (headed and c in changes and len(row) == width)) and not in_points and _BARE_RATE.fullmatch(text) else None
            read.append([] if value is None or value > 200 else [(-value if text[0] in "(-" else value) / 100])
        out.append(read)
    return out


_PRICE = re.compile(r"\$?\s*\(?\$?\s*\d{1,3}(?:,\d{3})?\.\d{2}\)?")


# "Average Sales Price", "Incentives Per Home Delivered": a column of what one
# of something costs, written in full in a table of thousands.
_PRICE_COLUMN = re.compile(r"\b[Aa]verage\b.{0,30}\b[Pp]rices?\b|\b[Pp]er(?:\s+|(?=[A-Z]))(?![Cc]ent|[Ss]hare|[Aa]nnum|[Yy]ear|[Qq]uarter|[Mm]onth|[Dd]ay)[A-Za-z]")


def has_price_column(rows: list[list[str]]) -> bool:
    """Whether a heading above the figures names a price. Evidence keeps no
    column positions, so its table's amounts are read as printed too."""
    for row in rows:
        if sum(bool(_NUMERIC_CELL.match(str(c).strip())) and not re.fullmatch(r"(19|20)\d\d", str(c).strip()) for c in row):
            return False
        if any(_PRICE_COLUMN.search(str(c)) and len(str(c)) < 60 for c in row):
            return True
    return False


def price_cells(rows: list[list[str]]) -> list[float]:
    """The per-share prices of a table with a per-share column ("Average price
    paid per share"): evidence keeps no column positions, so a cell written
    like a price is read as one beside its scaled value."""
    if not any(_PER_SHARE_ROW.search(str(cell)) for row in rows for cell in row):
        return []
    return [v for row in rows for cell in row if _PRICE.fullmatch(str(cell).strip()) for v in table_numbers(str(cell), 1.0)]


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
        negative = cell.lstrip("$€£ ").startswith(("(", "-", "−"))
        raw = re.sub(r"[^\d.]", "", cell)
        try:
            value = float(raw)
        except ValueError:
            continue
        if cell.endswith("%") or cell.endswith("%)"):
            values.append((-value if negative else value) / 100)
            continue
        if cell.endswith(("x", "×")):  # "4.9x": a multiple has no unit
            values.append(value)
            continue
        if re.fullmatch(r"(19|20)\d\d", cell):  # not "2,000" or "(2000)"
            continue
        values.append((-value if negative else value) * scale)
    return values


# --- what an ID stands for --------------------------------------------------


# Measures calculated from a fiscal year's line items: a citation of any of
# that year's items may carry them.
DERIVED_KEYS = (
    "revenue_growth", "net_margin", "free_cashflow", "cash_conversion", "debt_ratio",
    "gross_profit", "gross_margin", "operating_margin", "ebitda", "debt_total", "net_debt", "roe",
    "shareholder_return", "payout_of_fcf", "sbc_ratio",
    "net_revenue", "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roa", "loss_ratio",
)


# --- short IDs and number placeholders ---------------------------------------
#
# Briefs show each table figure under a short ID that names what it is:
#   fact:revenue:FY2024           the fiscal year's reported value
#   fact:revenue:FY2025Q3         the single quarter (reported or derived)
#   fact:revenue:FY2025YTD-Q3     the year to date the 10-Q itself reports
#   calc:revenue:FY2025Q1-Q3:sum  single quarters added up by the program
#   calc:net_margin:FY2024        a measure the program calculated for the year
# A writer may cite a short ID, or write it in braces in the sentence
# ({fact:revenue:FY2025Q3}) and let the program put in the number. The program
# check turns both into the filing IDs behind them before anything else reads
# the claim, so reports, receipts and finalize only ever see filing IDs.

_PLACEHOLDER = re.compile(r"\{((?:fact|calc):[A-Za-z_]+:FY[0-9A-Za-z\-]+(?::sum)?)\}")
# Writers part a placeholder from the Chinese word after it with a space, which
# the figure itself does not need.
_FIGURE_THEN_TEXT = re.compile(_PLACEHOLDER.pattern + r"(?: +(?=[\u4e00-\u9fff]))?")
_NAMED_LOSS = re.compile(r"(?:亏损|流出|赤字)(?:为|约|达|了|额)?\s*$")
_RATIO_KEYS = {
    "revenue_growth", "net_margin", "cash_conversion", "debt_ratio", "gross_margin", "operating_margin", "roe",
    "payout_of_fcf", "sbc_ratio", "efficiency_ratio", "loan_to_deposit", "provision_ratio", "roa", "loss_ratio",
}


# The line items each calculated measure is made of (its citations).
DERIVED_INPUTS = {
    "revenue_growth": ("revenue",),
    "net_margin": ("net_income", "revenue"),
    "free_cashflow": ("operating_cashflow", "capex"),
    "cash_conversion": ("operating_cashflow", "net_income"),
    "debt_ratio": ("liabilities", "assets"),
    "gross_profit": ("gross_profit", "revenue", "cost_of_revenue"),
    "gross_margin": ("gross_profit", "revenue", "cost_of_revenue"),
    "operating_margin": ("operating_income", "revenue"),
    "ebitda": ("operating_income", "d_and_a"),
    "debt_total": ("debt", "debt_current", "short_borrowings", "other_short_borrowings"),
    "net_debt": ("debt", "debt_current", "short_borrowings", "other_short_borrowings", "cash", "short_investments"),
    "roe": ("net_income", "equity"),
    "shareholder_return": ("buybacks", "dividends"),
    "payout_of_fcf": ("buybacks", "dividends", "operating_cashflow", "capex"),
    "sbc_ratio": ("sbc", "revenue"),
    "net_revenue": ("net_interest_income", "noninterest_income"),
    "efficiency_ratio": ("noninterest_expense", "revenue"),
    "loan_to_deposit": ("loans", "deposits"),
    "provision_ratio": ("provision", "loans"),
    "roa": ("net_income", "assets"),
    "loss_ratio": ("claims", "premiums"),
}


def _fy_label(start: str | None, end: str) -> str:
    try:
        return f"FY{fiscal_year(end, start)}"
    except ValueError:
        return f"FY{end[:4]}"


def fact_aliases(observations, metrics, quarters) -> dict[str, dict]:
    """Short ID -> {"value", "sources", "metric", "ratio"} for one research.

    A short ID that would name two different values (two filings' versions
    of one period, say) is left out rather than guessed.
    """
    out: dict[str, dict] = {}
    clash: set[str] = set()

    def put(alias, value, sources, metric, ratio=False):
        if value is None or not sources:
            return
        entry = {"value": float(value), "sources": list(dict.fromkeys(sources)), "metric": metric, "ratio": ratio}
        if alias in out and out[alias]["value"] != entry["value"]:
            clash.add(alias)
        out.setdefault(alias, entry)

    starts = {}
    for o in observations or []:
        if o.get("start"):
            starts.setdefault(o["end"], o["start"])
    for o in observations or []:
        put(f"fact:{o['metric']}:{_fy_label(o.get('start') or starts.get(o['end']), o['end'])}", o["value"], [o["source_id"]], o["metric"])
    by_metric = {}
    for o in observations or []:
        by_metric.setdefault((o["end"], o["metric"]), []).append(o["source_id"])
    periods = [row["period"] for row in metrics or []]
    for index, row in enumerate(metrics or []):
        label = _fy_label(starts.get(row["period"]), row["period"])
        for key in DERIVED_KEYS:
            if row.get(key) is None:
                continue
            # A calculated measure cites the line items it is made of, not
            # every figure of its year.
            sources = [r for m in measure_inputs(key, row, DERIVED_INPUTS.get(key, (key,))) for r in by_metric.get((row["period"], m), [])]
            if key == "revenue_growth":
                earlier = periods[index - 1] if index > 0 else max(
                    (e for (e, m) in by_metric if m == "revenue" and e < row["period"]), default=None)
                if earlier:
                    sources += by_metric.get((earlier, "revenue"), [])
            put(f"calc:{key}:{label}", row[key], sources, key, key in _RATIO_KEYS)
    singles: dict[tuple[str, str], dict[int, dict]] = {}
    for quarter in quarters or []:
        label = str(quarter.get("label") or "")
        match = re.match(r"FY(\d{4}) Q(\d)$", label)
        if not match:
            continue
        year, number = match.group(1), int(match.group(2))
        for metric, value in (quarter.get("values") or {}).items():
            put(f"fact:{metric}:FY{year}Q{number}", value.get("value"), value.get("sources") or [], metric)
            singles.setdefault((metric, year), {})[number] = value
            for part in value.get("parts") or []:
                if (isinstance(part, dict) and part.get("start") and part.get("end") == quarter.get("end")
                        and part["start"] == quarter.get("fiscal_year_start") and _days(part["end"], part["start"]) > 120):
                    put(f"fact:{metric}:FY{year}YTD-Q{number}", part.get("value"), [part["source_id"]], metric)
    for (metric, year), by_number in singles.items():
        if metric in _INSTANT:  # a balance is not added up over quarters
            continue
        for last in range(2, 5):
            if all(n in by_number for n in range(1, last + 1)):
                values = [by_number[n].get("value") for n in range(1, last + 1)]
                if all(isinstance(v, (int, float)) for v in values):
                    sources = [s for n in range(1, last + 1) for s in by_number[n].get("sources") or []]
                    put(f"calc:{metric}:FY{year}Q1-Q{last}:sum", sum(values), sources, metric)
    out = {k: v for k, v in out.items() if k not in clash}
    # "fact:free_cashflow:FY2026" can only mean the calculated one.
    for alias, entry in list(out.items()):
        kind, _, rest = alias.partition(":")
        other = f"{'calc' if kind == 'fact' else 'fact'}:{rest}"
        if alias.endswith(":sum"):
            out.setdefault(alias.removesuffix(":sum"), entry)
            out.setdefault(other, entry)
        elif other not in clash:
            out.setdefault(other, entry)
    return out


def format_figure(entry, currency: str | None = None) -> str:
    """How a placeholder reads in the sentence: an amount in 亿 of the
    research's reporting currency, or a percentage."""
    value = entry["value"]
    if entry.get("ratio"):
        return f"{value * 100:.1f}%"
    return f"{hundred_millions(value)} {money_unit(currency)}"


_ROW_REF = re.compile(r"(.+):r(\d+)")


def _row_cells(refs: "References", ref: str) -> list[str]:
    """The figures of a table's row cited as a whole ("…#table-p5:r12")."""
    match = _ROW_REF.fullmatch(ref)
    rows = getattr(refs, "tables", {}).get(match[1]) if match else None
    if not rows or not 0 < int(match[2]) <= len(rows):
        return []
    return [cell for c in range(1, len(rows[int(match[2]) - 1]) + 1) if refs.exists(cell := f"{ref}c{c}")]


def expand_claims(refs: "References", claims) -> tuple[list, list[dict]]:
    """Claims with short IDs replaced by filing IDs and placeholders by their
    figures; one fix per changed claim: {"claim", "sources", "text"?, "field"?, "expanded"}."""
    out, fixes = [], []
    for index, claim in enumerate(claims or []):
        if not isinstance(claim, dict):
            out.append(claim)
            continue
        changed, expanded = dict(claim), []
        sources = [s for s in claim.get("sources") or [] if isinstance(s, str)]
        resolved = []
        for ref in sources:
            alias = refs.aliases.get(ref)
            row = _row_cells(refs, ref)
            if alias or row:
                resolved += alias["sources"] if alias else row
                expanded.append(ref)
            else:
                resolved.append(ref)
        for field in ("text", "statement", "reason", "proposed_statement"):
            text = claim.get(field)
            if not isinstance(text, str) or "{" not in text:
                continue

            def figure(match):
                alias = refs.aliases.get(match.group(1))
                if not alias:
                    return match.group(0)
                resolved.extend(alias["sources"])
                expanded.append(match.group(1))
                # "净亏损 {…}" names the minus already; a loss is told by its size.
                size = _NAMED_LOSS.search(text[:match.start()]) and alias["value"] < 0
                return format_figure({**alias, "value": -alias["value"]} if size else alias, getattr(refs, "currency", None))

            new = _FIGURE_THEN_TEXT.sub(figure, text)
            if new != text:
                changed[field] = new
        resolved = list(dict.fromkeys(resolved))
        if expanded:
            changed["sources"] = resolved
            fix = {"claim": index, "sources": resolved, "expanded": sorted(set(expanded))}
            for field in ("text", "statement", "reason", "proposed_statement"):
                if changed.get(field) != claim.get(field):
                    fix[field] = changed[field]
            fixes.append(fix)
        out.append(changed)
    return out, fixes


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
        self.currency = next((o.get("unit") for o in self.observations if o.get("unit")), "USD")
        self.period_of: dict[str, str] = {}
        self.reported_flows = {}
        self.values: dict[str, list[float]] = {}
        self.metric_of: dict[str, str] = {}
        # What each value is a figure of: (measure, period or company, value,
        # whether it is the ID's own rather than worked out from its year).
        self.facts: dict[str, list[tuple[str, str, float, bool]]] = {}
        self.kind_of: dict[str, str] = {}
        self.paragraphs: dict[str, str] = {}
        self.paragraph_dates: dict[str, str] = {}
        self.table_scale: dict[str, tuple[float, float]] = {}  # amounts, share counts
        self.prose_unit: dict[str, float] = {}  # of dollar figures told without one
        self.tables: dict[str, list] = {}
        self.aliases = fact_aliases(self.observations, self.metrics, self.quarters)

        for o in self.observations:
            self._add(o["source_id"], o["value"], o["metric"], "annual")
            self._fact(o["source_id"], o["metric"], o["end"], o["value"])
            self.kind_of[o["source_id"]] = "annual"
            self.period_of[o["source_id"]] = o["end"]
        by_period = {row["period"]: row for row in self.metrics}
        for o in self.observations:
            row = by_period.get(o["end"])
            if row:
                for key in DERIVED_KEYS:
                    if row.get(key) is not None:
                        self.values.setdefault(o["source_id"], []).append(row[key])
                        self._fact(o["source_id"], key, o["end"], row[key], own=False)
        for quarter in self.quarters:
            for metric, value in (quarter.get("values") or {}).items():
                for source in value.get("sources") or []:
                    self._add(source, value.get("value"), metric, "quarter")
                    self._fact(source, metric, f"{quarter.get('start')}/{quarter.get('end')}", value.get("value"))
                    self.kind_of.setdefault(source, "quarter")
                # A derived quarter cites year-to-date facts: each also stands
                # for its own reported value (a six-month cash flow, say).
                for part in value.get("parts") or []:
                    if isinstance(part, dict) and part.get("source_id"):
                        self._add(part["source_id"], part.get("value"), metric, "quarter")
                        self._fact(part["source_id"], metric, f"{part.get('start')}/{part.get('end')}", part.get("value"))
                        if part.get("start") and part.get("end") and part.get("value") is not None:
                            key = metric, part["start"], part["end"], part["source_id"]
                            self.reported_flows[key] = part["value"]
                        self.kind_of.setdefault(part["source_id"], "quarter")
        for row in self.valuation.get("rows") or []:
            for key in ("price", "market_cap", "pe", "ps", "fcf_yield", "shares", "ev", "ev_ebitda"):
                if row.get(key) is not None:
                    self.values.setdefault(row["id"], []).append(row[key])
                    self._fact(row["id"], key, row["id"], row[key])
            self.kind_of[row["id"]] = "valuation"
        for price in self.valuation.get("prices") or []:
            self._add(price["id"], price.get("close"), "price", "price")
            self._fact(price["id"], "price", price["id"], price.get("close"))
            self.kind_of[price["id"]] = "price"
        for company in self.peers.get("companies") or []:
            market = company.get("valuation") or {}
            named = {**(company.get("values") or {}), **{k: market.get(k) for k in ("market_cap", "pe", "ps", "fcf_yield")}}
            named = {k: v for k, v in named.items() if isinstance(v, (int, float))}
            for metric, ids in (company.get("sources") or {}).items():
                for source in ids:
                    self.values.setdefault(source, []).extend(named.values())
                    for key, value in named.items():
                        self._fact(source, key, f"peer:{company.get('cik') or company.get('ticker')}", value, own=key == metric)
                    self.kind_of.setdefault(source, "peer")
            for accession in (company.get("filings") or {}):
                self.kind_of.setdefault(accession, "filing")
        for source in self.sources:
            self.kind_of.setdefault(source["id"], "filing")
        folder = root / "evidence"
        known = [v for values in list(self.values.values()) for v in values[:1]]
        if folder.is_dir():
            for path in sorted(folder.glob("*.json")):
                if path.name in ("index.json", "ids.json"):
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                sections = data.get("sections") or {}
                usual = printed_scale([p.get("rows") or [] for name in ("table", "notetable", "presstable") for p in sections.get(name, [])], known)
                prose = [p for name, items in sections.items() if name not in ("table", "notetable", "presstable") for p in items]
                stated = {m[1].lower() for p in prose if (m := _ALL_AMOUNTS.search(p["text"]))}
                if not stated and _written_bare(prose):
                    stated = {m[1].lower() for p in prose if (m := _UNIT_ALONE.match(p["text"]))}
                if len(stated) == 1:
                    self.prose_unit.update(dict.fromkeys((p["id"] for p in prose), {"m": 1e6, "t": 1e3}[stated.pop()[0]]))
                for section, paragraphs in sections.items():
                    for p in paragraphs:
                        self.paragraphs[p["id"]] = p["text"]
                        if section in ("table", "notetable", "presstable"):
                            caption = p.get("heading", "") + " " + p["text"][:300]
                            scale = table_scale(caption, usual)
                            self.table_scale[p["id"]] = (scale, share_scale(caption, scale))
                            self.tables[p["id"]] = p.get("rows") or []
                            self._add_cells(p, data.get("report_date") or "")
                        self.paragraph_dates[p["id"]] = data.get("report_date") or ""
                        self.kind_of[p["id"]] = "paragraph:" + section

    def _add_cells(self, paragraph, report_date):
        """Each numeric cell of a table is citable on its own and carries
        only its own value, so a claim citing a cell is checked against that
        one figure (scaled as the table says, a percentage as a ratio)."""
        rows = paragraph.get("rows") or []
        prices, priced = set(price_cells(rows)), has_price_column(rows)
        rates = unsigned_rates(rows, headed=True)
        for r, (row, scale) in enumerate(zip(rows, row_scales(rows, *self.table_scale[paragraph["id"]])), 1):
            for c, cell in enumerate(row, 1):
                text = str(cell).strip()
                ref = f"{paragraph['id']}:r{r}c{c}"
                if not _NUMERIC_CELL.match(text):
                    # A dash stands for nothing, and a row's name may state a rate.
                    told = [0.0] if _DASH.fullmatch(text) else paragraph_numbers(text)
                    if told:
                        self.values.setdefault(ref, []).extend(told)
                        self.kind_of[ref] = "cell"
                        self.paragraph_dates[ref] = report_date
                    continue
                values = table_numbers(text, 1.0 if text.endswith(("%", "%)")) else scale)
                if _PRICE.fullmatch(text) and scale != 1.0:
                    values += [v for v in table_numbers(text.strip("$ "), 1.0) if v in prices]
                if priced and scale != 1.0 and "%" not in text:
                    values += table_numbers(text, 1.0)
                for v in with_magnitude(row, values + rates[r - 1][c - 1]):
                    self.values.setdefault(ref, []).append(v)
                    self._fact(ref, str(row[0]).strip().casefold(), f"{paragraph['id']}:c{c}-{len(row) - c}", v)
                self.kind_of[ref] = "cell"
                self.paragraph_dates[ref] = report_date

    def _add(self, ref, value, metric, kind):
        if isinstance(value, (int, float)):
            self.values.setdefault(ref, []).append(float(value))
        self.metric_of.setdefault(ref, metric)

    def _fact(self, ref, measure, point, value, own=True):
        if isinstance(value, (int, float)):
            self.facts.setdefault(ref, []).append((measure, point, float(value), own))

    def exists(self, ref: str) -> bool:
        return ref in self.kind_of

    def closest(self, ref: str) -> str | None:
        """The real ID nearest an unknown one: same accession and tag at the
        nearest period, the table of a cell, or the filing."""
        if ref.startswith(("fact:", "calc:")):
            return None  # a short ID the brief did not show: never guessed
        if "#" in ref:
            table = ref.rsplit(":", 1)[0]
            if table in self.tables:  # a cell that is not there: its table is
                return table
            accession = ref.split("#", 1)[0]
            return accession if self.exists(accession) else None
        parts = ref.split(":")
        if len(parts) == 3:
            _accession, tag, end = parts
            same_tag = [r for r in self.kind_of if r.count(":") == 2 and r.split(":")[1] == tag]
            if same_tag:
                return min(same_tag, key=lambda r: (abs(_days(r.split(":")[2], end)), r))
        return None

    def cited_values(self, refs: list[str], told: bool = False) -> list[float]:
        """Every distinct value the cited IDs carry, each ID's own value first.
        ``told``: a fall a paragraph tells is the minus only.

        A fact's own value leads, then the year's derived ratios and the
        numbers a paragraph states.
        """
        primary, rest = [], []
        for ref in refs:
            own = list(self.values.get(ref, []))
            if own:
                primary.append(own[0])
                rest.extend(own[1:])
            if ref in self.paragraphs:
                if self.kind_of.get(ref) in ("paragraph:table", "paragraph:notetable", "paragraph:presstable"):
                    rest.extend(table_values(self.paragraphs[ref], *self.table_scale.get(ref, (1e6, 1e6))))
                else:
                    rest.extend(paragraph_numbers(self.paragraphs[ref], told, self.prose_unit.get(ref, 0)))
        seen, values = set(), []
        for value in primary + rest:
            if isinstance(value, (int, float)) and value not in seen:
                seen.add(value)
                values.append(value)
        return values


def _calendar(point: str) -> str:
    """What a fact's point is told in: a year end, a quarter, a table's
    columns. Two points of one calendar that differ are two times; a year end
    and a table's column may be the same one."""
    return point.rsplit(":", 1)[0] if ":" in point else "quarter" if "/" in point else "year"


def _one_column(p1: str, p2: str) -> bool:
    """Whether two points are one time, or one column of a table. Evidence keeps
    no empty cells: a total row that leaves the columns of words out is shorter,
    and its figures line up with the others from the right."""
    if p1 == p2:
        return True
    a, b = _COLUMN.fullmatch(p1), _COLUMN.fullmatch(p2)
    return bool(a and b and a[1] == b[1] and (a[2] == b[2] or a[3] == b[3]))


_COLUMN = re.compile(r"(.+:c)(\d+)-(\d+)")


def table_neighbours(refs: "References", ref: str, amounts: list[dict], text: str = "") -> list[float]:
    """What one step makes of a table's figure that the text states: its
    change from the next cells of its row, and its share of the others of its
    column. The table's other pairs are nothing the text spoke of. A row the
    text names ("Kesimpta 增长 49%") also gives the rates of its change columns."""
    rows = [[f[2] for f in refs.facts.get(f"{ref}:r{r}c{c}", [])][:1] for r, row in enumerate(refs.tables[ref], 1) for c in range(1, len(row) + 1)]
    width = max((len(row) for row in refs.tables[ref]), default=0)
    grid, at = [], 0
    for row in refs.tables[ref]:
        grid.append([cell[0] if cell else None for cell in rows[at:at + len(row)]] + [None] * (width - len(row)))
        at += len(row)
    percent = any("%" in str(cell) for row in refs.tables[ref][:3] for cell in row if not _NUMERIC_CELL.match(str(cell).strip()))
    out = []
    lengths = [len(row) for row in refs.tables[ref]]
    for row, rates in zip(refs.tables[ref], unsigned_rates(refs.tables[ref], headed=True)):
        name = re.sub(r"\s*\(?\d*\)?$", "", str(row[0]).strip()) if row else ""
        if re.search(r"[A-Za-z]{2}", name) and re.search(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", text, re.I):
            out += [v for rate in rates for v in rate]
    for r, row in enumerate(grid):
        for c, value in enumerate(row):
            if not value or not matches_any(amounts, value):
                continue
            beside = [v for v in row[:c][::-1] if v][:1] + [v for v in row[c + 1:] if v][:1]
            out += [x for v in beside for x in (value / v - 1, v / value - 1, value - v, v - value)]
            for other, length in zip(grid, lengths):
                ends = length - lengths[r] + c  # the same column, counted from the right
                out += [value / other[k] for k in {c, ends} if other is not row and 0 <= k < length and other[k]]
            # A "% change" column prints its figures bare.
            if percent:
                cells = [str(cell).strip() for cell in refs.tables[ref][r]]
                out += [n / 100 for cell in cells if _BARE_PERCENT.match(cell) for n in table_numbers(cell, 1.0)]
    return out


_BARE_PERCENT = re.compile(r"^[(\-−]?\d{1,3}(?:\.\d+)?\)?$")


def matches_any(numbers: list[dict], value: float) -> bool:
    return any(abs(abs(value) - abs(n["value"])) <= n["precision"] for n in numbers)


# A gross margin is what is left of the sales after their cost: told from those
# two figures, it is one minus their ratio.
_GROSS_MARGIN = re.compile(r"毛利率|gross margin", re.I)


def worked_values(refs: "References", known: list[str], text: str) -> list[float]:
    """What one step makes of two cited values that belong together. Two belong together when they are
    one measure at two times or of two companies (its change, ratio and
    difference), or two cited figures of one time (a share, a difference; a sum
    where the sentence says it adds up). Pairs of any two cited values gave
    almost every percentage there is, so a wrong digit passed."""
    out: list[float] = []
    facts = list(dict.fromkeys(f for ref in known for f in refs.facts.get(ref, [])))
    sums, of_cost = bool(SUM_WORDS.search(text)), bool(_GROSS_MARGIN.search(text))
    for (m1, p1, a, own1), (m2, p2, b, own2) in combinations(facts, 2):
        one_measure = m1 == m2 and p1 != p2
        if not (one_measure or (own1 and own2 and (_one_column(p1, p2) or _calendar(p1) != _calendar(p2)))):
            continue
        out += [a - b, b - a]
        for x, y in ((a, b), (b, a)):
            if y:
                out.append(x / y)
                if one_measure:
                    out.append((x - y) / abs(y))
        if sums and own1 and own2:
            out.append(a + b)
        if of_cost and own1 and own2 and p1 == p2 and min(a, b) > 0:
            out.append(1 - min(a, b) / max(a, b))
    if sums:
        single = list(dict.fromkeys(value for ref in known for _m, _p, value, first in refs.facts.get(ref, [])[:1] if first))
        if len(single) <= 8:
            out += [sum(group) for size in (3, 4) for group in combinations(single, size)]
        years = {}  # "2023 至 2025 年分红合计": one measure over all the years cited of it
        for measure, point, value, own in facts:
            if own and re.fullmatch(r"\d{4}-\d\d-\d\d", point):
                years.setdefault(measure, {})[point] = value
        # As the brief shows them, too: a writer adds the rounded figures.
        out += [sum(shown) for by_year in years.values() if len(by_year) > 2
                for shown in (by_year.values(), [round(v / 1e6) * 1e6 for v in by_year.values()])]
    amounts = [n for n in text_numbers(text) if n["kind"] == "amount"]
    for ref in known:
        if ref in refs.tables:
            out += table_neighbours(refs, ref, amounts, text)
    stated = [n["value"] for n in sorted(amounts, key=_listed)][:MAX_SHOWN]
    out += [a / b for a in stated for _m, _p, b, own in facts if own and b]
    return out


# "(59.53 + 34.81) / 91.83 = 102.7%": a figure the writer worked out, as its claim's "calc" shows it.
# "33,998 - 27,044 = 6,954 千美元 ≈ 0.07 亿美元" gives the result twice.
CALC = re.compile(r"^(?P<work>[^=＝≈]+)[=＝≈](?P<result>[^=＝≈]+)$")
_CALC_PARTS = re.compile(r"[=＝≈]")
CALC_SIGNS = str.maketrans("×÷−–（）xX", "*/--()**")
_CALC_FIGURE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(%|％|个百分点|个?基点|万亿|十亿|亿|百万|万|千(?=美元|元)|billion|million|bn|mn)?\s*(?:" + _CURRENCY + r"|USD|US\$|\$|倍)?", re.I)
_CALC_SCALES = {**_CN_SCALE, **_EN_SCALE, "bn": 1e9, "mn": 1e6, "%": 0.01, "％": 0.01, "个百分点": 0.01, "基点": 0.0001, "个基点": 0.0001}


def arithmetic(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        return -arithmetic(node.operand) if isinstance(node.op, ast.USub) else arithmetic(node.operand)
    if isinstance(node, ast.BinOp):
        x, y = arithmetic(node.left), arithmetic(node.right)
        if isinstance(node.op, ast.Add):
            return x + y
        if isinstance(node.op, ast.Sub):
            return x - y
        if isinstance(node.op, ast.Mult):
            return x * y
        if isinstance(node.op, ast.Div):
            return x / y
        if isinstance(node.op, ast.Pow) and abs(y) <= 40:
            return float(x**y)
    raise ValueError("not plain arithmetic")


def calculated(values: list[float], calcs, printed: str = "") -> list[float]:
    """What a claim's written calculations come to. The program does each sum
    again; a line counts only when every figure it starts from is a cited one
    (or the result of a line before) and its own result is right. ``printed``:
    the cited text, for counts that are no amount ("6,150,104 patient visits")."""
    out: list[float] = []
    for calc in (calcs if isinstance(calcs, list) else [calcs] if calcs else [])[:MAX_CALCS]:
        left, *results = [part.strip() for part in _CALC_PARTS.split(str(calc)[:300])]
        if not results or not all(results):
            continue
        work = left.replace("US$", "").replace("$", "").translate(CALC_SIGNS)
        for scale in (1e8, 1e6, 1e9, 1e3, 1.0, 0.01, 1e4, 1e12):  # of figures written bare, one for the line
            value = _recalculated(work, scale, [*values, *out], printed)
            if value is None:
                continue
            shown = text_numbers(re.sub(r"[（()）]", "", results[-1]))
            if not shown:
                bare = re.fullmatch(r"([-−]?\d[\d,]*)(\.\d+)?", results[-1])
                if not bare:
                    break
                size = float((bare[1] + (bare[2] or "")).replace(",", "").replace("−", "-"))
                shown = [{"kind": "amount", "value": size * s, "precision": 0.5 * 10 ** -len((bare[2] or ".")[1:]) * s} for s in (scale, 1.0)]
            # One off in the last digit is a slip of rounding; the sentence is held to the program's own value.
            if any(matches({**n, "value": abs(n["value"]), "precision": 2 * n["precision"]}, [abs(value)], REL_TOLERANCE) for n in shown):
                out.append(value)
                break
    return out


def cited_line(item: dict) -> str:
    """A checked sentence's sources, and the arithmetic behind its own figures,
    for whoever restates it: "〔来源：…；算式：…〕"."""
    calc = [c for c in item.get("calc") or [] if isinstance(c, str)]
    return f"〔来源：{', '.join(item.get('sources') or [])}{'；算式：' + '，'.join(calc) if calc else ''}〕"


def _recalculated(work: str, scale: float, known: list[float], printed: str) -> float | None:
    """The left side of a calculation, its bare figures read in ``scale``; None
    when one of them is not among ``known``, or nothing was worked out."""
    cited: list[float] = []
    strange = False

    def figure(found: re.Match) -> str:
        nonlocal strange
        plain, unit = float(found[1].replace(",", "")), (found[2] or "").lower()
        size = _CALC_SCALES[unit] if unit else scale
        # A count of years or of terms, a 1 or a 100% is part of the method.
        if plain == 100 or plain <= 12 and not unit and "." not in found[1]:
            return repr(plain * (size if unit else 1))
        slack = 0.5 * 10 ** -len(found[1].partition(".")[2]) * size * (1 + 1e-6)
        if any(abs(plain * size - abs(k)) <= slack for k in known):
            cited.append(plain * size)
            return repr(plain * size)
        if not unit and plain >= 1000 and re.search(rf"(?<![\d.,]){plain:,.0f}(?![\d]|[.,]\d)", printed):
            cited.append(plain * size)
            return repr(plain * size)
        strange = True
        return "0"

    try:
        value = arithmetic(ast.parse(_CALC_FIGURE.sub(figure, work).strip(), mode="eval").body)
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError, RecursionError):
        return None
    # A cited figure with its sign turned is not a calculation.
    if strange or not cited or any(abs(abs(value) - c) <= 1e-9 * c for c in cited):
        return None
    return value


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
    rolling = bool(re.search(r"相加|滚动|(?:最近|过去|近)(?:四|4)个?季|TTM", text, re.I))
    # The fiscal year last named before the figure, unless a later calendar year
    # is ("FY2024…，截至2025年4月的上半财年"): then the quarters that ended in it.
    ends = {str(q.get("end", ""))[:4] for q in refs.quarters}
    named = [m for m in re.finditer(r"FY\s*(\d{4})|(\d{4})财年|(\d{4})\s*年", text, re.I) if not m[3] or m[3] in ends]
    fiscal = [int(m[1] or m[2]) for m in named if not m[3]]
    year = by_end = None
    if fiscal:
        last = int(named[-1][1] or named[-1][2] or named[-1][3])
        back = 1 if re.search(r"(?:上年|去年)同期", text[named[-1].end():]) else 0
        year = fiscal[-1] - back if fiscal[-1] >= last else last - back
        by_end = last - back if named[-1][3] else None
    metrics = {"营收": "revenue", "营业收入": "revenue", "收入": "revenue", "净利润": "net_income", "净利": "net_income"}
    metric_names = re.findall(r"营收|营业收入|收入|净利润|净利(?!率)", re.split(r"[,，、]", text)[-1])
    target = metrics[metric_names[-1]] if metric_names else None
    ordered = sorted(refs.quarters, key=lambda q: q.get("end", ""))
    for metric in dict.fromkeys(m for q in ordered for m in q.get("values") or {} if m not in _INSTANT):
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
            if window and ((window[-1][0] != fy and not rolling) or _days(start, window[-1][1]) != 1):
                window.clear()
            window.append((fy, end, cell["value"], start, ids))
            for size in range(2, min(len(window), 4) + 1):
                parts = window[-size:]
                if parts[0][0] != fy:  # the last four quarters, over a year's end
                    if size == 4:
                        yield {"metric": metric, "start": parts[0][3], "end": end, "unit": "USD", "operation": "sum",
                               "parts": [{"end": p[1], "value": p[2], "sources": p[4]} for p in parts],
                               "value": sum(p[2] for p in parts)}
                    continue
                if duration:
                    count = {"二": 2, "两": 2, "三": 3, "四": 4}.get(duration[1], duration[1])
                    if size != int(count) or parts[0][3] != fy:
                        continue
                if year and q.get("label") and not q["label"].startswith(f"FY{year} ") and int(end[:4]) != by_end:
                    continue
                yield {"metric": metric, "start": parts[0][3], "end": end, "unit": "USD", "operation": "sum",
                       "parts": [{"end": p[1], "value": p[2], "sources": p[4]} for p in parts],
                       "value": sum(p[2] for p in parts)}


def year_on_year_sums(refs, known: list[str]) -> list[float]:
    """How the quarters added up so far changed on the same quarters of the
    year before, where a claim cites both years' quarters."""
    cited, out = set(known), []
    sums = {alias: entry for alias, entry in (getattr(refs, "aliases", None) or {}).items() if alias.startswith("calc:") and alias.endswith(":sum") and cited.issuperset(entry["sources"])}
    for alias, entry in sums.items():
        name = re.fullmatch(r"(calc:[a-z_]+:FY)(\d{4})(.*)", alias)
        before = sums.get(f"{name[1]}{int(name[2]) - 1}{name[3]}")
        if before and before["value"] > 0:
            out.append(entry["value"] / before["value"] - 1)
    return out


_LOSS = re.compile(r"亏|负|赤字|逆差|缺口|流出|拖累")
# These turn the sign only of the figure they stand beside.
_LOSS_BESIDE = re.compile(r"占用|损失|降幅|跌幅|净现金|扣除|减去|抵减|冲减|转回|冲回")


_GAIN = re.compile(r"收益|利得|和解款|退税|得益")
_ASSET_ROSE = re.compile(r"(?:应收|存货|库存|预付|其他[^，、,；;。]{0,10}资产)[^，、,；;。]{0,16}(?:增加|净增|上升|增)(?:了|约)?\s*$")


def _cash_flow_table(refs, ref: str) -> bool:
    rows = refs.tables.get(re.sub(r":r\d+(?:c\d+)?$", "", ref)) or []
    return any(re.search(r"\boperating activities\b", str(cell), re.I) for row in rows for cell in row[:1])


def _taken_off(refs, known: list[str]) -> list[float]:
    """The minuses of cited cells whose row cannot itself be a loss: not "Gain
    (loss) on hedges", nor a result."""
    cells = [cell for ref in known for cell in ([ref] if ref not in refs.tables else
             [f"{ref}:r{r}c{c}" for r, row in enumerate(refs.tables[ref], 1) for c in range(2, len(row) + 1)])]
    return [value for cell in cells if "#" in cell for name, _p, value, _own in refs.facts.get(cell, [])
            if value < 0 and not re.search(r"\(loss|\bloss(?:es)?\b(?! recover)|\bnet (?:income|earnings)\b", re.sub(r"\(gains?\)\s*/?\s*loss(?:es)?", "", name))]


def _match_number(refs, known, number, values, worked):
    """A duration fact and a single-quarter fact can share an accession/tag/end ID."""
    context = number["context"]
    direct = matches(number, values) or matches(number, worked, REL_TOLERANCE)
    after = number.get("after") or ""
    # "被扣除的收益由 0.54 亿扩大至 1.39 亿": the word stands before the first of the row.
    clause = re.split(r"[，,]", context)[-1]
    series = re.match(r"(.*?)[从由](?=.*\d)", clause)
    # "存货占用现金 1.91 亿，上年同期为 0.73 亿": the year before is told the way of the figure it is set against.
    compared = re.match(r"(.*)\d\s*[万亿]*(?:美元|元)?\s*[，,（(][^\d，,（()）]{0,4}(?:上年|去年|上一年|20\d\d)[^，,（()）]*$", re.split(r"[；;]", context)[-1])
    beside = [part[-14:] for part in (re.split(r"[，、,]", context)[-1], series[1] if series else "", compared[1].rstrip("0123456789., ") if compared else "")]
    if not direct and (_LOSS.search(context[-40:] + after) or any(_LOSS_BESIDE.search(part) for part in (beside[0] + after, *beside[1:]))):
        # A loss or an outflow is written as a size, and filed as a minus.
        direct = matches({**number, "value": abs(number["value"])}, [abs(v) for v in values + worked])
    if not direct and _ASSET_ROSE.search(context) and any(_cash_flow_table(refs, s) for s in known):
        # Cash put into receivables or stock is a minus of the cash flow statement.
        direct = matches({**number, "value": -number["value"]}, values)
    if not direct and number["value"] > 0 and _GAIN.search(clause[-24:] + (number.get("named") or after)):
        # A measure "before one-off items" takes a gain off: a gain is named by its size.
        direct = matches({**number, "value": -number["value"]}, _taken_off(refs, known))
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


def matches(number: dict, values: list[float], slack: float = 0.0) -> bool:
    """Whether the number is one of ``values`` as rounded in the text;
    ``slack`` allows for values worked out of inputs that were rounded too."""
    target = number["value"]
    for value in values:
        tolerance = number["precision"]
        if number["kind"] != "amount":
            tolerance = max(tolerance, slack * abs(value))
        if abs(value - target) <= tolerance:
            return True
    return False


_CHANGE_WORDS = re.compile(r"增加|增长|增至|减少|提高|提升|改善|下降|回落|回升|收窄|扩大|高出|低于|多出|少于|相差|差额|相距|剩|调整|剔除|扣除|除去|不含|隐含|仅多|只多|多了|少了")
_ABOVE = re.compile(r"(?:高于|超过|超出|逾|突破|大于|站上)\s*$")
_BELOW = re.compile(r"(?:低于|不足|小于|不到|跌破)\s*$")


_RISE_BESIDE = re.compile(r"(?:增长|增加|上升|提高|提升|上涨|大增|增|升)(?:了|约|近|达)?\s*$")
_LEFT_OUT = re.compile(r"剔除|扣除|除去|不含|不计")


def _follows(number: dict, matched: list[dict], cited: list[float] = ()) -> bool:
    """Whether a figure follows from others of the same text that match their
    sources: the difference of two of them ("由 15.39 亿增至 28.08 亿，增加
    12.69 亿"), their ratio, change or share ("78 亿，占 503 亿的 15.5%"), the rest
    of a whole ("59% 和 41%"), or a round bound they all keep ("三年都高于 130%")."""
    same = [m for m in matched if m["kind"] == number["kind"]]
    target = abs(number["value"])
    if number["kind"] != "amount":
        amounts = [abs(m["value"]) for m in sorted(matched, key=_listed) if m["kind"] == "amount" and m["value"]][:MAX_SHOWN]
        slack = max(number["precision"], REL_TOLERANCE * target)
        made = [x for a, b in permutations(amounts, 2) for x in (a / b, abs(a / b - 1))]
        if number["value"] < 0:  # told as a fall: a rise of that size is not one
            made = [-x for a, b in permutations(amounts, 2) if (x := a / b - 1) < 0]
        elif _RISE_BESIDE.search(number["context"]):  # nor a fall one told as a rise
            made = [x for a, b in permutations(amounts, 2) for x in (a / b, a / b - 1) if x > 0]
        if re.search(r"占|比重|份额", number["context"]):
            made += [a / (a + b) for a, b in permutations(amounts, 2)]
        if SUM_WORDS.search(number["context"]):
            made += [(a + b) / c for a, b, c in permutations(amounts, 3)]
        if any(abs(x - target) <= slack for x in made):
            return True
        if number.get("points") and number["text"][0] in "-−+":  # "降至 88.0%（-0.5 个百分点）": of the two before it
            two = [m for m in same if m["at"][1] <= number["at"][0] and not m.get("points")][-2:]
            if len(two) == 2 and abs(two[1]["value"] - two[0]["value"] - number["value"]) <= number["precision"] + sum(m["precision"] for m in two):
                return True
        if number["kind"] == "ratio" and any(abs(1 - m["value"] - target) <= 1e-9 for m in same):
            return True
    if _CHANGE_WORDS.search(number["context"][-12:] + (number.get("after") or "")):
        for a, b in combinations(same, 2):
            if abs(abs(a["value"] - b["value"]) - target) <= number["precision"] + a["precision"] + b["precision"]:
                return True
    if number["kind"] == "amount" and _LEFT_OUT.search(number["context"][-12:]):
        # "剔除后约 34.52 亿": what a cited total leaves without a part the text states.
        if any(abs(whole - abs(m["value"]) - target) <= number["precision"] + m["precision"] for whole in cited for m in same):
            return True
    after = number.get("after") or ""
    above = _ABOVE.search(number["context"]) or after.startswith("以上")
    below = _BELOW.search(number["context"]) or after.startswith("以下")
    if "." in number["text"] or not (above or below):
        return False
    near = [abs(m["value"]) for m in same if 0.8 * target <= abs(m["value"]) <= 1.25 * target]
    return bool(near) and all(v >= target if above else v <= target for v in near)


_RISE = r"增至|增[到]|增加[至到]|增长[至到]|升[至到]|上升[至到]|提高[至到]|提升[至到]|扩大[至到]|回升[至到]|攀升[至到]|跳升[至到]|涨[至到]"
_FALL = r"降[至到]|下降[至到]|降低[至到]|减[至到]|减少[至到]|下滑[至到]|回落[至到]|收窄[至到]|缩小[至到]|跌[至到]|缩减[至到]"
# A time, as it stands between two figures of one measure: "2023财年", "2026年9月末", "三季度", "截至日".
_TIME = (r"(?:\s|约|的|在|为|到|于|FY\s*\d{4}(?:\s*Q\d)?|\d{4}\s*(?:财年|年度|年)?(?:\s*Q\d)?|\d{1,2}\s*月(?:\d{1,2}\s*日)?|第?[一二三四1-4]季度?|[上下]半年|前[一二三]季度?"
         r"|[年月季]?末|年底|截止日|截至日|同期|当前|目前|今年|去年|上年|本年|本季|上季)*")
_ONWARD = r"(?:后|，|、|,|；|;|\s|又|再|则|并|而|随后|此后|之后|进一步|继续|小幅|大幅|略|微|仅|逐年|逐步|但|已)*"
_WENT = re.compile(rf"^{_TIME}{_ONWARD}{_TIME}{_ONWARD}(?:(?P<up>{_RISE})|(?P<down>{_FALL})){_TIME}(?:了)?\s*$")
_THAN = re.compile(rf"^{_ONWARD}(?:远|明显|显著|仍|均|都|也|稍)*(?:(?P<up>高于|超过|大于|高出)|(?P<down>低于|小于|不及)){_TIME}\s*$")
# "净利率 30.03%、ROE 11.45%，均高于 2023 年的 25.96% 和 10.91%": figures compared in
# pairs, so the two that stand side by side are not each other's.
_LISTED_BEFORE = re.compile(r"\d\s*(?:[%％倍]|个百分点|[万亿]*(?:" + _CURRENCY + r")?)\s*(?:和|与|及|、|，)[^，。；;\d]{0,16}$")
_LISTED_AFTER = re.compile(r"^\s*(?:和|与|及|、)[^，。；;\d]{0,16}\d")
_FLIPS = re.compile(r"亏|负(?!债)|赤字|逆差|缺口|流出|[-−]\s*\d")
# "收入 100 亿（同比增 6.7%）", "升至98.72亿、同比增6.70%": a rate told of the figure before it.
_ASIDE = re.compile(r"[（(][^（）()]*[）)]|[，、,]?\s*(?:同比|环比)(?:大幅|小幅)?(?:增长|增加|上升|下降|下滑|减少|增|升|降|减|跌)?(?:了|约)?\s*[-+−]?\d[\d.]*\s*[%％]")


def wrong_way(text: str) -> list[tuple[dict, dict]]:
    """Pairs of figures a sentence sets against its own word: "从 100 亿降至
    106 亿", "FY2024 为 98.72 亿，FY2025 降至 110.35 亿", "119 亿，低于上年的 90
    亿". Both figures match their sources, so nothing else would tell. Read
    only where nothing but times and connectives stands between the two."""
    text = re.sub(r"(?<![\d.,A-Za-z])(?!(?:19|20)\d\d(?![\d.,]))(\d[\d,]*(?:\.\d+)?)(?=\s*(?:" + _RISE + "|" + _FALL + r"|、)[^，。；,;]{0,24}?\d[\d,]*(?:\.\d+)?\s*(万亿|亿)(" + _CURRENCY + "?))",
                  lambda m: m[1] + m[2], str(text))  # "由 533.35 增至 577.69 亿": the unit is told once
    found, numbers = [], text_numbers(text)
    for i, b in enumerate(numbers):
        a = next((x for x in reversed(numbers[:i]) if x["kind"] == b["kind"] and not _is_aside(text, x)), None)
        if a is None or min(a["value"], b["value"]) <= 0 or _FLIPS.search(text[max(0, a["at"][0] - 16): b["at"][1]]) or _is_aside(text, b):
            continue
        between = _ASIDE.sub("", text[a["at"][1]: b["at"][0]])
        went = _WENT.match(between) or _THAN.match(between)
        if not went or went.re is _THAN and (_LISTED_BEFORE.search(text[:a["at"][0]]) or _LISTED_AFTER.match(text[b["at"][1]:])):
            continue
        rose = b["value"] > a["value"] if went.re is _WENT else a["value"] > b["value"]
        # "从 1.0% 升至 1.0%" tells a move its own figures do not show.
        if a["value"] == b["value"] and went.re is _WENT or a["value"] != b["value"] and rose != bool(went["up"]):
            found.append((a, b))
    return found


def _is_aside(text: str, number: dict) -> bool:
    start = number["at"][0]
    return any(m.start() <= start < m.end() for m in _ASIDE.finditer(text))


# What tells a fall, a loss or an outflow beside a figure written by its size.
_TOLD_MINUS = re.compile(r"亏|负|赤字|逆差|缺口|流出|占用|消耗|损失|下降|下滑|减少|降|跌|回落|收缩|萎缩|缩减|收窄|拖累|转弱|少|低于|扣除|抵减|冲减|净现金|转回|冲回")


def sign_lost(refs: "References", known: list[str], number: dict) -> bool:
    """Whether a figure is one of the reported or calculated figures cited, with
    its minus gone ("自由现金流 3.56 亿" of a year that burned it) or one put
    before it. A paragraph beside it tells an outflow by its size too, so a
    look-up alone finds the size and is content."""
    facts = [value for ref in known if "#" not in ref for _m, _p, value, _own in refs.facts.get(ref, [])]
    # A figure told roughly ("5 亿") meets another's size by chance.
    if not number["value"] or number["precision"] > 0.02 * abs(number["value"]) or matches(number, facts) or not matches({**number, "value": -number["value"]}, facts):
        return False
    if number["value"] < 0:
        # A rate that fell may be the size of another that rose: its own source tells.
        return number["text"][0] in "-−" and not matches(number, refs.cited_values(known, told=True))
    before = re.split(r"[；;]", number["context"])[-1]
    return not _TOLD_MINUS.search(max(before[-24:], re.split(r"[，,]", before)[-1], key=len) + (number.get("after") or ""))


def match_text(refs, known, text, calcs=None) -> list[tuple[dict, bool, dict | None]]:
    """Each number of ``text`` with whether its sources carry it or the claim's
    own calculations lead to it, and the quarterly sum it was read as, if any."""
    values, worked = refs.cited_values(known), worked_values(refs, known, str(text)) + year_on_year_sums(refs, known)
    def reversed_fall(number: dict) -> bool:
        """A rise where the filing tells a fall of that size, and nothing cited a rise."""
        if number["value"] <= 0 or not _RISE_BESIDE.search(number["context"]) or not matches(number, values):
            return False
        falls = refs.cited_values(known, told=True)
        return not matches(number, falls) and matches({**number, "value": -number["value"]}, falls) and not matches(number, worked, REL_TOLERANCE)

    rows = [(number, *((False, None) if sign_lost(refs, known, number) or reversed_fall(number) else _match_number(refs, known, number, values, worked))) for number in text_numbers(str(text))]
    for i in range(1, len(rows)):  # "分别下降 5.6%、2.7% 和 4.4%": the word is told once
        (before, _, _), (number, ok, total) = rows[i - 1], rows[i]
        between = str(text)[before["at"][1]:number["at"][0]]
        if not ok and number["value"] > 0 and before["fell"] and before["kind"] == number["kind"] and re.fullmatch(r"\s*(?:、|和|及|与)\s*", between):
            number["fell"] = True
            rows[i] = (number, matches({**number, "value": -number["value"]}, values), total)
    held = [number for number, ok, _ in rows if ok]
    own = [abs(value) for ref in known for _m, _p, value, first in refs.facts.get(ref, []) if first]
    own += [abs(entry["value"]) for alias, entry in (getattr(refs, "aliases", None) or {}).items() if alias.endswith(":sum") and set(known).issuperset(entry["sources"])]
    out, shown = [], []
    if calcs:
        # What the program worked out from the lines cited is a figure to start from too.
        own_measures = [entry["value"] for entry in (getattr(refs, "aliases", None) or {}).values() if set(known).issuperset(entry["sources"])]
        shown = calculated(values + worked + own_measures, calcs, "\n".join(refs.paragraphs.get(s, "") for s in known))
    for number, ok, calculation in rows:
        if not ok and shown:
            rose = number["value"] > 0 and _RISE_BESIDE.search(number["context"])
            ok = matches(number, shown, REL_TOLERANCE) if rose else matches(
                {**number, "value": abs(number["value"])}, [abs(v) for v in shown], REL_TOLERANCE)
        if not ok and _follows(number, held, own):
            ok = True
            held.append(number)  # a figure worked out may lead to the next
        out.append((number, ok, calculation))
    return out


# --- coverage ---------------------------------------------------------------

COVERAGE = {
    "business": [("business_filing", "最新年报的业务描述（产品、分部、客户或地区）")],
    "trends": [
        ("revenue", "收入及其增长"),
        ("margin", "利润率（净利润与收入）"),
        ("operating_cashflow", "经营现金流"),
        ("capex", "资本开支或自由现金流"),
        ("net_interest_income", "净利息收入"),
        ("credit", "信贷损失拨备"),
        ("deposits_loans", "存款与贷款规模"),
        ("premiums", "已赚保费"),
        ("claims", "赔付"),
        ("balance", "资产负债结构"),
        ("quarters", "区间内最近几个季度"),
    ],
    "risks": [("risk_paragraphs", "申报里最重要的风险因素（至少三处不同的风险段落）")],
    "valuation": [("valuation_as_of", "截止日的估值倍数"), ("valuation_history", "区间内估值的变化")],
    "peers": [("each_peer", "每一家同业公司")],
    "changes": [("each_new_filing", "每一份新申报")],
}
# Checklist items that only one kind of company has, and the line items each needs.
KIND_ITEMS = {
    "net_interest_income": (("bank", "lender", "broker"), ("net_interest_income",)),
    "credit": (("bank", "lender"), ("provision",)),
    "deposits_loans": (("bank",), ("deposits", "loans")),
    "premiums": (("insurance",), ("premiums",)),
    "claims": (("insurance",), ("claims",)),
}
# Items a kind does not measure (operating cash flow says little about a bank).
KIND_EXEMPT = {
    "bank": ("operating_cashflow", "capex"),
    "lender": ("operating_cashflow", "capex"),
    "broker": ("capex",),
    "insurance": ("capex",),
}
RISK_PARAGRAPHS = 3
# The figures each common trends item needs (any one group suffices).
METRIC_ITEMS = {
    "revenue": (("revenue",),),
    "margin": (("net_income", "revenue"),),
    "operating_cashflow": (("operating_cashflow",),),
    "capex": (("capex",),),
    "balance": (("assets",), ("liabilities",), ("equity",)),
}


def anomaly_applies(kind: str, metric: str) -> bool:
    """Whether a year-over-year swing of ``metric`` must be explained for this
    kind of company. A bank's, lender's or broker's operating cash flow swings
    with its trading and lending book, so neither it nor free cash flow is
    an anomaly to explain; a measure the kind does not use is not either."""
    if metric in KIND_EXEMPT.get(kind, ()):
        return False
    if kind in ("bank", "lender", "broker") and metric in ("operating_cashflow", "free_cashflow", "operating_income", "capex"):
        return False
    return True


def anomaly_figure_id(refs, metric: str, period: str) -> str | None:
    """The short ID of an anomaly's figure, so the checklist can name it."""
    for alias, entry in (getattr(refs, "aliases", None) or {}).items():
        if alias.split(":")[1:2] == [metric] and alias.count(":") == 2 and any(
                refs.period_of.get(s) == period for s in entry["sources"]):
            return alias
    return None


def _kind(kind=None, financial=False):
    return kind or ("bank" if financial else "general")


def risk_needed(refs: "References") -> int:
    """Distinct risk paragraphs the risks section must cite: three, or every
    one collected when the filings hold fewer (asking for more than exists
    could only be met by dropping the item)."""
    available = sum(1 for k in refs.kind_of.values() if k == "paragraph:risk")
    return min(RISK_PARAGRAPHS, available)


def coverage_items(refs: References, section: str, *, new_filings=(), financial=False, kind=None) -> list[dict]:
    """The checklist of one section, each item applicable or not, with the
    reason when it is not. Applicability is decided from everything collected,
    the same rule the final check uses."""
    kind = _kind(kind, financial)
    metrics = set(refs.metric_of.values())
    years = sorted({o["end"] for o in getattr(refs, "observations", None) or []})[-2:]
    current = {o["metric"] for o in getattr(refs, "observations", None) or [] if o["end"] in years} | {m for q in refs.quarters for m in q.get("values") or {}}
    items = []
    for key, label in COVERAGE.get(section, []):
        applicable, reason = True, None
        if key == "quarters":
            applicable = bool(refs.quarters)
            reason = None if applicable else "研究区间内没有季度数据"
        elif key in KIND_EXEMPT.get(kind, ()):
            applicable, reason = False, "该行业不适用"
        elif key in METRIC_ITEMS:
            # Asked for only when the filings carry the figures: a company
            # that never tags capex cannot be asked to cite it.
            # And still does: a line last reported years ago has nothing to follow.
            applicable = any(all(m in metrics for m in group) for group in METRIC_ITEMS[key])
            reason = None if applicable else "公司没有披露对应的结构化数据"
            if applicable and years and not any(all(m in current for m in group) for group in METRIC_ITEMS[key]):
                applicable, reason = False, "公司近两年没有再披露对应的数据"
        elif key in KIND_ITEMS:
            kinds, needs = KIND_ITEMS[key]
            if kind not in kinds:
                continue
            applicable = all(m in metrics for m in needs)
            reason = None if applicable else "公司没有披露对应的结构化数据"
        elif key in ("valuation_as_of", "valuation_history"):
            rows = refs.valuation.get("rows") or []
            applicable = bool(rows) if key == "valuation_as_of" else len(rows) > 1
            reason = None if applicable else "没有可用的估值时点"
        elif key == "each_peer":
            applicable = any(not c.get("primary") and not c.get("missing") for c in refs.peers.get("companies") or [])
            reason = None if applicable else "没有取到同业数据"
        elif key == "each_new_filing":
            applicable = bool(new_filings)
            reason = None if applicable else "没有新申报"
        elif key == "business_filing":
            applicable = any(k == "paragraph:business" for k in refs.kind_of.values())
            reason = None if applicable else "没有采集到年报业务段落"
        elif key == "risk_paragraphs":
            needed = risk_needed(refs)
            applicable = needed > 0
            reason = None if applicable else "没有采集到风险段落"
            if applicable and needed < RISK_PARAGRAPHS:
                label = f"申报里的风险因素（采集到的 {needed} 处风险段落都要写到）"
        item = {"key": key, "label": label, "applicable": applicable}
        if reason and not applicable:
            item["reason"] = reason
        items.append(item)
    if section == "trends":
        for anomaly in refs.anomalies:
            label = METRIC_NAMES.get(anomaly["metric"], anomaly["metric"])
            if not anomaly_applies(kind, anomaly["metric"]):
                continue
            figure = anomaly_figure_id(refs, anomaly["metric"], anomaly["period"])
            items.append(
                {
                    "key": f"anomaly:{anomaly['metric']}:{anomaly['period']}",
                    "label": f"解释{label}在 {anomaly['period']} 财年的异常变动（{anomaly['change']:+.0%}）：既要引用这个数字"
                             + (f"（{figure}）" if figure else "") + "，也要引用当期申报里说明原因的段落",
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
    if key in KIND_ITEMS:
        return all(m in metrics for m in KIND_ITEMS[key][1])
    if key == "balance":
        return bool(metrics & {"assets", "liabilities", "equity", "deposits", "loans"})
    if key == "quarters":
        return "quarter" in kinds
    if key == "business_filing":
        return kinds.count("paragraph:business") >= 1
    if key == "risk_paragraphs":
        return len({r for r in cited if refs.kind_of.get(r) == "paragraph:risk"}) >= max(1, risk_needed(refs))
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


_UP = r"升至|升到|增至|增加至|增加到|增长至|增长到|上升至|上升到|提高至|提高到|提升至|提升到|回升至|回升到|涨至|涨到|扩大至|扩大到|攀升至"
_DOWN = r"降至|降到|减至|减少至|减少到|下降至|下降到|降低至|降低到|回落至|回落到|下滑至|下滑到|跌至|跌到|收窄至|收窄到|缩小至"
_AMOUNT = r"(?P<{0}>[-−]?\d[\d,]*(?:\.\d+)?)\s*(?P<{0}u>%|倍|万亿|亿|个百分点|万)"
_MOVE = re.compile(
    r"(?:从|由)(?P<head>[^，。；、（）()]{0,24}?(?:的|为)?\s*)" + _AMOUNT.format("a") + r"(?P<mid>[^，。；、（）()\d]{0,10})(?P<verb>" + _UP + "|" + _DOWN
    + r")(?P<gap>\s*(?:(?:FY\s*)?20\d\d\s*(?:财年末|财年|年末|年底|年)?\s*(?:的|为)?\s*|[^，。；、（）()\d]{0,8}))" + _AMOUNT.format("b"))
_THEN = re.compile(
    r"^[^，。；（）()\d]{0,4}[，；]\s*(?:此后|随后|之后|而后|又|再|并)(?P<mid>[^，。；、（）()\d]{0,6})(?P<verb>" + _UP + "|" + _DOWN
    + r")(?P<gap>\s*(?:(?:FY\s*)?20\d\d\s*(?:财年末|财年|年末|年底|年)?\s*(?:的|为)?\s*|[^，。；、（）()\d]{0,8}))" + _AMOUNT.format("b"))
# Of a loss, a gap or a negative figure "扩大" and "增至" may go either way.
_SIGNED = re.compile(r"亏|负|赤字|逆差|缺口|净流出|[-−]\s*\d")


def direction_issues(text: str) -> list[str]:
    """Changes told the wrong way round: "从 2.80% 升至 1.68%". Only the plain
    pattern with both figures in the same unit is read."""
    found = []
    text = str(text)
    for match in _MOVE.finditer(text):
        if _SIGNED.search(text[max(0, match.start() - 24): match.end()]):
            continue
        before, unit, rest = match["a"], match["au"], text[match.end():]
        while match and match["bu"] == unit:
            a, b = (float(x.replace(",", "").replace("−", "-")) for x in (before, match["b"]))
            if a != b and (re.fullmatch(_UP, match["verb"]) is not None) != (b > a):
                found.append(f"{before}{unit}{match['verb']}{match['b']}{unit}")
            # "……，此后回落至 5.55 倍": the same measure goes on.
            before, match = match["b"], _THEN.match(rest)
            rest = rest[match.end():] if match else ""
    return found


_YOY = re.compile(
    r"(?P<amount>\d[\d,]*(?:\.\d+)?\s*(?:万亿|亿)" + _CURRENCY + r"?)[\s，,、（(]*同比(?:大幅|小幅|仅|约|再)?"
    r"(?P<verb>增长|增加|上升|提高|增|升|下降|下滑|减少|降低|回落|收缩|下跌|降|减|跌)(?:了|约|近)*\s*(?P<pct>\d+(?:\.\d+)?)\s*[%％]")
_FALLS = re.compile(r"下|减|降|回落|收缩|跌")


def yoy_issues(refs, text: str, sources) -> list[str]:
    """A year-on-year rate told right after a reported figure, worked out again
    from that figure and the one of a year earlier. Two rows of a release (net
    income in all, and the shareholders' part) each hold a true number, and a
    rate of one beside the amount of the other passes any look-up."""
    found = []
    for match in _YOY.finditer(str(text)):
        amount = text_numbers(match["amount"])[0]
        told = float(match["pct"]) / 100 * (-1 if _FALLS.search(match["verb"]) else 1)
        slack = 0.5 * 10 ** -len(match["pct"].partition(".")[2]) / 100 + 0.0015
        rates = []
        for alias, entry in refs.aliases.items():
            name = re.fullmatch(r"(fact:[a-z_]+:FY)(\d{4})(.*)", alias)
            before = refs.aliases.get(f"{name[1]}{int(name[2]) - 1}{name[3]}") if name else None
            if before and before["value"] > 0 and matches(amount, [entry["value"]]) and set(entry["sources"]) & set(sources):
                rates.append(entry["value"] / before["value"] - 1)
        if rates and all(abs(rate - told) > slack for rate in rates):
            found.append(f"{match[0]}；按申报值算是 {rates[0] * 100:+.1f}%")
    return found


def check_claims(refs, section, claims):
    issues = []
    for index, claim in enumerate(claims or []):
        if not isinstance(claim, dict):
            issues.append({"claim": index, "problem": "格式不对", "fix": "按格式重写"})
            continue
        for field, text in _fields(claim):
            for issue in _check_text(refs, index, text, claim.get("sources") or [], claim.get("calc")):
                issues.append({**issue, "field": field})
            for wrong in direction_issues(text):
                issues.append({"claim": index, "field": field, "problem": f"变化方向与数字不符：“{wrong}”",
                               "fix": "按前后两个数字的大小改写升降，或改正数字和期间"})
            for wrong in yoy_issues(refs, text, claim.get("sources") or []):
                issues.append({"claim": index, "field": field, "problem": f"同比与这个数字不是同一口径：“{wrong}”",
                               "fix": "改用这个数字自己的同比，或改写成那个同比对应的金额和口径"})
        # The evidence against a disputed conclusion is printed too.
        if isinstance(counter := claim.get("counter"), dict):
            issues += [{**issue, "field": "counter"} for issue in _check_text(refs, index, counter.get("text") or "", counter.get("sources") or [])]
    return issues


_CELL_REF = re.compile(r"((.+):r\d+c)(\d+)")


def _counted_a_missing_name(refs: References, claim: dict, sources: list[str]) -> dict | None:
    """A total row often has no name, and evidence keeps no empty cell: its
    figures start in column 1. A writer who counted the empty name is one too
    far to the right; moved only when the whole claim then passes."""
    replaced = {}
    for s in sources:
        m = _CELL_REF.fullmatch(s)
        row = refs.tables.get(m[2]) if m else None
        r = int(m[1][len(m[2]) + 2:-1]) if m else 0
        if row and 0 < r <= len(row) and int(m[3]) > 1 and _NUMERIC_CELL.match(str(row[r - 1][0]).strip()):
            replaced[s] = f"{m[1]}{int(m[3]) - 1}"
    repaired = list(dict.fromkeys(replaced.get(s, s) for s in sources))
    if not replaced or not any(_check_text(refs, 0, text, sources, claim.get("calc")) for _field, text in _fields(claim)) or any(
            _check_text(refs, 0, text, repaired, claim.get("calc")) for _field, text in _fields(claim)):
        return None
    return {"sources": repaired, "replaced": replaced}


def _counted_without_names(refs: References, claim: dict, sources: list[str]) -> dict | None:
    """A citation of column 1, the row's name, shows a writer who counted the
    figures only: the cells it cites in that table move one to the right, and
    only when the whole claim then passes. A cell that exists is otherwise
    never swapped: a figure of another period stays an error."""
    cells = {s: m for s in sources if (m := _CELL_REF.fullmatch(s))}
    tables = {m[2] for s, m in cells.items() if m[3] == "1" and not refs.exists(s)}
    replaced = {s: f"{m[1]}{int(m[3]) + 1}" for s, m in cells.items() if m[2] in tables}
    repaired = list(dict.fromkeys(replaced.get(s, s) for s in sources))
    if not replaced or any(_check_text(refs, 0, text, repaired, claim.get("calc")) for _field, text in _fields(claim)):
        return None
    return {"sources": repaired, "replaced": replaced}


def _holds_words(refs: References, cell: re.Match) -> bool:
    rows, r, c = refs.tables.get(cell[2]) or [], int(cell[1][len(cell[2]) + 2:-1]), int(cell[3])
    return 0 < r <= len(rows) and 1 < c <= len(rows[r - 1])


def repair_citations(refs: References, claims) -> list[dict]:
    """Citations the program can correct on its own, without the writer.

    A fact ID that does not exist (``accession:tag:end``) is swapped for the
    real ID of the same tag at the nearest period, and only when, with every
    such swap made, each field of the claim passes the number and citation
    check. Paragraph IDs are never guessed. One entry per repaired claim:
    ``{"claim", "sources", "replaced": {old: new}}``. Cells
    counted without the row's name are put right the same way.
    """
    fixes = []
    for index, claim in enumerate(claims or []):
        if not isinstance(claim, dict) or not isinstance(claim.get("sources"), list):
            continue
        sources = [s for s in claim["sources"] if isinstance(s, str)]
        moved = _counted_without_names(refs, claim, sources) or _counted_a_missing_name(refs, claim, sources)
        if moved:
            fixes.append({"claim": index, **moved})
            continue
        # A cell of words ("2031") is no figure to cite: its table is.
        words = {s: m[2] for s in sources if not refs.exists(s) and (m := _CELL_REF.fullmatch(s)) and _holds_words(refs, m)}
        if words and not any(_check_text(refs, index, text, list(dict.fromkeys(words.get(s, s) for s in sources)), claim.get("calc")) for _field, text in _fields(claim)):
            fixes.append({"claim": index, "sources": list(dict.fromkeys(words.get(s, s) for s in sources)), "replaced": words})
            continue
        unknown = [s for s in sources if not refs.exists(s)]
        if not unknown or any(s.count(":") != 2 for s in unknown):
            continue
        replaced = {s: refs.closest(s) for s in unknown}
        if not all(replaced.values()):
            continue
        repaired = list(dict.fromkeys(replaced.get(s, s) for s in sources))
        fixed = {**claim, "sources": repaired}
        if any(_check_text(refs, index, text, repaired, claim.get("calc")) for _field, text in _fields(fixed)):
            continue
        fixes.append({"claim": index, "sources": repaired, "replaced": replaced})
    return fixes


def last_digit(refs: References, text: str, sources: list[str], calcs=None) -> str:
    """The text with a percentage whose last digit is off put right: 43.66%
    written as 43.6%, or 14.45% worked out of rounded amounts as 14.3%. Only
    where the filings' own figures cited give the exact value, and nothing
    cited prints the figure as it was written."""
    facts = [s for s in sources if "#" not in s]
    slipped = [n for n in text_numbers(text) if n["kind"] == "ratio" and n["precision"] < 0.0006 and not (_ABOVE.search(n["context"]) or _BELOW.search(n["context"]))]
    if not facts or not slipped:
        return text
    exact = [abs(v) for v in worked_values(refs, facts, text) + year_on_year_sums(refs, facts) + [e["value"] for e in refs.aliases.values() if set(facts).issuperset(e["sources"])]]
    known = exact + [abs(v) for v in refs.cited_values(sources) + worked_values(refs, sources, text) + year_on_year_sums(refs, sources)]
    for number in sorted(slipped, key=lambda n: n["at"][0], reverse=True):
        size = {**number, "value": abs(number["value"])}
        if matches(size, known):
            continue
        start, end = number["at"]
        written = re.search(r"\d+\.(\d+)", text[start:end])
        shown = any(written and written[0] in str(calc) for calc in calcs or [])
        near = {f"{v / number['scale']:.{len(written[1])}f}" for v in exact if abs(v - size["value"]) <= (4 if shown else 2.2) * number["precision"]} if written else set()
        if len(near) == 1:
            text = text[:start] + text[start:end].replace(written[0], near.pop()) + text[end:]
    return text


def check_and_repair(refs: References, section, claims) -> tuple[list[dict], list[dict], list]:
    """(issues, fixes, claims): the check of the claims after the program's own
    repairs: short IDs and placeholders first, then citations of the wrong period."""
    claims, expansions = expand_claims(refs, claims)
    repairs = repair_citations(refs, claims)
    if repairs:
        claims = list(claims)
        for fix in repairs:
            claims[fix["claim"]] = {**claims[fix["claim"]], "sources": fix["sources"]}
    fixes = {f["claim"]: dict(f) for f in expansions}
    for fix in repairs:
        fixes[fix["claim"]] = {**fixes.get(fix["claim"], {}), **fix}
    for index, claim in enumerate(claims):
        field = next((f for f in ("text", "statement") if isinstance(claim, dict) and isinstance(claim.get(f), str)), None)
        sources = [s for s in claim.get("sources") or [] if isinstance(s, str)] if field else []
        if field and (right := last_digit(refs, claim[field], sources, claim.get("calc"))) != claim[field]:
            claims = [*claims[:index], {**claim, field: right}, *claims[index + 1:]]
            fixes[index] = {"claim": index, "sources": sources, **fixes.get(index, {}), field: right}
    issues = check_claims(refs, section, claims)
    for index, claim in enumerate(claims):
        for _field, text in _fields(claim) if isinstance(claim, dict) else ():
            left = _PLACEHOLDER.findall(text) + re.findall(r"\{[a-z]+:[^}]*\}", text)
            if left:
                issues.append({"claim": index, "problem": f"占位符 {left[0]} 不在简报的短 ID 里", "fix": "改用简报表格里的短 ID 或直接写数字"})
                break
    return issues, [fixes[k] for k in sorted(fixes)], claims


def _only_place(refs: References, cited: list[str], numbers: list[dict]) -> str | None:
    """The one paragraph or table of the filings a claim cites that carries
    every figure its citations do not: a pointer for the writer, who still has
    to see that it says the same thing. Never applied by the program."""
    filings = {s.split("#")[0] for s in cited if "#" in s}
    if not numbers or not filings:
        return None
    places = [p for p in refs.paragraphs if p.split("#")[0] in filings and all(matches(n, refs.cited_values([p])) for n in numbers)]
    return places[0] if len(places) == 1 else None


def _printed(refs: References, ref: str) -> str:
    """The words of a cited paragraph or table, or of the row a cited cell stands in."""
    if ref in refs.paragraphs:
        return refs.paragraphs[ref]
    match = re.fullmatch(r"(.+):r(\d+)(?:c\d+)?", ref)
    rows = refs.tables.get(match[1]) if match else None
    return " | ".join(map(str, rows[int(match[2]) - 1])) if rows and 0 < int(match[2]) <= len(rows) else ""


def _check_text(refs: References, index, text, sources, calcs=None):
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
    values = refs.cited_values(known)
    numeric = any(refs.values.get(s) for s in known)
    issues += [{"claim": index, "problem": f"方向写反：从「{a['text']}」到「{b['text']}」与句中的升降相反", "fix": "核对两个数字的先后和升降，改正其一"}
               for a, b in wrong_way(str(text))]
    checked = match_text(refs, known, text, calcs)
    things = counts(str(text))
    if things:
        printed = "\n".join(_printed(refs, s) for s in known)
        told, shown = [abs(v) for v in values], []
        for scale in (1.0, 1e3, 1e6):
            as_printed = plain_numbers(printed, scale)
            told += as_printed
            shown += calculated(as_printed, calcs) if calcs else []
        issues += [{"claim": index, "problem": f"数量「{n['text']}」在所引用的来源里找不到", "fix": "改引写有这个数量的段落，或改正数字；是算出来的，就在 \"calc\" 里写出算式"}
                   for n in things if not matches(n, told + shown)]
    whole = "若是表里的变动率，引它所在的单元格；若是由表里的两个数算出来的，改引那两个单元格。" if any(s in refs.tables for s in known) else ""
    where = _only_place(refs, sources, [number for number, matched, _ in checked if not matched])
    for number, matched, _ in checked:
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
        if not matched:
            if matches({**number, "value": -number["value"]}, values):
                issues.append(
                    {
                        "claim": index,
                        "problem": f"数字「{number['text']}」与所引用的数值对不上，正负号相反",
                        "fix": "来源里这个数的正负号与句子相反（括号表示减项）：写明它是支出、亏损、减项还是下降，或核对方向",
                    }
                )
                continue
            issues.append(
                {
                    "claim": index,
                    "problem": f"数字「{number['text']}」与所引用的数值对不上",
                    "fix": f"{where} 里有这个数字：核对它说的是同一件事，是就改引它，不是就改正数字" if where else "按简报表格里的数值改正，或改引真正给出这个数字的来源；是由引用的数算出来的，就在 \"calc\" 里写出算式。" + whole,
                }
            )
    return issues


def coverage(refs: References, section: str, claims: list, *, new_filings=(), financial=False, kind=None) -> dict:
    cited = {s for c in claims or [] if isinstance(c, dict) for s in c.get("sources") or [] if isinstance(s, str)}
    result = {"items": [], "missing": []}
    for item in coverage_items(refs, section, new_filings=new_filings, financial=financial, kind=kind):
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
    from .core import research_industry

    kind = research_industry(root)
    report = {"sections": {}, "judgments": {}, "numbers": {"checked": 0, "matched": 0}}
    for section in ANALYSIS_SECTIONS + OPTIONAL_SECTIONS:
        draft = ({"claims": draft_payload.get("analysis", {}).get(section)} if draft_payload is not None else _load(root, f"analysis/{section}.json"))
        if not isinstance(draft, dict) or not isinstance(draft.get("claims"), list):
            continue
        issues, fixes, claims = check_and_repair(refs, section, draft["claims"])
        cover = coverage(refs, section, claims, new_filings=new_filings, kind=kind)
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
            for _number, matched, calculation in match_text(refs, known, text, claim.get("calc")):
                report["numbers"]["checked"] += 1
                if matched:
                    report["numbers"]["matched"] += 1
                if calculation:
                    report.setdefault("calculations", []).append({**calculation, "field": field})
