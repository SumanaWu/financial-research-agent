"""ClosedBookMiddleware: a closed-book dispatch reaches the model with no tools."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import pytest

from ptc_agent.agent.middleware import closed_book
from ptc_agent.agent.middleware.closed_book import ClosedBookMiddleware, supports_json_object


@dataclass
class Request:
    tools: list = field(default_factory=lambda: ["read_file", "execute_code"])
    messages: list = field(default_factory=list)
    model_settings: dict = field(default_factory=dict)
    model: Any = None

    def override(self, **changes):
        return replace(self, **changes)


def _run(marker, request=None):
    seen = {}
    original = closed_book.closed_book_settings
    closed_book.closed_book_settings = lambda: marker
    try:
        ClosedBookMiddleware().wrap_model_call(request or Request(), lambda r: seen.setdefault("r", r))
    finally:
        closed_book.closed_book_settings = original
    return seen["r"]


def test_an_ordinary_dispatch_keeps_its_tools() -> None:
    assert _run(None).tools == ["read_file", "execute_code"]


def test_a_closed_dispatch_sees_no_tools() -> None:
    out = _run({"json": False})
    assert out.tools == [] and "response_format" not in out.model_settings


def test_json_output_only_for_models_that_take_it_and_only_when_on(monkeypatch) -> None:
    assert "response_format" not in _run({"json": True}).model_settings  # no model: never asked
    from langchain_deepseek import ChatDeepSeek

    model = ChatDeepSeek(model="deepseek-chat", api_key="x")
    assert supports_json_object(model)
    assert "response_format" not in _run({"json": True}, Request(model=model)).model_settings  # off by default
    monkeypatch.setattr(closed_book, "JSON_OUTPUT", True)
    out = _run({"json": True}, Request(model=model))
    assert out.model_settings["response_format"] == {"type": "json_object"}


def test_a_closed_reply_is_capped() -> None:
    assert _run({}).model_settings["max_tokens"] == closed_book.MAX_OUTPUT_TOKENS
    assert _run({}, Request(model_settings={"max_tokens": 1000})).model_settings["max_tokens"] == 1000
    assert "max_tokens" not in _run(None).model_settings


def test_a_silent_closed_reply_is_given_up_after_a_minute() -> None:
    from langchain_deepseek import ChatDeepSeek

    model = ChatDeepSeek(model="deepseek-chat", api_key="x", stream_chunk_timeout=600.0)
    out = _run({}, Request(model=model))
    assert out.model.stream_chunk_timeout == closed_book.STALLED_AFTER_S
    # Nor may the provider take longer to begin.
    assert out.model._get_request_payload([("user", "x")], **out.model_settings)["timeout"] == closed_book.STALLED_AFTER_S
    assert model.stream_chunk_timeout == 600.0  # the shared model is not touched
    assert _run(None, Request(model=model)).model is model
    model = ChatDeepSeek(model="deepseek-chat", api_key="x", stream_chunk_timeout=30.0)
    assert _run({}, Request(model=model)).model is model


def test_outside_a_graph_there_is_no_marker() -> None:
    assert closed_book.closed_book_settings() is None


@pytest.mark.asyncio
async def test_the_async_path_narrows_too() -> None:
    original = closed_book.closed_book_settings
    closed_book.closed_book_settings = lambda: {}
    try:
        async def handler(r):
            return r
        out = await ClosedBookMiddleware().awrap_model_call(Request(), handler)
    finally:
        closed_book.closed_book_settings = original
    assert out.tools == []


def test_a_closed_request_leaves_out_runtime_rows_ahead_of_the_brief() -> None:
    from langchain_core.messages import HumanMessage

    from ptc_agent.agent.middleware.runtime_context.durable import RUNTIME_UPDATE_SOURCE

    row = HumanMessage("turn opened 2026-12-21 00:41", additional_kwargs={"lc_source": RUNTIME_UPDATE_SOURCE})
    task = HumanMessage("<brief> task")
    out = _run({}, Request(messages=[row, task]))
    assert out.messages == [task]
    assert _run(None, Request(messages=[row, task])).messages == [row, task]


# --- the shared prefix: what every child of a run has in common goes first.


def _wire(role_prompt: str, task: str, task_id: str) -> str:
    """What one closed-book child sends, through the baseline block too, as one string."""
    import asyncio

    from langchain_core.messages import HumanMessage, SystemMessage

    from ptc_agent.agent.context_stack import SubagentContext
    from ptc_agent.agent.middleware.closed_book import _text

    context = SubagentContext(scratchpad="/home/workspace/x/.agents/scratchpad/1234", skills=lambda _s: "skill list")
    _, baseline = context.baseline(
        user_profile={"user": {"locale": "zh-CN"}}, memory=False, mcp_servers="tools of this role", files=True, writes_files=True, guidance=None
    )
    state = {"messages": [HumanMessage(task)]}
    config = {"configurable": {"checkpoint_ns": f"task:{task_id}", "closed_book": {"json": True}}}

    async def go():
        from langchain_core.runnables import RunnableLambda

        async def inner(_):
            state.update(await baseline.abefore_agent(state, None) or {})
            request = Request(messages=[HumanMessage(task)])
            request = _WithSystem(**{**request.__dict__, "system_message": SystemMessage(role_prompt), "state": state})
            sent = {}

            async def model(r):
                sent["r"] = r

            await ClosedBookMiddleware().awrap_model_call(request, lambda r: baseline.awrap_model_call(r, model))
            return sent["r"]

        return await RunnableLambda(inner).ainvoke(None, config)

    out = asyncio.run(go())
    return _text(out.system_message.content) + "\n" + "\n".join(_text(m.content) for m in out.messages)


@dataclass
class _WithSystem(Request):
    system_message: Any = None
    state: Any = None


def test_two_children_of_one_role_send_the_same_prefix_up_to_their_own_task() -> None:
    role = "You are the sec-analyst subagent.\n<role>\nCite IDs.\n</role>"
    brief = "# shared brief\n" + "row\n" * 50
    one, two = _wire(role, brief + "TASK one", "aaa111"), _wire(role, brief + "TASK two", "bbb222")
    assert "aaa111" not in one and "scratchpad" not in one
    shared = one[: one.index("TASK one")]
    assert two.startswith(shared)
    assert "skill list" not in one and "tools of this role" not in one


def test_a_writer_and_its_verifier_share_the_brief_and_each_keeps_its_role() -> None:
    brief = "# shared brief\n" + "row\n" * 50
    writer = _wire("You are A.\n# Tools\nuse them\n<role>\nWrite claims.\n</role>", brief + "write", "a1")
    verifier = _wire("You are B.\n<role>\nDoubt every claim.\n</role>", brief + "check", "b2")
    shared = writer[: writer.index("write")]
    assert shared.endswith(brief) and verifier.startswith(shared)
    assert writer.rstrip().endswith("Write claims.\n</your_role>")
    assert verifier.rstrip().endswith("Doubt every claim.\n</your_role>")
    assert "use them" not in writer


def test_an_open_child_keeps_its_own_system_prompt() -> None:
    from langchain_core.messages import HumanMessage, SystemMessage

    request = _WithSystem(messages=[HumanMessage("task")], system_message=SystemMessage("mine"))
    assert _run(None, request).system_message.content == "mine"


@pytest.mark.asyncio
async def test_a_closed_child_stays_closed_on_the_fallback_model(monkeypatch) -> None:
    """The primary fails for good; the fallback is sent the same closed request."""
    from ptc_agent.agent.middleware import model_resilience

    monkeypatch.setattr(closed_book, "closed_book_settings", lambda: {"json": True})
    primary, backup = "main", "backup"
    resilience = model_resilience.ModelResilienceMiddleware(
        primary_name="main", primary_client=primary, fallbacks=[("backup", backup)], initial_delay=0.0, jitter=False,
    )
    sent = []

    async def provider(request):
        sent.append(request)
        if request.model != backup:
            error = Exception("bad request")
            error.status_code = 400
            raise error
        return "answer"

    async def through_resilience(request):
        return await resilience.awrap_model_call(request, provider)

    out = await ClosedBookMiddleware().awrap_model_call(Request(model=primary), through_resilience)
    assert out == "answer" and [r.model for r in sent] == ["main", "backup"]
    assert all(r.tools == [] and r.model_settings["max_tokens"] == closed_book.MAX_OUTPUT_TOKENS for r in sent)
