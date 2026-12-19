"""The shipped company-research script, run against a fake host."""

from __future__ import annotations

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


class Host:
    def __init__(self, prepared: dict[str, Any], fail_labels: tuple[str, ...] = ()) -> None:
        self.prepared = prepared
        self.fail_labels = fail_labels
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.labels: list[str] = []

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        label = opts["label"]
        self.labels.append(label)
        assert opts["agentType"] == ("valuation-analyst" if label == "Valuation" else "sec-analyst")
        if label in self.fail_labels:
            return None
        if label == "Core judgments":
            return {"judgments": [{"statement": "Services grow faster.", "sources": ["a#mdna-p1"]}]}
        if label.startswith("Review"):
            return {"verdict": "weaken", "reason": "Growth slowed.", "proposed_statement": "Slower.", "sources": ["q#mdna-p2"]}
        return {"claims": [{"text": label, "sources": ["a#business-p1"]}]}

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        self.calls.append((action, opts))
        if action == "prepare":
            return {"root": "research/t", "state": "partial", "as_of": "2025-01-31", "company": "Apple Inc.", "focus": "", **self.prepared}
        return {"state": "partial", "errors": [], "gaps": [], "wall_s": 1.0, "claims": {}, "judgments": 1}


async def _run(host: Host):
    outcome = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    return outcome


@pytest.mark.asyncio
async def test_new_research_writes_three_sections_and_core_judgments() -> None:
    host = Host({"base_thread_id": None, "base_judgments": []})
    await _run(host)
    assert [c[0] for c in host.calls] == ["collect", "prepare", "finalize"]
    assert sorted(host.labels) == ["Business", "Core judgments", "Financial trends", "Risks"]
    final = host.calls[-1][1]
    assert set(final["analysis"]) == {"business", "trends", "risks"}
    assert final["judgments"]["candidates"][0]["statement"] == "Services grow faster."
    assert final["judgments"]["reviews"] == []


@pytest.mark.asyncio
async def test_review_tests_each_base_judgment_and_summarizes_changes() -> None:
    host = Host(
        {
            "base_thread_id": "base",
            "base_judgments": [{"id": "J1", "statement": "Fast growth."}, {"id": "J2", "statement": "Strong cash."}],
        }
    )
    await _run(host)
    assert "Core judgments" not in host.labels
    assert {"Changes since base", "Review J1", "Review J2"} <= set(host.labels)
    final = host.calls[-1][1]
    assert set(final["analysis"]) == {"business", "trends", "risks", "changes"}
    assert [r["base_id"] for r in final["judgments"]["reviews"]] == ["J1", "J2"]


@pytest.mark.asyncio
async def test_a_failed_analyst_leaves_its_section_out_but_the_run_seals() -> None:
    host = Host({"base_thread_id": None, "base_judgments": []}, fail_labels=("Risks",))
    await _run(host)
    final = host.calls[-1][1]
    assert set(final["analysis"]) == {"business", "trends"}


@pytest.mark.asyncio
async def test_blocked_data_skips_the_analysts() -> None:
    host = Host({"state": "blocked"})
    outcome = await _run(host)
    assert host.labels == []
    assert outcome.result["status"] == "blocked"


class ValidatingHost(Host):
    """Every dispatch goes through the real validator with the shipped caps."""

    def __init__(self, prepared: dict[str, Any]) -> None:
        import yaml

        from ptc_agent.agent.middleware.background_subagent.workflow.validation import validate_dispatch
        from src.config.models import WorkflowOrchestrationConfig

        super().__init__(prepared)
        config = yaml.safe_load((Path(__file__).resolve().parents[4] / "config.yaml").read_text())
        self.caps = WorkflowOrchestrationConfig(**config["workflow"])
        self.validate = validate_dispatch
        self.refused: list[str] = []

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        try:
            self.validate(
                prompt=prompt,
                opts=opts,
                known_subagent_types=["sec-analyst"],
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
        {"base_thread_id": None, "base_judgments": []},
        {"base_thread_id": "base", "base_judgments": [{"id": "J1", "statement": "Fast growth."}]},
    ],
)
async def test_every_dispatch_passes_the_shipped_schema_caps(prepared) -> None:
    # A real run once failed every analyst dispatch on schema_max_depth.
    host = ValidatingHost(prepared)
    await _run(host)
    assert host.labels
    assert host.refused == []


@pytest.mark.asyncio
async def test_a_priced_stock_gets_a_valuation_section_from_the_valuation_analyst() -> None:
    host = Host({"base_thread_id": None, "base_judgments": [], "valuation": True})
    await _run(host)
    assert "Valuation" in host.labels
    assert set(host.calls[-1][1]["analysis"]) == {"business", "trends", "risks", "valuation"}


class NoSpecialistHost(Host):
    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        if opts["agentType"] == "valuation-analyst":
            raise ValueError("opts.agentType 'valuation-analyst' is unknown")
        self.labels.append(opts["label"])
        return {"claims": [{"text": opts["label"], "sources": ["a#business-p1"]}]} if opts["label"] != "Core judgments" else {"judgments": []}


@pytest.mark.asyncio
async def test_without_the_valuation_analyst_the_sec_analyst_writes_valuation() -> None:
    host = NoSpecialistHost({"base_thread_id": None, "base_judgments": [], "valuation": True})
    await _run(host)
    assert "valuation" in host.calls[-1][1]["analysis"]
