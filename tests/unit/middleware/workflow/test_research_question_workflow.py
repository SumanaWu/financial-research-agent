"""The shipped research-question script, run against a fake host."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowLimits,
    run_workflow_script,
)

SCRIPT = (Path(__file__).resolve().parents[4] / "workflows/research-question/workflow.js").read_text()


class Host:
    def __init__(self, *, first_issues=(), verifier=(), second_issues=()):
        self.first_issues, self.verifier, self.second_issues = list(first_issues), list(verifier), list(second_issues)
        self.calls: list[tuple[str, dict]] = []
        self.labels: list[str] = []
        self.checks = 0

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        self.labels.append(opts["label"])
        if opts["agentType"] == "verifier":
            issues = self.verifier if "revised" not in opts["label"] else []
            return {"pass": not issues, "issues": issues}
        text = "修改后" if opts["label"] == "Revise answer" else "初稿"
        return {"status": "done", "claims": [{"text": f"{text}一", "sources": ["a"]}, {"text": f"{text}二", "sources": ["b"]}]}

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        self.calls.append((action, opts))
        if action == "ask":
            return {"qid": "q1734567890123"}
        if action == "answer_brief":
            return {"qid": opts["qid"], "text": "<brief>"}
        if action == "check_answer":
            self.checks += 1
            return {"qid": opts["qid"], "issues": self.first_issues if self.checks == 1 else self.second_issues}
        if action == "answer":
            return {"qid": opts["qid"], "claims": len(opts["claims"]), "unverified": 0, "markdown": "答[1]"}
        raise AssertionError(action)


async def _run(host, args):
    outcome = await run_workflow_script(SCRIPT, args, host, WorkflowLimits())
    return outcome


@pytest.mark.asyncio
async def test_a_clean_answer_is_written_checked_and_rendered():
    host = Host()
    outcome = await _run(host, {"question": "服务毛利率怎么变的？"})
    assert outcome.status == "completed", outcome.error
    assert [c[0] for c in host.calls] == ["ask", "answer_brief", "check_answer", "answer"]
    assert host.labels == ["Answer", "Verify answer"]
    result = outcome.result
    assert result["answer"] == "答[1]" and result["checked"] is True and result["unverified"] == []


@pytest.mark.asyncio
async def test_problems_are_revised_once_and_what_still_fails_is_unverified():
    host = Host(first_issues=[{"claim": 1, "problem": "数字对不上"}], second_issues=[{"claim": 1, "problem": "仍然对不上"}])
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert "Revise answer" in host.labels
    final = host.calls[-1][1]
    assert [c["text"] for c in final["claims"]] == ["修改后一"]
    assert final["notes"]["unverified"] == ["修改后二"]


@pytest.mark.asyncio
async def test_a_missing_question_fails_with_a_reason():
    outcome = await _run(Host(), {})
    assert outcome.status != "completed"
    assert "question" in (outcome.error or "")
