"""A subagent's run ends within the calls its size allows.

Run on a real graph: a stubbed config once kept one ``checkpoint_ns`` for every
step, which no real run does, and hid that the limit never came."""

from __future__ import annotations

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from ptc_agent.agent.limits import is_refusal
from ptc_agent.agent.middleware.background_subagent.subagent import _with_own_deadline
from ptc_agent.agent.middleware.background_subagent.task_budget import CALL_LIMIT_KEY, SIZES, TaskBudgetMiddleware, size_of


class _Model(GenericFakeChatModel):
    def bind_tools(self, *_args, **_kwargs):
        return self


def _agent(calls: int, middleware: TaskBudgetMiddleware):
    ran = []

    @tool
    def look() -> str:
        """Look something up."""
        ran.append(1)
        return "found"

    asks = [AIMessage("", tool_calls=[{"name": "look", "args": {}, "id": str(i)}]) for i in range(calls)]
    return create_agent(_Model(messages=iter([*asks, AIMessage("done")])), [look], middleware=[middleware]), ran


async def _run(agent, limit: int | None):
    config = _with_own_deadline({"configurable": {"thread_id": "t"}, "recursion_limit": 200}, 60, limit)
    return (await agent.ainvoke({"messages": [("user", "go")]}, config))["messages"]


@pytest.mark.asyncio
async def test_told_once_at_seven_tenths_and_tools_stop_at_the_last_call() -> None:
    agent, ran = _agent(11, TaskBudgetMiddleware())
    messages = await _run(agent, 10)
    told = [m.content for m in messages if "<task-budget>" in str(m.content)]
    assert len(told) == 1 and "used 7 of its 10" in told[0]
    # The tenth call's tool is refused, and the answer follows from what there is.
    assert len(ran) == 9 and [is_refusal(m) for m in messages if isinstance(m, ToolMessage)] == [False] * 9 + [True] * 2
    assert messages[-1].content == "done"


@pytest.mark.asyncio
async def test_a_run_has_its_own_count() -> None:
    middleware = TaskBudgetMiddleware()  # one instance serves every run of a role
    for _ in range(2):
        agent, ran = _agent(4, middleware)
        await _run(agent, 6)
        assert len(ran) == 4


def test_every_run_has_a_limit_and_the_launcher_s_is_not_inherited() -> None:
    child = _with_own_deadline({"configurable": {CALL_LIMIT_KEY: 3}}, 60)
    assert child["configurable"][CALL_LIMIT_KEY] == SIZES["standard"][1]
    assert _with_own_deadline({}, 60, 20)["configurable"][CALL_LIMIT_KEY] == 20
    with pytest.raises(ValueError):
        size_of("huge")
