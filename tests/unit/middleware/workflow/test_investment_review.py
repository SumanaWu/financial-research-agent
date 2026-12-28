"""``investment-review``: program data, two analysts, one round of argument, a checked conclusion."""

from __future__ import annotations

import json

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.driver import WorkflowRunError
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import PrebuiltWorkflowRegistry
from ptc_agent.agent.middleware.background_subagent.workflow.registry import WorkflowCatalog
from src.server.services import open_data

from .test_discuss_library import opening, replies, ruling
from .test_driver import _make_driver
from .test_open_workflows import ROLES
from .test_team_workflow import answer, found, receipts

CATALOG = WorkflowCatalog(prebuilt=PrebuiltWorkflowRegistry())
BRIEF = {
    "data": [{"text": "KO 营收 133.80 亿美元", "sources": ["https://sec.gov/ko"]}, {"text": "模拟账户没有持有 KO", "sources": ["模拟账户"]}],
    "held": None, "gaps": [], "review_on": "2027-02-03", "price": 94.07, "account": {"cash": 60_000.0, "equity": 100_000.0, "limits": {"max_position": 0.1, "min_cash": 0.05}},
}


async def _run(monkeypatch, behaviors, brief=BRIEF, **params):
    asked = []

    async def call(name, args, user_id):
        asked.append((name, args, user_id))
        return {**brief, "count": len(brief.get("data", [])), "source": "sec"} if "error" not in brief else brief

    monkeypatch.setattr(open_data, "call", call)
    entry = CATALOG.shipped("investment-review")
    driver, _, dispatcher, backend = await _make_driver(
        entry.script, source="builtin", card=entry.card, catalog=CATALOG, subagent_types=ROLES, script_args={"symbol": "ko", **params}, behaviors=behaviors,
    )
    if isinstance(behaviors, dict):  # by who was sent: some run side by side
        send = dispatcher.dispatch

        async def by_label(**kwargs):
            dispatcher.behaviors = [behaviors[kwargs["description"]]] * (len(dispatcher.calls) + 1)
            return await send(**kwargs)

        dispatcher.dispatch = by_label
    await driver.run()
    return json.loads(backend.writes[f"{driver.base_rel}/result.json"]), dispatcher.calls, asked, backend


STAGES = [
    found("市盈率 25 倍", "https://sec.gov/10q"), found("新任 CFO 上任", "https://sec.gov/8k"),
    opening(("收入在增长", ["b1"])), opening(("估值不便宜", ["b3"])), replies(("pass1", "qualify", "高于自身均值", ["b3"])), replies(("buy1", "concede", "确实增长", ["b1"])),
]


@pytest.mark.asyncio
async def test_a_decision_is_argued_ruled_on_and_checked(monkeypatch) -> None:
    result, calls, asked, backend = await _run(monkeypatch, [
        *STAGES, ruling("不买", ("b3",)), answer(("不买：市盈率 25 倍", ["b3"]), ("最强的反对意见是营收 133.80 亿美元仍在增长", ["b1"])), receipts(True, True),
    ])
    assert asked == [("decision_brief", {"symbol": "KO"}, "user-1")]
    assert result["status"] == "done" and result["decision"] == "不买" and result["review_on"] == "2027-02-03" and result["objection"]
    # 10% of the account, since that is less than the cash above its floor.
    assert result["account_room_usd"] == 10_000 and "25 倍" in backend.writes[result["file"]]
    assert [c["subagent_type"] for c in calls] == ["equity-analyst", "research", "equity-analyst", "research-editor", "equity-analyst", "research-editor", "research-editor", "equity-analyst", "verifier"]
    # The analysts get the program's figures with ids to cite, not a task to fetch them.
    assert all("[b1]" in c["prompt"] and "133.80" in c["prompt"] for c in calls[:2])
    assert result["argued"] == 2 and result["conceded"] == 1


@pytest.mark.asyncio
async def test_one_analyst_can_judge_alone_and_is_checked_all_the_same(monkeypatch) -> None:
    result, calls, *_ = await _run(monkeypatch, [
        found("市盈率 25 倍", "https://sec.gov/10q"), ruling("不买", ("b3",)), answer(("不买：市盈率 25 倍", ["b3"])), receipts(True),
    ], mode="quick")
    assert result["status"] == "done" and result["decision"] == "不买" and "views" not in result and "argued" not in result
    assert [c["subagent_type"] for c in calls] == ["equity-analyst", "equity-analyst", "equity-analyst", "verifier"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("alone", "decision"), [("买入", None), ("不买", "不买")])
async def test_side_by_side_neither_way_of_judging_outvotes_the_other(monkeypatch, alone, decision) -> None:
    said = {"独立判断": ruling(alone, ("b3",)), "裁定": ruling("不买", ("b3",))}
    result, calls, _, backend = await _run(monkeypatch, {
        **said, "业务与估值": STAGES[0], "消息与催化": STAGES[1], "buy": STAGES[2], "pass": STAGES[3], "buy 回应": STAGES[4], "pass 回应": STAGES[5],
        "结论": answer(("市盈率 25 倍", ["b3"])), "Verify 结论": receipts(True),
    }, mode="both")
    assert result["status"] == "done" and result["decision"] == decision
    assert [(v["by"], v["decision"]) for v in result["views"]] == [("独立判断", alone), ("正反讨论", "不买")]
    # Judged from the same evidence, without hearing the argument.
    judge = next(c for c in calls if c["description"] == "独立判断")
    assert "[b3]" in judge["prompt"] and "对方" not in judge["prompt"]
    # Both are asked for in the report, each under its own name, agreeing or not.
    writer = next(c for c in calls if c["description"] == "结论")
    assert f"独立判断：{alone}；正反讨论：不买" in writer["prompt"] and "不合并" in writer["prompt"]
    if decision is None:
        assert "reason" not in result and "两种判断不一致" in result["file"]


@pytest.mark.asyncio
async def test_what_is_held_changes_what_can_be_decided(monkeypatch) -> None:
    result, calls, _, _ = await _run(monkeypatch, [*STAGES, ruling("买入"), ruling("买入")], brief={**BRIEF, "held": {"value": 9_000}})
    # "buy" is not open to someone who already holds it.
    assert result["status"] == "partial" and "decision" not in result and "加仓" in calls[-1]["prompt"]


@pytest.mark.asyncio
async def test_without_data_nobody_is_asked(monkeypatch) -> None:
    result, calls, _, _ = await _run(monkeypatch, [], brief={"error": "not_found", "detail": "no US quote for KO"})
    assert result["status"] == "blocked" and "no US quote" in result["summary"] and calls == []


@pytest.mark.asyncio
async def test_a_workflow_without_the_permission_gets_no_data(monkeypatch) -> None:
    script = "export const meta = { name: 'x', description: 'd' }\nreturn await act('data', { call: 'quotes', args: { symbols: ['KO'] } })"
    driver, *_ = await _make_driver(script, subagent_types=ROLES)
    with pytest.raises(WorkflowRunError, match="data.read"):
        await driver.run()
