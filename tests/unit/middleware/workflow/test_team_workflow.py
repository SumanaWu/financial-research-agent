"""The ``team`` workflow: planned, run, planned again, checked."""

from __future__ import annotations

import json

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.declarative import compile_plan, plan_problems
from ptc_agent.agent.middleware.background_subagent.workflow.dry_run import rehearse
from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import PrebuiltWorkflowRegistry
from ptc_agent.agent.middleware.background_subagent.workflow.registry import WorkflowCatalog

from .test_driver import Immediate, _make_driver
from .test_open_workflows import ROLES, ok

CATALOG = WorkflowCatalog(prebuilt=PrebuiltWorkflowRegistry())
STEP = {"id": "msft", "by": "data-prep", "goal": "取微软 2024 财年资本开支", "deliverable": "findings"}
OTHER = {"id": "aapl", "by": "data-prep", "goal": "取苹果 2024 财年资本开支", "deliverable": "findings"}


def found(text: str, url: str, **more):
    return ok({"status": "done", "summary": text, "findings": [{"text": text, "sources": [url]}], **more})


def answer(*claims):
    return ok({"status": "done", "claims": [{"text": t, "sources": s} for t, s in claims], "open_questions": []})


def receipts(*good):
    return ok({"results": [{"claim": i, "ok": g, **({} if g else {"problem": "没有依据"})} for i, g in enumerate(good)], "issues": []})


async def _run(behaviors, **params):
    entry = CATALOG.shipped("team")
    driver, _, dispatcher, backend = await _make_driver(
        entry.script, source="builtin", card=entry.card, catalog=CATALOG, subagent_types=ROLES,
        script_args={"goal": "比较微软和苹果的资本开支", **params}, behaviors=behaviors,
    )
    await driver.run()
    return json.loads(backend.writes[f"{driver.base_rel}/result.json"]), dispatcher.calls, backend


@pytest.mark.asyncio
async def test_a_plan_runs_and_its_answer_passes_the_gate() -> None:
    result, calls, backend = await _run([
        ok({"approach": "并行取数", "title": "资本开支对比", "steps": [STEP, OTHER], "writer": "verifier"}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"), found("苹果资本开支 94.47 亿美元", "https://sec.gov/aapl"),
        answer(("微软 444.77 亿美元，苹果 94.47 亿美元", ["b1", "b2"])), receipts(True),
    ])
    assert result["status"] == "done" and result["checked"] and result["replans"] == 0
    assert "444.77 亿美元" in result["answer"] and "https://sec.gov/msft" in result["answer"]
    # The checker is never the writer, whatever the plan says.
    assert [c["subagent_type"] for c in calls] == ["general-purpose", "data-prep", "data-prep", "equity-analyst", "verifier"]
    assert result["file"] in backend.writes and "资本开支对比" in backend.writes[result["file"]]
    # What ran can be saved as a workflow as it is.
    plan = {**result["plan"], "name": "capex", "purpose": "p", "permissions": ["output.write"]}
    assert plan_problems(plan, roles=ROLES) == [] and "plan.run" in compile_plan(plan)


@pytest.mark.asyncio
async def test_a_plan_that_cannot_run_is_sent_back_once_with_the_reasons() -> None:
    bad = {**STEP, "by": "bloomberg"}
    result, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [bad]}), ok({"approach": "a", "title": "t", "steps": [STEP]}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"), answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ])
    assert "bloomberg" in calls[1]["prompt"] and result["status"] == "done"
    result, calls, _ = await _run([ok({"approach": "a", "title": "t", "steps": [bad]})] * 2)
    assert result["status"] == "blocked" and len(calls) == 2


@pytest.mark.asyncio
async def test_one_sentence_where_a_list_belongs_does_not_cost_another_plan() -> None:
    loose = {**OTHER, "id": "sum", "needs": "msft", "acceptance": "每个数字都有来源"}
    result, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [{**STEP, "acceptance": ""}, loose]}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"), found("苹果资本开支 94.47 亿美元", "https://sec.gov/aapl"),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ])
    assert result["status"] == "done" and [c["subagent_type"] for c in calls].count("general-purpose") == 1
    steps = {s["id"]: s for s in result["plan"]["steps"]}
    assert steps["sum"]["needs"] == ["msft"] and steps["sum"]["acceptance"] == ["每个数字都有来源"] and steps["msft"]["acceptance"] == []


@pytest.mark.asyncio
async def test_a_gap_is_filled_by_another_role_before_the_answer_without_a_new_plan() -> None:
    result, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [STEP]}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft", needs=[{"what": "微软管理层对 2025 财年投入的说法", "by": "data-prep", "blocks": True}, {"what": "苹果同期资本开支", "blocks": True}]),
        found("微软预计继续增加", "https://msft.com/call", needs=["苹果同期资本开支"]),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ])
    assert [c["subagent_type"] for c in calls] == ["general-purpose", "data-prep", "research", "equity-analyst", "verifier"]
    fill = calls[2]["prompt"]
    assert calls[2]["call_limit"] == 20 and calls[1]["call_limit"] is None
    # Whoever reported the gap has already looked; it is told what is missing and what was done.
    assert "微软管理层对 2025 财年投入的说法" in fill and "苹果同期资本开支" in fill and "444.77 亿美元" in fill
    assert "微软预计继续增加" in calls[3]["prompt"]
    # What the second one could not find either is reported, not planned for again.
    assert result["replans"] == 0 and result["needs"] == ["苹果同期资本开支"]
    assert result["filled"] == [{"id": "msft-fill1", "for": "msft", "by": "research", "status": "done"}]
    assert [s["id"] for s in result["plan"]["steps"]] == ["msft", "answer", "file"]


@pytest.mark.asyncio
async def test_sources_that_disagree_go_back_to_the_filing_and_what_waits_gets_the_outcome() -> None:
    later = {"id": "read", "by": "research", "goal": "说明差异原因", "needs": ["msft"], "deliverable": "findings"}
    result, calls, _ = await _run([
        found("微软资本开支 444.77 亿美元", "https://x.com/a", conflicts=["数据商 A 写 444.77 亿美元，B 写 557 亿美元"]),
        found("申报写 444.77 亿美元", "https://sec.gov/msft"), found("口径不同", "https://sec.gov/msft2"),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ], steps=[STEP, later])
    # The caller's steps need no planner, and the step that waits starts after the fill.
    assert [c["subagent_type"] for c in calls] == ["data-prep", "data-prep", "research", "equity-analyst", "verifier"]
    assert "557 亿美元" in calls[1]["prompt"] and "申报写 444.77 亿美元" in calls[2]["prompt"]
    assert result["conflicts"] == [] and result["status"] == "done"


@pytest.mark.asyncio
async def test_nobody_is_sent_after_what_does_not_stop_the_step_or_is_already_at_the_original() -> None:
    """What a company does not disclose, and a figure beside its restatement, both filed."""
    def figure(value):
        return {"text": f"微软资本开支 {value} 亿美元", "sources": ["https://www.sec.gov/a", "https://www.sec.gov/b"][:1 if value > 500 else 2], "entity": "微软", "metric": "资本开支", "period": "FY2024", "value": value, "unit": "亿美元"}

    result, calls, _ = await _run([
        ok({"status": "done", "summary": "s", "findings": [figure(444.77), figure(557.0)], "needs": ["分部级拆分，10-K 没有披露", {"what": "管理层的看法", "by": "research"}]}),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ], steps=[STEP])
    assert "filled" not in result and result["replans"] == 0 and [c["subagent_type"] for c in calls].count("research") == 0
    # They are told, not hidden.
    assert len(result["needs"]) == 2 and "557" in result["conflicts"][0]


@pytest.mark.asyncio
async def test_fills_stop_at_the_run_s_cap() -> None:
    steps = [{**STEP, "id": f"s{i}"} for i in range(8)]
    lacking = [found(f"数字 {i}", f"https://x.com/{i}", needs=[{"what": f"缺 {i}", "by": "research", "blocks": True}]) for i in range(8)]
    result, calls, _ = await _run([*lacking, *[found("补到了", "https://y.com/z")] * 6, answer(("数字 1", ["b1"])), receipts(True)], steps=steps, budget="small")
    assert len(result["filled"]) == 6 and len(result["needs"]) == 2


@pytest.mark.asyncio
async def test_it_stops_planning_at_its_budget_and_delivers_with_the_gap_named() -> None:
    def failed():
        return Immediate({"success": False, "error": "KeyError"})

    result, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [STEP, OTHER]}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"), failed(), failed(),
        ok({"approach": "b", "title": "t", "steps": [{**OTHER, "id": "aapl2", "by": "research"}]}), failed(), failed(),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ])
    assert result["replans"] == 1 and result["status"] == "partial" and any("aapl" in g for g in result["gaps"])
    assert "没有完成" in result["answer"]
    small, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [STEP, OTHER]}),
        found("微软资本开支 444.77 亿美元", "https://x.com/a"), failed(), failed(),
        answer(("微软 444.77 亿美元", ["b1"])), receipts(True),
    ], budget="small")
    assert small["replans"] == 0 and [c["subagent_type"] for c in calls].count("general-purpose") == 1


@pytest.mark.asyncio
async def test_a_comparison_is_a_table_and_a_wrong_figure_costs_one_cell() -> None:
    def cell(who, value):
        return {"text": f"{who}资本开支 {value}", "sources": ["b1", "b2"], "cell": {"table": "对比", "row": "资本开支", "col": who, "value": value}}

    result, calls, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [STEP, OTHER]}),
        found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"), found("苹果资本开支 94.47 亿美元", "https://sec.gov/aapl"),
        ok({"status": "done", "claims": [cell("微软", "444.77 亿美元"), cell("苹果", "99.9 亿美元"),
                                         {"text": "微软投入更多", "sources": ["b1", "b2"]}]}),
        receipts(True, False, True), ok({"fixes": []}),
    ])
    assert "**对比**" in result["answer"] and "| 资本开支 | 444.77 亿美元[1][2] |" in result["answer"]
    assert "99.9" not in result["answer"].split("## 未能核实")[0] and any("99.9" in x for x in result["removed"])
    assert '"cell"' in calls[3]["prompt"]


@pytest.mark.asyncio
async def test_a_figure_nothing_supports_does_not_reach_the_reader() -> None:
    result, _, _ = await _run([
        ok({"approach": "a", "title": "t", "steps": [STEP]}), found("微软资本开支 444.77 亿美元", "https://sec.gov/msft"),
        answer(("微软 444.77 亿美元", ["b1"]), ("微软明年 900 亿美元", ["b1"])), receipts(True, True),
        ok({"fixes": [{"index": 1, "text": "微软明年 900 亿美元", "sources": ["b1"]}]}), receipts(True, True),
    ])
    assert "900" not in result["answer"].split("## 未能核实")[0] and result["removed"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "params"), [
    ("team", {"goal": "比较两家公司", "steps": [STEP, {**OTHER, "needs": ["msft"], "deliverable": "claims"}]}),
    ("research-challenge", {"research": "206ca09e-3473-464c-b4c9-1926eb0b5026"}),
])
async def test_shipped_open_workflows_pass_their_rehearsal(name, params) -> None:
    entry = CATALOG.shipped(name)
    report = await rehearse(entry.script, params, card=entry.card, source="builtin", roles=ROLES, catalog=CATALOG)
    assert report["ok"], report
    assert not any(v.startswith("整个流程失败") for v in report["when_a_step_fails"].values()), report


@pytest.mark.asyncio
async def test_a_dispute_the_original_did_not_settle_gets_one_ruling() -> None:
    same = {"entity": "MSFT", "metric": "capex", "period": "FY2024", "unit": "亿美元"}

    def figure(value, url, **more):
        return ok({"status": "done", "summary": "s", "findings": [{"text": f"资本开支 {value} 亿美元", "sources": [url], "value": value, **same}], **more})

    entry = CATALOG.shipped("team")
    driver, _, dispatcher, backend = await _make_driver(
        entry.script, source="builtin", card=entry.card, catalog=CATALOG, subagent_types=[*ROLES, "arbiter"],
        script_args={"goal": "微软资本开支", "steps": [STEP, OTHER], "budget": "small"},
        behaviors=[
            figure(444.77, "https://sec.gov/msft"), figure(557, "https://x.com/a"),
            # The one sent to the original could not get it either.
            Immediate({"success": False, "error": "KeyError"}), Immediate({"success": False, "error": "KeyError"}),
            ok({"rulings": [{"conflict": 0, "keep": "b1", "reject": "b2", "why": "b1 是公司申报，b2 是网页转述"}]}),
            answer(("微软资本开支 444.77 亿美元", ["b1"])), receipts(True),
        ],
    )
    await driver.run()
    result = json.loads(backend.writes[f"{driver.base_rel}/result.json"])
    roles = [c["subagent_type"] for c in dispatcher.calls]
    assert roles.count("arbiter") == 1 and roles.index("arbiter") < roles.index("equity-analyst")
    assert result["conflicts"] == [] and "来源之间有出入" not in result["answer"] and "444.77" in result["answer"]
