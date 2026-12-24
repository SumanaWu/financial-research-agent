"""What the shared gate relies on from the research program (Phase 7)."""

import json

from src.company_research.briefs import brief_path, needs_path
from src.company_research.check import format_figure, text_numbers


def test_a_placeholder_reads_in_the_reporting_currency():
    entry = {"value": 2.894e12}
    assert format_figure(entry) == "28,940.00 亿美元"
    assert format_figure(entry, "TWD") == "28,940.00 亿新台币"
    assert format_figure({"value": 0.561, "ratio": True}, "TWD") == "56.1%"


def test_amounts_are_read_in_any_reporting_currency():
    got = [(n["kind"], n["value"]) for n in text_numbers("营收 28,943 亿新台币，每股 45.25 新台币，资本开支 3.5 百万瑞士法郎，毛利率 56.1%，市盈率 20 倍，300 万辆")]
    assert got == [("amount", 2.8943e12), ("amount", 45.25), ("amount", 3.5e6), ("ratio", 0.561), ("multiple", 20.0)]


def test_the_lookup_knows_what_each_task_has_already_read():
    assert brief_path("trends") == "briefs/trends.md" and needs_path("trends") == "analysis/needs-trends.json"
    assert brief_path("q1734567890123") == "answers/q1734567890123/brief.md"
    assert brief_path("memo") == "memo/brief.md" and needs_path("memo") == "memo/needs.json"


def test_an_answer_says_what_the_material_does_not_cover(tmp_path, monkeypatch):
    from src.company_research import question

    folder = tmp_path / "answers" / "q1734567890123"
    folder.mkdir(parents=True)
    (folder / "question.json").write_text(json.dumps({"question": "q?"}))
    (folder / "draft.json").write_text(json.dumps({"claims": []}))
    (folder / "notes.json").write_text(json.dumps({"checked": True, "open": ["2023 年的分部利润"]}))
    monkeypatch.setattr(question, "numbered", lambda root, claims: ([], [], []))
    out = question.render_answer(tmp_path, "q1734567890123")
    assert "没有覆盖的部分" in out["markdown"] and "2023 年的分部利润" in out["markdown"]
