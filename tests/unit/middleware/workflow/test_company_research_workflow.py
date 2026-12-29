"""The shipped company-research script, run against a fake host.

The flow under test: prepare → briefs → writers in parallel → program check →
verifier per part → one revision of what failed → second check (still failing
claims are removed and recorded) → editor → finalize with the quality record.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowLimits,
    run_workflow_script,
)

SCRIPT = (
    Path(__file__).resolve().parents[4] / "workflows/company-research/workflow.js"
).read_text()

WRITERS = {"sec-analyst", "valuation-analyst"}


def drafted(prompt: str) -> int:
    """How many claims a verify prompt sends (its numbered draft lines)."""
    draft = prompt.split("## 草稿", 1)[1].split("## 程序发现的问题", 1)[0]
    return sum(1 for line in draft.splitlines()[1:] if line[:1].isdigit())


def receipt(prompt: str, issues: list) -> dict:
    """One verdict per claim sent; issues name claims as the verifier sees them."""
    bad = {x["claim"]: x for x in issues if x.get("claim") is not None}
    return {
        "results": [{"claim": k, "ok": k not in bad, **({k2: v for k2, v in bad[k].items() if k2 != "claim"} if k in bad else {})}
                    for k in range(drafted(prompt))],
        "issues": [x for x in issues if x.get("claim") is None],
    }


class Host:
    """Writers return one claim per part; verifier, check and editor are configurable."""

    #: What the user sends while it runs, one message per checkpoint.
    said: list[str] = []

    def __init__(
        self,
        prepared: dict[str, Any],
        *,
        fail_labels: tuple[str, ...] = (),
        program_issues: dict[str, list] | None = None,
        verifier_issues: dict[str, list] | None = None,
        second_issues: dict[str, list] | None = None,
        editor: dict[str, Any] | None = None,
    ) -> None:
        self.prepared = prepared
        self.fail_labels = fail_labels
        self.program_issues = program_issues or {}
        self.verifier_issues = verifier_issues or {}
        self.second_issues = second_issues or {}
        self.editor = editor
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.labels: list[str] = []
        self.prompts: dict[str, str] = {}
        self.opts: dict[str, dict] = {}
        self.checks = 0

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        label = opts["label"]
        self.labels.append(label)
        self.prompts[label] = prompt
        self.opts[label] = opts
        kind = opts["agentType"]
        if label in self.fail_labels:
            return None
        if kind == "verifier":
            name = label.removeprefix("Verify ").removesuffix(" (revised)")
            table = self.second_issues if label.endswith("(revised)") else self.verifier_issues
            return receipt(prompt, table.get(name, []))
        if kind == "research-editor":
            return self.editor
        revising = label.startswith("Revise ")
        reply = self.draft(label.removeprefix("Revise "), revising)
        if revising and isinstance(reply, dict):
            # A revision returns only its changes; this one rewrites every item.
            key = next(k for k in ("claims", "judgments", "reviews") if k in reply)
            return {"fixes": [{"index": i, **item} for i, item in enumerate(reply[key])]}
        return reply

    def draft(self, name: str, revising: bool) -> Any:
        if name == "Core judgments":
            return {"status": "done", "judgments": [{"statement": "Services grow faster.", "sources": ["a#mdna-p1"]}]}
        if name.startswith("Review"):
            ids = name.split()[1:]
            return {"status": "done", "reviews": [
                {"base_id": i, "verdict": "weaken", "reason": f"{i} slowed.", "proposed_statement": "Slower.", "sources": ["q#mdna-p2"]} for i in ids
            ]}
        text = f"{name} revised" if revising else name
        return {"status": "done", "claims": [{"text": text, "sources": ["a#business-p1"]}, {"text": f"{name} two", "sources": ["changed" if revising and name == "Risks" else "x"]}], "open_questions": []}

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def call(self, name: str, opts: dict[str, Any]) -> Any:
        assert name == "inbox"
        return [{"text": self.said.pop(0), "from": "user"}] if self.said else []

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        self.calls.append((action, opts))
        if action == "prepare":
            return {"root": "research/t", "state": "partial", "as_of": "2025-01-31", "company": "Apple Inc.", "focus": "", **self.prepared}
        if action == "brief":
            return {"task": opts["task"], "text": f"<brief {opts['task']}>"}
        if action == "check":
            self.checks += 1
            table = self.program_issues if sum(1 for a, o in self.calls if a == "check" and o.get("unit") == opts.get("unit")) == 1 else {}
            return {"sections": {k: {"issues": v} for k, v in table.items()}, "judgments": {}}
        if action == "scope":
            return {"peers": self.prepared.get("peer_ciks", [])}
        if action == "collect":
            return {"wall_s": 1.0, "peers": self.prepared.get("peer_ciks", [])}
        return {"state": "partial", "errors": [], "gaps": [], "wall_s": 1.0, "claims": {}, "judgments": 1, "quality": {}}


def new(**extra):
    return {"base_thread_id": None, "base_judgments": [], "sections": ["business", "trends", "risks"], **extra}


async def _run(host: Host):
    outcome = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    return outcome


def final(host):
    return host.calls[-1][1]


@pytest.mark.asyncio
async def test_new_research_writes_checks_verifies_edits_and_seals() -> None:
    host = Host(new(), editor={"summary": [{"text": "Summary.", "sources": ["a#business-p1"]}], "drop": [], "judgment_conflicts": []})
    await _run(host)
    actions = [c[0] for c in host.calls if c[0] not in ("brief", "save", "stage")]
    assert actions == ["scope", "collect", "prepare", *(["check"] * 5), "finalize"]
    saved = [c[1]["key"] for c in host.calls if c[0] == "save"]
    assert {"draft-business", "done-business", "done-judgments", "editor"} <= set(saved)
    writers = [label for label in host.labels if host.opts[label]["agentType"] in WRITERS]
    assert sorted(writers) == ["Business", "Core judgments", "Financial trends", "Risks"]
    # Every part has two first readers; the summary only restates checked claims.
    parts = ["Verify Business", "Verify Core judgments", "Verify Financial trends", "Verify Risks"]
    assert sorted(label for label in host.labels if label.startswith("Verify")) == sorted(
        [*parts, *(f"{p} (second reader)" for p in parts), "Verify Summary and corrections"])
    assert "Editor" in host.labels
    result = final(host)
    assert set(result["analysis"]) == {"business", "trends", "risks", "summary"}
    assert result["judgments"]["candidates"][0]["statement"] == "Services grow faster."
    assert result["quality"]["first_issues"] == 0 and result["quality"]["removed"] == []


@pytest.mark.asyncio
async def test_writers_get_the_shared_brief_first_then_their_own() -> None:
    host = Host(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    prompt = host.prompts["Financial trends"]
    assert prompt.startswith("<brief common>\n<brief trends>")
    assert "任务单" in prompt and "验收" in prompt
    assert host.prompts["Verify Financial trends"].startswith("<brief common>\n<brief trends>")
    assert host.opts["Financial trends"]["timeout"] == 240
    assert host.opts["Verify Financial trends"]["agentType"] == "verifier"


@pytest.mark.asyncio
async def test_what_the_user_adds_reaches_the_writers_and_the_editor() -> None:
    host = Host(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    host.said = ["多讲现金流", "也说说回购"]
    result = (await _run(host)).result
    writer, editor = host.prompts["Financial trends"], host.prompts["Editor"]
    assert writer.startswith("<brief common>\n<brief trends>") and "多讲现金流" in writer and "也说说回购" not in writer
    assert "多讲现金流" in editor and "也说说回购" in editor
    assert result["user_requests"] == ["多讲现金流", "也说说回购"]


@pytest.mark.asyncio
async def test_problems_go_back_to_the_writer_and_what_still_fails_is_removed() -> None:
    host = Host(
        new(),
        program_issues={"trends": [{"claim": 1, "problem": "数字「5%」与所引用的数值对不上", "fix": "改正"}]},
        verifier_issues={"Risks": [{"claim": 0, "problem": "段落不支撑"}]},
        second_issues={"Risks": [{"claim": 0, "problem": "仍然不支撑"}]},
        editor={"summary": [], "drop": [], "judgment_conflicts": []},
    )
    await _run(host)
    assert {"Revise Financial trends", "Revise Risks"} <= set(host.labels)
    assert "Revise Business" not in host.labels
    assert "数字「5%」" in host.prompts["Revise Financial trends"]
    result = final(host)
    # Claims that passed are frozen: the writer's rewrite of them is ignored.
    assert [c["text"] for c in result["analysis"]["trends"]] == ["Financial trends"]
    assert [c["text"] for c in result["analysis"]["risks"]] == ["Risks two"]
    quality = result["quality"]
    assert quality["first_issues"] == 2 and quality["program_issues"] == 1 and quality["verifier_issues"] == 1
    assert sorted(quality["revised"]) == ["risks", "trends"]
    # The trends claim the writer returned unchanged after it failed is removed
    # without another check; the risks claim failed the second check.
    assert quality["removed"] == [
        {"section": "trends", "text": "Financial trends two", "reason": "修改稿没有改正这句"},
        {"section": "risks", "text": "Risks revised", "reason": "仍然不支撑"},
    ]


@pytest.mark.asyncio
async def test_editor_drops_repeats_and_flags_judgments() -> None:
    host = Host(
        new(focus="services"),
        editor={
            "summary": [{"text": "S", "sources": ["a"]}],
            "focus": [{"text": "F", "sources": ["a"]}],
            "drop": [{"ref": "business:1", "reason": "重复"}, {"ref": "nope:9", "reason": "x"}],
            "judgment_conflicts": [{"id": "J1", "reason": "正文没有支撑"}],
        },
    )
    await _run(host)
    result = final(host)
    assert [c["text"] for c in result["analysis"]["business"]] == ["Business"]
    assert result["analysis"]["focus"] == [{"text": "F", "sources": ["a"]}]
    assert "judgments" in result["quality"]["unchecked"]
    editor = result["quality"]["editor"]
    assert editor["drop"] == [{"section": "business", "text": "Business two", "reason": "重复"}]
    assert editor["judgment_conflicts"] == [{"id": "J1", "reason": "正文没有支撑"}]


@pytest.mark.asyncio
async def test_review_batches_judgments_four_at_a_time_and_reviews_all_twelve() -> None:
    base = [{"id": f"J{i}", "statement": f"Judgment {i}."} for i in range(1, 13)]
    host = Host(
        {"base_thread_id": "base", "base_judgments": base, "sections": ["business", "trends", "risks", "changes"]},
        editor={"summary": [], "drop": [], "judgment_conflicts": []},
    )
    await _run(host)
    reviews = [label for label in host.labels if label.startswith("Review")]
    assert reviews == ["Review J1 J2 J3 J4", "Review J5 J6 J7 J8", "Review J9 J10 J11 J12"]
    assert "Core judgments" not in host.labels and "Changes since base" in host.labels
    assert [r["base_id"] for r in final(host)["judgments"]["reviews"]] == [f"J{i}" for i in range(1, 13)]
    briefs = [c[1]["task"] for c in host.calls if c[0] == "brief"]
    assert "review-J12" in briefs and "judgments" not in briefs


@pytest.mark.asyncio
async def test_a_failed_writer_is_sent_once_more_then_left_out() -> None:
    host = Host(new(), fail_labels=("Risks",), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert host.labels.count("Risks") == 2
    assert set(final(host)["analysis"]) == {"business", "trends"}


@pytest.mark.asyncio
async def test_a_failed_verifier_marks_its_part_unchecked() -> None:
    host = Host(new(), fail_labels=("Verify Business", "Verify Business (second reader)", "Editor"), editor=None)
    await _run(host)
    quality = final(host)["quality"]
    assert "business" in quality["unchecked"] and "editor" in quality["unchecked"]


@pytest.mark.asyncio
async def test_blocked_data_skips_the_analysts() -> None:
    host = Host({"state": "blocked"})
    outcome = await _run(host)
    assert host.labels == []
    assert outcome.result["status"] == "blocked"


@pytest.mark.asyncio
async def test_peers_are_collected_and_get_their_section() -> None:
    host = Host(new(sections=["business", "trends", "risks", "valuation", "peers"], peer_ciks=["0000002488"]),
                editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    actions = [c[0] for c in host.calls]
    # The peer starts before the main company's collect finishes, and both before prepare.
    assert ("collect_peer", {"cik": "0000002488"}) in host.calls
    assert actions.index("collect_peer") < actions.index("prepare") and actions[0] == "scope"
    assert host.opts["Valuation"]["agentType"] == "valuation-analyst"
    assert {"valuation", "peers"} <= set(final(host)["analysis"])


class ValidatingHost(Host):
    """Every dispatch goes through the real validator with the shipped caps."""

    def __init__(self, prepared: dict[str, Any]) -> None:
        import yaml

        from ptc_agent.agent.middleware.background_subagent.workflow.validation import validate_dispatch
        from src.config.models import WorkflowOrchestrationConfig

        super().__init__(
            prepared,
            program_issues={"trends": [{"claim": 0, "problem": "p", "fix": "f"}]},
            editor={"summary": [], "drop": [], "judgment_conflicts": []},
        )
        config = yaml.safe_load((Path(__file__).resolve().parents[4] / "config.yaml").read_text())
        self.caps = WorkflowOrchestrationConfig(**config["workflow"])
        self.validate = validate_dispatch
        self.refused: list[str] = []

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        try:
            self.validate(
                prompt=prompt,
                opts=opts,
                known_subagent_types=["sec-analyst", "valuation-analyst", "verifier", "research-editor"],
                default_subagent_type="sec-analyst",
                caps=self.caps,
            )
        except Exception as error:  # noqa: BLE001 - recorded for the assertion
            self.refused.append(f"{opts.get('label')}: {error}")
        return await super().agent(prompt, opts)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "prepared",
    [
        new(sections=["business", "trends", "risks", "valuation", "peers"]),
        {"base_thread_id": "base", "base_judgments": [{"id": "J1", "statement": "Fast growth."}], "sections": ["business", "trends", "risks", "changes"]},
    ],
)
async def test_every_dispatch_passes_the_shipped_schema_caps(prepared) -> None:
    # A real run once failed every analyst dispatch on schema_max_depth.
    host = ValidatingHost(prepared)
    await _run(host)
    assert host.labels
    assert host.refused == []


class NoSpecialistHost(Host):
    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        if opts["agentType"] == "valuation-analyst":
            raise ValueError("opts.agentType 'valuation-analyst' is unknown")
        return await super().agent(prompt, opts)


@pytest.mark.asyncio
async def test_without_the_valuation_analyst_the_sec_analyst_writes_valuation() -> None:
    host = NoSpecialistHost(new(sections=["business", "trends", "risks", "valuation"]), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert "valuation" in final(host)["analysis"]
    assert host.opts["Valuation"]["agentType"] == "sec-analyst"


class NeedyHost(Host):
    """The trends writer says what it lacks on its first draft."""

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        if opts["label"] == "Financial trends":
            self.labels.append(opts["label"])
            self.prompts[opts["label"]] = prompt
            self.opts[opts["label"]] = opts
            return {"status": "partial", "claims": [{"text": "half", "sources": ["a"]}], "open_questions": [], "needs": ["2023 segment revenue"]}
        return await super().agent(prompt, opts)

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        if action == "supplement":
            self.calls.append((action, opts))
            return {"task": opts["task"], "paragraphs": 2, "text": "<supplement trends>"}
        return await super().research(action, opts)


@pytest.mark.asyncio
async def test_a_writer_that_names_what_it_lacks_gets_it_and_writes_again() -> None:
    host = NeedyHost(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    asked = [opts for action, opts in host.calls if action == "supplement"]
    assert asked == [{"task": "trends", "needs": ["2023 segment revenue"]}]
    # No separate rewrite: the supplement goes into the one revision round.
    assert not any("supplemented" in label for label in host.labels)
    prompt = host.prompts["Revise Financial trends"]
    assert "<supplement trends>" in prompt and "2023 segment revenue" in prompt
    # The verifier sees the supplement too, since the writer cites from it.
    assert "<supplement trends>" in host.prompts["Verify Financial trends (revised)"]
    result = final(host)
    assert [c["text"] for c in result["analysis"]["trends"]][0] == "half"
    assert len(result["analysis"]["trends"]) == 2
    assert result["quality"]["supplemented"] == [
        {"section": "trends", "needs": ["2023 segment revenue"], "paragraphs": 2, "used": True}
    ]


class StagedHost(Host):
    """Keeps saved stages across runs; finalize fails while ``broken``."""

    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.stages: dict[str, Any] = {}
        self.broken = True

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        if action == "save":
            self.calls.append((action, opts))
            self.stages[opts["key"]] = opts["data"]
            return {"key": opts["key"], "saved": True}
        if action == "stage":
            self.calls.append((action, opts))
            return {"key": opts["key"], "data": self.stages.get(opts["key"])}
        if action == "finalize" and self.broken:
            raise RuntimeError("finalize failed")
        return await super().research(action, opts)


@pytest.mark.asyncio
async def test_a_resumed_run_skips_the_parts_an_earlier_run_finished() -> None:
    host = StagedHost(
        new(),
        verifier_issues={"Risks": [{"claim": 0, "problem": "段落不支撑"}]},
        editor={"summary": [{"text": "S.", "sources": ["a"]}], "drop": [], "judgment_conflicts": []},
    )
    first = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert first.status != "completed"
    dispatched = len(host.labels)
    host.broken = False
    host.calls.clear()
    second = await run_workflow_script(SCRIPT, {"resume": True}, host, WorkflowLimits())
    assert second.status == "completed", second.error
    # Nothing is written, checked or edited again: every part and the editor were saved.
    assert len(host.labels) == dispatched
    result = final(host)
    assert [c["text"] for c in result["analysis"]["risks"]] == ["Risks revised", "Risks two"]
    assert result["analysis"]["summary"] == [{"text": "S.", "sources": ["a"]}]
    quality = result["quality"]
    assert quality["revised"] == ["risks"] and quality["verifier_issues"] == 1
    assert sorted(quality["resumed"]) == ["business", "judgments", "risks", "trends"]


@pytest.mark.asyncio
async def test_a_resume_redoes_only_the_parts_without_a_saved_stage() -> None:
    host = StagedHost(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    del host.stages["done-trends"], host.stages["draft-trends"]
    host.broken = False
    host.labels.clear()
    outcome = await run_workflow_script(SCRIPT, {"resume": True}, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    assert sorted(host.labels) == ["Editor", "Financial trends", "Verify Financial trends", "Verify Financial trends (second reader)"]


@pytest.mark.asyncio
async def test_stages_from_other_briefs_are_ignored() -> None:
    host = StagedHost(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    host.prepared = {**host.prepared, "as_of": "2026-01-31"}
    host.broken = False
    host.labels.clear()
    outcome = await run_workflow_script(SCRIPT, {"resume": True}, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    assert "Business" in host.labels and "Core judgments" in host.labels


@pytest.mark.asyncio
async def test_a_judgment_without_a_checked_review_stays_as_it_was() -> None:
    """AAPL acceptance: two of five reviews were removed by the checks and the
    two judgments vanished from the review list instead of staying as they were."""

    class SkipJ2(Host):
        async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
            result = await super().agent(prompt, opts)
            if opts["label"].startswith(("Review", "Revise Review")) and isinstance(result, dict):
                result["reviews"] = [r for r in result["reviews"] if r["base_id"] != "J2"]
            return result

    base = [{"id": f"J{i}", "statement": f"Judgment {i}."} for i in range(1, 4)]
    host = SkipJ2(
        {"base_thread_id": "base", "base_judgments": base, "sections": ["business", "changes"]},
        editor={"summary": [], "drop": [], "judgment_conflicts": []},
    )
    await _run(host)
    reviews = {r["base_id"]: r for r in final(host)["judgments"]["reviews"]}
    assert set(reviews) == {"J1", "J2", "J3"}
    assert reviews["J2"]["verdict"] == "insufficient" and reviews["J2"]["sources"] == []
    assert reviews["J1"]["verdict"] == "weaken"


@pytest.mark.asyncio
async def test_independent_review_checks_use_local_indexes():
    base = [{"id": f"J{i}", "statement": f"Judgment {i}."} for i in range(1, 6)]
    issue = [{"claim": 2, "problem": "wrong number"}]

    class FixJ3(Host):
        async def agent(self, prompt, opts):
            if opts["label"] == "Revise Review J1 J2 J3":
                self.labels.append(opts["label"])
                return {"fixes": [{"index": 2, "base_id": "J3", "verdict": "weaken", "reason": "J3 slowed (revised).",
                                   "proposed_statement": "Slower.", "sources": ["q#mdna-p2"]}]}
            return await super().agent(prompt, opts)

    host = FixJ3(new(base_thread_id="base", base_judgments=base),
                 verifier_issues={"Review J1 J2 J3": issue}, second_issues={"Review J1 J2 J3": [{"claim": 0, "problem": "wrong number"}]})
    await _run(host)
    result = final(host)
    prompt = host.prompts["Verify Review J1 J2 J3 (revised)"].split("## 草稿", 1)[1]
    assert "J3 slowed (revised)." in prompt and "J1 slowed." not in prompt
    assert result["quality"]["pending_reviews"] == ["J3"]
    assert next(r for r in result["judgments"]["reviews"] if r["base_id"] == "J5")["verdict"] == "weaken"
    # Five judgments go 3 + 2, not 4 + 1: the largest batch sets the pace.
    assert [label for label in host.labels if label.startswith("Review")] == ["Review J1 J2 J3", "Review J4 J5"]


@pytest.mark.asyncio
async def test_no_verifier_receipt_quarantines_only_the_failed_unit():
    class BadReply(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"].startswith("Verify Business"):
                return {"pass": False, "issues": []}
            return reply

    host = BadReply(new(reuse={"claims": [{"text": "Old business", "sources": ["a"]}]}))
    await _run(host)
    assert host.labels.count("Verify Business") == 2 and "Business" not in host.labels
    assert "business" not in final(host)["analysis"] and "trends" in final(host)["analysis"]


@pytest.mark.asyncio
async def test_missing_batch_keeps_every_judgment():
    base = [{"id": f"J{i}", "statement": f"Judgment {i}."} for i in range(1, 6)]
    host = Host(new(base_thread_id="base", base_judgments=base), fail_labels=("Review J4 J5",))
    await _run(host)
    assert final(host)["quality"]["pending_reviews"] == ["J4", "J5"]
    assert len(final(host)["judgments"]["reviews"]) == 5


@pytest.mark.asyncio
async def test_oversized_citation_is_repaired_before_host_validation():
    class LongId(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"] == "Core judgments":
                reply["judgments"][0]["sources"] = ["x" * 201]
            return reply

    host = LongId(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    json.dumps(final(host)["quality"])
    assert "Revise Core judgments" in host.labels
    assert final(host)["judgments"]["candidates"][0]["sources"] == ["a#mdna-p1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [False, True])
async def test_editor_cannot_certify_own_correction(accepted):
    class Correction(Host):
        async def research(self, action, opts):
            if action == "check" and opts.get("unit") == "correctionJ1":
                return {"judgments": {"candidates": {"issues": []}}}
            return await super().research(action, opts)

    editor = {"summary": [], "drop": [], "judgment_conflicts": [
        {"id": "J1", "reason": "wrong scope", "replacement": {"statement": "Correct scope", "sources": ["a"]}},
    ]}
    failures = {} if accepted else {"Summary and corrections": [{"claim": 0, "problem": "still wrong"}]}
    host = Correction(new(), editor=editor, verifier_issues=failures)
    await _run(host)
    assert host.labels.count("Verify Summary and corrections") == 1
    assert final(host)["judgments"]["candidates"] == ([editor["judgment_conflicts"][0]["replacement"]] if accepted else [])


@pytest.mark.asyncio
async def test_review_deduplicates_whole_tables_and_splits_long_inputs():
    class Tables(Host):
        async def research(self, action, opts):
            if action == "brief" and opts["task"].startswith("review-"):
                return {"text": "[table-a] 表格\nrow one\nrow two\n\n[" + opts["task"] + "] " + "a" * 51000}
            return await super().research(action, opts)

    base = [{"id": f"J{i}", "statement": "X"} for i in range(1, 5)]
    host = Tables(new(base_thread_id="base", base_judgments=base))
    await _run(host)
    for label in ("Review J1 J2", "Review J3 J4"):
        assert host.prompts[label].count("row two") == 1
        assert "见本批上文" in host.prompts[label]
    assert len(final(host)["judgments"]["reviews"]) == 4


@pytest.mark.asyncio
async def test_failed_revision_verifier_preserves_verified_unchanged_claims():
    host = Host(new(), verifier_issues={"Business": [{"claim": 0, "problem": "citation"}]},
                fail_labels=("Verify Business (revised)",))
    await _run(host)
    assert final(host)["analysis"]["business"] == [{"text": "Business two", "sources": ["x"]}]
    assert "business" in final(host)["quality"]["unchecked"]


@pytest.mark.asyncio
async def test_verbatim_summary_reuses_receipt_but_focus_and_new_sources_require_verification():
    original = {"text": "Business", "sources": ["a#business-p1"]}
    editor = {"summary": [original, {**original, "sources": ["x"]}], "focus": [original],
              "drop": [], "judgment_conflicts": []}
    host = Host(new(focus="Growth"), editor=editor, verifier_issues={
        "Summary and corrections": [{"claim": 0, "problem": "wrong evidence"}, {"claim": 1, "problem": "off topic"}],
        # The fill-in round asks once more for the focus answer; rejected here too.
        "Fill-in summary": [{"claim": 0, "problem": "off topic"}],
    })
    await _run(host)
    result = final(host)
    assert result["analysis"]["summary"] == [original]
    assert "focus" not in result["analysis"]
    quality = result["quality"]
    assert quality["editor"]["checked_indexes"] == [1, 2]
    assert [r["section"] for r in quality["removed"]] == ["summary", "focus"]
    assert "Fill in summary" in host.labels and "focus" in quality["unchecked"]


@pytest.mark.asyncio
async def test_only_identical_retained_summary_skips_extra_verifier():
    editor = {"summary": [{"text": "Business", "sources": ["a#business-p1"]}], "drop": [], "judgment_conflicts": []}
    host = Host(new(), editor=editor)
    await _run(host)
    assert "Verify Summary and corrections" not in host.labels
    assert final(host)["analysis"]["summary"] == editor["summary"]
    assert any(a == "check" and o.get("unit") == "summary" for a, o in host.calls)


@pytest.mark.asyncio
async def test_a_summary_that_restates_its_basis_needs_no_verifier():
    editor = {"summary": [
        {"text": "概括：Business two", "sources": ["x"], "basis": ["business:1"]},
        {"text": "Risks two", "sources": ["x"], "basis": ["risks:1"]},
    ], "drop": [], "judgment_conflicts": []}
    host = Host(new(), editor=editor)
    await _run(host)
    assert "Verify Summary and corrections" not in host.labels
    assert [s["text"] for s in final(host)["analysis"]["summary"]] == ["概括：Business two", "Risks two"]
    assert final(host)["quality"]["editor"]["restated"] == 2 and final(host)["quality"]["editor"]["post_checks"] == 0


@pytest.mark.asyncio
async def test_new_numbers_foreign_sources_or_dropped_basis_go_to_one_verifier():
    editor = {"summary": [
        {"text": "Business two 增长 12%", "sources": ["x"], "basis": ["business:1"]},  # a number the basis lacks
        {"text": "Business two", "sources": ["a#business-p1"], "basis": ["business:1"]},  # a source the basis lacks
        {"text": "Risks two", "sources": ["x"], "basis": ["risks:1"]},  # basis dropped below
        {"text": "Trends", "sources": ["x"], "basis": ["trends:1"]},  # restates
    ], "drop": [{"ref": "risks:1", "kind": "duplicate", "reason": "重复"}], "judgment_conflicts": []}
    host = Host(new(), editor=editor, verifier_issues={"Summary and corrections": [{"claim": 0, "problem": "12% 无出处"}]})
    await _run(host)
    assert host.labels.count("Verify Summary and corrections") == 1
    quality = final(host)["quality"]
    assert quality["editor"]["checked_indexes"] == [0, 1, 2]
    assert [s["text"] for s in final(host)["analysis"]["summary"]] == ["Business two", "Risks two", "Trends"]
    assert quality["removed"] == [{"section": "summary", "text": "Business two 增长 12%", "reason": "12% 无出处"}]


@pytest.mark.asyncio
async def test_receipt_shape_errors_are_corrected_without_another_dispatch():
    class Sloppy(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"] == "Verify Business":
                # A claim number as a string, a fail without a reason.
                return {"results": [{"claim": "0", "ok": True}, {"claim": 1, "ok": False}]}
            if opts["label"] == "Verify Risks":
                # An index past the draft, a whole-part issue, one claim named twice.
                return {"results": [{"claim": 0, "ok": True}, {"claim": 1, "ok": True}, {"claim": 1, "ok": False, "problem": "不支撑"},
                                    {"claim": 9, "ok": False}], "issues": [{"problem": "整段缺少现金流"}]}
            return reply

    host = Sloppy(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert host.labels.count("Verify Business") == 1 and host.labels.count("Verify Risks") == 1
    assert "Revise Business" in host.labels and "Revise Risks" in host.labels
    assert "整段缺少现金流" in host.prompts["Revise Risks"]
    assert '"claim":1' in host.prompts["Revise Risks"].replace(" ", "")


@pytest.mark.asyncio
async def test_a_receipt_without_verdicts_is_asked_again_and_a_left_out_claim_once_more():
    class Partial(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"].endswith("(second reader)"):
                return None  # the first reader's receipt stands alone
            if opts["label"] == "Verify Business":
                # First: the old pass/issues shape (no verdicts) -> asked again.
                if self.labels.count("Verify Business") == 1:
                    return {"pass": True, "issues": []}
                return {"results": [{"claim": 0, "ok": True}]}  # claim 1 left out
            if opts["label"] == "Verify Risks":
                if self.labels.count("Verify Risks") == 1:
                    return {"results": [{"claim": 0, "ok": True}]}  # claim 1 left out
                return reply  # asked again for claim 1 only
            return reply

    host = Partial(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    # Risks: the second ask carries only the claim left out.
    assert host.labels.count("Verify Risks") == 2
    result = final(host)
    assert [c["text"] for c in result["analysis"]["risks"]] == ["Risks", "Risks two"]
    # Business: two dispatches used up; claim 1 never got a verdict, so it is
    # checked once more in the second round rather than passed.
    assert host.labels.count("Verify Business") == 2 and "Verify Business (revised)" in host.labels
    assert [c["text"] for c in result["analysis"]["business"]] == ["Business", "Business two"]


@pytest.mark.asyncio
async def test_a_claim_passes_only_when_neither_reader_objects():
    class SecondObjects(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"] == "Verify Risks":
                return receipt(prompt, [{"claim": 0, "problem": "wrong year"}])
            if opts["label"] == "Verify Risks (second reader)":
                return receipt(prompt, [{"claim": 0, "problem": "another year"}, {"claim": 1, "problem": "misread source"}])
            return reply

    host = SecondObjects(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    # Both see the same draft, and the writer gets every objection once per claim.
    drafts = [host.prompts[f"Verify Risks{x}"] for x in ("", " (second reader)")]
    assert drafts[0] == drafts[1]
    todo = host.prompts["Revise Risks"]
    assert "wrong year" in todo and "another year" in todo and "misread source" in todo
    assert final(host)["quality"]["verifier_issues"] == 2


@pytest.mark.asyncio
async def test_program_corrected_citations_skip_the_revision():
    class Fixing(Host):
        async def research(self, action, opts):
            reply = await super().research(action, opts)
            if action == "check" and opts.get("unit") == "trends":
                reply["sections"]["trends"] = {"issues": [], "fixes": [{"claim": 1, "sources": ["acc:Revenues:2024-09-28"], "replaced": {"x": "acc:Revenues:2024-09-28"}}]}
            return reply

    host = Fixing(new(), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert "Revise Financial trends" not in host.labels
    result = final(host)
    assert result["analysis"]["trends"][1]["sources"] == ["acc:Revenues:2024-09-28"]
    assert result["quality"]["autofixed"] == [{"section": "trends", "replaced": {"x": "acc:Revenues:2024-09-28"}}]
    assert "acc:Revenues:2024-09-28" in host.prompts["Verify Financial trends"]


@pytest.mark.asyncio
async def test_a_revision_returns_only_its_changes():
    class Patch(Host):
        async def agent(self, prompt, opts):
            if opts["label"] == "Revise Risks":
                self.labels.append(opts["label"])
                self.prompts[opts["label"]] = prompt
                self.opts[opts["label"]] = opts
                return {"fixes": [{"index": 1, "drop": True}, {"index": None, "text": "现金流风险", "sources": ["a#risk-p2"]}, {"index": 7, "text": "bad index"}]}
            return await super().agent(prompt, opts)

    host = Patch(new(), verifier_issues={"Risks": [{"claim": 1, "problem": "不支撑"}, {"claim": None, "problem": "没有覆盖：现金流"}]},
                 editor={"summary": [], "drop": [], "judgments_conflicts": [], "judgment_conflicts": []})
    await _run(host)
    assert "只交回改动" in host.prompts["Revise Risks"] and host.opts["Revise Risks"]["schema"]["required"] == ["fixes"]
    result = final(host)
    # The entry with an index past the draft and no sources is not a claim: ignored.
    assert [c["text"] for c in result["analysis"]["risks"]] == ["Risks", "现金流风险"]
    assert result["quality"]["withdrawn"] == [{"section": "risks", "text": "Risks two"}]
    assert result["quality"]["removed"] == []
    # Only the added and the changed claims are checked again; "Risks" passed and did not change.
    revised = host.prompts["Verify Risks (revised)"].split("## 草稿", 1)[1]
    assert '"text":"Risks",' not in revised and "现金流风险" in revised
    # The passed claim comes along as context for contradictions.
    assert '"text":"Risks",' in host.prompts["Verify Risks (revised)"].split("## 草稿", 1)[0]


@pytest.mark.asyncio
async def test_roles_name_their_stand_ins_and_the_editor_is_essential():
    host = Host(new(sections=["business", "valuation"]), editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert host.opts["Business"]["fallback"] == ["equity-analyst"]
    assert host.opts["Valuation"]["fallback"] == ["sec-analyst"]
    assert host.opts["Verify Business"]["fallback"] == ["research-editor"]
    assert host.opts["Editor"]["fallback"] == ["verifier"] and host.opts["Editor"]["essential"] is True
    assert "essential" not in host.opts["Business"]


@pytest.mark.asyncio
async def test_remarks_the_verifier_marks_as_not_failing_are_not_issues():
    host = Host(new(), verifier_issues={"Business": [
        {"claim": 0, "problem": "非事实性提示（不影响通过）：可补充地区收入"},
        {"claim": 1, "problem": "措辞可更精确", "blocking": False},
    ]}, editor={"summary": [], "drop": [], "judgment_conflicts": []})
    await _run(host)
    assert "Revise Business" not in host.labels
    assert [c["text"] for c in final(host)["analysis"]["business"]] == ["Business", "Business two"]
    assert "List as not ok only problems that make a sentence wrong" in host.prompts["Verify Business"]


@pytest.mark.asyncio
async def test_a_focus_answer_borrows_its_basis_sources_before_it_is_removed():
    class Widening(Host):
        async def research(self, action, opts):
            reply = await super().research(action, opts)
            if action == "check" and opts.get("unit") == "summary":
                reply["sections"]["summary"] = {"issues": [{"claim": 0, "problem": "12% 与所引来源不一致"}]}
            if action == "check" and opts.get("unit") == "summarysources":
                self.widened = opts["analysis"]["summary"]
                reply["sections"]["summary"] = {"issues": []}
            return reply

    editor = {"summary": [], "focus": [{"text": "服务增长 12%", "sources": ["a#business-p1"], "basis": ["business:1"]}],
              "drop": [], "judgment_conflicts": []}
    host = Widening(new(focus="服务"), editor=editor)
    await _run(host)
    assert host.widened == [{**editor["focus"][0], "sources": ["a#business-p1", "x"]}]
    result = final(host)
    assert result["analysis"]["focus"] == [{"text": "服务增长 12%", "sources": ["a#business-p1", "x"]}]
    # Still answers the question only if the verifier says so: one merged check.
    assert host.labels.count("Verify Summary and corrections") == 1
    assert result["quality"]["editor"]["widened"] == 1 and result["quality"]["removed"] == []


@pytest.mark.asyncio
async def test_every_dispatch_opens_with_the_shared_brief() -> None:
    """What differs by task goes last, so all children share a cached prefix."""
    host = Host(
        new(focus="毛利率"),
        verifier_issues={"Risks": [{"claim": 0, "problem": "x"}]},
        editor={"summary": [{"text": "Summary.", "sources": ["a#business-p1"], "basis": ["business:0"]}], "focus": [{"text": "F.", "sources": ["x"]}], "drop": [], "judgment_conflicts": []},
    )
    await _run(host)
    assert {"Revise Risks", "Verify Risks (revised)", "Editor"} <= set(host.prompts)
    assert [label for label, prompt in host.prompts.items() if not prompt.startswith("<brief common>\n")] == []
