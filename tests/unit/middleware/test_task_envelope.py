"""A Task call's task form: its sections in the prompt, and the one correction
a reply that does not fit its deliverable gets before the task fails."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ptc_agent.agent.middleware.background_subagent import subagent as sa
from ptc_agent.agent.middleware.background_subagent.task_envelope import (
    DeliverableError,
    check_deliverable,
    compose_task_prompt,
)

SCHEMA = {
    "type": "object",
    "required": ["status", "answer"],
    "properties": {
        "status": {"enum": ["done", "partial", "blocked"]},
        "answer": {"type": "string"},
    },
}


def test_the_prompt_carries_each_section_it_was_given():
    text = compose_task_prompt(
        "Summarise the 10-K.",
        inputs=["research/brief.md"],
        scope="Only the research folder; no web.",
        deliverable=SCHEMA,
        acceptance=["Every number has a source"],
    )
    assert text.startswith("Summarise the 10-K.")
    for part in ("## Inputs", "- research/brief.md", "## Scope", "no web",
                 "## Acceptance", "Every number has a source", "## Deliverable",
                 "RESPONSE FORMAT REQUIREMENT", '"answer"'):
        assert part in text


def test_a_bare_prompt_is_left_as_it_was():
    assert compose_task_prompt("Do it.") == "Do it."


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"deliverable": {"type": "nonsense"}}, "not a valid JSON Schema"),
        ({"deliverable": []}, "JSON Schema object"),
        ({"inputs": [1, 2]}, "inputs must be a list of strings"),
        ({"acceptance": {"a": 1}}, "acceptance must be a list of strings"),
    ],
)
def test_a_malformed_form_is_refused(kwargs, reason):
    with pytest.raises(ValueError, match=reason):
        compose_task_prompt("p", **kwargs)


def test_a_valid_schema_passes_the_check():
    assert check_deliverable(SCHEMA) is None
    assert check_deliverable(None) is None


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.state = {"messages": []}
    runtime.tool_call_id = "tc-1"
    return runtime


def _patched(monkeypatch, replies: list[str]):
    """A Task tool whose subagent answers ``replies`` in turn; returns the tool
    and the list of inputs each run was given."""
    seen: list[dict] = []

    async def fake_run(subagent, state, config, registry=None, **_budget):
        seen.append(state)
        history = list(state.get("messages") or [])
        return {"messages": [*history, AIMessage(content=replies[len(seen) - 1])]}

    monkeypatch.setattr(sa, "arun_subagent_streaming", fake_run)
    monkeypatch.setattr(sa, "get_config", lambda: {})
    tool = sa._create_task_tool(
        subagent_graphs={"research": MagicMock()}, registry=None, checkpointer=None
    )
    return tool, seen


@pytest.mark.asyncio
async def test_a_reply_that_fits_is_returned_after_one_run(monkeypatch):
    tool, seen = _patched(monkeypatch, ['{"status": "done", "answer": "x"}'])
    reply = await tool.coroutine(
        description="d", prompt="p", subagent_type="research",
        deliverable=SCHEMA, runtime=_runtime(),
    )
    assert len(seen) == 1
    assert "RESPONSE FORMAT REQUIREMENT" in seen[0]["messages"][0].content
    message = reply.update["messages"][0]
    assert isinstance(message, ToolMessage)
    assert '"done"' in message.content


@pytest.mark.asyncio
async def test_a_reply_that_does_not_fit_gets_one_correction(monkeypatch):
    tool, seen = _patched(
        monkeypatch, ["Here is my answer: done", '{"status": "partial", "answer": "y"}']
    )
    reply = await tool.coroutine(
        description="d", prompt="p", subagent_type="research",
        deliverable=SCHEMA, runtime=_runtime(),
    )
    assert len(seen) == 2
    follow_up = seen[1]["messages"][-1]
    assert isinstance(follow_up, HumanMessage)
    assert "does not match the deliverable" in follow_up.content
    assert '"partial"' in reply.update["messages"][0].content


@pytest.mark.asyncio
async def test_a_second_miss_fails_the_task(monkeypatch):
    tool, seen = _patched(monkeypatch, ["nope", "still nope"])
    with pytest.raises(DeliverableError, match="after one correction"):
        await tool.coroutine(
            description="d", prompt="p", subagent_type="research",
            deliverable=SCHEMA, runtime=_runtime(),
        )
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_a_malformed_deliverable_is_refused_before_anything_runs(monkeypatch):
    tool, seen = _patched(monkeypatch, [])
    reply = await tool.coroutine(
        description="d", prompt="p", subagent_type="research",
        deliverable={"type": 5}, runtime=_runtime(),
    )
    assert isinstance(reply, ToolMessage) and reply.status == "error"
    assert seen == []


def test_the_answer_read_is_the_last_thing_the_subagent_said():
    result = {"messages": [AIMessage(content="first"), AIMessage(content=" last  "), HumanMessage("q")]}
    assert sa._final_text(result) == " last"
