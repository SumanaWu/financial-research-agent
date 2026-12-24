"""A plugin that brings workflows (Phase 7 step 6)."""

from __future__ import annotations

import json

import pytest

from src.server.models.plugin import InstallReport
from src.server.services.plugins.package import ValidatedPackage  # noqa: F401 - the module imports with workflows
from src.server.services.plugins.workflows import collect_workflows, is_workflow_file, store_workflows

STEPS = {"purpose": "p", "use_when": "u", "steps": [{"id": "a", "by": "data-prep", "goal": "g"}]}
SCRIPT = "export const meta = {name: 'sweep', description: 'd'};\nreturn await agent('x');"


def _files(**files):
    return {k.replace("__", "/"): (v if isinstance(v, str) else json.dumps(v)).encode() for k, v in files.items()}


def test_every_form_a_workflow_is_written_in_reads() -> None:
    plans, _ = collect_workflows({
        "workflows/sweep.js": SCRIPT.encode(), "workflows/brief.json": json.dumps(STEPS).encode(),
        "workflows/deep/workflow.json": json.dumps(STEPS).encode(), "workflows/deep/notes.md": b"x", "workflows/README.md": b"x",
    })
    assert {p.name: p.skip_code for p in plans} == {"brief": None, "deep": None, "sweep": None}
    assert all("export const meta" in p.script for p in plans)
    assert not is_workflow_file("workflows/README.md") and not is_workflow_file("skills/workflows/a.js")


@pytest.mark.parametrize(("path", "content", "said"), [
    ("workflows/a.js", "return 1", "meta"),
    ("workflows/other.js", SCRIPT, "must equal the file's name"),
    ("workflows/a.json", "{", "Expecting"),
    ("workflows/a.json", json.dumps({**STEPS, "steps": []}), "non-empty"),
    ("workflows/a.json", json.dumps({**STEPS, "permissions": ["research.produce"]}), "only for the workflows shipped"),
    ("workflows/research-memo.json", json.dumps(STEPS), "protected"),
])
def test_a_bad_one_is_dropped_with_its_reason(path, content, said) -> None:
    [plan], _ = collect_workflows({path: content.encode()})
    assert plan.skip_code == "invalid_workflow" and said in plan.skip_reason


@pytest.mark.asyncio
async def test_install_and_update_make_the_package_the_whole_truth(plugin_workflow_rows) -> None:
    async def land(plugin: str, files: dict) -> dict[str, str]:
        report = InstallReport()
        await store_workflows("u1", plugin, collect_workflows(files)[0], report)
        return {c.name: c.status for c in report.components}

    both = {"workflows/sweep.js": SCRIPT.encode(), "workflows/brief.json": json.dumps(STEPS).encode()}
    assert await land("p1", both) == {"brief": "created", "sweep": "created"}
    assert await land("p2", {"workflows/sweep.js": SCRIPT.encode()}) == {"sweep": "exists"}
    assert await land("p1", {"workflows/brief.json": json.dumps(STEPS).encode()}) == {"brief": "updated", "sweep": "deleted"}
    assert await land("p2", {"workflows/sweep.js": SCRIPT.encode()}) == {"sweep": "created"}
