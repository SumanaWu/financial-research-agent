"""A research thread's opening model call is answered with the workflow launch."""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ptc_agent.agent.middleware.research_launch import (
    ResearchLaunchMiddleware,
    launch_call,
    memo_request,
)
from ptc_agent.agent.middleware.runtime_context.durable import RUNTIME_UPDATE_SOURCE


def test_the_first_turn_launches_the_workflow():
    call = launch_call([HumanMessage("Research AAPL")], resume=False)
    assert call["name"] == "RunWorkflow" and call["args"] == {"workflow": "company-research", "description": "Company research"}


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


def _launched(user="请对 AAPL 运行 company-research", result="Workflow run started: **Task-x**"):
    call = launch_call([HumanMessage(user)], resume=False)
    return [HumanMessage(user), AIMessage("", tool_calls=[call]), ToolMessage(result, tool_call_id=call["id"])]


@pytest.mark.asyncio
async def test_a_started_launch_ends_the_turn_without_the_model():
    called = []

    async def handler(request):
        called.append(request)
        return "model"

    middleware = ResearchLaunchMiddleware()
    response = await middleware.awrap_model_call(_Request(_launched()), handler)
    assert called == []
    reply = response.result[0]
    assert not reply.tool_calls and "后台" in reply.content
    english = await middleware.awrap_model_call(_Request(_launched(user="Research AAPL")), handler)
    assert "background" in english.result[0].content


@pytest.mark.asyncio
async def test_a_refused_launch_is_left_to_the_model():
    async def handler(request):
        return "model"

    middleware = ResearchLaunchMiddleware()
    refused = _launched(result="Error: the workflow could not start")
    assert await middleware.awrap_model_call(_Request(refused), handler) == "model"
    # After the fixed line, a report-back or a later question goes to the model.
    done = [*_launched(), AIMessage("研究已在后台运行"), HumanMessage("结果呢？")]
    assert await middleware.awrap_model_call(_Request(done), handler) == "model"


@pytest.mark.asyncio
async def test_a_memo_request_launches_the_memo_workflow_and_ends_the_turn():
    history = [HumanMessage("Research AAPL"), AIMessage("Done."), HumanMessage("根据这份研究生成一份投资备忘录（PDF）")]
    call = launch_call(history, resume=False, request=memo_request("pdf"))
    assert call["args"]["workflow"] == "research-memo" and call["args"]["params"] == {"format": "pdf"}
    assert launch_call(history, resume=False, request=memo_request("pptx")) is None

    async def handler(request):
        raise AssertionError("the model is not called")

    middleware = ResearchLaunchMiddleware(request=memo_request("pdf"))
    launched = await middleware.awrap_model_call(_Request(history), handler)
    call = launched.result[0].tool_calls[0]
    after = [*history, launched.result[0], ToolMessage("Workflow run started: x", tool_call_id=call["id"])]
    reply = await middleware.awrap_model_call(_Request(after), handler)
    assert "后台运行" in reply.result[0].content and not reply.result[0].tool_calls


@pytest.mark.asyncio
async def test_rows_the_middleware_writes_do_not_hide_the_launch():
    """Live run: a tool-change system row and a runtime row followed the launch
    result, and the model was called anyway and polled the run files."""
    from langchain_core.messages import SystemMessage

    async def handler(request):
        return "model"

    user, call, result = _launched()
    rows = [
        user,
        HumanMessage("<runtime>", additional_kwargs={"lc_source": "runtime_context"}),
        call,
        result,
        SystemMessage([{"type": "tool_addition"}], additional_kwargs={"lc_source": "tool_change"}),
        HumanMessage("<row>", additional_kwargs={"lc_source": RUNTIME_UPDATE_SOURCE}),
    ]
    response = await ResearchLaunchMiddleware().awrap_model_call(_Request(rows), handler)
    assert "后台" in response.result[0].content
    blocks = [user, call, ToolMessage([{"type": "text", "text": "Workflow run started: **T**"}], tool_call_id=call.tool_calls[0]["id"])]
    response = await ResearchLaunchMiddleware().awrap_model_call(_Request(blocks), handler)
    assert "后台" in response.result[0].content


@pytest.mark.asyncio
async def test_notification_returns_the_sealed_message_without_model_or_workflow():
    async def refuse(request):
        pytest.fail("reporting cannot launch another model call")

    middleware = ResearchLaunchMiddleware(delivery_message="部分交付 · J5 待核实")
    reply = await middleware.awrap_model_call(_Request([HumanMessage("仅补发")]), refuse)
    assert reply.result[0].content == "部分交付 · J5 待核实" and not reply.result[0].tool_calls


@pytest.mark.asyncio
async def test_a_workflow_the_user_starts_runs_in_any_thread():
    async def handler(request):
        return "model"

    middleware = ResearchLaunchMiddleware(research=False, request={"name": "team", "params": {"goal": "g"}})
    opening = [HumanMessage("用动态团队做")]
    call = (await middleware.awrap_model_call(_Request(opening), handler)).result[0].tool_calls[0]
    assert call["args"] == {"workflow": "team", "params": {"goal": "g"}}
    resumed = launch_call(opening, resume=False, research=False, request={"resume_from": "abc", "answers": {"q": "A"}})
    assert resumed["args"] == {"resume_from": "abc", "answers": {"q": "A"}}
    # Nothing asked for: an ordinary thread's turn belongs to the model.
    assert launch_call(opening, resume=False, research=False) is None
