"""The collaboration timeline a reader sees, and the answers they give."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from ptc_agent.agent.middleware.background_subagent.board import Board
from src.server.services import team_board

TASKS = [{"task_id": "w1", "subagent_type": "research", "status": "in_progress"}, {"task_id": "d1", "subagent_type": "data-prep", "status": "completed"}]


async def _board() -> Board:
    board = Board(thread_id="t1")
    await board.request("大中华区营收？", author="research", sender="w1", to="d1")
    await board.answer("b1", "75.45 亿美元", by="data-prep")
    await board.request("用哪个利润率？", author="research", sender="w1", to="user", wait=False, assume="营业利润率")
    await board.post(author="main agent", findings=[{"text": "营收 889.0 亿美元", "sources": ["d.md"]}])
    await board.note_reader(["b3"], "w1")
    await board.post(author="data-prep", findings=[{"text": "营收 913.6 亿美元", "sources": ["https://sec.gov/x"], "rejects": ["b3"]}])
    await board.post(author="x", needs=["没人问的缺口"])
    return board


@pytest.mark.asyncio
async def test_the_timeline_names_who_asked_whom_and_what_fell() -> None:
    board = await _board()
    seen = team_board.timeline(await board.entries(), TASKS)
    asked, to_user, fell = seen["items"]
    assert asked["from"] == {"kind": "task", "task_id": "w1", "role": "research"} and asked["to"]["role"] == "data-prep"
    assert asked["answer"] == "75.45 亿美元" and asked["answered_at"]
    assert to_user["for_user"] and to_user["assume"] == "营业利润率" and to_user["asker_running"]
    assert seen["waiting_for_user"] == 1
    assert fell["kind"] == "correction" and fell["other"]["id"] == "b4" and fell["told"][0]["task_id"] == "w1"


@pytest.mark.asyncio
@pytest.mark.parametrize(("running", "turn", "state"), [(["w1"], None, "delivered"), ([], {"id": 1}, "delivered"), ([], None, "late")])
async def test_an_answer_reaches_whoever_is_at_work_or_is_late(running, turn, state) -> None:
    board = await _board()
    with (
        patch.object(team_board, "Board", return_value=board),
        patch("src.server.database.runs.subagent_runs.list_open_runs_for_thread", AsyncMock(return_value=[{"task_id": t} for t in running])),
        patch("src.server.database.runs.lifecycle.get_active_run", AsyncMock(return_value=turn)),
    ):
        done = await team_board.answer_question("t1", "u", None, "b2", "毛利率")
        assert done["state"] == state
        assert (await team_board.answer_question("t1", "u", None, "b2", "净利率"))["state"] == "already"
        # Only what was put to the user, or to the main agent, is theirs to answer.
        assert await team_board.answer_question("t1", "u", None, "b1", "x") is None
        assert await team_board.answer_question("t1", "u", None, "b9", "x") is None
