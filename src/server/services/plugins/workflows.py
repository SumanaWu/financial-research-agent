"""A package's ``workflows/`` folder: one workflow per file or folder.

``workflows/<name>.js`` is a whole script, ``workflows/<name>.json`` or
``workflows/<name>/workflow.json`` its declared steps, and a folder may hold a
``workflow.js`` instead: the forms the repository's own workflows and a user's
saved ones have. Each is checked as a saved one is (its card, its steps, that
it compiles); a bad one drops itself only. A plugin's card can ask for no more
than a user's own workflow may.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar

from src.server.database.plugin_workflows import (
    MAX_PLUGIN_WORKFLOWS_PER_USER,
    replace_plugin_workflows,
)
from src.server.models.plugin import ComponentResult, Diagnostic, InstallReport

WORKFLOWS_DIR = "workflows/"
_FILE = re.compile(r"^workflows/([A-Za-z0-9][A-Za-z0-9_-]{0,63})(?:\.(?:js|json)|/workflow\.(?:js|json))$")


def is_workflow_file(path: str) -> bool:
    return _FILE.match(path) is not None


@dataclass
class WorkflowPlan:
    kind: ClassVar[str] = "workflow"
    renamed: ClassVar[bool] = False

    name: str
    path: str
    text: str = ""
    script: str = ""
    skip_code: str | None = None
    skip_reason: str | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.name


def _read(plan: WorkflowPlan) -> str:
    """The script ``plan`` runs; raises ``ValueError`` in words for the report."""
    from ptc_agent.agent.backends.workflows import workflow_script_byte_cap
    from ptc_agent.agent.capabilities import card_from_data
    from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
        compile_plan,
    )
    from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
        WorkflowScriptError,
        compile_check,
    )
    from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import (
        get_prebuilt_workflows,
    )

    script = plan.text
    if plan.path.endswith(".json"):
        declared: Any = json.loads(plan.text)
        if not isinstance(declared, dict):
            raise ValueError("the file must hold one JSON object")
        script = compile_plan({**declared, "name": plan.name})
    if len(script.encode()) > workflow_script_byte_cap():
        raise ValueError(f"the script is over {workflow_script_byte_cap()} bytes")
    try:
        meta = compile_check(script)
    except WorkflowScriptError as error:
        raise ValueError(str(error)) from error
    if meta.name != plan.name:
        raise ValueError(f"meta.name is '{meta.name}'; it must equal the file's name '{plan.name}'")
    card_from_data(plan.name, meta.card, description=meta.description)
    shipped = get_prebuilt_workflows().card(plan.name)
    if shipped is not None and shipped.protected:
        raise ValueError("this name belongs to a protected workflow of the product")
    return script


def collect_workflows(files: dict[str, bytes]) -> tuple[list[WorkflowPlan], list[Diagnostic]]:
    """Every workflow in the package, read or skipped with the reason."""
    plans: dict[str, WorkflowPlan] = {}
    diagnostics: list[Diagnostic] = []
    for path in sorted(files):
        match = _FILE.match(path)
        if match is None:
            continue
        name = match.group(1)
        if name in plans:
            diagnostics.append(Diagnostic(
                scope="workflow", target=path, code="duplicate_workflow", message=f"{plans[name].path} already defines '{name}'",
            ))
            continue
        plan = plans[name] = WorkflowPlan(name=name, path=path)
        try:
            plan.text = files[path].decode("utf-8")
            if "\x00" in plan.text:
                raise ValueError("the file holds a NUL character")
            plan.script = _read(plan)
        except (ValueError, RecursionError) as error:
            plan.skip_code, plan.skip_reason = "invalid_workflow", str(error)[:500]
            plan.diagnostics.append(Diagnostic(scope="workflow", target=name, code="invalid_workflow", message=plan.skip_reason))
    return list(plans.values()), diagnostics


async def store_workflows(user_id: str, plugin_id: str, plans: list[WorkflowPlan], report: InstallReport) -> None:
    """Make the package's workflows the plugin's, at install and at update."""
    good = [p for p in plans if p.skip_code is None]
    stored, before = await replace_plugin_workflows(
        user_id, plugin_id,
        [{"name": p.name, "script": p.script, "file_path": p.path, "file_text": p.text} for p in good],
    )
    for plan in plans:
        report.diagnostics.extend(plan.diagnostics)
        if plan.skip_code is not None:
            report.components.append(ComponentResult.of(plan, "skipped", reason=plan.skip_reason or ""))
        elif plan.name in stored:
            report.components.append(ComponentResult.of(plan, "updated" if plan.name in before else "created"))
            report.workflows_created += plan.name not in before
        else:
            report.components.append(ComponentResult.of(
                plan, "exists",
                reason=f"another plugin has a workflow with this name, or your plugins already add {MAX_PLUGIN_WORKFLOWS_PER_USER}",
            ))
    for name in sorted(before - {p.name for p in plans}):
        report.components.append(ComponentResult(kind="workflow", key=name, name=name, status="deleted"))
