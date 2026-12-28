"""A subagent's run takes stock past the calls its size usually takes.

Run on a real graph: a stubbed config once kept one ``checkpoint_ns`` for every
step, which no real run does, and hid that the count never passed one."""

from __future__ import annotations

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from ptc_agent.agent.middleware.background_subagent.subagent import _with_own_deadline
from ptc_agent.agent.middleware.background_subagent.task_budget import USUAL_CALLS_KEY, SIZES, TaskBudgetMiddleware, size_of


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
async def test_asked_to_take_stock_at_the_usual_calls_and_every_half_after_and_never_stopped() -> None:
    agent, ran = _agent(21, TaskBudgetMiddleware())
    messages = await _run(agent, 10)
    told = [m.content for m in messages if "<task-budget>" in str(m.content)]
    assert [next(n for n in (10, 15, 20) if f"has taken {n} model calls" in t) for t in told] == [10, 15, 20]
    assert len(ran) == 21 and messages[-1].content == "done"


@pytest.mark.asyncio
async def test_a_run_has_its_own_count() -> None:
    middleware = TaskBudgetMiddleware()  # one instance serves every run of a role
    for _ in range(2):
        agent, ran = _agent(4, middleware)
        messages = await _run(agent, 6)
        assert len(ran) == 4 and not any("<task-budget>" in str(m.content) for m in messages)


def test_every_run_has_its_usual_calls_and_the_launcher_s_are_not_inherited() -> None:
    child = _with_own_deadline({"configurable": {USUAL_CALLS_KEY: 3}}, 60)
    assert child["configurable"][USUAL_CALLS_KEY] == SIZES["standard"][1]
    assert _with_own_deadline({}, 60, 20)["configurable"][USUAL_CALLS_KEY] == 20
    with pytest.raises(ValueError):
        size_of("huge")
