"""The shared workflow library: retries that fit the failure, and the gate any script delivers through."""

from __future__ import annotations

from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import WorkflowLimits, run_workflow_script
from ptc_agent.agent.middleware.background_subagent.workflow.library import library_source

from .conftest import workflow_script


class Host:
    """Answers each dispatch from a list of ``agent_result`` replies."""

    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.opts: list[dict] = []
        self.logs: list[str] = []

    async def agent(self, prompt, opts):  # pragma: no cover - the library asks for reasons
        raise AssertionError

    async def agent_result(self, prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        self.opts.append(opts)
        return self.replies.pop(0)

    def phase(self, title: str) -> None: ...

    def log(self, message: str) -> None:
        self.logs.append(message)


def fails(reason: str, detail: str = "") -> dict[str, Any]:
    return {"ok": False, "value": None, "reason": reason, "detail": detail}


def gives(value: Any) -> dict[str, Any]:
    return {"ok": True, "value": value}


async def _run(body: str, host: Host) -> Any:
    outcome = await run_workflow_script(workflow_script(body), None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    return outcome.result


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "sent"), [
    ("timeout", 2), ("invalid_schema", 2), ("rate_limited", 2), ("provider_error", 2), ("error", 2),
    ("cancelled", 1), ("cap_reached", 1), ("suspended", 1),
])
async def test_only_what_a_retry_can_cure_is_sent_again(reason, sent) -> None:
    host = Host([fails(reason, "detail"), fails(reason, "detail"), fails(reason)])
    result = await _run("return await gate.attempt('p', {label: 'x', agentType: 'a'});", host)
    assert len(host.prompts) == sent
    assert result["ok"] is False and result["reason"] == reason


@pytest.mark.asyncio
async def test_a_malformed_reply_is_told_what_was_wrong_after_the_shared_prefix() -> None:
    host = Host([fails("invalid_schema", "'claims' is required"), gives({"a": 1})])
    assert await _run("return await gate.ask('the brief and the task', {});", host) == {"a": 1}
    assert host.prompts[1].startswith(host.prompts[0]) and "'claims' is required" in host.prompts[1]


@pytest.mark.asyncio
async def test_a_rate_limit_waits_before_the_second_try() -> None:
    host = Host([fails("rate_limited"), gives("v")])
    await _run("return await gate.ask('p', {});", host)
    assert "delay" not in host.opts[0] and 4 <= host.opts[1]["delay"] <= 12


GATE = """
const claims = [{text: 'one', sources: ['a']}, {text: 'two', sources: ['b']}];
const checks = [];
const unit = {
  key: 'part', label: 'part', items: claims, evidence: '<evidence>', write: () => '<evidence>\\ntask',
  writer: {agentType: 'general-purpose'},
  check: async (items) => { checks.push(items.length); return {issues: [], fixes: []}; },
};
await gate.verified(unit);
return {items: unit.items, q: unit.q, checks};
"""


@pytest.mark.asyncio
async def test_any_script_can_deliver_through_the_gate() -> None:
    host = Host([
        gives({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": False, "problem": "没有依据"}]}),
        gives({"fixes": [{"index": 0, "text": "tampered", "sources": []}, {"index": 1, "text": "two, narrower", "sources": ["b"]}]}),
        gives({"results": [{"claim": 0, "ok": True}]}),
    ])
    out = await _run(GATE, host)
    assert [c["text"] for c in out["items"]] == ["one", "two, narrower"]
    assert out["q"]["verifier"] == 1 and out["q"]["removed"] == [] and out["checks"] == [2, 2]
    assert all(p.startswith("<evidence>") for p in host.prompts)  # one cached prefix for all three
    assert host.opts[0]["agentType"] == "verifier" and host.opts[1]["agentType"] == "general-purpose"


@pytest.mark.asyncio
async def test_a_reading_is_judged_as_reasoning_and_no_claim_changes_its_kind() -> None:
    body = GATE.replace("{text: 'one', sources: ['a']}", "{text: 'one', sources: ['a'], view: true}")
    host = Host([
        gives({"results": [{"claim": 0, "ok": False, "problem": "推不出"}, {"claim": 1, "ok": False, "problem": "没有依据"}]}),
        gives({"fixes": [{"index": 0, "text": "one, sounder", "sources": ["a"]}, {"index": 1, "text": "two", "sources": ["b", "c"], "view": True}]}),
        gives({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": True}]}),
    ])
    out = await _run(body, host)
    assert [c.get("view") for c in out["items"]] == [True, None]  # a failed fact is not passed off as a reading
    assert "held to another standard" in host.prompts[0] and "held to another standard" in host.prompts[2]
    labelled = Host([gives({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": True}]})])
    out = await _run(body.replace("'one'", "'看法：one'"), labelled)
    assert [c["text"] for c in out["items"]] == ["one", "two"]  # the mark already says it
    plain = Host([gives({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": True}]})])
    await _run(GATE, plain)
    assert "held to another standard" not in plain.prompts[0]


_DISPUTE = """
const unit = { key: 'a', label: 'A', evidence: 'E', max: 5, disputes: DISPUTES, write: () => 'W',
  items: [{ text: '看似稳健', sources: ['s'], view: true }],
  check: async (items) => ({ ok: true, issues: items.flatMap((x, i) => x.text.includes('错数') ? [{ claim: i, problem: 'wrong figure' }] : []) }) };
await gate.verified(unit);
return { items: unit.items, removed: unit.q.removed.length, disputed: (unit.q.disputed || []).length, frozen: unit.frozen.size };
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(("disputes", "counter", "sources", "kept"), [
    ("true", "债务同期上升", ["t"], True),
    ("true", "债务错数上升", ["t"], False),  # the program refuses the evidence itself
    ("true", "债务同期上升", [], False),
    ("true", "", ["t"], False),  # a wrong premise comes without a counter
    ("false", "债务同期上升", ["t"], False),
])
async def test_a_disputed_reading_stays_only_with_checked_evidence_against_it(disputes, counter, sources, kept) -> None:
    host = Host([
        gives({"results": [{"claim": 0, "ok": False, "problem": "结论不成立", "counter": "早了", "counter_sources": ["t"]}]}),
        gives({"fixes": [{"index": 0, "text": "仍算稳健", "sources": ["s"]}]}),
        gives({"results": [{"claim": 0, "ok": False, "problem": "仍有争议", "counter": counter, "counter_sources": sources}]}),
    ])
    out = await _run(_DISPUTE.replace("DISPUTES", disputes), host)
    assert '"counter"' not in host.prompts[0]  # the writer answers first
    assert ('"counter"' in host.prompts[2]) is (disputes == "true")
    if kept:
        assert out["items"][0]["counter"] == {"text": counter, "sources": sources}
        assert (out["removed"], out["disputed"], out["frozen"]) == (0, 1, 0)
    else:
        assert out["items"] == [] and out["removed"] == 1 and out["disputed"] == 0


@pytest.mark.asyncio
async def test_the_verifier_sees_the_ids_the_writer_cited() -> None:
    host = Host([gives({"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": True}]})])
    result = await _run("""
      const items = gate.mergeFixes([{text: 'a', sources: ['calc:x:sum']}, {text: 'b', sources: ['wrong']}], [
        {claim: 0, sources: ['q1', 'q2'], expanded: ['calc:x:sum', 'fact:y']},
        {claim: 1, sources: ['right'], replaced: {wrong: 'right'}},
      ])
      await gate.verify({label: 'T', evidence: ''}, items.map((x, i) => [i, x]))
      return items
    """, host)
    # A total's own ID, not the quarters behind it; a corrected citation as corrected.
    assert '"sources":["calc:x:sum","fact:y"]' in host.prompts[0] and '"sources":["right"]' in host.prompts[0]
    assert result[0]["sources"] == ["q1", "q2"]


@pytest.mark.asyncio
async def test_nothing_is_delivered_without_a_receipt() -> None:
    out = await _run(GATE, Host([gives({"results": "?"}), gives({"issues": []})]))
    assert out["items"] == [] and out["q"]["unchecked"] == ["part"]


@pytest.mark.asyncio
async def test_the_library_cannot_be_replaced_by_a_script() -> None:
    host = Host([])
    assert await _run("try { gate.verified = () => 1 } catch (e) {} try { globalThis.gate = 1 } catch (e) {} return typeof gate.verified === 'function' && gate.verified.length;", host) == 1


def test_the_library_is_read_again_when_a_file_changes(tmp_path) -> None:
    folder = tmp_path / "workflows" / "_lib"
    assert library_source(tmp_path) == ""
    folder.mkdir(parents=True)
    (folder / "a.js").write_text("1")
    assert library_source(tmp_path) == "1"
    (folder / "b.js").write_text("2")
    assert library_source(tmp_path) == "1\n;\n2"
