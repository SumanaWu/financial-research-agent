"""``discuss.run``: two sides, one round of replies, a ruling by neither."""

from __future__ import annotations

import json

import pytest

from .test_driver import Immediate, _make_driver
from .test_open_workflows import ROLES, ok

SCRIPT = """export const meta = { name: 'debate', description: 'd' }
return await discuss.run({
  question: '要不要加仓', evidence: '[e1] 收入增长 12%\\n[e2] 毛利率下降 3 个百分点', ids: ['e1', 'e2'],
  sides: [{ key: 'for', stance: '应该加仓', by: 'equity-analyst' }, { key: 'against', stance: '不应该加仓', by: 'research-editor' }],
  judge: 'verifier', choices: ['加仓', '不动'],
})"""


def opening(*points, needs=()):
    return ok({"points": [{"text": t, "sources": s} for t, s in points], "needs": list(needs)})


def replies(*answers):
    return ok({"answers": [{"point": p, "stance": st, "text": t, "sources": s} for p, st, t, s in answers]})


def ruling(decision="不动", sources=("e2",)):
    return ok({"decision": decision, "reason": "利润率在降", "sources": list(sources), "strongest_objection": "收入仍在增长", "wrong_if": ["毛利率回升"]})


async def _run(behaviors):
    driver, _, dispatcher, backend = await _make_driver(SCRIPT, subagent_types=ROLES, behaviors=behaviors)
    await driver.run()
    return json.loads(backend.writes[f"{driver.base_rel}/result.json"]), dispatcher.calls


@pytest.mark.asyncio
async def test_conceded_points_are_settled_and_the_rest_is_ruled_on() -> None:
    result, calls = await _run([
        opening(("收入在增长", ["e1"]), needs=["分部数据"]), opening(("毛利率在降", ["e2"]), ("估值太贵", [])),
        replies(("against1", "concede", "确实在降", ["e2"])), replies(("for1", "rebut", "增速会放缓", [])),
        ruling(),
    ])
    assert result["status"] == "done" and result["ruling"]["decision"] == "不动" and len(calls) == 5
    assert [p["id"] for p in result["agreed"]] == ["against1"] and [p["id"] for p in result["open"]] == ["for1"]
    # A point without a source is out, and a rebuttal without one is no answer.
    assert result["dropped"] == 1 and result["open"][0]["answer"] is None and "估值太贵" not in calls[4]["prompt"]
    assert result["needs"] == ["分部数据"] and "分部数据" in calls[4]["prompt"]
    # Neither side sees the other before it has opened.
    assert "毛利率在降" not in calls[0]["prompt"] and "收入在增长" in calls[3]["prompt"]


@pytest.mark.asyncio
async def test_a_ruling_outside_the_choices_or_without_evidence_is_asked_again_then_left_open() -> None:
    result, calls = await _run([
        opening(("收入在增长", ["e1"])), opening(("毛利率在降", ["e2"])), replies(), replies(),
        ruling("观望"), ruling(sources=("e9",)),
    ])
    assert result["status"] == "partial" and result["ruling"] is None and len(calls) == 6


@pytest.mark.asyncio
async def test_with_nothing_argued_there_is_nothing_to_rule_on() -> None:
    failed = Immediate({"success": False, "error": "KeyError"})
    result, _ = await _run([failed] * 4)
    assert result["status"] == "blocked"
