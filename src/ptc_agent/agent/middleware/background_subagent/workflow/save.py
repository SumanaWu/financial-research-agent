"""Keeping a workflow: checked, rehearsed, then stored under the user's name.

One path for every door (the ``SaveWorkflow`` tool and the REST surface), so a
workflow that is saved is one that runs: its card is valid, its plan has no
cycle, its rehearsal ends, and a failed step leaves a gap instead of taking the
run down. Saved means available on the next turn; nothing restarts.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from langchain_core.tools import BaseTool, tool
from langgraph.store.base import BaseStore

from ptc_agent.agent.backends.langgraph_store import namespace_write_lock
from ptc_agent.agent.backends.workflows import (
    WORKFLOW_NAME_RE,
    build_workflow_value,
    workflow_key,
    workflow_namespace,
    workflow_script_byte_cap,
)
from ptc_agent.agent.capabilities import card_from_data
from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
    PlanError,
    compile_plan,
    plan_problems,
)
from ptc_agent.agent.middleware.background_subagent.workflow.driver import run_dir
from ptc_agent.agent.middleware.background_subagent.workflow.dry_run import (
    rehearse,
    sample,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowScriptError,
    acompile_check,
)
from ptc_agent.agent.middleware.background_subagent.workflow.registry import (
    WorkflowCatalog,
)

logger = structlog.get_logger(__name__)

STORE_OP_TIMEOUT_S = 5.0


class SaveRefused(ValueError):
    """Why a workflow was not saved, in words its author can act on."""


async def check_workflow(
    name: str, *, plan: Any = None, script: str | None = None, sample_params: Any = None,
    catalog: WorkflowCatalog, roles: Any, caps: Any = None,
) -> tuple[str, dict[str, Any]]:
    """``(script, rehearsal)`` for a workflow that may be saved as ``name``."""
    if not WORKFLOW_NAME_RE.fullmatch(name or ""):
        raise SaveRefused("name: letters, digits, '-' and '_' only, at most 64")
    if (plan is None) == (script is None):
        raise SaveRefused("give either plan (declared steps) or script (JavaScript), not both")
    if plan is not None:
        if not isinstance(plan, dict):
            raise SaveRefused("plan must be an object with steps")
        problems = plan_problems(plan, roles=set(roles) or None)
        if problems:
            raise SaveRefused("; ".join(problems))
        try:
            script = compile_plan({**plan, "name": name})
        except PlanError as error:
            raise SaveRefused(str(error)) from error
    if len(script.encode()) > workflow_script_byte_cap():
        raise SaveRefused(f"the script is over {workflow_script_byte_cap()} bytes")
    try:
        meta = await acompile_check(script)
        card = card_from_data(name, meta.card, description=meta.description)
    except (WorkflowScriptError, ValueError) as error:
        raise SaveRefused(str(error)) from error
    if meta.name != name:
        raise SaveRefused(f"meta.name is '{meta.name}'; it must equal '{name}'")
    shipped = catalog.shipped(name)
    if shipped is not None and shipped.card.protected:
        raise SaveRefused(f"'{name}' is a protected workflow of the product; choose another name")
    params = sample_params if sample_params is not None else (sample(card.params) if card.params else None)
    report = await rehearse(script, params, card=card, source="saved", roles=roles, catalog=catalog, caps=caps)
    if not report["ok"]:
        raise SaveRefused(f"the rehearsal failed: {report['error']}")
    return script, report


async def store_workflow(store: BaseStore, user_id: str, name: str, script: str) -> bool:
    """Save ``script``; whether it replaced one of the user's own."""
    namespace, key = workflow_namespace(user_id), workflow_key(name)
    async with namespace_write_lock(store, namespace):
        item = await asyncio.wait_for(store.aget(namespace, key), STORE_OP_TIMEOUT_S)
        await asyncio.wait_for(
            store.aput(namespace, key, build_workflow_value(script, item.value if item else None)), STORE_OP_TIMEOUT_S
        )
    return item is not None


def create_save_workflow_tool(
    *, store: Any, user_id: str, catalog: WorkflowCatalog, roles: Any, backend: Any, short_thread_id: str,
) -> BaseTool:
    @tool("SaveWorkflow")
    async def save_workflow(
        name: str, plan: dict[str, Any] | None = None, script: str | None = None, from_run: str | None = None,
        sample_params: Any = None, replace: bool = False,
    ) -> str:
        """Save a reusable workflow under a name, when the user asks to keep one.

        It is checked and rehearsed first (no model is called), then can be run
        by name in any conversation from the next turn on.

        Args:
            name: Letters, digits, "-" and "_".
            plan: Declared steps, the form to prefer: {"purpose", "use_when", "params" (JSON Schema), "permissions", "steps": [...], "output"}. A step is {"id", "by": "<sub-agent>" or "action:<name>" or "workflow:<name>", "goal", "needs", "deliverable": "claims"|"findings"|"text", "acceptance", "gate": "verified", "optional"}. Replace what was specific to this request with {params.<name>} so the workflow fits the next one.
            script: Instead of plan, a whole JavaScript workflow, meta included, when it needs branches or loops.
            from_run: Instead of both, the id of a run in this conversation whose script to keep as it is.
            sample_params: Example params for the rehearsal; made from the params schema when left out.
            replace: True to overwrite a workflow of the user's with the same name.
        """
        if from_run and plan is None and script is None:
            folder = run_dir(short_thread_id, str(from_run).removeprefix("Task-").strip())
            try:
                script = await backend.aread_text(f"{folder}/workflow.js")
            except Exception:  # noqa: BLE001 - reported as a missing run
                script = None
            if not script:
                return f"Error: there is no workflow run '{from_run}' in this conversation."
        try:
            script, report = await check_workflow(
                name, plan=plan, script=script, sample_params=sample_params, catalog=catalog, roles=roles
            )
        except SaveRefused as refused:
            return f"Error: not saved. {refused}"
        try:
            if not replace:
                existing = await asyncio.wait_for(store.aget(workflow_namespace(user_id), workflow_key(name)), STORE_OP_TIMEOUT_S)
                if existing is not None:
                    return f"Error: the user already has a workflow '{name}'. Choose another name, or pass replace=true if they want it overwritten."
            replaced = await store_workflow(store, user_id, name, script)
        except Exception:  # noqa: BLE001 - the store's text can carry hosts
            logger.warning("SaveWorkflow could not write", workflow=name, exc_info=True)
            return "Error: the workflow store did not answer. Try again shortly."
        summary = {k: report[k] for k in ("dispatches", "layers", "permissions_used", "when_a_step_fails", "asks_user")}
        ungated = "" if report["quality_gate"] else (
            "\nNo step of it passes the quality gate, so nothing in its result is checked against its sources by the program: "
            'give the step the user reads "deliverable": "claims" and "gate": "verified", or tell the user that its results are unchecked. '
            "A verifier step of your own is not a substitute: it does not remove what fails."
        )
        return (
            f"{'Replaced' if replaced else 'Saved'} workflow '{name}'. Run it with RunWorkflow(workflow=\"{name}\", params=...).\n"
            f"Rehearsal: {json.dumps(summary, ensure_ascii=False)}{ungated}"
        )

    return save_workflow
