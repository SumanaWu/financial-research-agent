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
    def __init__(self, *, first_issues=(), verifier=(), second_issues=(), second_verifier=(), fixes=None, program_fixes=(), needs=(), found=None):
        self.program_fixes, self.needs, self.found = list(program_fixes), list(needs), found
        self.first_issues, self.verifier, self.second_issues = list(first_issues), list(verifier), list(second_issues)
        self.second_verifier = second_verifier
        self.fixes = fixes
        self.calls: list[tuple[str, dict]] = []
        self.labels: list[str] = []
        self.prompts: dict[str, str] = {}
        self.opts: dict[str, dict] = {}
        self.checks = 0

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        self.labels.append(opts["label"])
        self.prompts[opts["label"]] = prompt
        self.opts[opts["label"]] = opts
        if opts["agentType"] == "verifier":
            if "revised" in opts["label"]:
                return self.second_verifier if isinstance(self.second_verifier, dict) or self.second_verifier is None else receipt(prompt, self.second_verifier)
            return receipt(prompt, self.verifier)
        if opts["label"] == "Revise answer":
            if self.fixes is not None:
                return {"fixes": self.fixes}
            return {"fixes": [{"index": 0, "text": "修改后一", "sources": ["a"]}, {"index": 1, "text": "修改后二", "sources": ["b"]}]}
        return {"status": "done", "claims": [{"text": "初稿一", "sources": ["a"]}, {"text": "初稿二", "sources": ["b"]}],
                **({"needs": self.needs} if self.needs else {})}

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
            return {"qid": opts["qid"], "issues": self.first_issues if self.checks == 1 else self.second_issues,
                    "fixes": self.program_fixes if self.checks == 1 else []}
        if action == "supplement":
            return {"task": opts["task"], "paragraphs": 1 if self.found else 0, "text": self.found or ""}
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
    # The first sentence passed: the writer's rewrite of it is ignored.
    assert [c["text"] for c in final["claims"]] == ["初稿一"]
    assert final["notes"]["unverified"] == ["修改后二"]


@pytest.mark.asyncio
async def test_a_missing_question_fails_with_a_reason():
    outcome = await _run(Host(), {})
    assert outcome.status != "completed"
    assert "question" in (outcome.error or "")


@pytest.mark.asyncio
async def test_the_second_round_checks_only_what_changed():
    host = Host(verifier=[{"claim": 1, "problem": "不支撑"}], fixes=[{"index": 1, "text": "改后二", "sources": ["c"]}])
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    context, revised = host.prompts["Verify answer (revised)"].split("## 草稿", 1)
    assert "改后二" in revised and "初稿一" not in revised
    assert "初稿一" in context.split("## 已通过的句子", 1)[1]
    assert [c["text"] for c in host.calls[-1][1]["claims"]] == ["初稿一", "改后二"]
    assert host.opts["Verify answer"]["essential"] is True and host.opts["Verify answer"]["fallback"] == ["research-editor"]


@pytest.mark.asyncio
async def test_a_failed_second_check_still_delivers_the_verified_unchanged_sentences():
    host = Host(verifier=[{"claim": 1, "problem": "不支撑"}], fixes=[{"index": 1, "text": "改后二", "sources": ["c"]}],
                second_verifier=None)
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert host.labels.count("Verify answer (revised)") == 2
    final = host.calls[-1][1]
    assert [c["text"] for c in final["claims"]] == ["初稿一"]
    assert final["notes"]["unverified"] == ["改后二"]


@pytest.mark.asyncio
async def test_receipt_shape_errors_do_not_cost_another_dispatch():
    host = Host(verifier=[{"claim": 7, "problem": "没有回答问题本身"}])
    host.verifier_reply = None
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert host.labels.count("Verify answer") == 1
    assert "没有回答问题本身" in host.prompts["Revise answer"]


@pytest.mark.asyncio
async def test_an_unchanged_failing_sentence_is_not_checked_again():
    host = Host(verifier=[{"claim": 1, "problem": "不支撑"}], fixes=[])
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert "Verify answer (revised)" not in host.labels
    assert host.calls[-1][1]["notes"]["unverified"] == ["初稿二"]


# --- Phase 7: the shared gate.


@pytest.mark.asyncio
async def test_a_figure_the_program_filled_in_reaches_the_reader():
    """A placeholder the program expanded was dropped with only the citations
    kept, and the reader saw the raw {fact:...} (Phase 7, D6)."""
    host = Host(program_fixes=[{"claim": 0, "text": "营收 3,910.35 亿美元", "sources": ["aapl#fact-1"], "expanded": ["fact:revenue:FY2024"]}])
    outcome = await _run(host, {"question": "营收多少？"})
    assert outcome.status == "completed", outcome.error
    assert host.calls[-1][1]["claims"][0] == {"text": "营收 3,910.35 亿美元", "sources": ["aapl#fact-1"]}
    assert "3,910.35" in host.prompts["Verify answer"]


@pytest.mark.asyncio
async def test_a_sentence_that_passed_is_frozen():
    host = Host(verifier=[{"claim": 1, "problem": "不支撑"}])
    await _run(host, {"question": "q?"})  # its revision rewrites both sentences
    assert [c["text"] for c in host.calls[-1][1]["claims"]] == ["初稿一", "修改后二"]


@pytest.mark.asyncio
async def test_a_sentence_the_verifier_skipped_is_asked_about_again_not_revised():
    class Skips(Host):
        async def agent(self, prompt, opts):
            reply = await super().agent(prompt, opts)
            if opts["label"] == "Verify answer" and self.labels.count("Verify answer") == 1:
                reply["results"] = reply["results"][:1]
            return reply

    host = Skips()
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert host.labels == ["Answer", "Verify answer", "Verify answer"]
    assert "初稿一" not in host.prompts["Verify answer"].split("## 草稿", 1)[1]
    assert len(host.calls[-1][1]["claims"]) == 2


@pytest.mark.asyncio
async def test_what_the_writer_lacks_is_looked_up_once():
    host = Host(needs=["2023 年的服务毛利率"], found="[a#mdna-p9] 补充段落")
    outcome = await _run(host, {"question": "q?"})
    assert outcome.status == "completed", outcome.error
    assert [c for c in host.calls if c[0] == "supplement"][0][1]["needs"] == ["2023 年的服务毛利率"]
    assert "补充段落" in host.prompts["Revise answer"] and "补充段落" in host.prompts["Verify answer"]
