"""Turn saved SEC filing documents into small, citable paragraph files.

The analysis agents read these paragraphs instead of whole filings, and cite
them by ID (``<accession>#<section>-p<n>``). Extraction is deterministic and
works only on the raw documents already saved by ``collect``.
"""

import html
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from .adjustments import build as build_adjustments
from .adjustments import is_candidate

# Sections worth reading for business, trend and risk analysis, plus the
# financial statements and their notes (10-K Item 8, 10-Q Part I Item 1:
# segment and revenue breakdowns, debt, contingencies). A 10-Q's Part II
# Item 1 (legal proceedings) is shorter than Part I's, so the longest-span
# rule below picks the statements.
SECTIONS_10K = {"1": "business", "1A": "risk", "7": "mdna", "8": "notes"}
SECTIONS_10Q = {"2": "mdna", "1A": "risk", "1": "notes"}
# A 20-F: Item 3 (key information, holding the risk factors), Item 4 (the
# company), Item 5 (operating and financial review) and the statements, which
# sit under Item 18 or, as F-pages, after Item 19: the longer of the two.
SECTIONS_20F = {"3": "risk", "4": "business", "5": "mdna", "18": "notes", "19": "notes"}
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
_ITEM_RE = re.compile(r"^\s*(?:item[\s\u00a0]*|items[\s\u00a0]+)(\d{1,2}[a-c]?)\s*(?:[\.\:\-–—]|\s|$)", re.IGNORECASE)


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
_LINE_TOP = re.compile(r"(?:^|;)top:([\d.]+)pt")
_LINE_HEIGHT = re.compile(r"(?:^|;)line-height:([\d.]+)pt")
_NEW_PARAGRAPH = re.compile(r"[•●▪◦‣■–—]|\(?\d{1,2}[.)]\s")


def _line_place(style: str) -> tuple[float, float] | None:
    top, height = _LINE_TOP.search(style), _LINE_HEIGHT.search(style)
    return (float(top[1]), float(height[1])) if top and height else None


class _TextBlocks(HTMLParser):
    """Text blocks, as before, plus the data tables seen along the way.

    Tables are read in a side channel so the block stream (and with it every
    paragraph ID) stays exactly what it was before tables were kept.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self.tables = []
        self._buffer = []
        self._stack = []  # (tag, starts_skip)
        self._skip = 0
        self._tables = []  # open tables: {"at", "rows", "spans", "cell"}
        self._line = None  # place of the line being read: (top, line height)
        self._above = None  # place of the line that ended the last block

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
        if not 0 < top - above <= 1.35 * height or _NEW_PARAGRAPH.match(text):
            return False
        return not _ITEM_RE.match(text) and not _ITEM_RE.match(self.blocks[-1])

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _BLOCK_TAGS:
            self._flush()
        if not self._skip:
            self._table_start(tag, attrs)
        if tag in _VOID_TAGS:
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
        if tag in _BLOCK_TAGS:
            self._line = _line_place(style)
        # iXBRL hidden header blocks hold machine data, not prose.
        skip = tag in _SKIP_TAGS or "display:none" in style
        self._stack.append((tag, skip))
        if skip:
            self._skip += 1

    def handle_startendtag(self, tag, attrs):
        if tag.lower() in _BLOCK_TAGS:
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _BLOCK_TAGS:
            self._flush()
        if not self._skip:
            self._table_end(tag)
        if not any(open_tag == tag for open_tag, _ in self._stack):
            return
        while self._stack:
            open_tag, skip = self._stack.pop()
            if skip:
                self._skip -= 1
            if open_tag == tag:
                break

    def handle_data(self, data):
        if not self._skip:
            self._buffer.append(data)
            if self._tables and self._tables[-1]["cell"] is not None:
                self._tables[-1]["cell"].append(data)

    def close(self):
        super().close()
        self._flush()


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
    raw = document.decode("utf-8", errors="replace")
    if "<" not in raw[:5000]:
        return text_blocks(document), []
    parser = _TextBlocks()
    parser.feed(raw)
    parser.close()
    return parser.blocks, parser.tables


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
        if match:
            found.append((index, match.group(1).upper()))
    return found


# Section titles of reports without 10-K items (a 40-F's annual information
# form, MD&A and statements), English, as US and Canadian filers write them.
_TITLES = (
    ("business", re.compile(r"^(description of (the )?business|general development of (the )?business|our business|business overview)\b", re.I)),
    ("risk", re.compile(r"^(risk factors|business risks|risks and uncertainties)\b", re.I)),
    ("mdna", re.compile(r"^management.s discussion and analysis\b", re.I)),
    ("notes", re.compile(r"^notes to (the )?(audited )?consolidated financial statements\b", re.I)),
)
TITLED_SECTIONS = {name: name for name, _ in _TITLES}


def _titled_headings(blocks):
    found = []
    for index, block in enumerate(blocks):
        if len(block) > 120:
            continue
        for name, pattern in _TITLES:
            if pattern.match(block.strip()):
                found.append((index, name))
                break
    return found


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
        parts = {_plain(b) for b in stub if 10 < len(b) <= 160}
        starts = [[i for i, b in short if _MDNA_TITLE.match(b)], [i for i, b in short if _plain(b) in parts]]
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


def split_sections(blocks: list[str], form: str, tables: list[dict] | None = None) -> dict[str, list[dict]]:
    """Pick, for each wanted item, the occurrence followed by the most prose.

    A table of contents lists every item heading with nothing between them, so
    the longest span after a heading is the real section. Data tables inside a
    chosen section go to a "table" section, each noting the section it is in.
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
    for position, (start, item) in enumerate(headings):
        if item not in wanted:
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(blocks)
        body = blocks[start + 1 : end]
        size = sum(len(b) for b in body)
        if size > best.get(item, (0, []))[0]:
            best[item] = (size, body, start, end)
    for item, name in wanted.items():
        if wanted is not TITLED_SECTIONS and name in ("mdna", "notes") and best.get(item, (0,))[0] < STUB_CHARS:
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
    sections = {}
    kept_tables, note_tables = [], []
    for item, (_size, _body, start, end) in sorted(best.items(), key=lambda kv: kv[1][2]):
        notes = wanted[item] == "notes"
        into = note_tables if notes else kept_tables
        for table in tables or []:
            if start < table["at"] <= end and len(into) < (MAX_NOTE_TABLES if notes else MAX_TABLES):
                # The caption: the nearest short block before the table.
                caption = next(
                    (b for b in reversed(blocks[max(start + 1, table["at"] - 3) : table["at"]]) if len(b) < 200),
                    "",
                )
                into.append(
                    {"heading": _with_unit(caption, blocks, table["at"]), "text": table_text(table["rows"]), "rows": table["rows"][:80], "within": wanted[item], **_placed(table, blocks)}
                )
    for item, (_size, body, _start, _end) in best.items():
        name = wanted[item]
        paragraphs = []
        heading = ""
        for block in body:
            if len(block) < MIN_PARAGRAPH:
                heading = block
                continue
            paragraphs.append({"heading": heading, "text": block[:MAX_PARAGRAPH]})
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
    1-based over the rows and cells as the brief shows them, numbers only."""
    out = []
    for r, row in enumerate(paragraph.get("rows") or [], 1):
        for c, cell in enumerate(row, 1):
            if _NUMERIC_CELL.match(str(cell).strip()):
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
    wanted = ("mdna", "notes") if form.startswith("10-Q") else ("business", "mdna", "notes")
    return [name for name in wanted if sum(len(p["text"]) for p in sections.get(name, [])) < STUB_CHARS]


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
        blocks, tables = parse_document(path.read_bytes())
        sections = split_sections(blocks, form, tables)
        payload = {
            "accession": source["id"],
            "form": form,
            "report_date": source.get("reportDate"),
            "url": source.get("url"),
            "sections": {},
        }
        if unread_sections(form, sections):
            unread.append(f"{form} {source.get('reportDate') or source['id']}")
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
                found[p["id"]] = {"text": p["text"], "url": data.get("url")}
                if p.get("rows"):
                    found[p["id"]]["rows"] = p["rows"]
                    found[p["id"]]["heading"] = p.get("heading") or ""
                    # A cell cites its table: the reader sees the table.
                    for cell in cell_ids(p):
                        found[cell] = found[p["id"]]
    return found
