"""Investment memo from a delivered research: brief, check, render and seal.

The ``research-memo`` workflow asks the equity analyst for a 2–3 page memo
written only from the research folder. The program builds the brief (the
shared research brief plus the report's delivered sentences and judgments with
their sources), checks the draft's citations and numbers like the report's,
renders the memo with numbered sources and a closing check note into
``memo/memo.<docx|pdf>`` (plus markdown and JSON), and adds the memo files to
the folder's manifest without touching the sealed report.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from pathlib import Path

from .check import References, check_and_repair, check_claims, text_numbers

# Working files of the memo workflow; only the delivered memo is sealed.
MEMO_WORK = {"draft.json", "notes.json", "brief.md", "needs.json"}

# The parts of a memo written at the same time, each checked on its own.
PARTS = {"business": ("business", "financials"), "valuation": ("valuation",), "risks": ("risks", "watch"), "thesis": ("thesis",)}


def working_file(name: str) -> bool:
    return name in MEMO_WORK or name.startswith(("draft-", "needs-"))


FORMATS = ("docx", "pdf")
# The memo's sections, in order, and what each must do.
SECTIONS = (
    ("thesis", "投资要点", "一段话说清楚结论和最重要的 2–3 个理由"),
    ("business", "业务与增长", "收入从哪里来、增长靠什么、哪里在放缓"),
    ("financials", "财务与现金流", "利润率、现金流、资本回报和资产负债表"),
    ("valuation", "估值", "当前估值水平和同业比较；没有估值数据就写明"),
    ("risks", "主要风险", "最可能让结论出错的 2–4 个风险"),
    ("watch", "接下来跟踪什么", "下一次申报要看的指标或事件"),
)
SECTION_KEYS = tuple(key for key, _, _ in SECTIONS)
REQUIRED = ("thesis", "business", "financials", "risks")
# A 2–3 page memo in Chinese: roughly 1,500 to 4,500 characters of body text.
MIN_CHARS, MAX_CHARS = 1200, 5000
BRIEF_CHARS = 120_000
MAX_CLAIMS = 40


def memo_dir(root: Path) -> Path:
    folder = root / "memo"
    folder.mkdir(exist_ok=True)
    return folder


def _load(path: Path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def memo_brief(root: Path) -> dict:
    """memo/brief.md: the shared brief, the delivered report text and judgments."""
    from .report import SECTION_NAMES

    analysis = _load(root / "analysis.json")
    if not isinstance(analysis, dict):
        raise ValueError("This research has no delivered report yet")
    validation = _load(root / "validation.json") or {}
    if validation.get("state") in ("invalid", "blocked") or validation.get("errors"):
        raise ValueError("Research validation failed")
    out = []
    common = root / "briefs" / "common.md"
    if common.is_file():
        out += [common.read_text(encoding="utf-8"), ""]
    out += ["# 已交付报告的内容（已通过程序和核对员检查）", ""]
    count = 0
    for section, claims in analysis.items():
        if section in ("dropped", "missing_sections") or not isinstance(claims, list) or not claims:
            continue
        out.append(f"## {SECTION_NAMES.get(section, section)}")
        for claim in claims:
            if isinstance(claim, dict) and claim.get("text"):
                out.append(f"- {claim['text']}  〔来源：{', '.join(claim.get('sources') or [])}〕")
                count += 1
        out.append("")
    judgments = (_load(root / "judgments.json") or {}).get("items") or []
    if judgments:
        out += ["## 核心判断", ""]
        for item in judgments:
            if not item.get("sources"):
                continue
            statement = item.get("proposed_statement") or item.get("statement")
            verdict = f"（复核：{item['verdict']}）" if item.get("verdict") else ""
            out.append(f"- {item.get('id')}：{statement}{verdict}  〔来源：{', '.join(item.get('sources') or [])}〕")
        out.append("")
    quality = _load(root / "quality.json") or {}
    if quality.get("removed"):
        out += ["## 报告里因核对不通过而删去的内容（不要写进备忘录）", ""]
        out += [f"- {str(r)[:300]}" for r in quality["removed"][:20]]
        out.append("")
    text = "\n".join(out)[:BRIEF_CHARS] + "\n"
    (memo_dir(root) / "brief.md").write_text(text, encoding="utf-8")
    existing = folder_meta(root)
    return {"claims": count, "judgments": len(judgments), "chars": len(text), "reusable": bool(existing and existing.get("checked"))}


def folder_meta(root):
    path = root / "memo" / "memo.json"
    entries = _load(root / "manifest.json", {}) or {}
    if not path.is_file() or entries.get("memo/memo.json") != hashlib.sha256(path.read_bytes()).hexdigest():
        return None
    meta = _load(path)
    if not entries.get("analysis.json") or meta.get("analysis_sha256") != entries["analysis.json"]:
        return None
    if hashlib.sha256((root / "analysis.json").read_bytes()).hexdigest() != entries["analysis.json"]:
        raise ValueError("Research changed after sealing")
    return meta


def convert_memo(root, fmt):
    meta = folder_meta(root)
    if fmt not in FORMATS or not meta or not meta.get("checked"):
        raise ValueError("No verified memo to convert")
    target = root / "memo" / f"memo.{fmt}"
    if not target.exists():
        (write_docx if fmt == "docx" else write_pdf)(meta, target)
        seal_memo(root)
    elif hashlib.sha256(target.read_bytes()).hexdigest() != _load(root / "manifest.json").get(f"memo/memo.{fmt}"):
        raise ValueError("Memo changed after sealing")
    return {"file": f"memo/memo.{fmt}", "title": meta["title"], "checked": True, "converted": True}


def _draft(root: Path, part: str | None = None) -> dict:
    draft = _load(root / "memo" / (f"draft-{part}.json" if part else "draft.json"), {}) or {}
    claims = [c for c in draft.get("claims") or [] if isinstance(c, dict)][:MAX_CLAIMS]
    return {"title": str(draft.get("title") or "").strip()[:120], "claims": claims}


def check_memo(root: Path, part: str | None = None) -> dict:
    """The program check of memo/draft.json: citations and numbers, plus shape.
    With ``part``, of that part alone: its own sections, and no length."""
    if part and part not in PARTS:
        raise ValueError(f"Unknown memo part: {part}")
    draft = _draft(root, part)
    own = PARTS[part] if part else SECTION_KEYS
    refs = References(root)
    issues, fixes, claims = check_and_repair(refs, "memo", draft["claims"])
    for i, claim in enumerate(claims):
        if claim.get("section") not in own:
            issues.append({"claim": i, "problem": f"章节 {claim.get('section')!r} 不在{'这一部分' if part else '备忘录'}的章节里（{', '.join(own)}）"})
    present = {c.get("section") for c in claims}
    for key, title, _ in SECTIONS:
        if key in REQUIRED and key in own and key not in present:
            issues.append({"claim": None, "problem": f"缺少「{title}」一节"})
    chars = sum(len(str(c.get("text") or "")) for c in claims)
    if part:
        pass
    elif chars < MIN_CHARS:
        issues.append({"claim": None, "problem": f"正文只有 {chars} 字，备忘录要 2–3 页（约 {MIN_CHARS}–{MAX_CHARS} 字）"})
    elif chars > MAX_CHARS:
        issues.append({"claim": None, "problem": f"正文有 {chars} 字，超过 3 页（最多约 {MAX_CHARS} 字），请精简"})
    return {"issues": issues, "fixes": fixes, "claims": len(claims), "chars": chars}


def _numbers_checked(root: Path, claims: list) -> tuple[int, int]:
    """How many figures in the memo the program matched against their sources."""
    wrong = sum(1 for i in check_claims(References(root), "memo", claims) if "数字「" in i.get("problem", ""))
    total = sum(len(text_numbers(str(c.get("text") or ""))) for c in claims)
    return total - wrong, total


def render_memo(root: Path, fmt: str) -> dict:
    """memo/memo.{json,md,<fmt>}: the checked memo with numbered sources and a check note."""
    from .question import numbered

    if fmt not in FORMATS:
        raise ValueError(f"Format must be one of {', '.join(FORMATS)}")
    folder = memo_dir(root)
    draft = _draft(root)
    notes = _load(folder / "notes.json", {}) or {}
    claims = [c for c in draft["claims"] if str(c.get("text") or "").strip() and c.get("section") in SECTION_KEYS]
    lines, listing, cited = numbered(root, claims)
    snapshot = _load(root / "snapshot.json", {}) or {}
    request = _load(root / "request.json", {}) or {}
    company = snapshot.get("company") or f"CIK {request.get('cik')}"
    title = draft["title"] or f"{company} 投资备忘录"
    sections = []
    for key, heading, _ in SECTIONS:
        paragraphs = [line for line, claim in zip(lines, claims) if claim.get("section") == key]
        if paragraphs:
            sections.append({"key": key, "heading": heading, "paragraphs": paragraphs})
    matched, total = _numbers_checked(root, claims)
    unverified = [str(u)[:400] for u in notes.get("unverified") or []]
    check_note = [
        f"本备忘录只依据截至 {request.get('as_of')} 的 SEC 申报和本研究文件夹中的数据写成，不含之后的信息、实时股价或网络资料。",
        f"程序核对：正文中的 {total} 个数字有 {matched} 个与所引来源一致；每句话都标注了来源，编号见文末。",
        (
            "核对员已逐句核对数字和引用，发现的问题已修改一次。"
            if notes.get("checked")
            else "核对员没能完成核对，本备忘录只经过程序检查，请谨慎使用。"
        ),
    ]
    pending = (_load(root / "quality.json") or {}).get("pending")
    if pending:
        check_note.insert(0, "部分交付，待核实：" + "、".join(pending))
    if notes.get("missing"):
        check_note.insert(0, "以下部分没有写成，本备忘录不完整：" + "、".join(str(m) for m in notes["missing"]))
    if notes.get("first_issues"):
        check_note.append(f"初稿发现 {notes['first_issues']} 处问题，修改后复核。")
    if unverified:
        check_note.append(f"有 {len(unverified)} 句修改后仍未通过核对，已从正文删去。")
    meta = {
        "title": title,
        "company": company,
        "as_of": request.get("as_of"),
        "date": _dt.date.today().isoformat(),
        "sections": sections,
        "sources": listing,
        "cited": cited,
        "check_note": check_note,
        "checked": bool(notes.get("checked")),
        "unverified": unverified,
        "numbers": {"matched": matched, "checked": total},
        "format": fmt,
        "analysis_sha256": (_load(root / "manifest.json") or {}).get("analysis.json"),
    }
    (folder / "memo.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# {title}", "", f"研究截止日 {meta['as_of']} · 生成于 {meta['date']}", ""]
    for section in sections:
        md += [f"## {section['heading']}", ""] + [p + "\n" for p in section["paragraphs"]]
    md += ["## 核对说明", ""] + [f"- {n}" for n in check_note] + ["", "## 来源", ""] + listing
    (folder / "memo.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    target = folder / f"memo.{fmt}"
    (write_docx if fmt == "docx" else write_pdf)(meta, target)
    for other in FORMATS:
        alternative = folder / f"memo.{other}"
        if other != fmt and alternative.exists():
            (write_docx if other == "docx" else write_pdf)(meta, alternative)
    sealed = seal_memo(root)
    return {
        "file": f"memo/memo.{fmt}",
        "title": title,
        "sections": [s["heading"] for s in sections],
        "claims": len(claims),
        "sources": len(listing),
        "numbers": meta["numbers"],
        "unverified": len(unverified),
        "checked": meta["checked"],
        "sealed": sealed,
    }


_MARK = re.compile(r"(\[\d+\])")


def write_docx(meta: dict, path: Path) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    doc = Document()
    for style_name in ("Normal", "Heading 1", "Heading 2", "Title"):
        style = doc.styles[style_name]
        style.font.name = "Arial"
        style.element.rPr.rFonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    doc.styles["Normal"].font.size = Pt(10.5)
    section = doc.sections[0]
    section.left_margin = section.right_margin = Pt(64)
    doc.add_heading(meta["title"], level=0)
    sub = doc.add_paragraph(f"研究截止日 {meta['as_of']} · 生成于 {meta['date']}")
    sub.runs[0].font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    def body(text: str, size: float | None = None) -> None:
        para = doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        for part in _MARK.split(text):
            if not part:
                continue
            run = para.add_run(part)
            if _MARK.fullmatch(part):
                run.font.superscript = True
                run.font.color.rgb = RGBColor(0x1F, 0x5F, 0xAF)
            elif size:
                run.font.size = Pt(size)

    for block in meta["sections"]:
        doc.add_heading(block["heading"], level=1)
        for text in block["paragraphs"]:
            body(text)
    doc.add_heading("核对说明", level=1)
    for note in meta["check_note"]:
        doc.add_paragraph(note, style="List Bullet")
    doc.add_heading("来源", level=1)
    for line in meta["sources"]:
        p = doc.add_paragraph(line)
        p.runs[0].font.size = Pt(8.5)
    doc.save(str(path))


# TrueType CJK fonts reportlab can embed (Noto CJK ships CFF outlines it cannot read).
_CJK_TTF = (
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "C:/Windows/Fonts/msyh.ttc",
)


def write_pdf(meta: dict, path: Path) -> None:
    """The PDF: the Word layout converted by LibreOffice (fonts embedded), else reportlab."""
    import shutil
    import subprocess
    import tempfile

    office = shutil.which("soffice") or shutil.which("libreoffice")
    if office:
        with tempfile.TemporaryDirectory() as scratch:
            source = Path(scratch) / "memo.docx"
            write_docx(meta, source)
            try:
                subprocess.run(
                    [office, "--headless", f"-env:UserInstallation=file://{scratch}/profile", "--convert-to", "pdf", "--outdir", scratch, str(source)],
                    capture_output=True,
                    timeout=180,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                pass
            converted = Path(scratch) / "memo.pdf"
            if converted.is_file() and converted.stat().st_size > 0:
                shutil.copy(converted, path)
                return
    _reportlab_pdf(meta, path)


def _reportlab_pdf(meta: dict, path: Path) -> None:
    from xml.sax.saxutils import escape

    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    font = "STSong-Light"
    for candidate in _CJK_TTF:
        if Path(candidate).is_file():
            try:
                from reportlab.pdfbase.ttfonts import TTFont

                pdfmetrics.registerFont(TTFont("MemoCJK", candidate, subfontIndex=0))
                font = "MemoCJK"
                break
            except Exception:  # noqa: BLE001 - an unreadable font file falls through to the next
                continue
    if font == "STSong-Light":
        # Not embedded: readers without the Adobe CJK pack may not show it.
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    base = ParagraphStyle("body", fontName=font, fontSize=10.5, leading=17, wordWrap="CJK", spaceAfter=6)
    title = ParagraphStyle("title", parent=base, fontSize=18, leading=24, spaceAfter=4)
    sub = ParagraphStyle("sub", parent=base, fontSize=9, textColor=HexColor("#666666"), spaceAfter=10)
    h1 = ParagraphStyle("h1", parent=base, fontSize=13, leading=20, spaceBefore=10, spaceAfter=4, textColor=HexColor("#1F3B5F"))
    small = ParagraphStyle("small", parent=base, fontSize=8, leading=11, spaceAfter=2)

    def marked(text: str) -> str:
        return _MARK.sub(lambda m: f'<super><font color="#1F5FAF">{m[1]}</font></super>', escape(text))

    story = [Paragraph(escape(meta["title"]), title), Paragraph(escape(f"研究截止日 {meta['as_of']} · 生成于 {meta['date']}"), sub)]
    for block in meta["sections"]:
        story.append(Paragraph(escape(block["heading"]), h1))
        story += [Paragraph(marked(text), base) for text in block["paragraphs"]]
    story.append(Paragraph("核对说明", h1))
    story += [Paragraph("• " + escape(note), base) for note in meta["check_note"]]
    story.append(Paragraph("来源", h1))
    story += [Paragraph(escape(line), small) for line in meta["sources"]]
    story.append(Spacer(1, 4 * mm))
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm, title=meta["title"])
    doc.build(story)


def seal_memo(root: Path) -> int:
    """Add the memo files to manifest.json; the report's own entries stay as sealed."""
    manifest_path = root / "manifest.json"
    entries = _load(manifest_path)
    if not isinstance(entries, dict):
        raise ValueError("The research is not sealed yet")
    entries = {k: v for k, v in entries.items() if not k.startswith("memo/")}
    folder = root / "memo"
    for p in sorted(folder.iterdir()):
        if p.is_file() and not working_file(p.name):
            entries[f"memo/{p.name}"] = hashlib.sha256(p.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return sum(1 for k in entries if k.startswith("memo/"))
