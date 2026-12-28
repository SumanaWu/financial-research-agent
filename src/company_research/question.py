"""Follow-up questions on a delivered research: brief, check and answer.

The ``research-question`` workflow asks the SEC analyst to answer from the
research folder only. The program builds the brief (the shared research brief
plus the evidence paragraphs that bear on the question), checks the draft's
citations and numbers like the report's, and renders the answer with numbered
sources. Answers live in ``answers/<qid>/`` and never touch the sealed report.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .briefs import _paragraphs, fit, focus_terms as question_terms, load_evidence
from .check import References, check_and_repair

QUESTION_CHARS = 60_000
MAX_QUESTION = 500
_QID = re.compile(r"^q\d{10,16}$")

def _qdir(root: Path, qid: str) -> Path:
    if not _QID.match(qid or ""):
        raise ValueError("Bad question id")
    return root / "answers" / qid


def conclusions(root: Path) -> list[str]:
    """What the delivered research concluded: its summary and its judgments,
    each with the evidence it cites. A question may be about them, and a
    counter-case starts from them."""
    out = []
    for name, title in (("judgments.json", "核心判断"), ("analysis.json", "投资要点")):
        path = root / name
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        rows = (data.get("items") if name == "judgments.json" else data.get("summary")) if isinstance(data, dict) else data
        rows = [r for r in rows or [] if isinstance(r, dict)][:12]
        if rows:
            out.append(f"## {title}")
        for row in rows:
            text = row.get("statement") or row.get("text") or ""
            refs = "".join(f"[{s}]" for s in (row.get("sources") or [])[:12])
            out.append(f"- {row['id'] + '：' if row.get('id') else ''}{text}{refs}")
    if not out:
        return []
    return ["# 本研究已经得出的结论", "这些是研究的结论，不是证据；引用时用句中列出的证据编号。", "", *out, ""]


def question_brief(root: Path, qid: str) -> dict:
    """answers/<qid>/brief.md: the shared brief and the paragraphs the question needs."""
    folder = _qdir(root, qid)
    question = json.loads((folder / "question.json").read_text(encoding="utf-8"))["question"][:MAX_QUESTION]
    terms = question_terms(question)
    scored = []
    for order, filing in enumerate(load_evidence(root)):
        for section in filing.get("sections") or {}:
            for p in _paragraphs(filing, section):
                text = (p.get("heading", "") + " " + p.get("text", "")).lower()
                hits = sum(1 for t in terms if t in text)
                if hits:
                    scored.append((-hits, order, p))
    scored.sort(key=lambda item: (item[0], item[1]))
    kept, left = fit([p for _, _, p in scored], QUESTION_CHARS)
    out = [f"# 追问：{question}", ""]
    common = root / "briefs" / "common.md"
    if common.is_file():
        out += [common.read_text(encoding="utf-8"), ""]
    out += conclusions(root)
    out += ["# 与问题相关的申报段落", ""]
    if not kept:
        # Nothing matched: the trends and business briefs are the best general evidence.
        for name in ("trends", "business"):
            brief = root / "briefs" / f"{name}.md"
            if brief.is_file():
                out.append(brief.read_text(encoding="utf-8")[: QUESTION_CHARS // 2])
    for p in kept:
        heading = f"〔{p['heading']}〕" if p.get("heading") else ""
        label = "表格" if p.get("rows") else ""
        out.append(f"[{p['id']}] {p.get('form')} {p.get('report_date') or ''} {label}{heading}{p['text']}")
    if left:
        out += ["", f"（另有 {len(left)} 个相关段落因篇幅未收录。）"]
    text = "\n".join(out) + "\n"
    (folder / "brief.md").write_text(text, encoding="utf-8")
    return {"qid": qid, "paragraphs": len(kept), "chars": len(text)}


def check_answer(root: Path, qid: str) -> dict:
    """The program check of answers/<qid>/draft.json, as for report claims."""
    folder = _qdir(root, qid)
    draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
    refs = References(root)
    issues, fixes, _claims = check_and_repair(refs, "answer", draft.get("claims") or [])
    return {"qid": qid, "issues": issues, "fixes": fixes}


def numbered(root: Path, claims: list) -> tuple[list[str], list[str], list[str]]:
    """Each claim's text with [n] marks, the numbered source list, and the cited IDs in order."""
    from .cli import load_peers, load_quarters, load_valuation
    from .evidence import paragraph_lookup
    from .report import build_sources

    snapshot = json.loads((root / "snapshot.json").read_text()) if (root / "snapshot.json").is_file() else {}
    sources = build_sources(
        root,
        company=snapshot.get("company") or "",
        observations=json.loads((root / "observations.json").read_text()),
        sources_list=json.loads((root / "sources.json").read_text()),
        quarters=load_quarters(root),
        peers=load_peers(root),
        valuation=load_valuation(root),
        paragraphs=paragraph_lookup(root),
    )
    refs = References(root)
    numbers: dict[str, int] = {}
    lines = []
    for claim in claims:
        marks = []
        for ref in claim.get("sources") or []:
            if not refs.exists(ref):
                continue
            numbers.setdefault(ref, len(numbers) + 1)
            marks.append(f"[{numbers[ref]}]")
        # The writer's own reading is told from what the filings say.
        lines.append(("【分析】" if claim.get("view") is True else "") + str(claim["text"]).strip() + "".join(marks))
    listing = []
    for ref, n in numbers.items():
        _, group, url, detail, _excerpt, _ = sources.describe(ref)
        listing.append(f"[{n}] {group} · {detail}" + (f" <{url}>" if url.startswith("http") else ""))
    return lines, listing, list(numbers)


def render_answer(root: Path, qid: str) -> dict:
    """answers/<qid>/answer.json and answer.md: the checked answer with numbered sources."""
    folder = _qdir(root, qid)
    question = json.loads((folder / "question.json").read_text(encoding="utf-8"))["question"]
    draft = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
    notes = json.loads((folder / "notes.json").read_text(encoding="utf-8")) if (folder / "notes.json").is_file() else {}
    claims = [c for c in draft.get("claims") or [] if isinstance(c, dict) and str(c.get("text") or "").strip()]
    lines, listing, cited = numbered(root, claims)
    unverified = notes.get("unverified") or []
    body = "\n\n".join(lines) if lines else "研究文件夹里的材料不足以回答这个问题。"
    if unverified:
        body += "\n\n未能核实、已从回答中去掉的内容：\n" + "\n".join(f"- {u}" for u in unverified)
    missing = notes.get("open") or []
    if missing:
        body += "\n\n研究材料没有覆盖的部分：\n" + "\n".join(f"- {u}" for u in missing)
    markdown = body + ("\n\n来源：\n" + "\n".join(listing) if listing else "")
    answer = {
        "question": question,
        "claims": claims,
        "sources": cited,
        "unverified": unverified,
        "open": missing,
        "checked": notes.get("checked", False),
        "markdown": markdown,
    }
    (folder / "answer.json").write_text(json.dumps(answer, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "answer.md").write_text(f"# {question}\n\n{markdown}\n", encoding="utf-8")
    return {"qid": qid, "claims": len(claims), "unverified": len(unverified), "markdown": markdown[:20_000]}
