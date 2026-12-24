"""The shipped research-memo script, run against a fake host."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowLimits,
    run_workflow_script,
)

FOLDER = Path(__file__).resolve().parents[4] / "workflows/research-memo"
SCRIPT = (FOLDER / "workflow.js").read_text()


def receipt(prompt: str, issues) -> dict:
    """The verifier's reply in the per-sentence shape: one verdict per numbered
    sentence of the draft, sentence issues on their claim, the rest whole-part."""
    import re as _re

    draft = prompt.split("## 程序发现的问题", 1)[0]
    draft = draft[max(draft.rfind("## 草稿（"), draft.rfind("## 回答（"), draft.rfind("## 备忘录（")):]
    count = len(_re.findall(r"^\d+\. ", draft, _re.M))
    issues = list(issues or [])
    bad = {x["claim"]: x for x in issues if isinstance(x.get("claim"), int) and 0 <= x["claim"] < count}
    return {
        "results": [{"claim": k, "ok": k not in bad, **({"problem": bad[k].get("problem", "")} if k in bad else {}),
                     **({"blocking": bad[k]["blocking"]} if k in bad and "blocking" in bad[k] else {})} for k in range(count)],
        "issues": [x for x in issues if not (isinstance(x.get("claim"), int) and 0 <= x["claim"] < count)],
    }


class Host:
    def __init__(self, *, first_issues=(), verifier=(), second_issues=(), delivered=True, program_fixes=()):
        self.program_fixes = list(program_fixes)
        self.first_issues, self.verifier, self.second_issues = list(first_issues), list(verifier), list(second_issues)
        self.delivered = delivered
        self.calls: list[tuple[str, dict]] = []
        self.labels: list[str] = []
        self.prompts: list[str] = []
        self.checks = 0

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        self.labels.append(opts["label"])
        self.prompts.append(prompt)
        if opts["agentType"] == "verifier":
            issues = self.verifier if "revised" not in opts["label"] else []
            return receipt(prompt, issues)
        assert opts["agentType"] == "equity-analyst"
        if opts["label"] == "Revise memo":
            return {"fixes": [{"index": 0, "section": "thesis", "text": "修改后一", "sources": ["a"]},
                              {"index": 1, "section": "risks", "text": "修改后二", "sources": ["b"]}]}
        text = "初稿"
        return {
            "status": "done",
            "title": "苹果投资备忘录",
            "claims": [
                {"section": "thesis", "text": f"{text}一", "sources": ["a"]},
                {"section": "risks", "text": f"{text}二", "sources": ["b"]},
            ],
            "stance": "中性偏多",
            "key_points": ["服务增长"],
            "uncertain": ["估值"],
        }

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        self.calls.append((action, opts))
        if action == "memo_brief":
            return {"claims": 30 if self.delivered else 0, "judgments": 3, "chars": 100}
        if action == "memo_text":
            return {"text": "<brief>"}
        if action == "save":
            return {"key": opts["key"], "saved": True}
        if action == "check_memo":
            self.checks += 1
            return {"issues": self.first_issues if self.checks == 1 else self.second_issues,
                    "fixes": self.program_fixes if self.checks == 1 else []}
        if action == "memo":
            return {"file": f"memo/memo.{opts['format']}", "title": opts["title"], "sections": ["投资要点"], "claims": len(opts["claims"]), "numbers": {"matched": 3, "checked": 3}, "sealed": 4}
        raise AssertionError(action)


async def _run(host, args):
    return await run_workflow_script(SCRIPT, args, host, WorkflowLimits())


@pytest.mark.asyncio
async def test_a_clean_memo_is_written_checked_laid_out_and_sealed():
    host = Host()
    outcome = await _run(host, {"format": "pdf"})
    assert outcome.status == "completed", outcome.error
    assert [c[0] for c in host.calls] == ["memo_brief", "memo_text", "save", "check_memo", "memo"]
    assert host.labels == ["Memo draft", "Verify memo"]
    # The verifier reads the analyst's handoff note.
    assert "中性偏多" in host.prompts[1]
    final = host.calls[-1][1]
    assert final["format"] == "pdf" and final["notes"] == {"checked": True, "unverified": [], "first_issues": 0}
    assert outcome.result["file"] == "memo/memo.pdf" and outcome.result["handoff"]["stance"] == "中性偏多"


@pytest.mark.asyncio
async def test_problems_are_revised_once_and_what_still_fails_is_removed():
    host = Host(first_issues=[{"claim": None, "problem": "缺少「财务与现金流」一节"}], verifier=[{"claim": 1, "problem": "推断过度"}], second_issues=[{"claim": 1, "problem": "仍然对不上"}])
    outcome = await _run(host, {"format": "docx"})
    assert outcome.status == "completed", outcome.error
    # The revised sentence still fails the program check, so nothing is left to verify.
    assert host.labels == ["Memo draft", "Verify memo", "Revise memo"]
    final = host.calls[-1][1]
    assert [c["text"] for c in final["claims"]] == ["初稿一"]
    assert final["notes"]["unverified"] == ["修改后二"] and final["notes"]["first_issues"] == 2


@pytest.mark.asyncio
async def test_no_memo_without_a_delivered_report_or_a_format():
    outcome = await _run(Host(delivered=False), {"format": "docx"})
    assert outcome.status != "completed" and "还没有交付报告" in (outcome.error or "")
    outcome = await _run(Host(), {})
    assert outcome.status != "completed" and "format" in (outcome.error or "")


def test_the_card_matches_the_script():
    card = json.loads((FOLDER / "capability.json").read_text())
    assert card["params"]["properties"]["format"]["enum"] == ["docx", "pdf"]
    assert "name: 'research-memo'" in SCRIPT


@pytest.mark.asyncio
async def test_the_schemas_sent_fit_the_dispatch_caps():
    """Each response schema passes the engine's own shape check (depth, keys)."""
    from ptc_agent.agent.middleware.background_subagent.workflow.validation import _validate_schema
    from src.config.models import WorkflowOrchestrationConfig

    from . import test_research_question_workflow as question

    seen = []

    def recording(base):
        class Recording(base):
            async def agent(self, prompt, opts):
                seen.append((opts["label"], opts["schema"]))
                return await super().agent(prompt, opts)
        return Recording(verifier=[{"claim": 1, "problem": "x"}])

    await _run(recording(Host), {"format": "pdf"})
    await question._run(recording(question.Host), {"question": "q?"})
    assert {"Memo draft", "Verify memo", "Revise memo", "Answer", "Verify answer", "Revise answer"} <= {label for label, _ in seen}
    for _, schema in seen:
        _validate_schema(schema, WorkflowOrchestrationConfig())


@pytest.mark.asyncio
async def test_invalid_verifier_cannot_export_memo():
    class Broken(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            return {"issues": []} if opts["agentType"] == "verifier" else reply

    host = Broken()
    outcome = await _run(host, {"format": "pdf"})
    assert outcome.status != "completed"
    assert host.labels.count("Verify memo") == 2
    assert all(action != "memo" for action, _ in host.calls)


@pytest.mark.asyncio
async def test_a_whole_memo_issue_goes_to_the_analyst_instead_of_failing_the_memo():
    """The verifier is told claim may be null (a missing section); that is an
    issue for the analyst, not an invalid receipt that fails the memo."""
    host = Host(verifier=[{"claim": None, "problem": "缺少估值一节"}, {"claim": 99, "problem": "篇幅过长"}])
    outcome = await _run(host, {"format": "pdf"})
    assert outcome.status == "completed", outcome.error
    assert host.labels.count("Verify memo") == 1
    revise = host.prompts[host.labels.index("Revise memo")]
    assert "缺少估值一节" in revise and "篇幅过长" in revise and "只交回改动" in revise


@pytest.mark.asyncio
async def test_a_failed_second_check_keeps_the_verified_sentences():
    class SecondFails(Host):
        async def agent(self, prompt, opts):
            if opts["label"] == "Verify memo (revised)":
                self.labels.append(opts["label"])
                return None
            if opts["label"] == "Revise memo":
                self.labels.append(opts["label"])
                return {"fixes": [{"index": 1, "text": "改后二", "sources": ["c"]}]}
            return await super().agent(prompt, opts)

    host = SecondFails(verifier=[{"claim": 1, "problem": "推断过度"}])
    outcome = await _run(host, {"format": "docx"})
    assert outcome.status == "completed", outcome.error
    final = host.calls[-1][1]
    assert [c["text"] for c in final["claims"]] == ["初稿一"]
    assert final["claims"][0]["section"] == "thesis"
    assert final["notes"]["unverified"] == ["改后二"]


@pytest.mark.asyncio
async def test_a_figure_the_program_filled_in_reaches_the_memo():
    host = Host(program_fixes=[{"claim": 0, "text": "营收 8,942.38 亿新台币", "sources": ["tsm#fact-1"], "expanded": ["fact:revenue:FY2024"]}])
    outcome = await _run(host, {"format": "docx"})
    assert outcome.status == "completed", outcome.error
    assert host.calls[-1][1]["claims"][0] == {"section": "thesis", "text": "营收 8,942.38 亿新台币", "sources": ["tsm#fact-1"]}


@pytest.mark.parametrize("folder", ["research-memo", "research-question", "company-research"])
def test_no_script_hard_codes_the_dollar(folder):
    script = (FOLDER.parent / folder / "workflow.js").read_text()
    assert "figures in 亿美元" not in script
