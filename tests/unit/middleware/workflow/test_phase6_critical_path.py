"""Phase 6: the company-research script's serial depth and the parallel editor.

Each dispatch of the fake host takes the same simulated time; the depth is the
longest chain of dispatches where each starts after the previous one ended —
the number of model calls a reader waits for one after another.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from tests.unit.middleware.workflow.test_company_research_workflow import (
    SCRIPT,
    Host,
    NeedyHost,
    final,
    new,
)
from ptc_agent.agent.middleware.background_subagent.workflow.driver import critical_path
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowLimits,
    run_workflow_script,
)

STEP = 0.2
EDITOR = {"summary": [{"text": "S", "sources": ["a#business-p1"]}], "drop": [], "judgment_conflicts": []}


class Timed:
    """Mixin: every dispatch takes STEP seconds; spans are recorded."""

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        spans = self.__dict__.setdefault("spans", [])
        started = time.monotonic()
        await asyncio.sleep(STEP)
        reply = await super().agent(prompt, opts)  # type: ignore[misc]
        spans.append({"label": opts["label"], "started_at": started, "ended_at": time.monotonic()})
        return reply


class TimedHost(Timed, Host):
    pass


class TimedNeedy(Timed, NeedyHost):
    pass


def depth(spans: list[dict]) -> int:
    memo: dict[int, int] = {}

    def d(i: int) -> int:
        if i not in memo:
            start = spans[i]["started_at"]
            memo[i] = 1 + max([d(j) for j, s in enumerate(spans) if s["ended_at"] <= start + STEP / 2] or [0])
        return memo[i]

    return max(d(i) for i in range(len(spans)))


async def run(host) -> None:
    outcome = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error


@pytest.mark.asyncio
async def test_all_passing_keeps_the_short_path() -> None:
    host = TimedHost(new(), editor=EDITOR)
    await run(host)
    # write -> verify -> editor (its summary restates nothing here, so one check)
    assert depth(host.spans) == 4 and len(host.labels) == 10


@pytest.mark.asyncio
async def test_two_parts_with_one_error_each_take_four_layers_not_six() -> None:
    host = TimedHost(new(), editor=EDITOR, verifier_issues={
        "Risks": [{"claim": 0, "problem": "x"}], "Business": [{"claim": 1, "problem": "y"}]})
    await run(host)
    assert depth(host.spans) == 4
    assert len(host.labels) <= 14
    # The editor started before the revisions finished: it ran beside them.
    editor = next(s for s in host.spans if s["label"] == "Editor")
    revise = next(s for s in host.spans if s["label"] == "Revise Risks")
    assert editor["started_at"] < revise["ended_at"]


@pytest.mark.asyncio
async def test_a_writer_that_lacks_evidence_costs_no_extra_layer() -> None:
    host = TimedNeedy(new(), editor=EDITOR)
    await run(host)
    assert depth(host.spans) == 4  # was 7: write, supplemented rewrite, verify, revise, verify, editor, check


@pytest.mark.asyncio
async def test_the_editor_reads_only_claims_that_passed_the_first_check() -> None:
    host = Host(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []},
                verifier_issues={"Risks": [{"claim": 0, "problem": "x"}]})
    await run(host)
    listing = host.prompts["Editor"].split("## 全文", 1)[1]
    assert '"text":"Risks two"' in listing and '"text":"Risks"' not in listing
    assert '"text":"Risks revised"' not in listing
    # The revised claim still reaches the delivery once its own check passed.
    assert [c["text"] for c in final(host)["analysis"]["risks"]] == ["Risks revised", "Risks two"]


@pytest.mark.asyncio
async def test_a_revised_claim_repeating_a_passed_one_is_dropped_by_the_program() -> None:
    class Repeat(Host):
        async def agent(self, prompt, opts):
            if opts["label"] == "Revise Risks":
                self.labels.append(opts["label"])
                # Same figure and source as Business claim 0, which passed.
                return {"fixes": [{"index": 0, "text": "Business 12", "sources": ["a#business-p1"]}]}
            reply = await super().agent(prompt, opts)
            if opts["label"] == "Business":
                reply["claims"][0]["text"] = "Business 12"
            return reply

    host = Repeat(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []},
                  verifier_issues={"Risks": [{"claim": 0, "problem": "x"}]})
    await run(host)
    result = final(host)
    assert [c["text"] for c in result["analysis"]["risks"]] == ["Risks two"]
    assert any(r["reason"].startswith("与另一句重复") for r in result["quality"]["removed"])


@pytest.mark.asyncio
async def test_every_research_dispatch_is_closed_book() -> None:
    host = Host(new(), editor=EDITOR, verifier_issues={"Risks": [{"claim": 0, "problem": "x"}]})
    await run(host)
    assert host.opts and all(o.get("closed") is True for o in host.opts.values())
    assert all("没有工具" in p for p in host.prompts.values() if "任务单" in p)


@pytest.mark.asyncio
async def test_a_judgment_removed_for_a_conflict_leaves_the_set_delivered_when_three_stay() -> None:
    class Five(Host):
        def draft(self, name, revising):
            if name == "Core judgments":
                return {"status": "done", "judgments": [{"statement": f"J{i}.", "sources": ["a#mdna-p1"]} for i in range(1, 5)]}
            return super().draft(name, revising)

    host = Five(new(), editor={"summary": [], "drop": [], "judgment_conflicts": [{"id": "J2", "reason": "正文不支撑"}]})
    await run(host)
    result = final(host)
    assert [j["statement"] for j in result["judgments"]["candidates"]] == ["J1.", "J3.", "J4."]
    assert "judgments" not in result["quality"]["unchecked"]
    assert any(r["section"] == "judgments" for r in result["quality"]["removed"])


def test_critical_path_follows_the_chain_that_ended_last() -> None:
    rows = [
        {"seq": 1, "label": "write a", "started_at": 0, "ended_at": 10, "duration_s": 10, "queued_s": 0},
        {"seq": 2, "label": "write b", "started_at": 0, "ended_at": 30, "duration_s": 30, "queued_s": 0},
        {"seq": 3, "label": "verify a", "started_at": 11, "ended_at": 20, "duration_s": 9, "queued_s": 0},
        {"seq": 4, "label": "verify b", "started_at": 31, "ended_at": 50, "duration_s": 19, "queued_s": 2},
        {"seq": 5, "label": "editor", "started_at": 51, "ended_at": 90, "duration_s": 39, "queued_s": 0},
    ]
    path = critical_path(rows)
    assert [link["label"] for link in path["links"]] == ["write b", "verify b", "editor"]
    assert path["layers"] == 3 and path["span_s"] == 90 and path["queued_s"] == 2


@pytest.mark.asyncio
async def test_a_revision_never_takes_the_judgments_past_five() -> None:
    class Grow(Host):
        def draft(self, name, revising):
            if name == "Core judgments" and not revising:
                return {"status": "done", "judgments": [{"statement": f"J{i}.", "sources": ["a#mdna-p1"]} for i in range(1, 6)]}
            return super().draft(name, revising)

        async def agent(self, prompt, opts):
            if opts["label"] == "Revise Core judgments":
                self.labels.append(opts["label"])
                return {"fixes": [{"index": 0, "statement": "J1 fixed.", "sources": ["a#mdna-p1"]}]
                        + [{"index": None, "statement": f"extra {i}.", "sources": ["a#mdna-p1"]} for i in range(4)]}
            return await super().agent(prompt, opts)

    host = Grow(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []},
                verifier_issues={"Core judgments": [{"claim": 0, "problem": "x"}]})
    await run(host)
    assert len(final(host)["judgments"]["candidates"]) == 5


def test_every_check_unit_the_scripts_name_passes_the_host_rule() -> None:
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[4] / "workflows"
    for script in root.glob("*/workflow.js"):
        for name in re.findall(r"unit: '([^']*)'", script.read_text()):
            assert name.isalnum() and len(name) <= 32, (script.parent.name, name)


@pytest.mark.asyncio
async def test_a_verifier_remark_about_the_whole_part_is_a_note_not_a_pending_item() -> None:
    host = Host(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []},
                verifier_issues={"Risks": [{"claim": None, "problem": "还可以写写汇率风险"}]})
    await run(host)
    quality = final(host)["quality"]
    assert "risks" not in quality["uncovered"]
    assert quality["verifier_notes"]["risks"] == ["还可以写写汇率风险"]


@pytest.mark.asyncio
async def test_an_editor_focus_answer_without_a_research_focus_is_ignored() -> None:
    host = Host(new(), editor={"summary": [], "focus": [{"text": "F", "sources": ["a"]}], "drop": [], "judgment_conflicts": []})
    await run(host)
    result = final(host)
    assert "focus" not in result["analysis"]
    assert not any(r["section"] == "focus" for r in result["quality"]["removed"])
    assert "focus" not in result["quality"]["unchecked"]
