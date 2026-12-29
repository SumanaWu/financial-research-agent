"""Turn saved SEC filing documents into small, citable paragraph files.

The analysis agents read these paragraphs instead of whole filings, and cite
them by ID (``<accession>#<section>-p<n>``). Extraction is deterministic and
works only on the raw documents already saved by ``collect``.
"""

import html
import json
import re
from html.parser import HTMLParser
from collections import Counter
from pathlib import Path

from .adjustments import build as build_adjustments
from .adjustments import is_candidate
from .check import is_citable

# Sections worth reading for business, trend and risk analysis, plus the
# financial statements and their notes (10-K Item 8, 10-Q Part I Item 1:
# segment and revenue breakdowns, debt, contingencies). A 10-Q's Part II
# Item 1 (legal proceedings) is shorter than Part I's, so the longest-span
# rule below picks the statements.
SECTIONS_10K = {"1": "business", "1A": "risk", "7": "mdna", "8": "notes"}
SECTIONS_10Q = {"2": "mdna", "1A": "risk", "1": "notes"}
# A 20-F: Item 3 (key information, holding the risk factors), Item 4 (the
# company), Item 5 (operating and financial review) and the statements, which
# sit under Item 18 or, as F-pages, after Item 19 (some head them "Item 8.
# Financial Statements" again there): the longest of them.
SECTIONS_20F = {"3": "risk", "4": "business", "5": "mdna", "8": "notes", "18": "notes", "19": "notes"}
MIN_PARAGRAPH = 40
MAX_PARAGRAPH = 2000
MAX_PARAGRAPHS = 400
# An earnings release is short; its tables and boilerplate past this add nothing.
MAX_PRESS_PARAGRAPHS = 60

_BLOCK_TAGS = {
    "p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "section", "article", "ul", "ol", "td", "th", "title",
}
_SKIP_TAGS = {"script", "style", "head", "ix:header"}
# "Items 1. and 2. Business and Properties" is read as its first item.
_ITEM_RE = re.compile(r"^\s*(?:item[\s\u00a0]*|items[\s\u00a0]+)(\d{1,2}[a-c]?)(?!\s+(?:of|in|on|to|for|above|below|under|is|was)\b)\s*(?:[\.\:\-–—]|\s|$)", re.IGNORECASE)


_VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr"}


MAX_TABLES = 60
# Tables of the notes are kept apart ("notetable"), so the IDs of the
# sections' own tables ("table") stay what they were before notes were read.
MAX_NOTE_TABLES = 80
MAX_PRESS_TABLES = 20
MAX_TABLE_CHARS = 4000
_SPACED = re.compile(r"^[\(\-−—$€£]*\s*\d{1,3}(?:[ \u00a0\u202f'’]\d{3})+(?:\.\d+)?\s*[%\)]*$")
_NUMERIC_CELL = re.compile(r"^[\(\-−—$€]*\s*[\d,]+(\.\d+)?\s*[%\)]*$")


# A page laid out as print gives every line its own block and its place on the page.
_LINE_TOP = re.compile(r"(?:^|;)top:([\d.]+)(pt|px)")
_LINE_HEIGHT = re.compile(r"(?:^|;)line-height:([\d.]+)(pt|px)")
_FONT_SIZE = re.compile(r"(?:^|;)font-size:([\d.]+)(pt|px)")
_PAGE_BREAK = re.compile(r"(?:^|;)(?:page-)?break-(before|after):(?:always|page)")
_NEW_PARAGRAPH = re.compile(r"[•●▪◦‣■–—]|\(?\d{1,2}[.)]\s")


def _line_place(style: str) -> tuple[float, float] | None:
    top = _LINE_TOP.search(style)
    height = _LINE_HEIGHT.search(style) or _FONT_SIZE.search(style)
    return (float(top[1]), float(height[1])) if top and height and top[2] == height[2] else None


class _TextBlocks(HTMLParser):
    """Text blocks, as before, plus the data tables seen along the way.

    Tables are read in a side channel so the block stream (and with it every
    paragraph ID) stays exactly what it was before tables were kept.
    """

    def __init__(self, page_text=False):
        super().__init__(convert_charrefs=True)
        self._page_text = page_text
        self.blocks = []
        self.tables = []
        self._buffer = []
        self._stack = []  # (tag, starts_skip, ends_page)
        self._skip = 0
        self._tables = []  # open tables: {"at", "rows", "spans", "cell"}
        self._line = None  # place of the line being read: (top, line height)
        self._above = None  # place of the line that ended the last block
        self.breaks = []  # the block each new page starts at

    def _table_start(self, tag, attrs=()):
        if tag == "table":
            self._tables.append({"at": len(self.blocks), "rows": [], "spans": [], "cell": None})
        elif self._tables:
            table = self._tables[-1]
            if tag == "tr" or (tag in ("td", "th") and not table["rows"]):
                table["rows"].append([])
                table["spans"].append([])
            if tag in ("td", "th"):
                table["cell"] = []
                # Where the cell stands: its first column and the one after it.
                given = dict(attrs)
                wide = str(given.get("colspan") or "1").strip()
                width = int(wide) if wide.isdigit() and 0 < int(wide) < 200 else 1
                # A hidden cell takes no place, and its text is not kept either.
                if "display:none" not in (given.get("style") or "").replace(" ", "").lower():
                    start = table["spans"][-1][-1][1] if table["spans"][-1] else 0
                    table["spans"][-1].append((start, start + width))

    def _table_end(self, tag):
        if not self._tables:
            return
        table = self._tables[-1]
        if tag in ("td", "th") and table["cell"] is not None:
            text = re.sub(r"\s+", " ", "".join(table["cell"])).strip()
            table["rows"][-1].append(text)
            table["cell"] = None
        elif tag == "table":
            self._tables.pop()
            rows, spans = _clean_cells(table["rows"], table["spans"])
            if _is_data_table(rows):
                self.tables.append({"at": table["at"], "rows": rows, "spans": spans})

    def _flush(self):
        if self._page_text and len(raw := "".join(self._buffer)) > MAX_PARAGRAPH and raw.count("\n") > 10:
            self.blocks.extend(_from_lines(raw))
            self._buffer = []
            return
        text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
        if text:
            if self._continues(text):
                self.blocks[-1] += text if self.blocks[-1].endswith("-") else " " + text
            else:
                self.blocks.append(text)
            self._above = self._line
        self._buffer = []

    def _continues(self, text) -> bool:
        """Whether this line goes on with the paragraph above it: one line
        lower on the page, where a new paragraph stands further off."""
        if not (self._line and self._above and self.blocks) or self._tables:
            return False
        (top, height), (above, _) = self._line, self._above
        if top == above:  # words of another typeface in the same line; a table's figures stand apart
            return not _NUMERIC_CELL.match(text) and not _NUMERIC_CELL.match(self.blocks[-1])
        if not 0 < top - above <= 1.35 * height or _NEW_PARAGRAPH.match(text):
            return False
        return not _ITEM_RE.match(text) and not _ITEM_RE.match(self.blocks[-1])

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        # The space between two words of a placed line may be a box of its own.
        inline = tag == "div" and self._line is not None and "display:inline" in style
        if tag in _BLOCK_TAGS and not inline:
            self._flush()
        if not self._skip:
            self._table_start(tag, attrs)
        turn = _PAGE_BREAK.search(style)
        if turn and (turn[1] == "before" or tag in _VOID_TAGS):
            self._turn_page()
        if tag in _VOID_TAGS:
            return
        if tag in _BLOCK_TAGS and not inline:
            self._line = _line_place(style)
        # iXBRL hidden header blocks hold machine data, not prose.
        skip = tag in _SKIP_TAGS or "display:none" in style
        self._stack.append(("inline" if inline else tag, skip, bool(turn and turn[1] == "after")))
        if skip:
            self._skip += 1

    def handle_startendtag(self, tag, attrs):
        if tag.lower() in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "div" and self._stack and self._stack[-1][0] == "inline":
            self._stack.pop()
            return
        if tag in _BLOCK_TAGS:
            self._flush()
        if not self._skip:
            self._table_end(tag)
        if not any(open_tag == tag for open_tag, _, _ in self._stack):
            return
        while self._stack:
            open_tag, skip, turns = self._stack.pop()
            if skip:
                self._skip -= 1
            if turns:
                self._turn_page()
            if open_tag == tag:
                break

    def _turn_page(self):
        self._flush()
        if self.breaks[-1:] != [len(self.blocks)]:
            self.breaks.append(len(self.blocks))
        self._above = None  # a line's place counts from the top of its page

    def handle_data(self, data):
        if not self._skip:
            self._buffer.append(data)
            if self._tables and self._tables[-1]["cell"] is not None:
                self._tables[-1]["cell"].append(data)

    def close(self):
        super().close()
        self._flush()


def _figures(line: str) -> bool:
    return sum(c.isdigit() for c in line) > len(line) * 0.25


def _from_lines(page: str) -> list[str]:
    """The paragraphs of a page filed as a picture with its text beneath, one
    printed line to a line: a line goes on with the one above it unless that
    one was short, or either is a row of figures."""
    lines = [line for raw in page.splitlines() if (line := re.sub(r"\s+", " ", raw).strip())]
    if not lines:
        return []
    width = sorted(map(len, lines))[int(0.8 * (len(lines) - 1))]
    blocks, above = [], ""
    for line in lines:
        # A full line that ends a sentence may stand over a title.
        ended = above.endswith((".", "!", "?", ":")) and (len(above) < 0.9 * width or len(line) < 0.6 * width and line[:1].isupper())
        if above and len(above) >= 0.6 * width and not ended and not _figures(above) and not _figures(line) and not _NEW_PARAGRAPH.match(line):
            blocks[-1] += " " + line
        else:
            blocks.append(line)
        above = line
    return blocks


def _clean_rows(rows):
    """Rows without empty cells, with "$", "%" and ")" folded into their numbers."""
    return _clean_cells(rows, [[(0, 0)] * len(row) for row in rows])[0]


def _clean_cells(rows, spans):
    """``_clean_rows`` with the place each kept cell had in its table."""
    cleaned, places = [], []
    for row, places_of in zip(rows, spans):
        cells = []
        for cell, place in zip(row, places_of):
            if not cell:
                continue
            if _SPACED.match(cell):  # "18 046": some foreign issuers part thousands with a space
                cell = re.sub(r"(?<=\d)[ \u00a0\u202f'’](?=\d{3})", ",", cell)
            if cell in ("%", ")", "%)", ")%") and cells:
                cells[-1] = (cells[-1][0] + cell, cells[-1][1])
            elif cells and cells[-1][0] in ("$", "(", "($", "$("):
                # The number's own place, not its sign's, is the column's.
                cells[-1] = (cells[-1][0].replace("$", "") + cell, place)
            else:
                cells.append((cell, place))
        cells = [c for c in cells if c[0] not in ("$", "(")]
        if cells:
            cleaned.append([c for c, _ in cells])
            places.append([p for _, p in cells])
    return cleaned, places


def _is_data_table(rows) -> bool:
    """A table of figures: three or more rows of two or more cells, a fair share numeric."""
    full = [r for r in rows if len(r) >= 2]
    if len(full) < 3:
        return False
    cells = [c for r in full for c in r]
    if any(_ITEM_RE.match(c) for c in cells):
        return False  # a layout table holding the item headings
    numeric = sum(1 for c in cells if _NUMERIC_CELL.match(c))
    return numeric >= 0.3 * len(cells)


def parse_document(document: bytes) -> tuple[list[str], list[dict]]:
    """Text blocks and data tables (each with the block index it starts at)."""
    return parse_pages(document)[:2]


def parse_pages(document: bytes, page_text: bool = False) -> tuple[list[str], list[dict], list[int]]:
    """``parse_document`` with the block each printed page starts at.
    ``page_text``: an exhibit may be pictures of pages with their text beneath."""
    raw = document.decode("utf-8", errors="replace")
    if "<" not in raw[:5000]:
        return text_blocks(document), [], []
    parser = _TextBlocks(page_text)
    parser.feed(raw)
    parser.close()
    return parser.blocks, parser.tables, parser.breaks


def table_text(rows) -> str:
    """One line per row, cells joined by " | ", cut to the table budget."""
    text = "\n".join(" | ".join(r) for r in rows)
    return text[:MAX_TABLE_CHARS]


def text_blocks(document: bytes) -> list[str]:
    raw = document.decode("utf-8", errors="replace")
    if "<" not in raw[:5000]:
        # Plain-text submissions: paragraphs are separated by blank lines.
        return [
            re.sub(r"\s+", " ", html.unescape(part)).strip()
            for part in re.split(r"\n\s*\n", raw)
            if part.strip()
        ]
    parser = _TextBlocks()
    parser.feed(raw)
    parser.close()
    return parser.blocks


def _headings(blocks):
    found = []
    for index, block in enumerate(blocks):
        if len(block) > 200:
            continue
        match = _ITEM_RE.match(block)
        # "Item 17 ☐ Item 18 ☒" is a box to tick on the cover.
        if match and not _TICK_BOX.search(" ".join(blocks[index:index + 2])[:210]):
            found.append((index, match.group(1).upper()))
    return found


_TICK_BOX = re.compile(r"[☐☑☒□■¨þ]")


def _contents_row(blocks: list[str], at: int) -> bool:
    """Whether a title stands in a list of contents: short lines and page numbers follow it."""
    after = blocks[at + 1:at + 7]
    return all(len(b) < 160 for b in after) and sum(bool(re.fullmatch(r"[\d,\s–-]{1,12}", b)) for b in after) >= 2


# Section titles of reports without 10-K items (a 40-F's annual information
# form, MD&A and statements), English, as US and Canadian filers write them.
_TITLES = (
    ("business", re.compile(r"^(description of (the )?business|general development of (the )?business)\b|^(our business( structure)?|business overview)\W*$", re.I)),
    ("risk", re.compile(r"^(risk factors|business risks|risks and uncertainties)\b", re.I)),
    ("mdna", re.compile(r"^(management.s discussion and analysis\b|(operating and )?financial review( and prospects)?$)", re.I)),
    ("notes", re.compile(r"^notes to (the )?(audited )?consolidated financial statements\b", re.I)),
)
TITLED_SECTIONS = {name: name for name, _ in _TITLES}


_CROSS_REFERENCE = re.compile(r"\bcross[\s-]?reference\b", re.I)


def _titled_headings(blocks):
    # A table that tells which pages answer which item names every section.
    table = max((i for i, b in enumerate(blocks[:1500]) if len(b) <= 120 and _CROSS_REFERENCE.search(b)), default=-1)
    # It ends where text begins: a row may be long, two close together are paragraphs.
    long = [i for i in range(max(table, 0), len(blocks)) if len(blocks[i]) > 400]
    first = next((i for i, after in zip(long, long[1:]) if after - i <= 6), len(blocks)) if table >= 0 else 0
    found = []
    for index, block in enumerate(blocks):
        if index < first or len(block) > 120:
            continue
        for name, pattern in _TITLES:
            if pattern.match(block.strip()) and not _contents_row(blocks, index):
                found.append((index, name))
                break
    # "Our business" over and over is the heading of each segment, not of the section.
    segments = [i for i, _ in found if re.match(r"our business", blocks[i], re.I)]
    if len(segments) > 2:
        found = [f for f in found if f[0] not in segments]
    # The title repeated at the top of every page does not start the section again.
    repeated = Counter(blocks[i].lower() for i, _ in found)
    return [f for before, f in zip([(None, None), *found], found)
            if f[1] != before[1] or repeated[blocks[f[0]].lower()] < 3 or blocks[f[0]].lower() != blocks[before[0]].lower()]


# An item may only say "see the pages that follow Item 15": its text stands
# there, under its title.
STUB_CHARS = 4000
_MDNA_TITLE = re.compile(r"^\W*(?:management.s discussion and analysis|financial review)\b", re.I)
_STATEMENT_TITLE = re.compile(
    r"^\W*(?:notes to (?:the )?|(?:un)?audited |condensed |interim )*consolidated (?:balance sheets?|statements? of|financial statements|income statements?)\b(?!.*\b(?:analysis|review|highlights)\b)", re.I)
_NOTES_TITLE = re.compile(r"^\W*notes to (?:the )?(?:(?:un)?audited |condensed |consolidated )*financial statements\b", re.I)
_AUDITOR_TITLE = re.compile(r"^\W*report of independent registered\b", re.I)


def _placed_after(name: str, blocks: list[str], items: list[int], tables: list[dict], stub: list[str]) -> tuple | None:
    """(size, body, start, end) of the longest stretch under the title of
    ``name`` ("mdna" or "notes"), up to the next item. ``stub`` is what the
    item itself says: a contents page that lists the parts of the discussion
    leads to it when no title of its own does."""
    short = [(i, b) for i, b in enumerate(blocks) if len(b) <= 160]
    figures = {t["at"] for t in tables}
    # A list of the statements names them too, with no figures under them.
    statements = [i for i, b in short if _STATEMENT_TITLE.match(b) and any(at in figures for at in range(i + 1, i + 13))]
    if name == "mdna":
        parts = {_plain(b) for b in stub if 10 < len(b) <= 160} - {""}
        starts = [[i for i, b in short if _MDNA_TITLE.match(b) and not _contents_row(blocks, i)], [i for i, b in short if _plain(b) in parts]]
        stops = sorted({*items, *(i for i, b in short if _AUDITOR_TITLE.match(b)), *(i for i in statements if re.search("balance sheet", blocks[i], re.I))})
    else:
        starts, stops = [statements, [i for i, b in short if _NOTES_TITLE.match(b)]], items
    for tried in starts:
        best = None
        for start in tried:
            end = next((i for i in stops if i > start), len(blocks))
            size = sum(len(b) for b in blocks[start + 1 : end])
            if best is None or size > best[0]:
                best = (size, blocks[start + 1 : end], start, end)
        if best and best[0] > STUB_CHARS:
            return best
    return None


def _plain(title: str) -> str:
    return re.sub(r"\(.*?\)|\W", "", title).lower()


# An item may also only say where its text stands: "“Financial Review” on pages
# 50 to 64 of the Annual Report included as exhibit 15.1", "Risk factors (50-61)".
_PAGE = r"((?:F-)?\d{1,3})(?:\s*(?:-|–|—|to|through)\s*((?:F-)?\d{1,3}))?"
# A bare number in brackets names a page after words only: "(45)" in a table is a loss.
_PAGE_REF = re.compile(rf"(?<=[a-z’”)\"] )\(\s*{_PAGE}\s*\)|\bpages?\s+{_PAGE}", re.I)
_REFERRED = re.compile(r"\bincorporated\b[^.]{0,80}\bby reference\b", re.I)
_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z0-9“\"])")
# "exhibit 15.1 to the Form 20-F dated ..." is another year's filing.
_EXHIBIT = re.compile(r"\bexhibits?\s+\(?(13|15|99)(\.\d{1,2})?\b(?!\s+to (?:the|our|its)\b)", re.I)
_EARLIER = re.compile(r"\bexhibits?\s+[\d.]+\s+to (?:the|our|its)\b", re.I)
_FOOTER_NUMBER = re.compile(r"^(F-)?(\d{1,3})\b(?!\s*[%.,/]|\s+\w+ \d{4})|(?:^|\s|\|)(F-)?(\d{1,3})$")


def _sentences(body: list[str]) -> list[str]:
    return _SENTENCE.split(" ".join(body))


def _own_size(body: list[str]) -> int:
    """How much a stretch says itself, its pointers to other pages left out."""
    text = " ".join(body)
    if not (_REFERRED.search(text) or re.search(r"annual report", text, re.I)):
        return len(text)
    return sum(len(s) for s in _SENTENCE.split(text) if not (_PAGE_REF.search(s) or _REFERRED.search(s)))


def numbered_pages(blocks: list[str], breaks: list[int]) -> list[dict[str, tuple[int, int]]]:
    """What the pages of a document call themselves: {"50": (first block, last
    block + 1)}, one map for each run of numbers (front matter and an annual
    report bound with it both count from 1). A number belongs to a run when it
    keeps step with the pages around it."""
    edges = [0, *breaks, len(blocks)]
    pages = [(a, b) for a, b in zip(edges, edges[1:]) if b > a]
    steps: dict[tuple[str, int], dict[int, tuple[int, int]]] = {}
    for at, (start, end) in enumerate(pages):
        for block in {*blocks[start:min(start + 12, end)], *blocks[max(start, end - 12):end]}:
            if len(block) > 200:
                continue
            for match in _FOOTER_NUMBER.finditer(block.strip("\u200b ")):
                prefix, number = (match[1] or match[3] or "").upper(), int(match[2] or match[4])
                steps.setdefault((prefix, at - number), {})[number] = (at, number)
    runs = []
    for (prefix, step), numbers in steps.items():
        if len(numbers) < 5:
            continue
        # A page whose own number was not read keeps its place in the run.
        runs.append({f"{prefix}{n}": pages[n + step] for n in range(min(numbers), max(numbers) + 1) if 0 <= n + step < len(pages)})
    return sorted(runs, key=len, reverse=True)


def _pointers(name: str, body: list[str]) -> list[tuple[list[str], str, str]]:
    """(titles, first page, last page) of what an item refers to for ``name``."""
    out = []
    for sentence in _sentences(body):
        if _EARLIER.search(sentence):
            continue
        done = 0
        for match in _PAGE_REF.finditer(sentence):
            before, done = sentence[done:match.start()], match.end()
            first, last = match[1] or match[3], match[2] or match[4]
            quoted = re.findall(r"[“\"]([^”\"]{4,200})[”\"]", before)
            titles = [re.split(r"\s*[—–]\s*", q.strip(" ,—–"))[-1] for q in quoted] or [
                part for part in re.split(r"[:;()]|,\s*(?=[A-Z])|\bReport\b", before) if len(_plain(part)) >= 6][-1:]
            wide = " ".join(titles)
            noted = bool(re.search(r"\bNotes?\s+\d", before))
            if not titles or noted and name != "notes" or name == "risk" and "risk" not in wide.lower() or name == "mdna" and re.search("risk factors", wide, re.I):
                continue
            last = last or first
            out.append((titles, first, last if last[:1] == first[:1] or last[0].isdigit() and first[0].isdigit() else first))
    return out


def _on_pages(name: str, body: list[str], blocks: list[str], breaks: list[int], but: list[tuple[int, int]] = ()) -> list[tuple[int, int]]:
    """The stretches of ``blocks`` an item's page references lead to. A page is
    taken only when a title the reference names stands on it, and never the
    page the reference itself is on (``but``). Less than half of the pages
    found is not the section."""
    runs, spans, taken, named = numbered_pages(blocks, breaks), [], set(), set()
    for titles, first, last in _pointers(name, body):
        low, high = (int(re.sub(r"\D", "", n)) for n in (first, last))
        pages = range(low, max(low, min(high, low + 150)) + 1)
        named.update((first[:1] in "Ff", n) for n in pages)
        for run in runs:
            if first not in run:
                continue
            start, end = run[first]
            if any(a < end and start < z for a, z in but):
                continue
            page = _plain(" ".join(blocks[start:end]).replace("(", " ").replace(")", " "))
            if not any(len(_plain(title)) >= 6 and _plain(title) in page for title in titles):
                continue
            prefix = "F-" if first.upper().startswith("F-") else ""
            for number in pages:
                span = run.get(f"{prefix}{number}")
                if span and span not in taken:
                    taken.add(span)
                    spans.append(span)
            break
    return spans if 2 * len(taken) >= len(named) else []


def _statements_start(item: str, blocks: list[str], start: int, end: int, tables: list[dict]) -> int | None:
    """Where the statements begin under a 20-F's Item 19, past its list of
    exhibits, or under an "Item 8. Financial Statements" that repeats Item 18.
    None: there are none under it."""
    if item == "8":
        return start if re.search(r"financial statements", blocks[start], re.I) else None
    figures = {t["at"] for t in tables}
    for at in range(start + 1, end):
        if len(blocks[at]) <= 160 and (_STATEMENT_TITLE.match(blocks[at]) and any(n in figures for n in range(at + 1, at + 13)) or _AUDITOR_TITLE.match(blocks[at])):
            return at
    return None


def _elsewhere(name: str, body: list[str], but: list[tuple[int, int]], own: tuple, exhibit: tuple | None) -> tuple | None:
    """(stretches, blocks, tables, mark) an item's references lead to; the
    mark says which document its paragraphs are from."""
    if exhibit:
        blocks, tables, breaks = exhibit
        spans = _on_pages(name, body, blocks, breaks)
        # Pictures of pages have no headings to go by: their numbers or nothing.
        if not spans and name in ("mdna", "notes") and (tables or not breaks) and (after := _placed_after(name, blocks, [], tables, [])):
            spans = [(after[2] + 1, after[3])]
        if spans:
            return spans, blocks, tables, {"from": "exhibit"}
    if _EXHIBIT.search(" ".join(body)):
        return None
    blocks, tables, breaks = own
    spans = _on_pages(name, body, blocks, breaks, but)
    return (spans, blocks, tables, {"from": "pages"}) if spans else None


_UNIT_NOTE = re.compile(r"\([^()]*\bin (?:thousands|millions|billions)\b[^()]*\)", re.I)


def _with_unit(caption: str, blocks: list[str], at: int) -> str:
    """The caption, with the unit the lines above the table give when it has
    none: "The following table reconciles ... (in billions):" is too long to
    be a caption itself."""
    if _UNIT_NOTE.search(caption):
        return caption
    note = next((m[0] for b in reversed(blocks[max(0, at - 3): at]) if (m := _UNIT_NOTE.search(b))), "")
    return f"{caption} {note}".strip()


def _context(blocks, at) -> str:
    return " / ".join(b for b in blocks[max(0, at - 3): at] if len(b) < 300)


def _placed(table, blocks) -> dict:
    """What only the reader of reconciliations needs (dropped before the
    evidence file is written): each cell's column, the words above the table."""
    return {"spans": (table.get("spans") or [])[:80], "context": _context(blocks, table["at"])}


def split_sections(blocks: list[str], form: str, tables: list[dict] | None = None, breaks: list[int] | None = None,
                   exhibit: tuple[list[str], list[dict], list[int]] | None = None) -> dict[str, list[dict]]:
    """Pick, for each wanted item, the occurrence followed by the most prose.

    A table of contents lists every item heading with nothing between them, so
    the longest span after a heading is the real section. Data tables inside a
    chosen section go to a "table" section, each noting the section it is in.
    An item that only refers to pages (of this document, or of the annual
    report filed as its ``exhibit``) is read there; one that cannot be found is
    left out rather than given as the section.
    """
    if form.startswith("8-K"):
        sections = press_paragraphs(blocks)
        # The release's tables (its non-GAAP reconciliations among them).
        # Past the first ones only the reconciliations are kept: they often
        # stand last, and the earlier tables' IDs stay what they were.
        press_tables = [
            {"heading": _with_unit(next((b for b in reversed(blocks[max(0, t["at"] - 3): t["at"]]) if len(b) < 200), ""), blocks, t["at"]),
             "text": table_text(t["rows"]), "rows": t["rows"][:80], "within": "press", **_placed(t, blocks)}
            for n, t in enumerate(tables or [])
            if n < MAX_PRESS_TABLES or n < MAX_PRESS_TABLES * 4 and is_candidate(t, _context(blocks, t["at"]))
        ]
        if press_tables:
            sections["presstable"] = press_tables
        return sections
    wanted = SECTIONS_10Q if form.startswith("10-Q") else SECTIONS_20F if form.startswith("20-F") else SECTIONS_10K
    headings = _headings(blocks)
    if form.startswith("40-F") or not any(item in wanted for _, item in headings):
        # A 40-F's items are not a 10-K's, and some reports have no items at
        # all: read the sections by their titles instead.
        wanted = TITLED_SECTIONS
        headings = _titled_headings(blocks)
    best = {}
    # What the short occurrences of an annual report's item say, and where.
    said: dict[str, tuple[list[str], list[tuple[int, int]]]] = {}
    annual = form.startswith(("10-K", "20-F")) and wanted is not TITLED_SECTIONS
    for position, (start, item) in enumerate(headings):
        if item not in wanted:
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(blocks)
        if wanted is SECTIONS_20F and item in ("8", "19"):
            start = _statements_start(item, blocks, start, end, tables or [])
            if start is None:
                continue
        body = blocks[start + 1 : end]
        size = sum(len(b) for b in body)
        if size > best.get(item, (0, []))[0]:
            best[item] = (size, body, start, end)
        if annual and size < 4 * STUB_CHARS and _own_size(body) < size:
            text, at = said.setdefault(wanted[item], ([], []))
            text.extend(body)
            at.append((start, end))
    found = {name: place for name, (body, at) in said.items() if (place := _elsewhere(name, body, at, (blocks, tables or [], breaks or []), exhibit))}
    for item, name in wanted.items():
        if wanted is not TITLED_SECTIONS and name in ("mdna", "notes") and name not in found and best.get(item, (0,))[0] < STUB_CHARS:
            after = _placed_after(name, blocks, [i for i, _ in headings], tables or [], best.get(item, (0, []))[1])
            if after:
                best[item] = after
    # Two items read into one section (a 20-F's 18 and 19): the longer one.
    by_name = {}
    for item, value in best.items():
        name = wanted[item]
        if name not in by_name or value[0] > best[by_name[name]][0]:
            by_name[name] = item
    best = {item: value for item, value in best.items() if by_name[wanted[item]] == item}
    # Read where the item points when it says little itself; an item that only
    # points, to where nothing was found, is not the section.
    for name in list(by_name):
        item = by_name[name]
        spans, there = found[name][:2] if name in found else ([], [])
        # A 20-F's last item runs on into whatever is bound after it: the pages
        # Item 18 names are the statements.
        if spans and item == "19" or sum(len(b) for start, end in spans for b in there[start:end]) > 2 * _own_size(best[item][1]):
            del best[item]
            continue
        found.pop(name, None)
        size = sum(len(b) for b in best[item][1])
        if annual and _own_size(best[item][1]) < min(STUB_CHARS, size / 2):
            del best[item]
    sections = {}
    kept_tables, note_tables = [], []
    places = [(wanted[item], start, end, blocks, tables or [], {}) for item, (_size, _body, start, end) in sorted(best.items(), key=lambda kv: kv[1][2])]
    # A page's own first table stands at its first block.
    places += [(name, start - 1, end - 1, there, theirs, mark) for name, (spans, there, theirs, mark) in found.items() for start, end in spans]
    for name, start, end, text, theirs, mark in places:
        notes = name == "notes"
        into = note_tables if notes else kept_tables
        for table in theirs:
            if start < table["at"] <= end and len(into) < (MAX_NOTE_TABLES if notes else MAX_TABLES):
                # The caption: the nearest short block before the table.
                caption = next(
                    (b for b in reversed(text[max(start + 1, table["at"] - 3) : table["at"]]) if len(b) < 200),
                    "",
                )
                into.append(
                    {"heading": _with_unit(caption, text, table["at"]), "text": table_text(table["rows"]), "rows": table["rows"][:80], "within": name, **mark, **_placed(table, text)}
                )
    bodies = [(wanted[item], body, {}) for item, (_size, body, _start, _end) in best.items()]
    bodies += [(name, [b for start, end in spans for b in there[start:end]], mark) for name, (spans, there, _theirs, mark) in found.items()]
    for name, body, mark in bodies:
        paragraphs = []
        heading = ""
        for block in body:
            if len(block) < MIN_PARAGRAPH:
                heading = block
                continue
            # Pages read by number hold tables laid out as text, their columns
            # lost: rows of figures are left out, the names of rows are no prose.
            if mark and sum(c.isdigit() for c in block) > len(block) * 0.25:
                continue
            if mark and len(block) < 120 and not re.search(r"[.:;!?”)]$", block):
                heading = block
                continue
            paragraphs.append({"heading": heading, "text": block[:MAX_PARAGRAPH], **mark})
            if len(paragraphs) >= MAX_PARAGRAPHS:
                break
        if paragraphs:
            sections[name] = paragraphs
    if kept_tables:
        sections["table"] = kept_tables
    if note_tables:
        sections["notetable"] = note_tables
    return sections


TABLE_SECTIONS = ("table", "notetable", "presstable")


def cell_ids(paragraph: dict) -> list[str]:
    """Citable cells of one table paragraph: ``<table id>:r<row>c<col>``,
    1-based over the rows and cells as the brief shows them. The ones the check
    reads a figure in: a sentence it passed must not be dropped at the sealing."""
    out = []
    for r, row in enumerate(paragraph.get("rows") or [], 1):
        for c, cell in enumerate(row, 1):
            if is_citable(str(cell).strip()):
                out.append(f"{paragraph['id']}:r{r}c{c}")
    return out


def press_paragraphs(blocks: list[str]) -> dict[str, list[dict]]:
    """An earnings release (8-K Exhibit 99.1): its prose paragraphs, in order."""
    paragraphs, heading = [], ""
    for block in blocks:
        if len(block) < MIN_PARAGRAPH:
            heading = block
            continue
        # Number-heavy rows are table cells, already covered by the XBRL facts.
        digits = sum(c.isdigit() for c in block)
        if digits > len(block) * 0.25:
            continue
        paragraphs.append({"heading": heading, "text": block[:MAX_PARAGRAPH]})
        if len(paragraphs) >= MAX_PRESS_PARAGRAPHS:
            break
    return {"press": paragraphs} if paragraphs else {}


# Full-text evidence comes from the latest filings only: a long research range
# would otherwise hand the analysts dozens of filings to read. Older filings
# still back the financial values and stay citable by accession number.
MAX_EVIDENCE_FILINGS = {"10-K": 3, "10-Q": 6, "8-K": 4, "20-F": 3, "40-F": 3}


def evidence_sources(sources: list[dict]) -> list[dict]:
    """The filings cut into evidence paragraphs: the newest of each form."""
    kept, counts = [], {}
    for source in sorted(sources, key=lambda s: s.get("reportDate") or "", reverse=True):
        form = (source.get("form") or "").split("/")[0]
        limit = MAX_EVIDENCE_FILINGS.get(form)
        if limit is None or counts.get(form, 0) >= limit:
            continue
        counts[form] = counts.get(form, 0) + 1
        kept.append(source)
    return kept


def unread_sections(form: str, sections: dict[str, list[dict]]) -> list[str]:
    """The sections every report of this form has that came out empty or as a
    stub: what the analysis can then not explain, and the reader is told."""
    if not form.startswith(("10-K", "10-Q", "20-F")):
        return []
    # A smaller company may leave its risk factors out; a 20-F may not.
    wanted = ("mdna", "notes") if form.startswith("10-Q") else ("risk", "business", "mdna", "notes") if form.startswith("20-F") else ("business", "mdna", "notes")
    return [name for name in wanted if _own_size([p["text"] for p in sections.get(name, [])]) < STUB_CHARS]


def exhibit_needed(document: bytes, form: str) -> str | None:
    """The exhibit ("13", "15.1") an annual report says holds its own text, when
    a section it should have is not to be found without it."""
    if not form.startswith(("10-K", "20-F")) or not re.search(rb"annual(?:\s|&nbsp;|&#160;)+report", document, re.I):
        return None
    blocks, tables, breaks = parse_pages(document)
    if not {"mdna", "notes"} & set(unread_sections(form, split_sections(blocks, form, tables, breaks))):
        return None
    referring = [b for b in blocks if _REFERRED.search(b) or _PAGE_REF.search(b)]
    named = [m[1] + (m[2] or "") for b in referring for m in _EXHIBIT.finditer(b) if m[1] != "99"]
    if named:
        return max(named, key=named.count)
    # "... in the Annual Report": a 10-K files the one sent to shareholders as its exhibit 13.
    return "13" if form.startswith("10-K") and any(re.search(r"annual report", b, re.I) for b in referring) else None


def build_evidence(root: Path) -> dict:
    """Write evidence/<accession>.json and evidence/index.json from raw filings."""
    sources = evidence_sources(json.loads((root / "sources.json").read_text()))
    out = root / "evidence"
    out.mkdir(exist_ok=True)
    unread: list[str] = []
    index, tabled = [], []
    for source in sources:
        path = root / "raw" / (source["id"] + ".html")
        if not path.is_file():
            continue
        form = source.get("form", "")
        blocks, tables, breaks = parse_pages(path.read_bytes())
        attached = root / "raw" / (source["id"] + ".exhibit.html")
        sections = split_sections(blocks, form, tables, breaks, parse_pages(attached.read_bytes(), page_text=True) if attached.is_file() else None)
        for paragraph in (p for paragraphs in sections.values() for p in paragraphs):
            if paragraph.pop("from", None) == "exhibit":
                paragraph["url"] = source.get("exhibit_url")
        payload = {
            "accession": source["id"],
            "form": form,
            "report_date": source.get("reportDate"),
            "url": source.get("url"),
            "sections": {},
        }
        if missing := unread_sections(form, sections):
            unread.append(f"{form} {source.get('reportDate') or source['id']} ({'+'.join(missing)})")
        for name, paragraphs in sections.items():
            payload["sections"][name] = [
                {"id": f"{source['id']}#{name}-p{n}", **paragraph}
                for n, paragraph in enumerate(paragraphs, 1)
            ]
        tabled.append({"accession": source["id"], "form": form, "report_date": source.get("reportDate"),
                       "tables": [dict(p) for name in ("presstable", "table") for p in payload["sections"].get(name) or []]})
        for paragraphs in payload["sections"].values():
            for paragraph in paragraphs:
                paragraph.pop("spans", None)
                paragraph.pop("context", None)
        (out / (source["id"] + ".json")).write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        index.append(
            {
                "accession": source["id"],
                "form": form,
                "report_date": source.get("reportDate"),
                "file": f"evidence/{source['id']}.json",
                "sections": {k: len(v) for k, v in payload["sections"].items()},
            }
        )
    snapshot = root / "snapshot.json"
    if snapshot.is_file():
        kept = json.loads(snapshot.read_text(encoding="utf-8"))
        kept["unread_filings"] = unread
        snapshot.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
    calls = earnings_calls(root)
    for call in calls:
        # Filed with the filing whose period the call reports, as its "call" section.
        path = out / (call["accession"] + ".json")
        if not path.is_file():
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["sections"]["call"] = [
            {"id": f"{call['accession']}#call-p{n}", **turn}
            for n, turn in enumerate(call_turns(call["content"]), 1)
        ][:MAX_CALL_TURNS]
        payload["call"] = {k: call[k] for k in ("fiscal_year", "quarter", "call_date")}
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        for entry in index:
            if entry["accession"] == call["accession"]:
                entry["sections"]["call"] = len(payload["sections"]["call"])
    index.sort(key=lambda item: item.get("report_date") or "", reverse=True)
    (out / "ids.json").write_text(json.dumps(sorted(evidence_ids(root))), encoding="utf-8")
    (out / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    adjusted = build_adjustments(root, tabled)
    return {"filings": len(index), "paragraphs": sum(sum(i["sections"].values()) for i in index), "adjustments": len(adjusted["items"])}


MAX_CALL_TURNS = 120
_SPEAKER = re.compile(r"^([A-Z][\w.'\- ]{1,60}?):\s+(.+)$")


def earnings_calls(root: Path) -> list[dict]:
    """The transcripts the server fetched (raw/transcripts.json), if any."""
    path = root / "raw" / "transcripts.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return []
    return [c for c in data.get("calls") or [] if isinstance(c, dict) and c.get("accession") and c.get("content")]


def transcript_status(root: Path) -> str:
    path = root / "raw" / "transcripts.json"
    try:
        return (json.loads(path.read_text(encoding="utf-8")) or {}).get("status") or "missing"
    except (OSError, ValueError):
        return "missing"


def call_turns(content: str) -> list[dict]:
    """A transcript split into speaker turns: {"heading": speaker, "text"},
    a long turn cut into paragraphs of at most MAX_PARAGRAPH characters."""
    turns, speaker, buffer = [], "", []

    def flush():
        text = " ".join(buffer).strip()
        while text:
            turns.append({"heading": speaker, "text": text[:MAX_PARAGRAPH]})
            text = text[MAX_PARAGRAPH:].strip()

    for line in (content or "").splitlines():
        line = line.strip()
        if not line:
            continue
        match = _SPEAKER.match(line)
        if match:
            flush()
            speaker, buffer = match.group(1).strip(), [match.group(2)]
        else:
            buffer.append(line)
    flush()
    return [t for t in turns if len(t["text"]) >= MIN_PARAGRAPH]


def evidence_ids(root: Path) -> set[str]:
    ids = set()
    folder = root / "evidence"
    if not folder.is_dir():
        return ids
    for path in folder.glob("*.json"):
        if path.name in ("index.json", "ids.json"):
            continue
        data = json.loads(path.read_text())
        for section, paragraphs in data.get("sections", {}).items():
            ids.update(p["id"] for p in paragraphs)
            if section in TABLE_SECTIONS:
                for p in paragraphs:
                    ids.update(cell_ids(p))
    return ids


def paragraph_lookup(root: Path) -> dict[str, dict]:
    """ID -> {text, url} for rendering citations."""
    found = {}
    folder = root / "evidence"
    if not folder.is_dir():
        return found
    for path in folder.glob("*.json"):
        if path.name in ("index.json", "ids.json"):
            continue
        data = json.loads(path.read_text())
        for paragraphs in data.get("sections", {}).values():
            for p in paragraphs:
                found[p["id"]] = {"text": p["text"], "url": p.get("url") or data.get("url")}
                if p.get("rows"):
                    found[p["id"]]["rows"] = p["rows"]
                    found[p["id"]]["heading"] = p.get("heading") or ""
                    # A cell cites its table: the reader sees the table.
                    for cell in cell_ids(p):
                        found[cell] = found[p["id"]]
    return found
