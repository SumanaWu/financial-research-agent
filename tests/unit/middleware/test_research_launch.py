"""A research thread's opening model call is answered with the workflow launch."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ptc_agent.agent.middleware.research_launch import ResearchLaunchMiddleware, launch_call
from ptc_agent.agent.middleware.runtime_context.durable import RUNTIME_UPDATE_SOURCE


def test_the_first_turn_launches_the_workflow():
    call = launch_call([HumanMessage("Research AAPL")], resume=False)
    assert call["name"] == "RunWorkflow" and call["args"] == {"workflow": "company-research"}


def test_a_later_question_is_left_to_the_model():
    history = [HumanMessage("Research AAPL"), AIMessage("Started."), HumanMessage("What about margins?")]
    assert launch_call(history, resume=False) is None


def test_a_resume_turn_launches_with_resume_once():
    history = [HumanMessage("Research AAPL"), AIMessage("Failed."), HumanMessage("从失败处继续")]
    call = launch_call(history, resume=True)
    assert call["args"]["params"] == {"resume": True}
    launched = AIMessage("", tool_calls=[call])
    after = [*history, launched, ToolMessage("started", tool_call_id=call["id"])]
    assert launch_call(after, resume=True) is None


def test_runtime_rows_are_not_the_users_message():
    row = HumanMessage("switch on", additional_kwargs={"lc_source": RUNTIME_UPDATE_SOURCE})
    history = [HumanMessage("Research AAPL"), AIMessage("", tool_calls=[{"name": "RunWorkflow", "args": {}, "id": "c1"}]), row]
    assert launch_call(history, resume=False) is None


class _Request:
    def __init__(self, messages):
        self.messages = messages


@pytest.mark.asyncio
async def test_the_middleware_answers_without_calling_the_model():
    called = []

    async def handler(request):
        called.append(request)
        return "model"

    middleware = ResearchLaunchMiddleware()
    response = await middleware.awrap_model_call(_Request([HumanMessage("Research AAPL")]), handler)
    assert called == []
    assert response.result[0].tool_calls[0]["name"] == "RunWorkflow"
    assert await middleware.awrap_model_call(
        _Request([HumanMessage("a"), AIMessage("b"), HumanMessage("c")]), handler
    ) == "model"
