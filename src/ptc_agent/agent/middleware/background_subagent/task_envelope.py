"""The task form a Task call can carry, and the check of what comes back.

A ``Task`` call may name, beside its prompt, the files to read (``inputs``),
what the subagent may and may not use (``scope``), the JSON Schema of the
answer (``deliverable``) and the checks the answer must pass
(``acceptance``). The workflow scripts send the same fields in their task
forms, so a subagent reads one shape whoever dispatched it.

With a ``deliverable`` the answer is read back against the schema. A reply
that does not fit is sent back to the same subagent once, with the reason;
a second miss fails the task, so the main agent never receives an answer it
asked to be shaped and has to guess at.
"""

from __future__ import annotations

import json
from typing import Any

MAX_INPUTS = 40
MAX_ITEM_CHARS = 500


class DeliverableError(Exception):
    """The answer still does not fit the deliverable after one correction."""


def _strings(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{field} must be a list of strings")
    if len(value) > MAX_INPUTS:
        raise ValueError(f"{field} takes at most {MAX_INPUTS} items")
    return [v.strip()[:MAX_ITEM_CHARS] for v in value if v.strip()]


def check_deliverable(schema: Any) -> str | None:
    """Why ``schema`` cannot be a deliverable, or None when it can."""
    if schema is None:
        return None
    if not isinstance(schema, dict) or not schema:
        return "deliverable must be a JSON Schema object"
    from jsonschema import SchemaError
    from jsonschema.validators import validator_for

    try:
        validator_for(schema).check_schema(schema)
    except SchemaError as error:
        return f"deliverable is not a valid JSON Schema: {error.message}"
    if len(json.dumps(schema)) > 20_000:
        return "deliverable schema is too large (over 20000 characters)"
    return None


def compose_task_prompt(
    prompt: str,
    *,
    inputs: Any = None,
    scope: str | None = None,
    deliverable: dict[str, Any] | None = None,
    acceptance: Any = None,
) -> str:
    """The prompt with the task form's sections after it.

    Raises ``ValueError`` for a field of the wrong shape, which the tool
    turns into a refusal before anything is spawned.
    """
    reason = check_deliverable(deliverable)
    if reason:
        raise ValueError(reason)
    files = _strings(inputs, "inputs")
    checks = _strings(acceptance, "acceptance")
    if scope is not None and not isinstance(scope, str):
        raise ValueError("scope must be a string")
    parts = [prompt.rstrip()]
    if files:
        parts.append("## Inputs\nRead these first:\n" + "\n".join(f"- {f}" for f in files))
    if scope and scope.strip():
        parts.append("## Scope\n" + scope.strip()[:2000])
    if checks:
        parts.append(
            "## Acceptance\nYour answer is checked against each of these:\n"
            + "\n".join(f"- {c}" for c in checks)
        )
    if deliverable is not None:
        from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
            schema_instruction,
        )

        parts.append(
            "## Deliverable\n"
            "If something you need is missing, say so in the answer's own fields "
            "(for example status, open_questions or needs) instead of guessing.\n"
            + schema_instruction(deliverable)
        )
    return "\n\n".join(parts)


def read_deliverable(text: str, schema: dict[str, Any]) -> tuple[bool, Any, str | None]:
    """``(fits, value, reason)`` for a final answer against its schema."""
    from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
        parse_schema_result,
    )

    return parse_schema_result(text, schema)


def correction_prompt(reason: str, schema: dict[str, Any]) -> str:
    """The one follow-up a subagent gets when its answer does not fit."""
    from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
        schema_instruction,
    )

    return (
        f"Your answer does not match the deliverable: {reason}\n"
        "Send the whole answer again, corrected. Keep its content; fix only the shape.\n\n"
        + schema_instruction(schema)
    )
