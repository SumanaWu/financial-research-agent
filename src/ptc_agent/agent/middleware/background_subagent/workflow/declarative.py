"""Workflows written as data: a card and a list of steps, no JavaScript.

A plan and a script run on the same engine: ``compile_plan`` turns the steps
into a two-line script that hands them to the shared library's ``plan.run``
(``workflows/_lib/plan.js``). The ``team`` workflow lets a model write the same
steps and runs them through the same function, which is what lets a one-off
collaboration be saved as a workflow without rewriting it.

``plan_problems`` is the one check both go through: every capability named
exists, the steps form no cycle, and nothing asks for more than the bounds.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from typing import Any

MAX_STEPS = 24
#: The bound of a plan a model writes on the spot (``team``).
MAX_TEAM_STEPS = 12
MAX_GOAL_CHARS = 4000
MAX_PLAN_BYTES = 64 * 1024

_STEP_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
#: Program actions a step may name (``by: "action:<name>"``).
STEP_ACTIONS = ("data", "evidence", "lookup", "check_claims", "render_claims", "board_read", "board_post")
DELIVERABLES = ("claims", "findings", "text")
_STEP_KEYS = {
    "id", "by", "goal", "needs", "inputs", "deliverable", "acceptance", "gate", "closed",
    "with", "optional", "when", "timeout", "size", "max", "title",
}
SIZES = ("small", "standard", "large")
_CARD_KEYS = (
    "purpose", "use_when", "avoid_when", "returns", "side_effects", "params", "permissions", "takes_messages",
)
_PLAN_KEYS = {"name", "description", "steps", "output", "evidence", "fill", "protected", "where", *_CARD_KEYS}


class PlanError(ValueError):
    """A plan that cannot run, with every problem found in it."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def plan_problems(
    plan: Any,
    *,
    roles: Collection[str] | None = None,
    workflows: Collection[str] | None = None,
    max_steps: int = MAX_STEPS,
) -> list[str]:
    """Everything wrong with ``plan``; [] when it can run.

    ``roles`` and ``workflows`` are what exists for this run; None skips that
    check (a plan is also compiled where nobody knows them yet).
    """
    if not isinstance(plan, dict):
        return ["the plan must be an object with a list of steps"]
    problems: list[str] = []
    if len(json.dumps(plan, ensure_ascii=False, default=str).encode()) > MAX_PLAN_BYTES:
        return [f"the plan is over {MAX_PLAN_BYTES // 1024} KB"]
    unknown = sorted(set(plan) - _PLAN_KEYS)
    if unknown:
        problems.append(f"unknown plan fields: {', '.join(unknown)}")
    if plan.get("evidence") not in (None, "research", "board"):
        problems.append("evidence must be 'research' (a delivered company research) or 'board' (what the team found)")
    if not isinstance(plan.get("fill", True), bool):
        problems.append("fill must be true or false")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        return [*problems, "steps must be a non-empty list"]
    if len(steps) > max_steps:
        problems.append(f"{len(steps)} steps; the limit is {max_steps}")
    ids: list[str] = []
    for index, step in enumerate(steps):
        where = f"step {index + 1}"
        if not isinstance(step, dict):
            problems.append(f"{where} must be an object")
            continue
        step_id = step.get("id")
        if not isinstance(step_id, str) or not _STEP_ID.match(step_id):
            problems.append(f"{where}: id must match {_STEP_ID.pattern}")
            step_id = f"#{index + 1}"
        elif step_id in ids:
            problems.append(f"two steps are called '{step_id}'")
        ids.append(step_id)
        where = f"step '{step_id}'"
        extra = sorted(set(step) - _STEP_KEYS)
        if extra:
            problems.append(f"{where}: unknown fields {', '.join(extra)}")
        problems += [f"{where}: {p}" for p in _step_problems(step, roles, workflows)]
    known = set(ids)
    graph: dict[str, list[str]] = {}
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get("id"), str):
            continue
        needs = step.get("needs") or []
        if not isinstance(needs, list) or not all(isinstance(n, str) for n in needs):
            problems.append(f"step '{step['id']}': needs must be a list of step ids")
            continue
        missing = [n for n in needs if n not in known]
        if missing:
            problems.append(f"step '{step['id']}' needs {', '.join(missing)}, which is not a step")
        graph[step["id"]] = [n for n in needs if n in known]
    cycle = _cycle(graph)
    if cycle:
        problems.append(f"the steps wait for each other: {' → '.join(cycle)}")
    output = plan.get("output")
    if output is not None and output not in known:
        problems.append(f"output '{output}' is not a step")
    return problems


def _step_problems(step: dict[str, Any], roles: Any, workflows: Any) -> list[str]:
    out: list[str] = []
    by = step.get("by")
    if not isinstance(by, str) or not by:
        return ["by must name who does it: a sub-agent type, 'action:<name>' or 'workflow:<name>'"]
    kind, _, name = by.partition(":") if ":" in by else ("role", "", by)
    if kind == "action":
        if name not in STEP_ACTIONS:
            out.append(f"unknown action '{name}' (available: {', '.join(STEP_ACTIONS)})")
    elif kind == "workflow":
        if workflows is not None and name not in workflows:
            out.append(f"unknown workflow '{name}'")
    elif kind == "role":
        if roles is not None and name not in roles:
            out.append(f"unknown sub-agent '{name}' (available: {', '.join(sorted(roles))})")
        goal = step.get("goal")
        if not isinstance(goal, str) or not goal.strip():
            out.append("goal must say what to do")
        elif len(goal) > MAX_GOAL_CHARS:
            out.append(f"goal is over {MAX_GOAL_CHARS} characters")
    else:
        out.append(f"by '{by}' must be a sub-agent type, 'action:<name>' or 'workflow:<name>'")
    deliverable = step.get("deliverable")
    if deliverable is not None and deliverable not in DELIVERABLES and not isinstance(deliverable, dict):
        out.append(f"deliverable must be {', '.join(DELIVERABLES)} or a JSON Schema")
    if step.get("size") not in (None, *SIZES):
        out.append(f"size must be {', '.join(SIZES)}")
    if step.get("gate") not in (None, "none", "verified"):
        out.append("gate must be 'verified' or 'none'")
    if step.get("gate") == "verified" and (deliverable or "claims") != "claims":
        out.append("gate 'verified' checks claims: set deliverable to 'claims'")
    if step.get("with") is not None and not isinstance(step["with"], dict):
        out.append("with must be an object")
    for key in ("inputs", "acceptance"):
        value = step.get(key)
        if value is not None and (not isinstance(value, list) or not all(isinstance(v, str) for v in value)):
            out.append(f"{key} must be a list of strings")
    return out


def _cycle(graph: dict[str, list[str]]) -> list[str] | None:
    """One cycle of ``graph`` as the steps it runs through, or None."""
    done: set[str] = set()

    def walk(node: str, path: list[str]) -> list[str] | None:
        if node in path:
            return [*path[path.index(node):], node]
        if node in done:
            return None
        for need in graph.get(node, []):
            found = walk(need, [*path, node])
            if found:
                return found
        done.add(node)
        return None

    for node in graph:
        found = walk(node, [])
        if found:
            return found
    return None


def compile_plan(plan: dict[str, Any]) -> str:
    """The workflow script that runs ``plan``; raises ``PlanError``."""
    problems = plan_problems(plan)
    name, description = plan.get("name"), plan.get("description") or plan.get("purpose")
    if not isinstance(name, str) or not name:
        problems.append("name is required")
    if not isinstance(description, str) or not description.strip():
        problems.append("description (or purpose) is required")
    if problems:
        raise PlanError(problems)
    meta = {"name": name, "description": description.strip()[:500]}
    meta.update({key: plan[key] for key in _CARD_KEYS if plan.get(key) not in (None, "")})
    body = {key: plan[key] for key in ("steps", "output", "evidence", "fill") if plan.get(key) is not None}
    return (
        f"export const meta = {_js(meta)}\n"
        "// Declared steps, run by the shared library (workflows/_lib/plan.js).\n"
        f"const PLAN = {_js(body)}\n"
        "return await plan.run(PLAN, typeof args === 'undefined' ? null : args)\n"
    )


def plan_of_script(script: str) -> dict[str, Any] | None:
    """The steps of a script ``compile_plan`` wrote, or None for any other."""
    marker = "\nconst PLAN = "
    start = script.find(marker)
    if start < 0 or "return await plan.run(PLAN" not in script:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(script, start + len(marker))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _js(value: Any) -> str:
    """JSON that is also a JavaScript literal."""
    text = json.dumps(value, ensure_ascii=False, indent=2)
    return text.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
