"""A rehearsal of a workflow: its script runs for real, no model is called.

Every dispatch gets an answer made from its own schema, so the whole script
runs in a moment. Then it is run again with one dispatch failing at a time,
which shows whether a failed step leaves a gap in the result or takes the
whole workflow down. ``SaveWorkflow`` requires a clean rehearsal.
"""

from __future__ import annotations

import asyncio
from typing import Any

from ptc_agent.agent.capabilities import RESEARCH_PRODUCE, CapabilityCard
from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.workflow.actions import ACTIONS
from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
    MAX_TEAM_STEPS,
    plan_problems,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowLimits,
    WorkflowUsageError,
    run_workflow_script,
)
from ptc_agent.agent.middleware.background_subagent.workflow.registry import (
    params_problem,
)
from ptc_agent.agent.middleware.background_subagent.workflow.research_host import (
    ACTION_PERMISSION,
)
from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
    DispatchValidationError,
    validate_dispatch,
)

MAX_FAILURES = 12
_QID = "q1700000000000"
_TEXT = "示例内容"


def sample(schema: Any, name: str = "") -> Any:
    """A value that fits ``schema``: the smallest useful one."""
    if not isinstance(schema, dict):
        return _TEXT
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if schema.get(key):
            return sample(schema[key][0], name)
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "null")
    if kind == "object" or (kind is None and "properties" in schema):
        return {k: sample(v, k) for k, v in (schema.get("properties") or {}).items()} or _of_required(schema)
    if kind == "array":
        items = schema.get("items") or {}
        needed = set(items.get("required") or []) if isinstance(items, dict) else set()
        if {"claim", "ok"} <= needed:
            # A verifier's receipt: a verdict for every claim it could be sent.
            return [{"claim": i, "ok": True, "problem": ""} for i in range(int(schema.get("maxItems") or 60))]
        if name in ("issues", "fixes", "conflicts", "needs", "open_questions"):
            return []
        return [sample(items, name)] * max(1, int(schema.get("minItems") or 1))
    return {"number": 1, "integer": 1, "boolean": True, "null": None}.get(kind, "b1" if name == "sources" else _TEXT)


def _of_required(schema: dict[str, Any]) -> dict[str, Any]:
    return {k: ["b1"] if k == "sources" else _TEXT for k in schema.get("required") or []}


class _Rehearsal:
    """The host of one rehearsed run."""

    def __init__(self, *, card: CapabilityCard, source: str, roles: Any, catalog: Any, caps: Any, failing: int | None = None) -> None:
        self.card, self.source, self.roles, self.catalog, self.caps = card, source, list(roles), catalog, caps
        self.failing = failing
        self.dispatches: list[dict[str, Any]] = []
        self.used: set[str] = set()
        self.called: list[str] = []
        self.questions: list[str] = []
        self.board = Board(thread_id="rehearsal")
        self._settled_layer = 0
        self._labels: list[str] = []

    async def agent(self, prompt: str, opts: dict[str, Any]) -> Any:
        return (await self.agent_result(prompt, opts))["value"]

    async def agent_result(self, prompt: str, opts: dict[str, Any]) -> dict[str, Any]:
        opts = dict(opts)
        fallback = opts.pop("fallback", None) or []
        opts.pop("essential", None)
        wanted = opts.get("agentType")
        if wanted is not None and wanted not in self.roles:
            opts["agentType"] = next((r for r in fallback if r in self.roles), wanted)
        if len(self.dispatches) >= self.caps.max_dispatches_per_run:
            raise WorkflowHostError(f"Run dispatch cap max_dispatches_per_run={self.caps.max_dispatches_per_run} has been reached")
        try:
            rec = validate_dispatch(prompt=prompt, opts=opts, known_subagent_types=self.roles,
                                    default_subagent_type="general-purpose", caps=self.caps)
        except DispatchValidationError as error:
            raise WorkflowUsageError(str(error)) from error
        label = rec["label"] or prompt[:40]
        layer = self._settled_layer + 1
        self.dispatches.append({"label": label, "role": rec["subagent_type"], "layer": layer})
        if label not in self._labels:
            self._labels.append(label)
        await asyncio.sleep(0.002)
        self._settled_layer = max(self._settled_layer, layer)
        if self.failing is not None and self._labels.index(label) == self.failing:
            return {"ok": False, "value": None, "reason": "timeout", "detail": "rehearsed failure"}
        return {"ok": True, "value": _TEXT if rec["schema"] is None else sample(rec["schema"])}

    async def research(self, action: str, opts: dict[str, Any]) -> Any:
        needed = "output.write" if action == "save" and str(opts.get("key") or "").startswith("memo-") else ACTION_PERMISSION.get(action)
        if needed is None:
            raise WorkflowUsageError(f"research(action): unknown action '{action}'")
        if not self.card.allows(needed) or (needed == RESEARCH_PRODUCE and self.source != "builtin"):
            raise WorkflowUsageError(f"research('{action}') needs the permission {needed}, which this workflow's card does not hold")
        self.used.add(needed)
        return {
            "qid": _QID, "text": _TEXT, "paragraphs": 0, "issues": [], "fixes": [], "ok": True, "markdown": _TEXT, "claims": opts.get("claims") or 1,
            "file": "memo/memo.docx", "title": _TEXT, "root": "research/rehearsal", "data": None, "reusable": False,
        }

    async def call(self, name: str, opts: dict[str, Any]) -> Any:
        if name == "inbox":
            return []
        if name == "ask_user":
            self.questions.append(str(opts.get("question")))
            return (opts.get("options") or [_TEXT])[0]
        if name == "workflow":
            wanted = str(opts.get("name") or "")
            entry = await self.catalog.resolve(wanted) if self.catalog is not None else None
            if entry is None:
                raise WorkflowUsageError(f"workflow('{wanted}'): there is no such workflow")
            problem = params_problem(entry.card, opts.get("params"))
            if problem:
                raise WorkflowUsageError(f"workflow('{wanted}'): {problem}")
            self.called.append(wanted)
            return {"status": "done", "summary": _TEXT, "answer": _TEXT, "claims": [], "files": []}
        if name not in ACTIONS:
            raise WorkflowUsageError(f"act('{name}') is not an action (available: {', '.join(ACTIONS)})")
        if name == "board_post":
            return await self.board.post(author=str(opts.get("author") or ""), step=opts.get("step"),
                                         findings=opts.get("findings") or [], files=opts.get("files") or [], needs=opts.get("needs") or [])
        if name == "board_read":
            return await self.board.read(steps=opts.get("steps") or [], ids=opts.get("ids") or [])
        if name == "check_plan":
            problems = plan_problems(opts.get("plan"), roles=set(self.roles), max_steps=MAX_TEAM_STEPS)
            return {"ok": not problems, "problems": problems}
        if name == "capabilities":
            return {"text": _TEXT, "roles": self.roles, "workflows": []}
        if name == "render_claims":
            await self._needs_output()
            return {"file": "reports/rehearsal.md", "markdown": _TEXT}
        if name == "data":
            if not self.card.allows("data.read"):
                raise WorkflowUsageError("act('data') needs the permission data.read, which this workflow's card does not hold")
            self.used.add("data.read")
            return {"count": 0, "data": [], "source": "rehearsal"}
        if name == "check_claims":
            return {"ok": True, "issues": [], "fixes": []}
        return {"id": _QID, "text": _TEXT, "paragraphs": 0}

    async def _needs_output(self) -> None:
        if not self.card.allows("output.write"):
            raise WorkflowUsageError("act('render_claims') needs the permission output.write, which this workflow's card does not hold")
        self.used.add("output.write")

    def phase(self, title: str) -> None: ...

    def log(self, message: str) -> None: ...


def _verdict(outcome: Any) -> str:
    if outcome.status != "completed":
        return f"整个流程失败：{outcome.error}"
    status = outcome.result.get("status") if isinstance(outcome.result, dict) else None
    return f"仍然交付（{status}）" if status else "仍然交付"


async def rehearse(
    script: str, params: Any, *, card: CapabilityCard, source: str, roles: Any, catalog: Any = None, caps: Any = None,
) -> dict[str, Any]:
    """``{ok, error, dispatches, layers, ...}`` for one workflow and its params."""
    if caps is None:
        from src.config.settings import get_workflow_orchestration_config

        caps = get_workflow_orchestration_config()
    if card.allows(RESEARCH_PRODUCE):
        return {"ok": False, "error": "this workflow collects real data; it cannot be rehearsed"}
    limits = WorkflowLimits(memory_limit_mb=caps.memory_limit_mb, cpu_budget_s=max(caps.cpu_budget_s, 30))

    async def once(failing: int | None = None) -> tuple[_Rehearsal, Any]:
        host = _Rehearsal(card=card, source=source, roles=roles, catalog=catalog, caps=caps, failing=failing)
        return host, await run_workflow_script(script, params, host, limits)

    host, outcome = await once()
    labels = list(host._labels)
    report: dict[str, Any] = {
        "ok": outcome.status == "completed",
        "error": outcome.error,
        "dispatches": len(host.dispatches),
        "max_dispatches": caps.max_dispatches_per_run,
        "layers": max((d["layer"] for d in host.dispatches), default=0),
        "steps": [f"{d['layer']}. {d['label']} ({d['role']})" for d in host.dispatches][:40],
        "permissions_used": sorted(host.used),
        "calls_workflows": host.called,
        "asks_user": host.questions,
        # The gate dispatches its verifier under this label. Without it the
        # result reaches the user with figures no program has compared.
        "quality_gate": any(d["role"] == "verifier" and str(d["label"]).startswith("Verify ") for d in host.dispatches),
    }
    if not report["ok"]:
        return report
    failures = {}
    for index, label in enumerate(labels[:MAX_FAILURES]):
        _, failed = await once(index)
        failures[label] = _verdict(failed)
    report["when_a_step_fails"] = failures
    return report
