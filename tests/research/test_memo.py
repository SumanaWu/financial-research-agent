import json

import pytest

from test_pipeline import ACC, bundle
from src.company_research.cli import prepare, seal, write
from src.company_research.memo import check_memo, memo_brief, render_memo


def _delivered(root):
    bundle(root)
    prepare(root, xlsx_scripts=None)
    write(root / "analysis.json", {
        "business": [{"text": "服务收入增长带动净销售额上升。", "sources": [f"{ACC}#mdna-p1"]}],
        "trends": [{"text": "收入 100 美元。", "sources": [f"{ACC}:Tag:revenue"]}],
        "risks": [],
        "dropped": 0,
    })
    write(root / "quality.json", {"removed": ["一句被删掉的话"]})
    seal(root)
    (root / "memo").mkdir()


def _claims(text_len=320):
    pad = "，" + "这一点在申报中有明确说明" * (text_len // 12)
    return [
        {"section": "thesis", "text": "服务收入增长带动净销售额上升" + pad + "。", "sources": [f"{ACC}#mdna-p1"]},
        {"section": "business", "text": "服务业务是增长来源" + pad + "。", "sources": [f"{ACC}#mdna-p1"]},
        {"section": "financials", "text": "收入 100 美元，净利润 20 美元。", "sources": [f"{ACC}:Tag:revenue", f"{ACC}:Tag:net_income"]},
        {"section": "risks", "text": "竞争加剧可能压低利润率" + pad + "。", "sources": [f"{ACC}#mdna-p1"]},
        {"section": "watch", "text": "下一次申报关注服务收入增速" + pad + "。", "sources": [f"{ACC}#mdna-p1"]},
    ]


def test_the_brief_carries_the_delivered_report_and_what_was_removed(tmp_path):
    _delivered(tmp_path)
    out = memo_brief(tmp_path)
    text = (tmp_path / "memo" / "brief.md").read_text()
    assert out["claims"] == 2 and "研究简报" in text
    assert "服务收入增长带动净销售额上升。" in text and f"{ACC}#mdna-p1" in text
    assert "一句被删掉的话" in text and "不要写进备忘录" in text


def test_the_program_check_finds_bad_numbers_missing_sections_and_length(tmp_path):
    _delivered(tmp_path)
    write(tmp_path / "memo" / "draft.json", {"title": "t", "claims": [
        {"section": "thesis", "text": "收入 300 美元。", "sources": [f"{ACC}:Tag:revenue"]},
        {"section": "other", "text": "随便一句。", "sources": [f"{ACC}#mdna-p1"]},
    ]})
    problems = [i["problem"] for i in check_memo(tmp_path)["issues"]]
    assert any("300" in p for p in problems)
    assert any("other" in p for p in problems)
    assert any("财务与现金流" in p for p in problems) and any("2–3 页" in p for p in problems)
    write(tmp_path / "memo" / "draft.json", {"title": "t", "claims": _claims()})
    assert check_memo(tmp_path)["issues"] == []


def test_a_part_is_checked_for_its_own_sections_only(tmp_path):
    _delivered(tmp_path)
    write(tmp_path / "memo" / "draft-business.json", {"claims": [c for c in _claims() if c["section"] == "business"]})
    problems = [i["problem"] for i in check_memo(tmp_path, "business")["issues"]]
    assert problems == ["缺少「财务与现金流」一节"]
    write(tmp_path / "memo" / "draft-valuation.json", {"claims": [{"section": "risks", "text": "随便一句。", "sources": [f"{ACC}#mdna-p1"]}]})
    assert "这一部分" in check_memo(tmp_path, "valuation")["issues"][-1]["problem"]
    with pytest.raises(ValueError):
        check_memo(tmp_path, "nothing")


@pytest.mark.parametrize("fmt", ["docx", "pdf"])
def test_the_memo_is_laid_out_with_sources_and_a_check_note_and_sealed(tmp_path, fmt):
    pytest.importorskip("docx" if fmt == "docx" else "reportlab")
    _delivered(tmp_path)
    before = json.loads((tmp_path / "manifest.json").read_text())
    write(tmp_path / "memo" / "draft.json", {"title": "苹果投资备忘录", "claims": _claims()})
    write(tmp_path / "memo" / "notes.json", {"checked": True, "first_issues": 2, "unverified": ["去掉的一句"]})
    out = render_memo(tmp_path, fmt)
    assert out["file"] == f"memo/memo.{fmt}" and out["checked"] is True
    assert out["sections"] == ["投资要点", "业务与增长", "财务与现金流", "主要风险", "接下来跟踪什么"]
    assert out["numbers"] == {"matched": 2, "checked": 2}
    md = (tmp_path / "memo" / "memo.md").read_text()
    assert "[1]" in md and "## 核对说明" in md and "去掉的一句" not in md and "1 句" in md and "## 来源" in md
    data = (tmp_path / "memo" / f"memo.{fmt}").read_bytes()
    assert data[:4] == (b"PK\x03\x04" if fmt == "docx" else b"%PDF")
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    # The report's own entries are untouched; the memo's delivered files are added.
    assert {k: v for k, v in manifest.items() if not k.startswith("memo/")} == {k: v for k, v in before.items() if not k.startswith("memo/")}
    assert {f"memo/memo.{fmt}", "memo/memo.md", "memo/memo.json"} <= manifest.keys()
    assert "memo/draft.json" not in manifest and "memo/brief.md" not in manifest
    # A rebuild's seal keeps the memo and leaves the working files out too.
    seal(tmp_path)
    resealed = json.loads((tmp_path / "manifest.json").read_text())
    assert f"memo/memo.{fmt}" in resealed and "memo/notes.json" not in resealed


def test_a_memo_needs_a_sealed_research_and_a_known_format(tmp_path):
    _delivered(tmp_path)
    write(tmp_path / "memo" / "draft.json", {"title": "t", "claims": _claims()})
    with pytest.raises(ValueError):
        render_memo(tmp_path, "pptx")


def test_convert_without_new_draft_keeps_both_files(tmp_path):
    pytest.importorskip("docx")
    pytest.importorskip("reportlab")
    from src.company_research.memo import convert_memo
    _delivered(tmp_path)
    write(tmp_path / "memo/draft.json", {"title": "样例", "claims": _claims()})
    write(tmp_path / "memo/notes.json", {"checked": True})
    render_memo(tmp_path, "docx")
    original = (tmp_path / "memo/memo.docx").read_bytes()
    assert memo_brief(tmp_path)["reusable"]
    assert convert_memo(tmp_path, "pdf")["converted"]
    assert (tmp_path / "memo/memo.pdf").read_bytes().startswith(b"%PDF")
    assert original == (tmp_path / "memo/memo.docx").read_bytes()
