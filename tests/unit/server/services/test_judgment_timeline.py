from src.server.services.company_research import build_timeline


def test_a_judgment_is_followed_from_proposal_through_each_review():
    versions = [
        {"thread_id": "v1", "as_of": "2024-12-31", "version": 1, "decisions": {"J1": "adopted", "J2": "rejected"},
         "judgments": {"items": [
             {"id": "J1", "kind": "new", "statement": "服务增长快于硬件。"},
             {"id": "J2", "kind": "new", "statement": "毛利率见顶。"},
         ]}},
        {"thread_id": "v2", "as_of": "2025-03-31", "version": 2, "decisions": {"R1": "adopted"},
         "judgments": {"items": [
             {"id": "R1", "kind": "review", "base_id": "J1", "statement": "服务增长快于硬件。", "verdict": "weaken", "reason": "放缓。", "proposed_statement": "服务增长放缓但仍快于硬件。"},
             {"id": "J3", "kind": "new", "statement": "回购力度下降。"},
         ]}},
        {"thread_id": "v3", "as_of": "2025-06-30", "version": 3, "decisions": {}, "judgments": {"items": [
            {"id": "R1", "kind": "review", "base_id": "J1", "statement": "服务增长放缓但仍快于硬件。", "verdict": "support", "reason": "回升。"},
        ]}},
        {"thread_id": "v4", "as_of": "2025-09-30", "version": 4, "decisions": {}, "judgments": None},
    ]
    lines = {line["id"]: line for line in build_timeline(versions)}
    assert list(lines) == ["J1", "J2", "J3"]
    j1 = lines["J1"]
    assert [e["kind"] for e in j1["events"]] == ["proposed", "review", "review"]
    assert j1["events"][0]["decision"] == "adopted" and j1["events"][1]["verdict"] == "weaken"
    assert j1["counts"] == {"weaken": 1, "support": 1}
    # The adopted rewrite becomes the judgment's current wording.
    assert j1["statement"] == "服务增长放缓但仍快于硬件。"
    assert lines["J2"]["events"][0]["decision"] == "rejected"
