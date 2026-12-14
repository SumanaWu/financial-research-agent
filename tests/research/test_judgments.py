"""Core judgments: citation filtering, review verdicts and the confirmed set."""

import json

from test_pipeline import ACC, bundle

from src.company_research.cli import finalize, prepare, write
from src.company_research.core import confirmed_judgments, filter_judgments

ALLOWED = {f"{ACC}#mdna-p1", f"{ACC}#risk-p1"}
BASE = [
    {"id": "J1", "statement": "Services grow fast.", "sources": ["old#p1"]},
    {"id": "J2", "statement": "Cash is strong.", "sources": ["old#p2"]},
    {"id": "J3", "statement": "Margins are stable.", "sources": ["old#p3"]},
]


def test_candidates_need_a_statement_and_known_sources():
    items, dropped = filter_judgments(
        [
            {"statement": " Services grow faster. ", "sources": [f"{ACC}#mdna-p1", f"{ACC}#mdna-p1"]},
            {"statement": "Invented.", "sources": [f"{ACC}#mdna-p99"]},
            {"statement": "", "sources": [f"{ACC}#mdna-p1"]},
            {"statement": "No sources.", "sources": []},
        ],
        [],
        ALLOWED,
    )
    assert dropped == 3
    assert items == [
        {"id": "J1", "kind": "new", "statement": "Services grow faster.", "sources": [f"{ACC}#mdna-p1"]}
    ]


def test_reviews_must_name_a_base_judgment_and_a_valid_verdict():
    items, dropped = filter_judgments(
        [],
        [
            {"base_id": "J1", "verdict": "weaken", "reason": "Slower.", "proposed_statement": "Services slow.", "sources": [f"{ACC}#mdna-p1"]},
            {"base_id": "J2", "verdict": "insufficient", "reason": "Nothing new.", "sources": []},
            {"base_id": "J9", "verdict": "support", "reason": "?", "sources": [f"{ACC}#mdna-p1"]},
            {"base_id": "J3", "verdict": "maybe", "reason": "?", "sources": [f"{ACC}#mdna-p1"]},
            {"base_id": "J3", "verdict": "support", "reason": "No evidence.", "sources": []},
        ],
        ALLOWED,
        BASE,
    )
    assert dropped == 3
    assert [(i["id"], i["base_id"], i["verdict"]) for i in items] == [("R1", "J1", "weaken"), ("R2", "J2", "insufficient")]
    assert items[0]["proposed_statement"] == "Services slow."
    assert items[1]["proposed_statement"] == "Cash is strong."  # no suggestion keeps the wording


def test_confirmed_set_follows_the_users_decisions():
    items, _ = filter_judgments(
        [{"statement": "Wearables shrink.", "sources": [f"{ACC}#risk-p1"]}],
        [
            {"base_id": "J1", "verdict": "weaken", "reason": "Slower.", "proposed_statement": "Services slow.", "sources": [f"{ACC}#mdna-p1"]},
            {"base_id": "J2", "verdict": "mixed", "reason": "Both.", "proposed_statement": "Cash is volatile.", "sources": [f"{ACC}#mdna-p1"]},
        ],
        ALLOWED,
        BASE,
    )
    assert confirmed_judgments(items, {}, BASE) == [BASE[2]]  # only the unreviewed one carries
    confirmed = confirmed_judgments(items, {"J4": "adopted", "R1": "adopted", "R2": "rejected"}, BASE)
    by_id = {j["id"]: j for j in confirmed}
    assert set(by_id) == {"J1", "J2", "J3", "J4"} and len(confirmed) == 4
    assert by_id["J2"] == {"id": "J2", "statement": "Cash is strong.", "sources": ["old#p2"], "verdict": "mixed"}
    assert by_id["J1"]["statement"] == "Services slow." and by_id["J1"]["sources"] == [f"{ACC}#mdna-p1"]
    assert by_id["J4"]["statement"] == "Wearables shrink."  # numbered after the base set


def test_finalize_writes_judgments_and_reports_them(tmp_path):
    bundle(tmp_path)
    prepare(tmp_path, xlsx_scripts=None)
    (tmp_path / "analysis").mkdir()
    write(tmp_path / "analysis" / "business.json", {"claims": [{"text": "Designs phones.", "sources": [f"{ACC}#business-p1"]}]})
    write(
        tmp_path / "analysis" / "judgments.json",
        {
            "candidates": [
                {"statement": "Competition pressures margins.", "sources": [f"{ACC}#risk-p1"]},
                {"statement": "Invented.", "sources": ["nope"]},
            ],
            "reviews": [],
        },
    )
    result = finalize(tmp_path)
    assert result["judgments"] == 1
    saved = json.loads((tmp_path / "judgments.json").read_text())
    assert saved["dropped"] == 1 and saved["items"][0]["id"] == "J1"
    assert "Competition pressures margins." in (tmp_path / "report.html").read_text()
    assert "judgments.json" in json.loads((tmp_path / "manifest.json").read_text())


def test_a_supported_judgment_keeps_its_wording():
    items, _ = filter_judgments(
        [],
        [{"base_id": "J1", "verdict": "support", "reason": "Holds.", "proposed_statement": "Services grow fast", "sources": [f"{ACC}#mdna-p1"]}],
        ALLOWED,
        BASE,
    )
    assert items[0]["proposed_statement"] == "Services grow fast."
