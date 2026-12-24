"""Subagents asking each other (Phase 7 step 8)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ptc_agent.agent.middleware.background_subagent import teammate as mod
from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.context import current_background_tool_call_id
from ptc_agent.agent.middleware.background_subagent.teammate import TeammateDesk, create_team_tools, give_team_tools

from .test_driver import FakeDispatcher, Hang, Immediate, RecordingRegistry

ROLES = ["data-prep", "research", "equity-analyst", "verifier"]


async def _desk(behaviors=None):
    registry = RecordingRegistry()
    dispatcher = FakeDispatcher(registry, behaviors, subagent_types=ROLES)
    desk = TeammateDesk(Board(thread_id="t1"))
    desk.bind(dispatcher)

    async def asker(name: str, role: str = "equity-analyst"):
        return await registry.register(tool_call_id=name, description="d", prompt="p", subagent_type=role, run_id="r1")

    async def ask(as_call: str, question: str, **kw):
        token = current_background_tool_call_id.set(as_call)
        try:
            return await desk.ask(question=question, **{"role": "data-prep", **kw})
        finally:
            current_background_tool_call_id.reset(token)

    return desk, dispatcher, asker, ask


@pytest.mark.asyncio
async def test_a_teammate_answers_and_the_board_remembers() -> None:
    desk, dispatcher, asker, ask = await _desk([Immediate({"success": True, "result": "分部收入在 data/segments.csv"})])
    a = await asker("a1")
    await asker("a2")
    first = await ask("a1", "苹果 2024 财年分部收入", inputs=["data/raw.csv"])
    again = await ask("a2", "苹果 2024 财年分部收入")
    assert "data/segments.csv" in first and "Already answered" in again and len(dispatcher.calls) == 1
    call = dispatcher.calls[0]
    assert call["subagent_type"] == "data-prep" and "data/raw.csv" in call["prompt"] and call["owner_task_id"] == a.task_id
    assert desk.log[0]["status"] == "answered"


@pytest.mark.asyncio
async def test_the_same_question_asked_twice_at_once_is_one_dispatch() -> None:
    _, dispatcher, asker, ask = await _desk()
    await asker("a1")
    await asker("a2")
    answers = await asyncio.gather(ask("a1", "同一个问题"), ask("a2", "同一个问题"))
    assert len(dispatcher.calls) == 1 and answers[0] == answers[1]


@pytest.mark.asyncio
async def test_a_helper_cannot_ask_and_nobody_asks_a_verifier() -> None:
    desk, dispatcher, asker, ask = await _desk()
    await asker("a1")
    await ask("a1", "第一个问题")
    assert "cannot ask another" in await ask(dispatcher.tasks[0].tool_call_id, "再转问别人")
    assert "cannot be asked" in await ask("a1", "请核验我的结论", role="verifier")
    assert "cannot be asked" in await ask("a1", "问一个不存在的角色", role="nobody")
    assert len(dispatcher.calls) == 1


@pytest.mark.asyncio
async def test_questions_are_limited_per_asker_and_per_run() -> None:
    desk, dispatcher, asker, ask = await _desk()
    await asker("a1")
    for i in range(mod.MAX_PER_ASKER):
        assert "answers" in await ask("a1", f"问题 {i}")
    assert "no more questions" in await ask("a1", "再来一个")
    desk._asked["run:turn"] = mod.MAX_PER_RUN
    await asker("a2")
    assert "no more questions" in await ask("a2", "换个人问")


@pytest.mark.asyncio
async def test_a_slow_helper_is_stopped_and_the_question_stays_open(monkeypatch) -> None:
    monkeypatch.setattr(mod, "HELP_TIMEOUT_S", 0.05)
    desk, dispatcher, asker, ask = await _desk([Hang(asyncio.Event())])
    await asker("a1")
    assert "No answer" in await ask("a1", "很慢的问题")
    await asyncio.sleep(0)
    assert dispatcher.tasks[0].cancelled and [e["text"] for e in await desk.board.open_requests()] == ["很慢的问题"]


@pytest.mark.asyncio
async def test_a_finished_teammate_is_asked_with_its_own_work_in_view() -> None:
    desk, dispatcher, asker, ask = await _desk([Immediate({"success": True, "result": "我把口径定为 GAAP"})])
    await asker("a1")
    await ask("a1", "准备数据")
    mate = dispatcher.tasks[0]
    mate.result = {"success": True, "result": "我把口径定为 GAAP"}
    await ask("a1", "为什么用这个口径？", role=None, task_id=mate.task_id)
    assert "我把口径定为 GAAP" in dispatcher.calls[1]["prompt"] and dispatcher.calls[1]["subagent_type"] == "data-prep"


def test_only_open_work_gets_the_tools_and_a_checker_cannot_ask() -> None:
    def spec(name, *tools):
        return {"name": name, "tools": [SimpleNamespace(name=t) for t in tools]}

    specs = [spec("research", "WebSearch"), spec("verifier", "ExecuteCode", "Read"), spec("sec-analyst", "Read")]
    give_team_tools(specs, TeammateDesk(Board(thread_id="t1")))
    names = [[t.name for t in s["tools"]] for s in specs]
    assert names == [["WebSearch", "AskTeammate", "TeamBoard"], ["ExecuteCode", "Read", "TeamBoard"], ["Read"]]


def test_a_subagent_is_told_whom_it_can_ask() -> None:
    def spec(name, *tools, about="does things. More. Rest."):
        tool = lambda n: type("T", (), {"name": n})()  # noqa: E731
        return {"name": name, "description": about, "system_prompt": "You are.", "tools": [tool(t) for t in tools]}

    writer, data, checker, closed = specs = [
        spec("equity-analyst", "WebSearch"), spec("data-prep", "ExecuteCode", about="Fetches figures. Saves files. Never seen."),
        spec("verifier", "ExecuteCode"), spec("sec-analyst", "Read"),
    ]
    give_team_tools(specs, TeammateDesk(Board(thread_id="t1")))
    assert "- data-prep: Fetches figures. Saves files\n" in writer["system_prompt"]
    # Never itself, and never a checker.
    assert "- equity-analyst" not in writer["system_prompt"] and "- verifier" not in writer["system_prompt"]
    assert "- equity-analyst" in data["system_prompt"]
    assert checker["system_prompt"] == closed["system_prompt"] == "You are."


@pytest.mark.asyncio
async def test_the_board_tool_posts_and_reads() -> None:
    desk, _, _, _ = await _desk()
    _, board = create_team_tools(desk)
    assert "nothing" in await board.ainvoke({"action": "read"})
    posted = await board.ainvoke({"action": "post", "findings": [{"text": "微软资本开支 444.77 亿美元", "sources": ["https://sec.gov/x"]}], "needs": ["谷歌的数字"]})
    assert "b1 (sourced)" in posted and "b2 (open)" in posted
    assert "444.77" in await board.ainvoke({"action": "read", "query": "微软"})
    assert "Error" in await board.ainvoke({"action": "erase"})


@pytest.mark.asyncio
async def test_a_question_asked_inside_a_workflow_shows_in_its_log() -> None:
    desk, dispatcher, asker, ask = await _desk()
    run = await asker("run", role="workflow")
    a = await asker("a1")
    a.owner_task_id = run.task_id
    lines: list[str] = []

    async def note(line: str) -> None:
        lines.append(line)

    run.on_note = note
    await ask("a1", "苹果 2024 财年分部收入")
    assert len(lines) == 1 and lines[0].startswith("[ask]") and "data-prep: 苹果" in lines[0]
