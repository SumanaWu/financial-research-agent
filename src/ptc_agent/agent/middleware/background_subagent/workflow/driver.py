"""Server-side driver and host bridge for QuickJS workflow runs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any

import structlog

from ptc_agent.agent.capabilities import RESEARCH_PRODUCE, CapabilityCard, card_from_data
from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.dispatch import SubagentDispatcher
from ptc_agent.core.paths import WorkspaceLayout
from ptc_agent.core.project_context import ProjectContext, set_project
from ptc_agent.agent.middleware.background_subagent.outcomes import (
    is_time_limit_cancel,
)
from ptc_agent.agent.middleware.background_subagent.registry import (
    BackgroundTask,
    BackgroundTaskRegistry,
)
from ptc_agent.agent.middleware.background_subagent.tools import extract_result_content
from ptc_agent.agent.middleware.background_subagent.workflow.actions import ACTIONS
from ptc_agent.agent.middleware.background_subagent.workflow.declarative import plan_of_script
from ptc_agent.agent.middleware.background_subagent.workflow.emitter import (
    WORKFLOW_CHILD_STATUSES,
    WorkflowChildStatus,
    WorkflowEmitter,
    WorkflowRunStatus,
    truncate_to_bytes,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowInputNeeded,
    WorkflowUsageError,
    WorkflowLimits,
    WorkflowMeta,
    WorkflowOutcome,
    run_workflow_script,
)
from ptc_agent.agent.middleware.background_subagent.workflow.registry import params_problem
from ptc_agent.agent.middleware.background_subagent.workflow.ui_snapshot import (
    persist_task_result,
)
from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
    DispatchValidationError,
    check_prompt_cap,
    compose_child_prompt,
    parse_schema_result,
    validate_dispatch,
)
from src.config.models import WorkflowOrchestrationConfig
from src.server.utils.error_sanitization import sanitize_error_text
from src.utils.host_clock import host_clock

logger = structlog.get_logger(__name__)

# The per-child record is a workspace file rather than a UI frame, so it keeps
# more of the failure than the 500-byte SSE clip — bounded all the same, since
# the text is an upstream exception sized by nothing we control.
_RECORD_ERROR_BYTES = 4000
# How long a timed-out child's writer gets to finish unwinding before this run
# reads its usage. Generous for an already-cancelled task, and the cost of
# overrunning it is a token count, never a stuck run.
_CANCEL_SETTLE_TIMEOUT = 5.0
# After the computer wakes, how long a child gets to show that its model call
# survived before it is given up and sent again.
WAKE_GRACE_S = 20.0
# Tools a child may have used and still be sent again from the start: running
# them twice changes nothing.
REPEATABLE_TOOLS = frozenset({
    "Read", "Glob", "Grep", "read_file", "glob", "grep", "ls",
    "WebSearch", "WebFetch", "web_search", "web_fetch",
})
# Why a dispatch gave no value, as ``agentResult()`` tells the script.
_RATE_LIMITED = re.compile(r"\b429\b|rate.?limit|too many requests|quota", re.IGNORECASE)
_PROVIDER = re.compile(
    r"\b5\d\d\b|connection|stream|overloaded|server error|service unavailable|timed? ?out|APIError|incomplete chunk",
    re.IGNORECASE,
)
# Dispatches a shipped workflow's ordinary calls leave for its essential ones:
# two editor attempts and two attempts of the check after it.
BUILTIN_RESERVE = 4
# The least JavaScript budget a shipped workflow runs with (see _cpu_budget).
BUILTIN_CPU_BUDGET_S = 300.0
# How deep ``workflow()`` goes: a run's script may call one, which may not.
MAX_NESTING = 1


# The configurable key a closed-book dispatch carries; read by
# ``ptc_agent.agent.middleware.closed_book.ClosedBookMiddleware``.
from ptc_agent.agent.middleware.closed_book import CLOSED_BOOK_KEY  # noqa: E402


#: Research steps that rewrite the sealed manifest; the kept copy follows them.
RESEALING_ACTIONS = frozenset({"finalize", "memo", "convert_memo"})


def run_dir(short_thread_id: str, run_task_id: str) -> str:
    """A run's artifact directory — the launch-time snapshot and the driver's
    own writes have to land in the same place."""
    return WorkspaceLayout.thread_subdir(short_thread_id, "workflows", run_task_id)


@dataclass(kw_only=True)
class WorkflowRunSpec:
    """Everything a driver needs, captured at RunWorkflow call time."""

    run_task: BackgroundTask
    registry: BackgroundTaskRegistry
    dispatcher: SubagentDispatcher
    backend: Any
    # The run's graph checkpointer (the writer-guard's session-bound saver on
    # fenced deployments) — the terminal ui snapshot writes through it so the
    # namespace fence applies to the snapshot too. None = no persistence.
    checkpointer: Any = None
    thread_id: str
    short_thread_id: str
    script: str
    meta: WorkflowMeta
    script_args: Any = None
    # Where the script came from: 'inline' | 'file' | 'saved' | 'builtin'.
    source: str = "inline"
    base_configurable: dict[str, Any] = field(default_factory=dict)
    caps: WorkflowOrchestrationConfig = field(
        default_factory=WorkflowOrchestrationConfig
    )
    # The launching turn's project, captured here rather than read in ``run``:
    # the driver's task may be created before the project is bound, and a task
    # only inherits the context that existed when it was created.
    project: ProjectContext | None = None
    # A company-research thread's server-held scope (spec, SEC identity, base
    # version): what its shipped pipeline produces a research from.
    research_scope: dict[str, Any] | None = None
    # The workflow's card. None: the shipped one of this name, or what the
    # script's own meta declares.
    card: CapabilityCard | None = None
    # ``(thread_id) -> scope`` for a delivered research of this workspace,
    # checked by the server; raises ``ValueError`` with the reason it cannot
    # be read. None where nothing can be resolved.
    research_access: Callable[[str], Awaitable[dict[str, Any]]] | None = None
    # Copies what the program sealed, so a later change can be put back
    # (``services/research_seal.ResearchSeal``).
    research_seal: Any = None
    # ``(name) -> WorkflowEntry | None`` and every entry's card, for
    # ``workflow()`` and the planner.
    catalog: Any = None
    # The thread's collaboration board; one of its own when not given.
    board: Board | None = None
    # An earlier run of this thread whose finished steps are reused, and the
    # user's answers to what it asked, by question key.
    resume_from: str | None = None
    answers: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class RunFrame:
    """The script being run: the run's own, or one it called as a step.

    What a script may do is its own card's, never its caller's; the dispatch
    cap, the concurrency limit, the board and the ledger are the run's.
    """

    name: str
    source: str
    card: CapabilityCard
    args: Any = None
    depth: int = 0
    # Keeps the last dispatches for the steps marked essential.
    reserves: bool = False
    # Reviewed JavaScript: shipped, or steps a plan compiled to.
    trusted: bool = False


class WorkflowRunError(RuntimeError):
    """Terminal workflow failure; raised from ``run()`` so the writer
    wrapper (``_run_background_task``) records the run as an error."""


@dataclass
class _Terminal:
    """A finished script, normalized: ``summary`` on success, ``error`` on
    failure. Every arm of ``run()`` produces one, so the settle tail below
    them runs once and reads the same way for every exit."""

    summary: str = ""
    result_preview: str | None = None
    error: str | None = None


def usage_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """One child's model calls, tokens by kind and cost, from its call records."""
    summary = {"calls": len(records), "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "cost_usd": None}
    for record in records:
        usage = record.get("usage") or {}
        for key in ("input_tokens", "cached_tokens", "output_tokens"):
            value = usage.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                summary[key] += int(value)
    if records:
        try:
            from src.utils.tracking.core import calculate_cost_from_per_call_records

            cost = calculate_cost_from_per_call_records(records).get("total_cost")
            summary["cost_usd"] = round(float(cost), 6) if cost is not None else None
        except Exception:  # noqa: BLE001 - an unpriced model leaves the cost unknown
            summary["cost_usd"] = None
    return summary


def run_ledger(children: list[dict[str, Any]], *, run_id: str, workflow: str, status: str, duration_s: float | None) -> dict[str, Any]:
    """The run ledger: totals, by agent type and by phase, and every child."""

    def add(into: dict[str, Any], row: dict[str, Any]) -> None:
        into["children"] = into.get("children", 0) + 1
        into["seconds"] = round(into.get("seconds", 0) + (row.get("duration_s") or 0), 1)
        for key in ("calls", "input_tokens", "cached_tokens", "output_tokens"):
            into[key] = into.get(key, 0) + (row.get(key) or 0)
        if row.get("cost_usd") is not None:
            into["cost_usd"] = round((into.get("cost_usd") or 0) + row["cost_usd"], 6)
        else:
            into.setdefault("cost_usd", None)

    totals: dict[str, Any] = {"children": 0, "seconds": 0, "calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "cost_usd": None}
    by_agent: dict[str, dict[str, Any]] = {}
    by_phase: dict[str, dict[str, Any]] = {}
    for row in children:
        add(totals, row)
        add(by_agent.setdefault(str(row.get("agent_type")), {}), row)
        add(by_phase.setdefault(str(row.get("phase") or "—"), {}), row)
    totals["cache_rate"] = round(totals["cached_tokens"] / totals["input_tokens"], 4) if totals["input_tokens"] else None
    totals["tools"] = sum(int(row.get("tools") or 0) for row in children)
    reasons: dict[str, int] = {}
    for row in children:
        reason = row.get("reason") or (row.get("status") if row.get("status") != "ok" else None)
        if reason:
            reasons[str(reason)] = reasons.get(str(reason), 0) + 1
    totals["failures"] = reasons
    return {
        "run_id": run_id,
        "workflow": workflow,
        "status": status,
        "duration_s": duration_s,
        "totals": totals,
        "by_agent": by_agent,
        "by_phase": by_phase,
        "children": sorted(children, key=lambda r: r.get("seq") or 0),
        "critical_path": critical_path(children),
    }


def _part(row: dict[str, Any]) -> str:
    """The part a dispatch works on, from its label: "Verify Risks (revised)" → "risks"."""
    label = re.sub(r"\s*\(.*?\)\s*$", "", str(row.get("label") or ""))
    return re.sub(r"^(verify|revise|recheck|check)\s+", "", label, flags=re.I).strip().lower()


def critical_path(children: list[dict[str, Any]], *, slack: float = 0.5) -> dict[str, Any]:
    """The chain of dispatches that set the run's length, read from the timeline.

    The script's dependencies are not declared to the host, so the chain is
    rebuilt the usual way: from the child that ended last, step back to the
    child that ended latest before it was asked for (within ``slack`` seconds),
    and so on. Gaps between links are program work (checks, briefs) or waiting.
    """
    rows = [r for r in children if isinstance(r.get("started_at"), (int, float)) and isinstance(r.get("ended_at"), (int, float))]
    if not rows:
        return {"links": [], "layers": 0, "model_s": 0.0, "queued_s": 0.0, "span_s": 0.0}
    current = max(rows, key=lambda r: r["ended_at"])
    chain = [current]
    while True:
        before = [r for r in rows if r is not current and r["ended_at"] <= current["started_at"] + slack and r["ended_at"] < current["ended_at"]]
        if not before:
            break
        # Parts run side by side: of the ones that ended just before, the one
        # this dispatch continues ("Verify Risks" after "Risks") is its cause.
        latest = max(r["ended_at"] for r in before)
        near = [r for r in before if r["ended_at"] >= min(latest, current["started_at"]) - 2.0]
        about = _part(current)
        current = max(near, key=lambda r: (bool(about) and _part(r) == about, r["ended_at"]))
        chain.append(current)
    chain.reverse()
    links = [{
        "seq": r.get("seq"), "label": r.get("label"), "agent_type": r.get("agent_type"),
        "queued_s": r.get("queued_s") or 0.0, "duration_s": r.get("duration_s") or 0.0,
        "calls": r.get("calls"), "tools": r.get("tools"),
    } for r in chain]
    return {
        "links": links,
        "layers": len(links),
        "model_s": round(sum((r.get("duration_s") or 0) - (r.get("queued_s") or 0) for r in chain), 1),
        "queued_s": round(sum(r.get("queued_s") or 0 for r in chain), 1),
        "span_s": round(chain[-1]["ended_at"] - chain[0]["started_at"], 1),
    }


class _NestedHost:
    """The host of a workflow run as a step: the run's own dispatches, board
    and ledger, under the called workflow's permissions."""

    def __init__(self, driver: WorkflowDriver, frame: RunFrame) -> None:
        self._driver = driver
        self._inner = frame

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        return (await self._driver._agent(self._inner, prompt, opts, retry=True))["value"]

    async def agent_result(self, prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        return await self._driver.agent_result_of(self._inner, prompt, opts)

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        return await self._driver.research_step(self._inner, action, opts)

    async def call(self, name: str, opts: dict[str, Any]) -> Any:
        return await self._driver.host_call(self._inner, name, opts)

    def phase(self, title: str) -> None:
        self._driver.phase(f"{self._inner.name} › {title}")

    def log(self, message: str) -> None:
        self._driver.log(message)


class _CutOffBySleep(asyncio.TimeoutError):
    """A child whose model call did not survive the computer's sleep."""


@dataclass(kw_only=True)
class _ChildRun:
    """One dispatched child, from admission to record.

    The single description of a child: every arm below mutates this in place,
    so the script's ``agent()`` return and the on-disk record are two views of
    one object rather than two shapes assembled from the same locals.
    """

    seq: int
    label: str
    phase: str | None
    subagent_type: str
    started_at: float
    # One clock read serves the frame and the record, which otherwise disagree
    # about how long the child took by however long the frame's emit blocked.
    ended_at: float = 0.0
    task: BackgroundTask | None = None
    status: WorkflowChildStatus = "error"
    content: str | None = None
    error: str | None = None
    parsed: Any = None
    schema_valid: bool | None = None
    truncated: bool = False
    tokens_used: int = 0
    began_at: float = 0.0
    # Why it gave no value (``failure_reason``); None when it did.
    reason: str | None = None

    @property
    def duration_s(self) -> float:
        return round(self.ended_at - self.started_at, 1)

    def to_record(self) -> dict[str, Any]:
        task_id = self.task.task_id if self.task else None
        # The error travels the same sanitize-then-clip path the UI frame takes
        # (clipping first could split a credential and leave a fragment the
        # pattern misses). This record is a file in the agent's workspace, so
        # an upstream exception carrying a token must not land verbatim.
        error = self.error
        if error:
            error = truncate_to_bytes(sanitize_error_text(error), _RECORD_ERROR_BYTES)[0]
        return {
            "seq": self.seq,
            "task_id": task_id,
            "label": self.label,
            "subagent_type": self.subagent_type,
            "phase": self.phase,
            "status": self.status,
            "result": self.content,
            "result_json": self.parsed,
            "schema_valid": self.schema_valid,
            "reason": self.reason,
            "error": error,
            "truncated": self.truncated,
            "full_result_ref": {"task_id": task_id} if task_id else None,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_s": self.duration_s,
        }


def _value(child: _ChildRun) -> dict[str, Any]:
    return {"ok": True, "value": child.content if child.schema_valid is None else child.parsed}


def _no_value(reason: str, detail: str | None) -> dict[str, Any]:
    text = sanitize_error_text(detail or "")
    return {"ok": False, "value": None, "reason": reason, "detail": truncate_to_bytes(text, 1000)[0]}


def _stop_targets_this_run() -> bool:
    """Whether the cancellation being handled is aimed at the run itself.

    A child's task is awaited through a shield, so a stop aimed at that child
    alone surfaces as ``CancelledError`` without this coroutine ever being
    cancelled — which is what separates the two cases.
    """
    current = asyncio.current_task()
    return current is not None and bool(current.cancelling())


def _child_status(task: BackgroundTask | None) -> WorkflowChildStatus:
    """The child's outcome as the run card spells it.

    The task is the single authority; only the name differs — the child
    vocabulary says ``ok`` where a task says ``completed``. A task that never
    reached a terminal status failed on the way there, and so does any status
    the vocabulary doesn't declare: widening ``TerminalStatus`` must not widen
    the wire without someone deciding it should.
    """
    status = task.terminal_status if task is not None else None
    if status == "completed":
        return "ok"
    return status if status in WORKFLOW_CHILD_STATUSES else "error"


def failure_reason(status: str, error: str | None) -> str | None:
    """A child's status and error as one of the reasons a script can act on."""
    if status == "ok":
        return None
    if status in ("timeout", "invalid_schema", "cancelled"):
        return status
    text = error or ""
    if _RATE_LIMITED.search(text):
        return "rate_limited"
    return "provider_error" if _PROVIDER.search(text) else "error"


class WorkflowDriver:
    """Run one workflow and implement its server-side host operations."""

    def __init__(self, spec: WorkflowRunSpec) -> None:
        self.spec = spec
        self.wf_task_id = spec.run_task.task_id
        self.base_rel = run_dir(spec.short_thread_id, self.wf_task_id)
        self._emitter = WorkflowEmitter(
            run_task=spec.run_task,
            registry=spec.registry,
            checkpointer=spec.checkpointer,
            thread_id=spec.thread_id,
            max_summary_bytes=spec.caps.max_summary_bytes,
        )
        self._sem: asyncio.Semaphore | None = None
        self._dispatched = 0
        # Children sent again because the computer slept.
        self._resent = 0
        self._child_seq = 0
        self._tokens_spent = 0
        # Per-child usage already folded into the total, keyed by child task id.
        self._accrued: dict[str, int] = {}
        # Per-child calls, tokens by kind and cost (the run ledger), by task id.
        self._usage: dict[str, dict[str, Any]] = {}
        # One row per finished child, written as the run ledger at the end.
        self._ledger: list[dict[str, Any]] = []
        # Roles a shipped workflow asked for that were off, and who stood in.
        self._substitutions: list[dict[str, str]] = []
        self._started_at: float | None = None
        # Children that have announced themselves but not yet reported a
        # terminal frame, keyed by seq. A stop unwinds their coroutines only
        # after this run's own terminal frame is persisted, so the cancel path
        # reports them from here instead of waiting on them.
        self._inflight: dict[int, dict[str, Any]] = {}
        # Set once the run starts tearing down, so a child unwinding afterwards
        # is read as part of that teardown rather than as a child-alone stop.
        self._stopping = False
        self._progress: Any = None
        self._cpu_s: float | None = None
        self.board = spec.board or Board(thread_id=spec.thread_id)
        self._root = self._frame(spec.meta.name, spec.source, spec.script, spec.card or self._own_card(), spec.script_args)
        # Whether this run produces the thread's research itself (not a
        # follow-up, a memo or anything else run beside it).
        self._produces = spec.research_scope is not None and spec.source == "builtin" and self._root.card.allows(RESEARCH_PRODUCE)
        # What the run asks the user before it can go on (``askUser``).
        self._question: dict[str, Any] | None = None
        # Finished steps of the run being resumed, by dispatch key.
        self._finished: dict[str, list[dict[str, Any]]] = {}
        self._reused = 0
        # Messages that came too late for any checkpoint of the script.
        self._unread: list[str] = []
        self._nested: list[dict[str, Any]] = []
        self._scopes: dict[str, dict[str, Any]] = {}

    def _own_card(self) -> CapabilityCard:
        meta = self.spec.meta
        if self.spec.source == "builtin":
            from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import get_prebuilt_workflows

            card = get_prebuilt_workflows().card(meta.name)
            if card is not None:
                return card
        return card_from_data(meta.name, meta.card, description=meta.description)

    @staticmethod
    def _frame(name: str, source: str, script: str, card: CapabilityCard, args: Any, depth: int = 0) -> RunFrame:
        shipped = source == "builtin"
        return RunFrame(
            name=name, source=source, card=card, args=args, depth=depth,
            reserves=shipped or "gate." in script or "plan.run(" in script,
            trusted=shipped or plan_of_script(script) is not None,
        )

    async def run(self, _request: Any = None) -> str:
        """Drive the run to a terminal state.

        Returns the summary string the launching turn shows on success;
        raises ``WorkflowRunError`` on failure/timeout (the writer wrapper
        turns that into the task's error result and ledger status).
        """
        caps = self.spec.caps
        if self.spec.project is not None:
            set_project(self.spec.project)
        self._emitter.bind_loop(asyncio.get_running_loop())
        self._sem = asyncio.Semaphore(caps.max_concurrent_children)
        self._started_at = time.time()
        self.spec.run_task.stop_at = self._started_at + caps.run_timeout
        self.spec.run_task.clock_from = self._started_at
        try:
            await self._emitter.emit(
                "run_started",
                name=self.spec.meta.name,
                description=self.spec.meta.description,
                source=self.spec.source,
                max_agents=caps.max_dispatches_per_run,
            )
            self.spec.run_task.on_note = self._note
            if self.spec.resume_from:
                self._finished = await self._finished_steps(self.spec.resume_from)
            async with asyncio.timeout(caps.run_timeout) as limit, host_clock.allows(limit, self._started_at):
                outcome = await run_workflow_script(
                    self.spec.script,
                    self.spec.script_args,
                    host=self,
                    limits=WorkflowLimits(
                        memory_limit_mb=caps.memory_limit_mb,
                        cpu_budget_s=self._cpu_budget(),
                    ),
                )
            self._cpu_s = outcome.cpu_s
            # Terminal bookkeeping runs outside the deadline — a run that
            # beat the timeout must not have its finalize killed by it.
            terminal = await self._finish_outcome(outcome)
        except asyncio.CancelledError as cancel:
            # A stop for running past its time limit ends the run as its own
            # clock would, unless a user's stop reached the run too: it
            # stamps the run cancelled, and wins.
            user_stop = self.spec.run_task.terminal_status == "cancelled"
            if user_stop or not is_time_limit_cancel(cancel):
                await self._shielded(self._on_cancelled())
                raise
            asyncio.current_task().uncancel()
            error = await self._shielded(
                self._fail(f"Run timed out after {caps.run_timeout}s")
            )
            raise WorkflowRunError(error) from None
        except TimeoutError:
            terminal = _Terminal(error=f"Run timed out after {caps.run_timeout}s")
        except Exception as error:
            logger.error(
                "Workflow driver crashed",
                wf_task_id=self.wf_task_id,
                error=str(error),
                exc_info=True,
            )
            terminal = _Terminal(error=str(error))

        if terminal.error is None:
            await self._finalize("completed", result_preview=terminal.result_preview)
            return terminal.summary
        raise WorkflowRunError(await self._fail(terminal.error))

    async def _shielded(self, cleanup: Coroutine[Any, Any, Any]) -> Any:
        """Run a stop's terminal bookkeeping past a cancel of the run, so the
        run card gets its terminal frame. It checkpoints, so it counts among
        the run's writers until it ends, and like any of them it gets the tail
        drain's bounded unwind before the time-limit backstop stops it."""
        work = asyncio.ensure_future(cleanup)
        self.spec.run_task.keep_straggler(work)
        return await asyncio.shield(work)

    async def _fail(self, raw_error: str) -> str:
        # Scrubbed and clipped once, here, because every delivery below shares
        # this string: the ledger row, the task result TaskOutput reads back,
        # and the reason the children are told. Terminal bookkeeping reaches
        # this branch as a raw exception — a checkpointer or database failure
        # carries whatever the driver happened to be holding — and unlike the
        # child record and the lifecycle frame, neither delivery scrubs it.
        # Sanitize before clipping: clipping first can split a credential and
        # leave a fragment no pattern matches.
        error = truncate_to_bytes(
            sanitize_error_text(raw_error), _RECORD_ERROR_BYTES
        )[0]
        await self._cancel_children(reason=error)
        await self._finalize("failed", error=error)
        return error

    async def _finish_outcome(self, outcome: WorkflowOutcome) -> _Terminal:
        if self._question is not None and outcome.status != "completed":
            # Not a failure: the run waits for the user without holding
            # anything, and goes on from its finished steps once answered.
            await self._cancel_children(reason="the run is waiting for the user")
            outcome = WorkflowOutcome(status="completed", result={
                "status": "needs_input", **self._question,
                "how_to_continue": (
                    f"Ask the user this question. Then call RunWorkflow(resume_from=\"{self.wf_task_id}\", "
                    f"answers={{\"{self._question['key']}\": <the answer>}}): finished steps are not run again."
                ),
            }, cpu_s=outcome.cpu_s)
        if outcome.status != "completed":
            await self._write_json(
                "error.json",
                {
                    "status": outcome.status,
                    "error": outcome.error,
                    "error_stack": outcome.error_stack,
                },
            )
            # The failure mode rides the message the run card shows: a CPU
            # timeout and a script error are different problems, and "failed"
            # alone cannot tell the agent which one it hit.
            return _Terminal(error=f"Workflow {outcome.status}: {outcome.error}")

        try:
            self._unread = [m["text"] for m in await self._read_inbox()]
        except Exception:  # noqa: BLE001 - never costs a finished run
            logger.warning("late workflow messages unread", exc_info=True)
        result_json = json.dumps(outcome.result, ensure_ascii=False, default=str)
        wrote_full = await self._write_json("result.json", outcome.result)
        display_result, truncated = truncate_to_bytes(
            result_json, self.spec.caps.max_summary_bytes
        )
        if truncated and not wrote_full:
            # The clipped copy is all that is left and the file holding the
            # rest never landed. Reporting success here would hand the agent a
            # result_ref to nothing and silently drop the omitted portion, so
            # the run fails with the reason instead.
            return _Terminal(
                error=(
                    f"Result is {len(result_json)} bytes and was truncated for "
                    f"display, but {self.base_rel}/result.json could not be "
                    f"written — the full result would be unrecoverable"
                )
            )
        # Named only where it is load bearing, and only because it is known to
        # exist: past the guard above, a truncated display always has its full
        # copy on disk, so this never points the agent at a missing file.
        remainder = (
            f"Result truncated for display — the full value is "
            f"{self.base_rel}/result.json\n"
            if truncated
            else ""
        )
        summary = (
            f"Workflow '{self.spec.meta.name}' completed: "
            f"{self._dispatched} subagent dispatch(es).\n"
            f"Result:\n{display_result}\n"
            f"{remainder}"
            + (
                "Sent after the workflow's last checkpoint and NOT applied; tell the user, or act on it now: "
                + json.dumps(self._unread, ensure_ascii=False) + "\n"
                if self._unread
                else ""
            )
            + f"\nRun files: {self.base_rel}/ "
            f"(per-child records under children/)"
        )
        await self._archive_result(summary, truncated=truncated, has_full=wrote_full)
        return _Terminal(
            summary=summary,
            result_preview=self._emitter.clip_result_preview(result_json),
        )

    async def _archive_result(
        self, text: str, *, truncated: bool, has_full: bool
    ) -> None:
        """Persist the run's TaskOutput text before anything reports success.

        Not best-effort, and ahead of the ``run_completed`` emit rather than
        merely the ledger CAS: a run that announced completion and then failed
        this write would leave the card settled on a status the ledger never
        adopted. Raising here routes the run down the failure arm instead,
        which is what keeps "completed" and "result readable" the same claim.
        """
        task_run_id = self.spec.run_task.task_run_id
        if not task_run_id:
            # No ledger row, so no ledger-authoritative read to satisfy —
            # TaskOutput answers such runs from the registry entry itself.
            return
        if self.spec.checkpointer is None:
            raise WorkflowRunError(
                "run result cannot be archived: the run is ledgered but has "
                "no checkpointer"
            )
        await persist_task_result(
            self.spec.checkpointer,
            self.spec.thread_id,
            self.wf_task_id,
            task_run_id=task_run_id,
            text=text,
            truncated=truncated,
            # Only advertise the file when it landed — a ref to a missing path
            # reads as "the rest is over there" and sends the agent nowhere.
            result_ref=f"{self.base_rel}/result.json" if has_full else None,
        )

    def phase(self, title: str) -> None:
        self._emitter.phase(title)

    def log(self, message: str) -> None:
        self._emitter.log(message)

    async def show_plan(self, steps: list[dict[str, Any]]) -> None:
        await self._emitter.emit("plan", steps=steps)

    async def _note(self, message: str) -> None:
        """A line about this run from outside its script: who asked whom."""
        await self._emitter.emit("log", message=message)

    def _research_progress(self) -> Any:
        """The research folder's progress file, for the run that produces it only."""
        if not self._produces:
            return None
        if getattr(self, "_progress", None) is None:
            from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
                ResearchProgress,
            )

            self._progress = ResearchProgress(
                self.spec.backend, self.spec.thread_id, self.wf_task_id
            )
        return self._progress

    async def _research_activity(self):
        progress = getattr(self, "_progress", None)
        if not progress:
            return
        progress.state["activity"] = {
            "roles": sorted({r["subagent_type"] for r in self._inflight.values()}),
            "finished": len(self._ledger),
        }
        await progress.save()

    def timeline(self) -> dict[str, Any]:
        """Compact per-dispatch timing for the quality record."""
        origin = self._started_at or 0.0
        rows = [{
            "seq": r.get("seq"), "label": r.get("label"), "agent_type": r.get("agent_type"), "status": r.get("status"), "reason": r.get("reason"),
            "start_s": round((r.get("started_at") or origin) - origin, 1), "queued_s": r.get("queued_s") or 0.0,
            "duration_s": r.get("duration_s"), "calls": r.get("calls"), "tools": r.get("tools"),
            "input_tokens": r.get("input_tokens"), "cached_tokens": r.get("cached_tokens"), "output_tokens": r.get("output_tokens"),
            "cost_usd": r.get("cost_usd"),
        } for r in sorted(self._ledger, key=lambda r: r.get("seq") or 0)]
        return {"children": rows, "reused": self._reused, "critical_path": critical_path(self._ledger), "suspended_s": self._suspended_s(), "resent": self._resent}

    def _suspended_s(self) -> float:
        """Seconds of the run the computer was asleep."""
        return round(host_clock.suspended_since(self._started_at), 1) if self._started_at else 0.0

    # --- what a script asks the host for ----------------------------------

    def reads_research(self, frame: RunFrame, opts: dict[str, Any]) -> bool:
        """Whether an action's evidence is a company research, not the board."""
        return bool(self._named_research(frame, opts)) or self.spec.research_scope is not None

    @staticmethod
    def _named_research(frame: RunFrame, opts: dict[str, Any]) -> str | None:
        named = opts.get("research") or (frame.args.get("research") if isinstance(frame.args, dict) else None)
        return str(named).strip().removeprefix("research/").strip("/") if named else None

    async def _target(self, frame: RunFrame, opts: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        """The research an action works on: ``(thread id, scope)``."""
        named = self._named_research(frame, opts)
        if not named or named == self.spec.thread_id:
            return self.spec.thread_id, self.spec.research_scope
        if named not in self._scopes:
            if self.spec.research_access is None:
                raise WorkflowUsageError("No delivered research can be read from this thread")
            try:
                self._scopes[named] = await self.spec.research_access(named)
            except ValueError as error:
                raise WorkflowUsageError(str(error)) from error
        # Another thread's research is read, never produced from here.
        return named, self._scopes[named]

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        """Run one fixed company-research program step in the sandbox."""
        return await self.research_step(self._root, action, opts)

    async def call(self, name: str, opts: dict[str, Any]) -> Any:
        """The operations behind ``act``, ``workflow``, ``inbox`` and ``askUser``."""
        return await self.host_call(self._root, name, opts)

    async def host_call(self, frame: RunFrame, name: str, opts: dict[str, Any]) -> Any:
        if name == "workflow":
            return await self._call_workflow(frame, str(opts.get("name") or ""), opts.get("params"))
        if name == "inbox":
            return await self._read_inbox() if frame.depth == 0 else []
        if name == "ask_user":
            return self._ask_user(opts)
        action = ACTIONS.get(name)
        if action is None:
            raise WorkflowUsageError(f"act('{name}') is not an action (available: {', '.join(ACTIONS)})")
        return await action(self, frame, opts)

    async def workflow_cards(self) -> list[CapabilityCard]:
        """The workflows this run can call as a step."""
        cards = await self.spec.catalog.cards() if self.spec.catalog is not None else []
        return [c for c in cards if not c.allows(RESEARCH_PRODUCE) and c.where != "research"]

    def role_description(self, role: str) -> str:
        described = getattr(self.spec.dispatcher, "descriptions", None) or {}
        return str(described.get(role) or role)[:400]

    async def _call_workflow(self, frame: RunFrame, name: str, params: Any) -> Any:
        """Run another workflow as one step of this one."""
        if frame.depth >= MAX_NESTING:
            raise WorkflowUsageError(f"workflow('{name}'): a workflow called by another cannot call a third")
        entry = await self.spec.catalog.resolve(name) if self.spec.catalog is not None and name else None
        if entry is None:
            raise WorkflowUsageError(f"workflow('{name}'): there is no such workflow")
        if entry.card.allows(RESEARCH_PRODUCE):
            raise WorkflowUsageError(f"workflow('{name}') produces a sealed research and only runs in a research thread of its own")
        problem = params_problem(entry.card, params)
        if problem:
            raise WorkflowUsageError(f"workflow('{name}'): {problem}")
        inner = self._frame(name, entry.source, entry.script, entry.card, params, frame.depth + 1)
        self._emitter.log(f"[workflow] {name} started as a step")
        outcome = await run_workflow_script(
            entry.script, params, host=_NestedHost(self, inner),
            limits=WorkflowLimits(memory_limit_mb=self.spec.caps.memory_limit_mb, cpu_budget_s=self._cpu_budget(inner)),
        )
        self._nested.append({"workflow": name, "source": entry.source, "status": outcome.status})
        if self._question is not None:
            raise WorkflowInputNeeded("waiting for the user")
        if outcome.status != "completed":
            raise WorkflowHostError(f"workflow '{name}' failed: {outcome.error}")
        return outcome.result

    async def _read_inbox(self) -> list[dict[str, Any]]:
        """What was sent into this run since the script last looked. Taking a
        message closes it: the script holds it from here."""
        task = self.spec.run_task
        inbox = getattr(self.spec.registry, "report_inbox", None)
        take, confirm = getattr(inbox, "take_task", None), getattr(inbox, "confirm_task", None)
        if take is None or confirm is None or not task.task_run_id:
            return []
        taken = await take(self.spec.thread_id, self.wf_task_id, task.task_run_id)
        if not taken:
            return []
        await confirm(task.task_run_id, [t["job_id"] for t in taken])
        self._emitter.log(f"[inbox] {len(taken)} instruction(s) received")
        try:
            await self.spec.registry.append_captured_event(task.tool_call_id, {
                "event": "steering_delivered", "ts": time.time(),
                "data": {
                    "agent": f"task:{self.wf_task_id}", "content": "\n".join(t["content"] for t in taken), "count": len(taken),
                    "input_ids": [t["input_id"] for t in taken if t.get("input_id")],
                    "entries": [{"input_id": t.get("input_id"), "content": t["content"]} for t in taken],
                },
            })
        except Exception:  # noqa: BLE001 - the script has the message either way
            logger.debug("inbox event was not captured", exc_info=True)
        return [{"text": t["content"], "from": t.get("sender") or "user"} for t in taken]

    def _ask_user(self, opts: dict[str, Any]) -> Any:
        question = str(opts.get("question") or "")[:1000]
        key = str(opts.get("key") or hashlib.sha256(question.encode()).hexdigest()[:8])[:40]
        if key in self.spec.answers:
            return self.spec.answers[key]
        choices = opts.get("options")
        self._question = {"key": key, "question": question, "options": [str(o)[:200] for o in choices[:8]] if isinstance(choices, list) else []}
        raise WorkflowInputNeeded(question)

    # --- resuming ------------------------------------------------------------

    async def _finished_steps(self, run_id: str) -> dict[str, list[dict[str, Any]]]:
        """An earlier run's successful dispatches, by key, in the order made."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
            return {}
        folder = f"{run_dir(self.spec.short_thread_id, run_id)}/children"
        try:
            paths = sorted(await self.spec.backend.aglob_paths("*.json", folder))
        except Exception:  # noqa: BLE001 - nothing to reuse: every step runs
            logger.warning("could not list the steps of the run to resume", run=run_id, exc_info=True)
            return {}

        async def read(path: str) -> dict[str, Any] | None:
            try:
                return json.loads(await self.spec.backend.aread_text(path) or "")
            except Exception:  # noqa: BLE001 - an unreadable record is a step to run again
                return None

        done: dict[str, list[dict[str, Any]]] = {}
        for record in await asyncio.gather(*(read(p) for p in paths)):
            if isinstance(record, dict) and record.get("key") and record.get("status") == "ok" and not record.get("truncated"):
                done.setdefault(record["key"], []).append(record)
        self._emitter.log(f"[resume] {sum(map(len, done.values()))} finished step(s) of {run_id} can be reused")
        return done

    @staticmethod
    def _dispatch_key(rec: dict[str, Any]) -> str:
        """What makes two dispatches the same work: role, prompt, shape and
        whether tools were there. A changed input is a changed prompt."""
        what = [rec["subagent_type"], rec["prompt"], rec["schema"], rec["closed"]]
        return hashlib.sha256(json.dumps(what, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    async def _file_hashes(self, value: Any) -> dict[str, str | None]:
        """The files a reply names, as they are now."""
        files = value.get("files") if isinstance(value, dict) else None
        paths = [f.get("path") if isinstance(f, dict) else f for f in files] if isinstance(files, list) else []
        out: dict[str, str | None] = {}
        for path in [p for p in paths if isinstance(p, str) and p][:20]:
            try:
                text = await self.spec.backend.aread_text(path)
            except Exception:  # noqa: BLE001
                text = None
            out[path] = hashlib.sha256(text.encode()).hexdigest() if isinstance(text, str) else None
        return out

    async def _reuse(self, key: str, label: str, phase: str | None) -> dict[str, Any] | None:
        """The value an earlier run already has for this dispatch, or None.
        A step whose files are gone or changed is run again."""
        while self._finished.get(key):
            record = self._finished[key].pop(0)
            before = record.get("files") or {}
            if before and await self._file_hashes({"files": list(before)}) != before:
                continue
            seq = self._next_seq()
            self._reused += 1
            self._emitter.log(f"[resume] {label} reused")
            now = time.time()
            self._ledger.append({
                "seq": seq, "label": label, "agent_type": record.get("subagent_type"), "phase": phase, "status": "ok", "reason": None,
                "reused": True, "duration_s": 0.0, "queued_s": 0.0, "tools": 0, "started_at": now, "ended_at": now,
            })
            # Kept with this run too, so a run resumed twice still has it.
            await self._write_json(f"children/{seq:03d}.json", {**record, "seq": seq, "reused": True})
            return {"ok": True, "value": record.get("result") if record.get("schema_valid") is None else record.get("result_json")}
        return None

    async def research_step(self, frame: RunFrame, action: str, opts: dict[str, Any]) -> Any:
        from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
            run_research_action,
        )

        from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
            TRACKED_ACTIONS,
        )

        # Only the steps the result card shows move its progress; check and
        # brief run inside the analysis step.
        thread_id, scope = await self._target(frame, opts)
        progress = self._research_progress() if action in TRACKED_ACTIONS else None
        if action == "finalize" and isinstance(opts.get("quality"), dict):
            # The dispatch timeline so far: what each child waited and took,
            # and the chain that set the analysis time.
            opts = {**opts, "quality": {**opts["quality"], "timeline": self.timeline()}}
        self._emitter.log(f"[research] {action} started")
        if progress is not None:
            await progress.started(action)
        try:
            result = await run_research_action(
                backend=self.spec.backend,
                project=self.spec.project,
                source=frame.source,
                scope=scope,
                thread_id=thread_id,
                action=action,
                opts=opts,
                run_id=self.wf_task_id,
                permissions=frame.card.permissions,
            )
        except WorkflowHostError:
            self._emitter.log(f"[research] {action} failed")
            if progress is not None:
                await progress.finished(action, ok=False)
            raise
        if progress is not None:
            await progress.finished(action, ok=True)
        if action in RESEALING_ACTIONS and self.spec.research_seal is not None:
            try:
                await self.spec.research_seal.seal(thread_id)
            except Exception:  # noqa: BLE001 - the next turn makes the copy
                logger.warning("research copy failed", thread_id=thread_id, exc_info=True)
        self._emitter.log(
            f"[research] {action} done"
            + (f" in {result['wall_s']}s" if result.get("wall_s") is not None else "")
            + (f" · state {result['state']}" if result.get("state") else "")
        )
        return result

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        """Dispatch one subagent for the JavaScript ``agent()`` helper: its
        value, or None for every way it can fail."""
        return (await self._agent(self._root, prompt, opts, retry=True))["value"]

    async def agent_result(self, prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        """The same dispatch for ``agentResult()``, which says why it failed:
        ``{ok, value, reason, detail}``. A cap reached is a reason too, so a
        script stops asking instead of catching."""
        return await self.agent_result_of(self._root, prompt, opts)

    async def agent_result_of(self, frame: RunFrame, prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        try:
            return await self._agent(frame, prompt, opts)
        except WorkflowUsageError:
            raise
        except WorkflowHostError as error:
            return _no_value("cap_reached" if self._cap_reached() else "error", str(error))

    async def _agent(self, frame: RunFrame, prompt: str, opts: dict[str, Any], *, retry: bool = False) -> dict[str, Any]:
        # ``retry``: a plain ``agent()`` of a script that does not see why a
        # child failed has its malformed answer sent back once here. Shipped
        # workflows and ``agentResult()`` retry in the script.
        retry = retry and frame.source != "builtin"
        opts = self._resolve_role(opts)
        if frame.reserves:
            # Ordinary dispatches leave the last few for essential ones (the
            # editor, the checks after it, a follow-up's or memo's verifier).
            remaining = self.spec.caps.max_dispatches_per_run - self._dispatched
            reserve = 0 if opts.get("essential") is True else BUILTIN_RESERVE
            if 0 < remaining <= reserve or (remaining <= 0 and frame.source == "builtin"):
                return _no_value("cap_reached", "the run's last dispatches are kept for its final steps")
        opts = {k: v for k, v in opts.items() if k not in ("fallback", "essential")}
        if self._cap_reached():
            raise WorkflowHostError(
                "Run dispatch cap max_dispatches_per_run="
                f"{self.spec.caps.max_dispatches_per_run} has been reached"
            )
        try:
            rec = validate_dispatch(
                prompt=prompt,
                opts=opts,
                known_subagent_types=self.spec.dispatcher.subagent_types,
                default_subagent_type="general-purpose",
                caps=self.spec.caps,
            )
        except DispatchValidationError as error:
            # Misuse, not misfortune: this call fails identically on every
            # retry, so the prelude gets to treat it as a script bug. The cap
            # above and the retry-prompt cap below stay plain host errors —
            # both depend on how the run unfolded, not on the call's shape.
            raise WorkflowUsageError(str(error)) from error
        phase = rec["phase"] or self._emitter.current_phase
        label = rec["label"] or prompt[:60]
        rec["key"] = self._dispatch_key(rec)
        reused = await self._reuse(rec["key"], label, phase) if self._finished else None
        if reused is not None:
            return reused
        if self._cap_reached():
            # The look at the earlier run's files gave others time to dispatch.
            raise WorkflowHostError(
                f"Run dispatch cap max_dispatches_per_run={self.spec.caps.max_dispatches_per_run} has been reached"
            )
        self._dispatched += 1
        seq = self._next_seq()
        schema = rec["schema"]

        if rec["delay"]:
            await asyncio.sleep(rec["delay"])
        child = await self._dispatch_child(
            seq=seq,
            rec=rec,
            prompt=rec["prompt"],
            label=label,
            phase=phase,
            schema=schema,
        )
        if child.status == "ok" and (schema is None or child.schema_valid):
            return _value(child)
        # A script that retries itself must not have it repeated here: that
        # turned one malformed response into four paid dispatches.
        if not retry or child.status != "invalid_schema" or self._cap_reached():
            return _no_value(child.reason or "error", child.error)
        retry_prompt = compose_child_prompt(
            prompt, schema, validation_error=child.error
        )
        try:
            # The retry is a dispatch like any other, so it clears the same cap
            # — the first one passing says nothing about a prompt that has since
            # grown a validation error.
            check_prompt_cap(retry_prompt, self.spec.caps)
        except DispatchValidationError as error:
            raise WorkflowHostError(str(error)) from error
        self._dispatched += 1
        again = await self._dispatch_child(
            seq=self._next_seq(),
            rec=rec,
            prompt=retry_prompt,
            label=label,
            phase=phase,
            schema=schema,
        )
        return _value(again) if again.schema_valid else _no_value(again.reason or "error", again.error)

    def _resolve_role(self, opts: dict[str, Any]) -> dict[str, Any]:
        """The first available role of ``agentType`` then ``opts.fallback``.

        An operator can switch a built-in role off in ``subagents.enabled``;
        a workflow names who stands in (never the writer for its own
        verifier) instead of failing the dispatch as an unknown type. The
        substitution is logged and kept on the run ledger.
        """
        fallback = opts.get("fallback")
        wanted = opts.get("agentType")
        known = self.spec.dispatcher.subagent_types
        if not isinstance(fallback, list) or wanted is None or wanted in known:
            return opts
        for role in fallback:
            if isinstance(role, str) and role in known:
                self._substitutions.append({"label": str(opts.get("label") or ""), "requested": wanted, "used": role})
                self._emitter.log(f"[roles] {wanted} unavailable, {role} stands in")
                return {**opts, "agentType": role}
        return opts

    async def _dispatch_child(self, *, seq: int, **call: Any) -> _ChildRun:
        """Dispatch one child; one the computer's sleep cut off is sent again,
        once, outside the dispatch cap: the script did not ask for it twice."""
        run = await self._dispatch_once(seq=seq, **call)
        if run.reason != "suspended":
            return run
        self._emitter.log(f"[runtime] the computer slept; {run.label} is sent again")
        self._resent += 1
        return await self._dispatch_once(seq=self._next_seq(), **call)

    async def _dispatch_once(
        self,
        *,
        seq: int,
        rec: dict[str, Any],
        prompt: str,
        label: str,
        phase: str | None,
        schema: dict[str, Any] | None,
    ) -> _ChildRun:
        sem = self._sem
        if sem is None:
            raise RuntimeError("workflow driver has not started")
        run = _ChildRun(
            seq=seq,
            label=label,
            phase=phase,
            subagent_type=rec["subagent_type"],
            started_at=time.time(),
        )

        async with sem:
            # Time spent waiting for a concurrency slot, kept apart from the
            # child's own work so the critical path shows queueing.
            run.began_at = time.time()
            try:
                # Children carry the LAUNCHING turn's run stamp — the same
                # stamp a Task-tool subagent of that turn would get — so the
                # standard turn collector claims, drains, and bills them.
                run.task = await self.spec.dispatcher.dispatch(
                    subagent_type=rec["subagent_type"],
                    description=label,
                    prompt=prompt,
                    run_id=self.spec.run_task.spawned_run_id,
                    owner_task_id=self.wf_task_id,
                    base_configurable=self._child_configurable(rec, schema),
                    time_limit=self._child_time_limit(rec.get("timeout")),
                    call_limit=rec.get("calls"),
                )
                await self._emitter.emit(
                    "child_started",
                    seq=seq,
                    label=label,
                    subagent_type=rec["subagent_type"],
                    workflow_phase=phase,
                    child_task_id=run.task.task_id,
                )
                self._inflight[seq] = {
                    "task": run.task,
                    "phase": phase,
                    "started_at": run.started_at,
                    "label": run.label,
                    "subagent_type": run.subagent_type,
                }
                await self._research_activity()
                await self._await_child(run, rec.get("timeout"))
                # Read-only accrual at child completion: the turn collector
                # later snapshots-and-clears per_call_records when it bills,
                # so this must run first (and must never clear them itself).
                run.tokens_used = self._accrue_tokens(run.task)
            except asyncio.CancelledError:
                raise
            except Exception as dispatch_error:
                run.error = str(dispatch_error)

        run.status = _child_status(run.task)
        run.reason = run.reason or failure_reason(run.status, run.error)
        if schema is not None and run.status == "ok" and run.content is not None:
            # Off the loop: this walks agent-supplied schema against model
            # output, and both are sized by the turn rather than by us.
            run.schema_valid, run.parsed, schema_error = await asyncio.to_thread(
                parse_schema_result, run.content, schema
            )
            if not run.schema_valid:
                run.status = run.reason = "invalid_schema"
                run.error = schema_error

        run.ended_at = time.time()
        if run.content is not None:
            run.content, run.truncated = truncate_to_bytes(
                run.content, self.spec.caps.max_result_bytes
            )
        self._inflight.pop(seq, None)
        usage = self._usage.get(run.task.task_id, {}) if run.task else {}
        self._ledger.append({
            "seq": seq, "label": run.label, "agent_type": run.subagent_type, "phase": phase,
            "status": run.status, "reason": run.reason, "duration_s": run.duration_s, **usage,
            "queued_s": round(max(0.0, (run.began_at or run.started_at) - run.started_at), 1),
            "tools": int(getattr(run.task, "total_tool_calls", 0) or 0) if run.task else 0,
            "started_at": run.started_at, "ended_at": run.ended_at,
        })
        await self._research_activity()
        await self._emitter.emit(
            "child_done",
            seq=seq,
            status=run.status,
            duration_s=run.duration_s,
            workflow_phase=phase,
            child_task_id=run.task.task_id if run.task else None,
            error=run.error,
            tokens_used=run.tokens_used,
            tokens_spent=self._tokens_spent,
            calls=usage.get("calls"),
            cost_usd=usage.get("cost_usd"),
        )
        files = await self._file_hashes(run.parsed) if run.status == "ok" else {}
        await self._write_json(f"children/{seq:03d}.json", {**run.to_record(), "key": rec.get("key"), **({"files": files} if files else {})})
        return run

    def _cpu_budget(self, frame: RunFrame | None = None) -> float:
        """The script's budget: the configured one, or for a shipped workflow
        at least ``BUILTIN_CPU_BUDGET_S``. The budget is wall-clock time while
        JavaScript runs on the run's worker thread, which a busy server (many
        children streaming at once) stretches far past the CPU the script
        actually uses; a shipped script is trusted and light, a user's keeps
        the configured guard against runaway loops."""
        caps = self.spec.caps
        if (frame or self._root).trusted:
            return max(caps.cpu_budget_s, BUILTIN_CPU_BUDGET_S)
        return caps.cpu_budget_s

    def _child_configurable(self, rec: dict[str, Any], schema: dict[str, Any] | None) -> dict[str, Any]:
        """The run's configurable, plus the closed-book marker for a child
        that must answer from its prompt alone (``ClosedBookMiddleware``)."""
        base = dict(self.spec.base_configurable or {})
        if rec.get("closed"):
            base[CLOSED_BOOK_KEY] = {"json": schema is not None}
        return base

    def _child_time_limit(self, timeout: float | None = None) -> float:
        """The clock a child starts on: its own cap, or what is left of the
        run's when that ends first.

        The driver kills a child at whichever comes first, so a child on the
        turn's longer clock was asked for its answer after it was gone. Read
        when it is dispatched, past the concurrency gate, since a child that
        waited there has that much less of the run left.
        """
        caps = self.spec.caps
        started = self._started_at if self._started_at is not None else time.time()
        limit = min(caps.child_timeout, timeout or caps.child_timeout)
        # Time the computer slept, or no model answered, is not time the run used.
        used = time.time() - started - host_clock.lost_since(started)
        return min(limit, caps.run_timeout - used)

    async def _await_child(self, run: _ChildRun, timeout: float | None = None) -> None:
        """Await one dispatched child and settle how it ended.

        Every arm leaves the task at a terminal status and ``run`` holding
        either content or an error, never both.
        """
        task = run.task
        limit = min(self.spec.caps.child_timeout, timeout or self.spec.caps.child_timeout)
        try:
            result = await self._settled(run, limit)
            task.adopt_writer_outcome(task.asyncio_task)
            ok, run.content = extract_result_content(result)
            if not ok:
                run.error, run.content = run.content, None
        except asyncio.TimeoutError as timeout_error:
            if isinstance(timeout_error, _CutOffBySleep):
                run.reason = "suspended"
                run.error = str(timeout_error)
            else:
                run.error = f"Timed out after {limit:g}s"
            # Durable intent before signalling the writer (registry cancel-path
            # invariant): a worker dying mid-unwind must recover this child as
            # cancelled, not worker_lost. A timeout is this run's own verdict on
            # one child, not a scope teardown, so it settles the task directly
            # rather than through the registry's owner-scoped cancel.
            await self.spec.registry.stamp_cancel_intent([task])
            task.force_cancel(run.error, status="timeout")
            # `force_cancel` only *schedules* the cancellation, and the writer
            # merges its token tracker in its own settle `finally`. Accrual
            # runs the moment this returns and caches what it reads, so
            # without this wait a timed-out child reports zero tokens for the
            # life of the run. Bounded, and already cancelled: this waits on
            # an unwind, not on the work.
            if task.asyncio_task is not None:
                await asyncio.wait(
                    [task.asyncio_task], timeout=_CANCEL_SETTLE_TIMEOUT
                )
        except asyncio.CancelledError:
            # Either signal alone misses an ordering: the sweep sets _stopping
            # before children unwind, while a stop delivered straight to this
            # coroutine arrives before the sweep runs.
            if self._stopping or _stop_targets_this_run():
                # The run is unwinding and nothing downstream will run, so
                # report the child here, shielded. The cancel sweep usually got
                # there first, making this a no-op.
                await asyncio.shield(self._emit_child_cancelled(run.seq))
                raise
            # Only this child was stopped; the run is live. agent() resolves to
            # null for any child that does not succeed, so fall through and
            # report this one the same way — unwinding here would strand the
            # script's promise and kill the run.
            run.error = "Cancelled"
            task.mark_cancelled()
        except Exception as child_error:
            run.error = str(child_error)
            task.mark_error(run.error)

    async def _settled(self, run: _ChildRun, limit: float) -> Any:
        """The child's result, or ``TimeoutError`` at its limit.

        The limit runs on the loop's clock, which the computer's sleep does
        not advance; an outage of every model moves it on. When it wakes, a child that shows no output within the
        grace period has lost its model call: it raises ``_CutOffBySleep``
        when sending it again repeats nothing, and is otherwise left to its
        own retries and its limit.
        """
        task = run.task
        loop = asyncio.get_running_loop()
        end, started = loop.time() + limit, time.time()
        wake = host_clock.next_wake()
        try:
            while True:
                await asyncio.wait(
                    {task.asyncio_task, wake}, timeout=max(0.0, end + host_clock.outage_since(started) - loop.time()),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if task.asyncio_task.done():
                    return task.asyncio_task.result()
                if not wake.done():
                    if loop.time() < end + host_clock.outage_since(started):
                        continue
                    raise asyncio.TimeoutError
                slept, wake = wake.result(), host_clock.next_wake()
                seen = task.captured_event_count
                await asyncio.wait({task.asyncio_task}, timeout=WAKE_GRACE_S)
                if task.asyncio_task.done():
                    return task.asyncio_task.result()
                if task.captured_event_count == seen and self._repeatable(run):
                    raise _CutOffBySleep(f"the computer slept for {slept:.0f} s and the model call was lost")
        finally:
            wake.cancel()

    @staticmethod
    def _repeatable(run: _ChildRun) -> bool:
        """Whether the child has done nothing a second run would do twice."""
        used = getattr(run.task, "tool_call_counts", None) or {}
        return all(name in REPEATABLE_TOOLS for name in used)

    def _cap_reached(self) -> bool:
        """Whether the run has spent its dispatch budget.

        The counter is the driver's, so the cap is the driver's: both the
        script's ``agent()`` and the schema retry (which never reaches
        ``validate_dispatch``) admit themselves here. Every caller must
        increment with no await in between — concurrent ``agent()`` calls are
        separate tasks, and a suspension point there would let each of them
        admit itself against the same stale count.
        """
        return self._dispatched >= self.spec.caps.max_dispatches_per_run

    def _next_seq(self) -> int:
        seq = self._child_seq
        self._child_seq += 1
        return seq

    def _accrue_tokens(self, task: BackgroundTask) -> int:
        """Fold one child's usage into the run total, at most once per child.

        A child settles inside ``_await_child`` but stays in ``_inflight``
        until its own frame is emitted, so a stop landing in between makes the
        cancel path report a child the normal path also accrues. Both callers
        get the same per-child number; only the first moves the run total.
        """
        cached = self._accrued.get(task.task_id)
        if cached is not None:
            return cached
        child_total = 0
        for record in task.per_call_records or []:
            usage = record.get("usage") or {}
            total = usage.get("total_tokens")
            if total is None:
                total = (usage.get("input_tokens") or 0) + (
                    usage.get("output_tokens") or 0
                )
            if isinstance(total, (int, float)) and not isinstance(total, bool):
                child_total += int(total)
        self._accrued[task.task_id] = child_total
        self._tokens_spent += child_total
        self._usage[task.task_id] = usage_summary(task.per_call_records or [])
        return child_total

    async def _emit_child_cancelled(self, seq: int) -> None:
        """Report an in-flight child as stopped, once."""
        rec = self._inflight.pop(seq, None)
        if rec is None:
            return
        task = rec["task"]
        tokens_used = self._accrue_tokens(task)
        usage = self._usage.get(task.task_id, {})
        duration = round(time.time() - rec["started_at"], 1)
        self._ledger.append({
            "seq": seq, "label": rec.get("label"), "agent_type": rec.get("subagent_type"), "phase": rec["phase"],
            "status": "cancelled", "duration_s": duration, **usage,
        })
        await self._emitter.emit(
            "child_done",
            terminal=True,
            seq=seq,
            status="cancelled",
            duration_s=duration,
            workflow_phase=rec["phase"],
            child_task_id=task.task_id,
            error=None,
            tokens_used=tokens_used,
            tokens_spent=self._tokens_spent,
            calls=usage.get("calls"),
            cost_usd=usage.get("cost_usd"),
        )

    async def _cancel_children(self, *, reason: str) -> int:
        self._stopping = True
        cancelled = await self.spec.registry.cancel_owner_children(
            self.wf_task_id, reason=reason
        )
        # Their own coroutines unwind after this run's terminal frame is already
        # snapshotted, so the last word on each child has to be said here.
        for seq in sorted(self._inflight):
            await self._emit_child_cancelled(seq)
        return cancelled

    async def _on_cancelled(self) -> None:
        try:
            await self._cancel_children(reason="Workflow cancelled")
            await self._finalize("cancelled", error="Workflow cancelled")
        except Exception:
            logger.warning(
                "Workflow cancel cleanup failed",
                wf_task_id=self.wf_task_id,
                exc_info=True,
            )

    async def _finalize(
        self,
        status: WorkflowRunStatus,
        *,
        error: str | None = None,
        result_preview: str | None = None,
    ) -> None:
        """Emit completion and write terminal status.

        The emit goes first: on thread-cancel the registry entry may be torn
        down while the (slow) sandbox status write is in flight, and a late
        emit against a cleared registry is a silent no-op.
        """
        duration = round(time.time() - self._started_at, 1) if self._started_at is not None else None
        ledger = run_ledger(self._ledger, run_id=self.wf_task_id, workflow=self.spec.meta.name, status=status, duration_s=duration)
        ledger["script_cpu_s"] = getattr(self, "_cpu_s", None)
        ledger["script_budget_s"] = self._cpu_budget()
        ledger["suspended_s"] = self._suspended_s()
        ledger["resent"] = self._resent
        ledger["reused"] = self._reused
        if self._unread:
            ledger["unread_messages"] = self._unread
        if self.spec.resume_from:
            ledger["resumed_from"] = self.spec.resume_from
        if self._nested:
            ledger["nested"] = list(self._nested)
        if self._substitutions:
            ledger["substitutions"] = list(self._substitutions)
        await self._emitter.emit(
            "run_completed",
            terminal=True,
            status=status,
            error=error,
            result_preview=result_preview,
            children_total=self._child_seq,
            tokens_spent=self._tokens_spent,
            duration_s=duration,
            calls_total=ledger["totals"]["calls"],
            cost_usd=ledger["totals"]["cost_usd"],
        )
        await self._write_json("ledger.json", ledger)
        await self._write_research_ledger(ledger)
        progress = getattr(self, "_progress", None)
        if progress is not None:
            progress.state["suspended_s"] = self._suspended_s()
            await progress.ended(status, error)
            if self._produces:
                from src.tools.secretary.research_batch import batch_completed

                batch_completed.set()
        payload = {
            "run_id": self.wf_task_id,
            "status": status,
            "name": self.spec.meta.name,
            "dispatched_total": self._dispatched,
            "error": error,
            "updated_at": time.time(),
        }
        await self._write_json("status.json", payload)
        await self._emitter.persist_snapshot()

    async def _write_research_ledger(self, ledger: dict[str, Any]) -> None:
        """A shipped research run's ledger also lands in its research folder:
        ledger/<workflow>-<run>.json, and run_ledger.json for the research itself.
        Not sealed: it describes how the delivery was made, not what it says."""
        if self.spec.research_scope is None or self._root.source != "builtin":
            return
        from ptc_agent.agent.middleware.background_subagent.workflow.research_host import research_root

        root = research_root(self.spec.thread_id)
        text = json.dumps(ledger, ensure_ascii=False, default=str)
        paths = [f"{root}/ledger/{self.spec.meta.name}-{self.wf_task_id}.json"]
        if self._produces:
            paths.append(f"{root}/run_ledger.json")
        for path in paths:
            try:
                await self.spec.backend.awrite_text(path, text)
            except Exception:
                logger.debug("Failed to write the research run ledger", path=path, exc_info=True)

    async def _write_json(self, path: str, value: Any) -> bool:
        """Write one run artifact; False if it did not land.

        Most artifacts are best-effort and ignore the result — ``result.json``
        does not, because it is the only full copy of a truncated result.
        """
        full_path = f"{self.base_rel}/{path}"
        try:
            return bool(
                await self.spec.backend.awrite_text(
                    full_path,
                    json.dumps(value, ensure_ascii=False, default=str),
                )
            )
        except Exception:
            logger.debug(
                "Failed to write workflow run artifact",
                path=full_path,
                exc_info=True,
            )
            return False
