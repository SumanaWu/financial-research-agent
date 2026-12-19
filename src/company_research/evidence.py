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

# Sections worth reading for business, trend and risk analysis.
SECTIONS_10K = {"1": "business", "1A": "risk", "7": "mdna"}
SECTIONS_10Q = {"2": "mdna", "1A": "risk"}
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
_ITEM_RE = re.compile(r"^\s*item[\s ]*(\d{1,2}[a-c]?)\s*[\.\:\-–—]?(?:\s|$)", re.IGNORECASE)


_VOID_TAGS = {"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr"}


class _TextBlocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks = []
        self._buffer = []
        self._stack = []  # (tag, starts_skip)
        self._skip = 0

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buffer)).strip()
        if text:
            self.blocks.append(text)
        self._buffer = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag in _VOID_TAGS:
            return
        style = (dict(attrs).get("style") or "").replace(" ", "").lower()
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

    def close(self):
        super().close()
        self._flush()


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


def split_sections(blocks: list[str], form: str) -> dict[str, list[dict]]:
    """Pick, for each wanted item, the occurrence followed by the most prose.

    A table of contents lists every item heading with nothing between them, so
    the longest span after a heading is the real section.
    """
    if form.startswith("8-K"):
        return press_paragraphs(blocks)
    wanted = SECTIONS_10Q if form.startswith("10-Q") else SECTIONS_10K
    headings = _headings(blocks)
    best = {}
    for position, (start, item) in enumerate(headings):
        if item not in wanted:
            continue
        end = headings[position + 1][0] if position + 1 < len(headings) else len(blocks)
        body = blocks[start + 1 : end]
        size = sum(len(b) for b in body)
        if size > best.get(item, (0, []))[0]:
            best[item] = (size, body)
    sections = {}
    for item, (_size, body) in best.items():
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
    return sections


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
MAX_EVIDENCE_FILINGS = {"10-K": 3, "10-Q": 6, "8-K": 4}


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


def build_evidence(root: Path) -> dict:
    """Write evidence/<accession>.json and evidence/index.json from raw filings."""
    sources = evidence_sources(json.loads((root / "sources.json").read_text()))
    out = root / "evidence"
    out.mkdir(exist_ok=True)
    index = []
    for source in sources:
        path = root / "raw" / (source["id"] + ".html")
        if not path.is_file():
            continue
        form = source.get("form", "")
        sections = split_sections(text_blocks(path.read_bytes()), form)
        payload = {
            "accession": source["id"],
            "form": form,
            "report_date": source.get("reportDate"),
            "url": source.get("url"),
            "sections": {},
        }
        for name, paragraphs in sections.items():
            payload["sections"][name] = [
                {"id": f"{source['id']}#{name}-p{n}", **paragraph}
                for n, paragraph in enumerate(paragraphs, 1)
            ]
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
    index.sort(key=lambda item: item.get("report_date") or "", reverse=True)
    (out / "ids.json").write_text(json.dumps(sorted(evidence_ids(root))), encoding="utf-8")
    (out / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return {"filings": len(index), "paragraphs": sum(sum(i["sections"].values()) for i in index)}


def evidence_ids(root: Path) -> set[str]:
    ids = set()
    folder = root / "evidence"
    if not folder.is_dir():
        return ids
    for path in folder.glob("*.json"):
        if path.name in ("index.json", "ids.json"):
            continue
        data = json.loads(path.read_text())
        for paragraphs in data.get("sections", {}).values():
            ids.update(p["id"] for p in paragraphs)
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
    return found
