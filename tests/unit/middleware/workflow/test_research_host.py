"""research(): fixed company-research steps, available only to shipped workflows."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowLimits,
    WorkflowUsageError,
    run_workflow_script,
)
from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
    build_command,
    run_research_action,
)

from .conftest import workflow_script as _script

SCOPE = {"spec": {"cik": "0000320193"}, "identity": "Jane Doe jane@research.org"}


class ExecBackend:
    def __init__(self, output: str = '{"state": "partial"}', exit_code: int = 0) -> None:
        self.output = output
        self.exit_code = exit_code
        self.commands: list[tuple[str, int | None]] = []
        self.writes: dict[str, str] = {}

    async def aexecute(self, command: str, *, timeout: int | None = None) -> Any:
        self.commands.append((command, timeout))
        return SimpleNamespace(output=self.output, exit_code=self.exit_code)

    async def awrite_text(self, path: str, content: str) -> bool:
        self.writes[path] = content
        return True


async def _run(backend: ExecBackend, action: str, *, source: str = "builtin", scope=SCOPE, opts=None):
    return await run_research_action(
        backend=backend,
        project=None,
        source=source,
        scope=scope,
        thread_id="t-1",
        action=action,
        opts=opts or {},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["inline", "saved", "file"])
async def test_only_shipped_workflows_may_run_research_steps(source: str) -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "collect", source=source)


@pytest.mark.asyncio
async def test_threads_without_a_research_scope_are_refused() -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "prepare", scope=None)


@pytest.mark.asyncio
async def test_unknown_actions_are_refused() -> None:
    with pytest.raises(WorkflowUsageError, match="unknown action"):
        await _run(ExecBackend(), "rm")


@pytest.mark.asyncio
async def test_collect_passes_identity_in_the_environment_with_a_fixed_root() -> None:
    backend = ExecBackend('noise\n{"action": "collect", "sources": 5}\n')
    result = await _run(backend, "collect")
    command, timeout = backend.commands[0]
    assert command.startswith("SEC_IDENTITY='Jane Doe jane@research.org' python3 -m company_research.cli collect")
    assert "--root research/t-1" in command
    assert timeout == 900
    assert result["sources"] == 5 and result["root"] == "research/t-1"


@pytest.mark.asyncio
async def test_collect_without_identity_leaves_it_to_the_collector() -> None:
    backend = ExecBackend('{"action": "collect", "cached": true}')
    await _run(backend, "collect", scope={"spec": {}})
    assert "SEC_IDENTITY" not in backend.commands[0][0]


@pytest.mark.asyncio
async def test_finalize_saves_analysis_drafts_before_running() -> None:
    backend = ExecBackend('{"state": "partial"}')
    await _run(
        backend,
        "finalize",
        opts={
            "analysis": {
                "business": [{"text": "Sells phones.", "sources": ["a#business-p1"]}, "junk"],
                "risks": None,
            }
        },
    )
    saved = json.loads(backend.writes["research/t-1/analysis/business.json"])
    assert saved == {"claims": [{"text": "Sells phones.", "sources": ["a#business-p1"]}]}
    assert "research/t-1/analysis/risks.json" not in backend.writes


@pytest.mark.asyncio
async def test_a_failed_step_raises_with_the_output_tail() -> None:
    with pytest.raises(WorkflowHostError, match=r"(?s)exit 1.*boom"):
        await _run(ExecBackend("Traceback\nValueError: boom", exit_code=1), "prepare")


def test_prepare_command_names_the_xlsx_scripts_and_pythonpath() -> None:
    command = build_command(
        "prepare",
        "research/t-1",
        workspace="/home/ws",
        pythonpath="/a:/b",
        xlsx_scripts="/home/.agents/skills/xlsx/scripts",
    )
    assert command.startswith("cd /home/ws && export PYTHONPATH=/a:/b")
    assert "--xlsx-scripts /home/.agents/skills/xlsx/scripts" in command


class _Layout:
    workspace = "/home/workspace/proj"

    def pythonpath(self, computer: Any) -> list[str]:
        return ["/home/workspace/proj/_internal/src"]


class _PTCSandbox:
    """Just what _sandbox_paths reads off the real sandbox."""

    layout = SimpleNamespace(skills="/home/.agents/skills")
    config = SimpleNamespace(filesystem=SimpleNamespace(working_directory="/home/workspace"))

    def workspace(self, project: Any) -> _Layout:
        return _Layout()


def test_paths_resolve_through_the_composite_backend_chain() -> None:
    # RunWorkflow's backend: Composite -> SandboxBackend -> PTCSandbox. A real
    # run once resolved nothing here and the collector could not be imported.
    from ptc_agent.agent.backends.composite import CompositeFilesystemBackend
    from ptc_agent.agent.backends.sandbox import SandboxBackend
    from ptc_agent.agent.middleware.background_subagent.workflow.research_host import _sandbox_paths

    backend = CompositeFilesystemBackend(sandbox=SandboxBackend(_PTCSandbox()), routes=[])
    assert _sandbox_paths(backend, None) == (
        "/home/workspace/proj",
        "/home/workspace/proj/_internal/src",
        "/home/.agents/skills/xlsx/scripts",
    )


class ResearchHost:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        return prompt

    def phase(self, title: str) -> None:
        pass

    def log(self, message: str) -> None:
        pass

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        if self.fail:
            raise WorkflowHostError("sec down")
        return {"action": action, "opts": opts}


@pytest.mark.asyncio
async def test_script_receives_the_step_result() -> None:
    outcome = await run_workflow_script(
        _script("return await research('prepare', { a: 1 });"),
        None,
        ResearchHost(),
        WorkflowLimits(),
    )
    assert outcome.result == {"action": "prepare", "opts": {"a": 1}}


@pytest.mark.asyncio
async def test_empty_strings_in_host_results_reach_the_script() -> None:
    # The native marshaller left the promise pending on a nested "", which
    # a prepare result with no research focus always contains.
    outcome = await run_workflow_script(
        _script(
            "const r = await research('prepare', { focus: '' });"
            " const a = await agent('p', {});"
            " return { focus: r.opts.focus, a };"
        ),
        None,
        ResearchHost(),
        WorkflowLimits(),
    )
    assert outcome.status == "completed", outcome.error
    assert outcome.result == {"focus": "", "a": "p"}


@pytest.mark.asyncio
async def test_a_failed_step_is_a_catchable_error() -> None:
    outcome = await run_workflow_script(
        _script("try { await research('collect'); } catch (e) { return String(e); }"),
        None,
        ResearchHost(fail=True),
        WorkflowLimits(),
    )
    assert outcome.result == "Error: sec down"


@pytest.mark.asyncio
async def test_research_binding_is_frozen_and_raw_binding_hidden() -> None:
    outcome = await run_workflow_script(
        _script("return [typeof globalThis.__host_research, typeof research];"),
        None,
        ResearchHost(),
        WorkflowLimits(),
    )
    assert outcome.result == ["undefined", "function"]


@pytest.mark.asyncio
async def test_progress_tracks_steps_and_the_analysis_gap() -> None:
    from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
        ResearchProgress,
    )

    backend = ExecBackend()
    progress = ResearchProgress(backend, "t-1", "run-1")
    await progress.started("collect")
    await progress.finished("collect", ok=True)
    await progress.started("prepare")
    await progress.finished("prepare", ok=True)
    state = json.loads(backend.writes["research/t-1/progress.json"])
    assert state["current"] == "analysis" and state["steps"]["analysis"]["status"] == "running"
    await progress.started("finalize")
    await progress.finished("finalize", ok=False)
    await progress.ended("failed", "research('finalize') failed")
    state = json.loads(backend.writes["research/t-1/progress.json"])
    assert state["status"] == "failed" and state["error"] == "finalize"
    assert state["steps"]["analysis"]["status"] == "done"
    assert all("duration_s" in state["steps"][s] for s in ("collect", "prepare", "analysis", "finalize"))


class ReadBackend(ExecBackend):
    def __init__(self, files: dict[str, str]) -> None:
        super().__init__()
        self.files = files

    async def aread_text(self, path: str) -> str | None:
        return self.files.get(path)


@pytest.mark.asyncio
async def test_brief_reads_a_brief_without_a_sandbox_command() -> None:
    backend = ReadBackend({"research/t-1/briefs/trends.md": "# trends"})
    result = await _run(backend, "brief", opts={"task": "trends"})
    assert result == {"task": "trends", "text": "# trends"}
    assert backend.commands == []
    assert (await _run(ReadBackend({"research/t-1/briefs/review-J12.md": "x"}), "brief", opts={"task": "review-J12"}))["text"] == "x"


@pytest.mark.asyncio
@pytest.mark.parametrize("task", ["../scope", "trends.md", "", "Review-J1"])
async def test_brief_names_are_fixed(task: str) -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ReadBackend({}), "brief", opts={"task": task})


@pytest.mark.asyncio
async def test_a_missing_brief_is_a_host_error() -> None:
    with pytest.raises(WorkflowHostError):
        await _run(ReadBackend({}), "brief", opts={"task": "risks"})


@pytest.mark.asyncio
async def test_prepare_saves_the_base_judgments_first() -> None:
    backend = ExecBackend()
    scope = {**SCOPE, "base_judgments": [{"id": "J1", "statement": "s", "sources": []}]}
    await _run(backend, "prepare", scope=scope)
    assert json.loads(backend.writes["research/t-1/analysis/base_judgments.json"])[0]["id"] == "J1"


@pytest.mark.asyncio
async def test_check_saves_the_drafts_then_runs_the_program_check() -> None:
    backend = ExecBackend('{"sections": {}}')
    await _run(backend, "check", opts={"analysis": {"trends": [{"text": "t", "sources": ["a"]}]}, "judgments": {"candidates": [], "reviews": []}})
    assert "research/t-1/analysis/trends.json" in backend.writes
    assert "company_research.cli check" in backend.commands[0][0]


@pytest.mark.asyncio
async def test_finalize_saves_the_quality_record() -> None:
    backend = ExecBackend()
    await _run(backend, "finalize", opts={"analysis": {}, "quality": {"first_issues": 2}})
    assert json.loads(backend.writes["research/t-1/analysis/quality_inputs.json"]) == {"first_issues": 2}


@pytest.mark.asyncio
async def test_supplement_saves_the_needs_for_its_task_then_runs() -> None:
    backend = ExecBackend('{"task": "trends", "paragraphs": 1, "text": "x"}')
    result = await _run(backend, "supplement", opts={"task": "trends", "needs": ["2023 segment revenue"]})
    assert result["paragraphs"] == 1
    assert json.loads(backend.writes["research/t-1/analysis/needs-trends.json"]) == ["2023 segment revenue"]
    assert "company_research.cli supplement --root research/t-1 --task trends" in backend.commands[0][0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "opts",
    [{"task": "common", "needs": ["x"]}, {"task": "../x", "needs": ["x"]}, {"task": "trends", "needs": []}, {"task": "trends", "needs": [1]}],
)
async def test_supplement_needs_a_task_and_what_is_missing(opts) -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "supplement", opts=opts)


@pytest.mark.asyncio
async def test_stages_are_saved_and_read_back_without_a_sandbox_command() -> None:
    backend = ReadBackend({})
    await _run(backend, "save", opts={"key": "done-trends", "data": {"stamp": "s", "items": []}})
    path = "research/t-1/analysis/stages/done-trends.json"
    assert json.loads(backend.writes[path]) == {"stamp": "s", "items": []}
    backend.files[path] = backend.writes[path]
    assert (await _run(backend, "stage", opts={"key": "done-trends"}))["data"]["stamp"] == "s"
    assert (await _run(backend, "stage", opts={"key": "draft-risks"}))["data"] is None
    assert backend.commands == []


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["../x", "", "Done", "a" * 41])
async def test_stage_keys_are_fixed(key: str) -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ReadBackend({}), "save", opts={"key": key, "data": {}})


@pytest.mark.asyncio
async def test_ask_saves_the_question_and_runs_the_question_brief() -> None:
    backend = ExecBackend('{"qid": "q1", "paragraphs": 3}')
    await _run(backend, "ask", opts={"question": " 服务毛利率？ "})
    (path, content), = [(p, c) for p, c in backend.writes.items() if p.endswith("question.json")]
    qid = path.split("/")[-2]
    assert json.loads(content) == {"question": "服务毛利率？"}
    assert f"company_research.cli question --root research/t-1 --qid {qid}" in backend.commands[0][0]


@pytest.mark.asyncio
async def test_answer_saves_draft_and_notes_then_renders() -> None:
    backend = ExecBackend('{"qid": "q1734567890123", "markdown": "x"}')
    await _run(backend, "answer", opts={"qid": "q1734567890123", "claims": [{"text": "t", "sources": ["a"]}], "notes": {"checked": True, "unverified": ["u"]}})
    assert json.loads(backend.writes["research/t-1/answers/q1734567890123/notes.json"]) == {"checked": True, "unverified": ["u"], "open": []}
    assert "company_research.cli answer --root research/t-1 --qid q1734567890123" in backend.commands[0][0]
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "answer", opts={"qid": "../x", "claims": []})


@pytest.mark.asyncio
async def test_memo_saves_draft_with_sections_and_notes_then_renders_in_the_format() -> None:
    backend = ExecBackend('{"file": "memo/memo.pdf"}')
    claims = [{"section": "thesis", "text": "t", "sources": ["a"]}, {"section": "../x", "text": "u", "sources": []}, "bad"]
    await _run(backend, "memo", opts={"title": "T", "claims": claims, "format": "pdf", "notes": {"checked": True, "first_issues": 2, "unverified": ["v"]}})
    draft = json.loads(backend.writes["research/t-1/memo/draft.json"])
    assert draft["title"] == "T" and [c["section"] for c in draft["claims"]] == ["thesis", "../x"]
    assert json.loads(backend.writes["research/t-1/memo/notes.json"]) == {"checked": True, "first_issues": 2, "unverified": ["v"]}
    assert "company_research.cli memo --root research/t-1 --format pdf" in backend.commands[0][0]


@pytest.mark.asyncio
async def test_memo_needs_a_known_format_and_claims_and_reads_its_brief() -> None:
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "memo", opts={"claims": [{"section": "thesis", "text": "t", "sources": []}], "format": "pptx"})
    with pytest.raises(WorkflowUsageError):
        await _run(ExecBackend(), "check_memo", opts={"claims": []})
    backend = ReadBackend({"research/t-1/memo/brief.md": "# brief"})
    assert (await _run(backend, "memo_text"))["text"] == "# brief"
    with pytest.raises(WorkflowHostError):
        await _run(ReadBackend({}), "memo_text")


@pytest.mark.asyncio
async def test_scope_names_the_peers_without_a_sandbox_command() -> None:
    backend = ExecBackend()
    scope = {**SCOPE, "spec": {**SCOPE["spec"], "peers": ["789019"]}}
    assert await _run(backend, "scope", scope=scope) == {"peers": ["0000789019"]}
    assert backend.commands == []


@pytest.mark.parametrize("count", [12, 13, 17, 25])
def test_research_sources_survive_cleaning(count):
    from ptc_agent.agent.middleware.background_subagent.workflow.research_host import _clean_judgments
    refs = [f"evidence-{i}" for i in range(count)]
    assert _clean_judgments([{"reason": "test", "sources": refs}])[0]["sources"] == refs


@pytest.mark.asyncio
async def test_isolated_review_check_preserves_every_citation(tmp_path):
    from src.company_research.check import run_check
    ids = [f"source-{i}" for i in range(17)]
    refs = [dict(source_id=k, metric="net_income", value=(i + 1) * 1e8, end="2024-12-31") for i,k in enumerate(ids)]
    (tmp_path / "observations.json").write_text(json.dumps(refs))
    backend = ExecBackend()
    await _run(backend, "check", opts={"unit": "reviews2", "judgments": {"reviews": [
        {"base_id": "J5", "verdict": "mixed", "reason": "净利润17亿美元", "proposed_statement": "净利润999亿美元", "sources": ids}
    ]}})
    assert list(backend.writes) == ["research/t-1/analysis/stages/check-reviews2.json"]
    report = run_check(tmp_path, json.loads(next(iter(backend.writes.values()))))
    assert [r["field"] for r in report["judgments"]["reviews"]["issues"]] == ["proposed_statement"]
    assert report["numbers"] == {"checked": 2, "matched": 1}


@pytest.mark.asyncio
async def test_repair_only_imports_a_sealed_stage():
    import hashlib

    path = "research/base/analysis/stages/done-business.json"
    stage = json.dumps({"items": [{"sources": ["a"]}], "q": {"removed": []}})
    receipt = json.dumps({"stage_hashes": {"done-business": hashlib.sha256(stage.encode()).hexdigest()}})
    backend = ReadBackend({
        path: stage,
        "research/base/quality.json": receipt,
        "research/base/manifest.json": json.dumps({"quality.json": hashlib.sha256(receipt.encode()).hexdigest()}),
    })
    args = {"scope": {**SCOPE, "repair_thread_id": "base"}, "opts": {"key": "done-business"}}
    assert (await _run(backend, "stage", **args))["data"] == json.loads(stage)
    backend.files[path] = stage.replace('"a"', '"b"')
    assert (await _run(backend, "stage", **args))["data"] is None


@pytest.mark.asyncio
async def test_a_delivered_answer_or_memo_leaves_a_report_for_the_server():
    backend = ExecBackend('{"qid": "q1734567890123", "claims": 1, "markdown": "答[1]\\n\\n来源：\\n[1] x"}')
    await run_research_action(
        backend=backend, project=None, source="builtin", scope=SCOPE, thread_id="t-1", action="answer",
        opts={"qid": "q1734567890123", "claims": [{"text": "t", "sources": ["a"]}], "notes": {"checked": True, "unverified": ["u"]}},
        run_id="wf_abc123",
    )
    report = json.loads(backend.writes["research/t-1/reports/wf_abc123.json"])
    assert report == {"kind": "question", "qid": "q1734567890123", "markdown": "答[1]\n\n来源：\n[1] x", "unverified": ["u"]}

    backend = ExecBackend('{"file": "memo/memo.pdf", "title": "苹果", "numbers": {"matched": 3, "checked": 3}}')
    await run_research_action(
        backend=backend, project=None, source="builtin", scope=SCOPE, thread_id="t-1", action="memo",
        opts={"title": "苹果", "format": "pdf", "claims": [{"section": "thesis", "text": "t", "sources": ["a"]}]},
        run_id="../evil",
    )
    assert not any("reports/" in path for path in backend.writes)


def test_follow_up_and_memo_reports_are_written_by_the_program():
    from src.server.services.company_research import followup_message

    question = followup_message({"kind": "question", "qid": "q1", "markdown": "服务收入增长 13%[1]", "unverified": ["错句"]}, "research/t")
    assert question.startswith("服务收入增长 13%[1]") and "- 错句" in question and "(research/t/answers/q1/answer.md)" in question
    memo = followup_message({"kind": "memo", "file": "memo/memo.docx", "title": "苹果投资备忘录",
                             "numbers": {"matched": 76, "checked": 77}, "unverified": []}, "research/t")
    assert "**苹果投资备忘录** 已生成" in memo and "76/77" in memo and "(research/t/memo/memo.docx)" in memo
    assert followup_message({"kind": "other"}, "research/t") is None


def test_delivery_message_names_pending_items_in_words():
    from src.server.services.company_research import delivery_message

    text = delivery_message({
        "state": "partial", "errors": [], "company": "Apple Inc.", "version": 2, "root": "research/t",
        "spec": {"cik": "320193", "as_of": "2025-06-30"},
        "quality": {"pending": ["focus", "J4", "trends", "reviews2", "summary"]},
    })
    assert "待核实项：研究重点的回答、核心判断 J4、财务趋势、判断复核、执行摘要" in text


def test_a_failed_research_is_reported_by_the_program_with_its_reason():
    """Live run: asked to report NextEra's failed checks, the model wrote its
    own workflow and rebuilt the research by hand."""
    from src.server.services.company_research import delivery_message

    text = delivery_message({"state": "invalid", "errors": ["balance_sheet_mismatch:2023-12-31", "balance_sheet_mismatch:2024-12-31"],
                             "progress": {"status": "failed", "error": "x"}})
    assert "没有交付报告" in text and "资产负债表加总不平（2023-12-31、2024-12-31）" in text
    stopped = delivery_message({"state": None, "errors": [], "progress": {"status": "failed", "error": "SEC unavailable"}})
    assert "SEC unavailable" in stopped and "继续" in stopped


def test_a_reading_keeps_its_mark_on_the_way_to_the_report() -> None:
    from ptc_agent.agent.middleware.background_subagent.workflow.research_host import _clean_claims

    cleaned = _clean_claims([{"text": "推断。", "sources": ["a"], "view": True, "other": 1}, {"text": "事实。", "sources": ["a"], "view": "yes"}])
    assert cleaned == [{"text": "推断。", "sources": ["a"], "view": True}, {"text": "事实。", "sources": ["a"]}]
