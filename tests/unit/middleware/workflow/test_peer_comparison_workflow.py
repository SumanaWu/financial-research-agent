"""The shipped peer-comparison script, run against a fake host."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowLimits,
    run_workflow_script,
)

SCRIPT = (
    Path(__file__).resolve().parents[4] / "workflows/peer-comparison/workflow.js"
).read_text()


class Host:
    def __init__(self, peers: list[str], failing: tuple[str, ...] = ()) -> None:
        self.peers = peers
        self.failing = failing
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.labels: list[str] = []

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        self.labels.append(opts["label"])
        if opts["label"] == "Core judgments":
            return {"judgments": [{"statement": "Leads on margin.", "sources": ["a#mdna-p1"]}]}
        return {"claims": [{"text": opts["label"], "sources": ["a#business-p1"]}]}

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        self.calls.append((action, opts))
        if action == "collect":
            return {"peers": self.peers, "wall_s": 1.0}
        if action == "collect_peer":
            if opts["cik"] in self.failing:
                raise WorkflowHostError("SEC unavailable")
            return {"cik": opts["cik"]}
        if action == "prepare":
            return {"root": "research/t", "state": "partial", "as_of": "2024-12-31", "company": "Apple Inc.",
                    "focus": "", "base_thread_id": None, "base_judgments": [], "peers": [{"cik": c} for c in self.peers]}
        return {"state": "partial", "errors": [], "gaps": [], "wall_s": 1.0, "claims": {}, "judgments": 1}


@pytest.mark.asyncio
async def test_every_peer_is_collected_before_prepare_and_a_peer_section_is_written() -> None:
    host = Host(["0000789019", "0001018724"])
    outcome = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    actions = [c[0] for c in host.calls]
    assert actions[0] == "collect" and actions[-2:] == ["prepare", "finalize"]
    assert sorted(c[1]["cik"] for c in host.calls if c[0] == "collect_peer") == ["0000789019", "0001018724"]
    assert "Peer comparison" in host.labels
    assert set(host.calls[-1][1]["analysis"]) == {"business", "trends", "risks", "peers"}


@pytest.mark.asyncio
async def test_a_failed_peer_does_not_stop_the_run() -> None:
    host = Host(["0000789019", "0001018724"], failing=("0000789019",))
    outcome = await run_workflow_script(SCRIPT, None, host, WorkflowLimits())
    assert outcome.status == "completed", outcome.error
    assert host.calls[-1][0] == "finalize"
