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
