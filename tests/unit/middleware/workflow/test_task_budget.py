"""A subagent's run ends within the calls its size allows."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from langchain_core.messages import ToolMessage

from ptc_agent.agent.limits import is_refusal
from ptc_agent.agent.middleware.background_subagent import task_budget
from ptc_agent.agent.middleware.background_subagent.subagent import _with_own_deadline
from ptc_agent.agent.middleware.background_subagent.task_budget import CALL_LIMIT_KEY, SIZES, TaskBudgetMiddleware, size_of


@pytest.fixture
def running(monkeypatch):
    config = {"configurable": {CALL_LIMIT_KEY: 10, "turn_deadline": 1000.0, "checkpoint_ns": "task:a"}}
    monkeypatch.setattr(task_budget, "get_config", lambda: config)
    return config["configurable"]


async def _tool(middleware):
    async def handler(_request):
        return ToolMessage(content="ran", tool_call_id="t")

    return await middleware.awrap_tool_call(SimpleNamespace(tool_call={"id": "t", "name": "Bash"}), handler)


@pytest.mark.asyncio
async def test_told_once_at_seven_tenths_and_tools_stop_at_the_last_call(running) -> None:
    middleware = TaskBudgetMiddleware()
    told = []
    for call in range(1, 11):
        if await middleware.abefore_model({"messages": []}):
            told.append(call)
        result = await _tool(middleware)
        assert is_refusal(result) == (call == 10), call
    assert told == [8]


@pytest.mark.asyncio
async def test_a_run_has_its_own_count(running) -> None:
    middleware = TaskBudgetMiddleware()
    for _ in range(10):
        await middleware.abefore_model({"messages": []})
    assert is_refusal(await _tool(middleware))
    running["turn_deadline"] = 2000.0  # resumed: a new run on a new clock
    await middleware.abefore_model({"messages": []})
    assert not is_refusal(await _tool(middleware))


def test_every_run_has_a_limit_and_the_launcher_s_is_not_inherited() -> None:
    child = _with_own_deadline({"configurable": {CALL_LIMIT_KEY: 3}}, 60)
    assert child["configurable"][CALL_LIMIT_KEY] == SIZES["standard"][1]
    assert _with_own_deadline({}, 60, 20)["configurable"][CALL_LIMIT_KEY] == 20
    with pytest.raises(ValueError):
        size_of("huge")
