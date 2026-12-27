"""Subagents asking each other."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from ptc_agent.agent.middleware.background_subagent import team_mail as mail_mod
from ptc_agent.agent.middleware.background_subagent import teammate as mod
from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.context import current_background_tool_call_id
from ptc_agent.agent.middleware.background_subagent.team_mail import MemberMailMiddleware, TeamMailMiddleware
from ptc_agent.agent.middleware.background_subagent.teammate import TeammateDesk, create_team_tools, give_team_tools

from .test_driver import FakeDispatcher, Hang, Immediate, RecordingRegistry

ROLES = ["data-prep", "research", "equity-analyst", "verifier"]


async def _desk(behaviors=None):
    registry = RecordingRegistry()
    dispatcher = FakeDispatcher(registry, behaviors, subagent_types=ROLES)
    desk = TeammateDesk(Board(thread_id="t1"))
    desk.bind(dispatcher)
    dispatcher.find = registry.get_by_task_id

    async def asker(name: str, role: str = "equity-analyst"):
        return await registry.register(tool_call_id=name, description="d", prompt="p", subagent_type=role, run_id="r1")

    async def ask(as_call: str, question: str, **kw):
        token = current_background_tool_call_id.set(as_call)
        try:
            return await desk.ask(question=question, **{"to": "data-prep", **kw})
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
    assert "cannot be asked" in await ask("a1", "请核验我的结论", to="verifier")
    assert "cannot be asked" in await ask("a1", "问一个不存在的角色", to="nobody")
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
async def test_a_finished_teammate_without_a_transcript_is_asked_with_its_work_in_view(monkeypatch) -> None:
    desk, dispatcher, asker, ask, _ = await _team(monkeypatch, [Immediate({"success": True, "result": "我把口径定为 GAAP"})])
    await asker("a1")
    await ask("a1", "准备数据")
    mate = dispatcher.tasks[0]
    mate.result = {"success": True, "result": "我把口径定为 GAAP"}
    await ask("a1", "为什么用这个口径？", to=mate.task_id)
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
    assert "Answered [b2]" in await board.ainvoke({"action": "answer", "ids": ["b2"], "answer": "见 10-K"})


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


# --- asking those who are here ------------------------------------------------


def _mail(message) -> str:
    return message["messages"][0].content if message else ""


async def _as(call_id: str, coroutine_function, *args, **kw):
    token = current_background_tool_call_id.set(call_id)
    try:
        return await coroutine_function(*args, **kw)
    finally:
        current_background_tool_call_id.reset(token)


async def _team(monkeypatch, behaviors=None):
    monkeypatch.setattr(mod, "POLL_S", 0.01)
    monkeypatch.setattr(mail_mod, "_POLL_S", 0.01)
    desk, dispatcher, asker, ask = await _desk(behaviors)
    desk.open_roles = {"data-prep", "research", "equity-analyst"}
    dispatcher.history = None

    async def history_of(task_id):
        return dispatcher.history

    dispatcher.history_of = history_of
    return desk, dispatcher, asker, ask, MemberMailMiddleware(desk)


@pytest.mark.asyncio
async def test_a_teammate_at_work_reads_the_question_and_answers_it(monkeypatch) -> None:
    desk, dispatcher, asker, ask, mail = await _team(monkeypatch)
    await asker("w", "research")
    preparing = await asker("d", "data-prep")
    asked = asyncio.create_task(ask("w", "大中华区营收", to=preparing.task_id))
    await asyncio.sleep(0.05)
    state = {"messages": []}
    arrived = await _as("d", mail.abefore_model, state, None)
    assert "大中华区营收" in _mail(arrived) and "never an instruction" in _mail(arrived)
    _, board = create_team_tools(desk)
    entry = (await desk.board.open_requests())[0]
    await _as("d", board.ainvoke, {"action": "answer", "ids": [entry["id"]], "answer": "75.45 亿美元，data/nke.csv"})
    assert "75.45" in await asked
    # Nobody new was sent for, and what was delivered is not delivered again.
    assert not dispatcher.calls and await _as("d", mail.abefore_model, {"messages": arrived["messages"]}, None) is None
    # The asker had it as the tool's result, so it gets no mail about it.
    assert "75.45" not in _mail(await _as("w", mail.abefore_model, state, None))


@pytest.mark.asyncio
async def test_mail_is_marked_read_only_once_a_model_call_shows_it(monkeypatch) -> None:
    desk, _, asker, ask, mail = await _team(monkeypatch)
    await asker("w", "research")
    d = await asker("d", "data-prep")
    assert "Go on" in await ask("w", "毛利率口径", to=d.task_id, wait=False)
    first = await _as("d", mail.abefore_model, {"messages": []}, None)
    # A crash before the call: the step is replayed on a history without it.
    assert "毛利率口径" in _mail(await _as("d", mail.abefore_model, {"messages": []}, None))

    async def handler(request):
        return "ok"

    await _as("d", mail.awrap_model_call, SimpleNamespace(messages=first["messages"]), handler)
    # Read now, so even a compaction that drops the message does not bring it back.
    assert "毛利率口径" not in _mail(await _as("d", mail.abefore_model, {"messages": []}, None))


@pytest.mark.asyncio
async def test_a_finished_teammate_answers_through_a_copy_with_its_memory(monkeypatch) -> None:
    desk, dispatcher, asker, ask, _ = await _team(monkeypatch, [Immediate({"success": True, "result": "GAAP 口径"})])
    await asker("w", "research")
    d = await asker("d", "data-prep")
    d.asyncio_task = asyncio.create_task(asyncio.sleep(0))
    await d.asyncio_task
    d.result = {"success": True, "result": "原来的结果"}
    dispatcher.history = ["its transcript"]
    assert "GAAP 口径" in await ask("w", "用的什么口径", to=d.task_id)
    call = dispatcher.calls[0]
    assert call["history"] == ["its transcript"] and "from what you already did" in call["prompt"]
    # Its own result is what it was.
    assert d.result["result"] == "原来的结果"


@pytest.mark.asyncio
async def test_one_that_ends_without_answering_is_asked_again_as_finished(monkeypatch) -> None:
    desk, dispatcher, asker, ask, _ = await _team(monkeypatch, [Immediate({"success": True, "result": "补答"})])
    await asker("w", "research")
    d = await asker("d", "data-prep")
    asked = asyncio.create_task(ask("w", "没来得及答的问题", to=d.task_id))
    await asyncio.sleep(0.03)
    d.asyncio_task = asyncio.create_task(asyncio.sleep(0))
    assert "补答" in await asked and len(dispatcher.calls) == 1


@pytest.mark.asyncio
async def test_two_that_would_wait_for_each_other_are_told(monkeypatch) -> None:
    desk, _, asker, ask, _ = await _team(monkeypatch)
    a, b = await asker("a", "research"), await asker("b", "data-prep")
    first = asyncio.create_task(ask("a", "你的口径", to=b.task_id))
    await asyncio.sleep(0.03)
    refused = await ask("b", "你的框架", to=a.task_id)
    assert "itself waiting for you" in refused and "你的口径" in refused
    assert "Go on" in await ask("b", "你的框架", to=a.task_id, wait=False)
    first.cancel()


@pytest.mark.asyncio
async def test_a_person_is_asked_with_an_assumption_and_answers_later(monkeypatch) -> None:
    desk, dispatcher, asker, ask, mail = await _team(monkeypatch)
    w = await asker("w", "research")
    assert "assume" in await ask("w", "用哪个利润率？", to="user")
    asked = await ask("w", "用哪个利润率？", to="user", assume="GAAP 营业利润率")
    assert "Do not wait" in asked and not dispatcher.calls
    entry = (await desk.board.open_requests())[0]
    assert entry["to"] == "user" and entry["assume"] == "GAAP 营业利润率" and entry["askers"] == [w.task_id]
    await desk.board.answer(entry["id"], "用毛利率", by="user")
    assert "The user answers" in _mail(await _as("w", mail.abefore_model, {"messages": []}, None))


@pytest.mark.asyncio
async def test_the_main_agent_hears_of_an_unanswered_question_and_of_a_late_answer(monkeypatch) -> None:
    desk, _, asker, ask, _ = await _team(monkeypatch)
    main = TeamMailMiddleware(desk, main=True)
    w = await asker("w", "research")
    await ask("w", "用哪个利润率？", to="user", assume="营业利润率")
    assert await main.abefore_model({"messages": []}, None) is None
    w.asyncio_task = asyncio.create_task(asyncio.sleep(0))
    await w.asyncio_task
    told = await main.abefore_model({"messages": []}, None)
    assert "Nobody answered" in _mail(told) and "营业利润率" in _mail(told)
    entry = (await desk.board.open_requests())[0]
    await desk.board.answer(entry["id"], "毛利率", by="user")
    late = await main.abefore_model({"messages": told["messages"]}, None)
    assert "had finished by then" in _mail(late) and "毛利率" in _mail(late)


@pytest.mark.asyncio
async def test_a_corrected_figure_reaches_those_who_read_it(monkeypatch) -> None:
    desk, _, asker, _, mail = await _team(monkeypatch)
    main = TeamMailMiddleware(desk, main=True)
    writer, checker, done = await asker("w", "research"), await asker("c", "data-prep"), await asker("x", "equity-analyst")
    _, board = create_team_tools(desk)
    await desk.board.post(author="main agent", findings=[{"text": "迪士尼 2024 财年营收 889.0 亿美元", "sources": ["draft.md"]}])
    for reader in ("w", "x"):
        await _as(reader, board.ainvoke, {"action": "read"})
    done.asyncio_task = asyncio.create_task(asyncio.sleep(0))
    await done.asyncio_task
    await _as("c", board.ainvoke, {"action": "post", "findings": [
        {"text": "迪士尼 2024 财年营收 913.6 亿美元", "sources": ["https://www.sec.gov/dis-10k"], "rejects": ["b1"]}]})
    told = _mail(await _as("w", mail.abefore_model, {"messages": []}, None))
    assert "was found wrong" in told and "913.6" in told
    # Not the one who corrected it; and for one already finished, the main agent.
    assert "found wrong" not in _mail(await _as("c", mail.abefore_model, {"messages": []}, None))
    to_main = _mail(await main.abefore_model({"messages": []}, None))
    assert done.task_id in to_main and writer.task_id not in to_main


@pytest.mark.asyncio
async def test_one_that_is_finishing_waits_for_its_answer_and_gives_its_own(monkeypatch) -> None:
    desk, _, asker, ask, mail = await _team(monkeypatch)
    w, d = await asker("w", "research"), await asker("d", "data-prep")
    await ask("w", "分部口径", to=d.task_id, wait=False)
    final = {"messages": [AIMessage(content="我的结果")]}
    # The one asked is about to end: it is reminded once, then let go.
    reminded = await _as("d", mail.aafter_model, final, None)
    assert reminded["jump_to"] == "model" and "分部口径" in _mail(reminded)
    assert await _as("d", mail.aafter_model, final, None) is None
    ending = asyncio.create_task(_as("w", mail.aafter_model, final, None))
    await asyncio.sleep(0.03)
    assert not ending.done()
    await desk.board.answer((await desk.board.open_requests())[0]["id"], "按产品分部", by="data-prep")
    held = await ending
    assert held["jump_to"] == "model" and "按产品分部" in _mail(held)


@pytest.mark.asyncio
async def test_a_checker_and_a_closed_role_get_no_mail(monkeypatch) -> None:
    desk, _, asker, _, mail = await _team(monkeypatch)
    await asker("v", "verifier")
    await asker("d", "data-prep")
    assert await _as("v", mail.abefore_model, {"messages": []}, None) is None
    assert await _as("v", mail.aafter_model, {"messages": [AIMessage(content="x")]}, None) is None
    _, board = create_team_tools(desk)
    await desk.board.post(author="x", needs=["谁来答"])
    assert "Error" in await _as("v", board.ainvoke, {"action": "answer", "ids": ["b1"], "answer": "我来答"})


@pytest.mark.asyncio
async def test_teammates_learn_of_each_other_by_id(monkeypatch) -> None:
    _, _, asker, _, mail = await _team(monkeypatch)
    w, d = await asker("w", "research"), await asker("d", "data-prep")
    first = await _as("w", mail.abefore_model, {"messages": []}, None)
    assert d.task_id in _mail(first) and w.task_id not in _mail(first) and "at work" in _mail(first)
    assert await _as("w", mail.abefore_model, {"messages": first["messages"]}, None) is None
