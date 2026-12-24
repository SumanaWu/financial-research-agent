"""Things written in more than one place stay the same in every place.

The section list lives in the program (core.py), the workflow (TASKS), the
briefs and the report; the memo outline lives in memo.py and in its workflow;
each workflow's params live in its capability card, its script and the skill;
the agent types a workflow dispatches live in the subagent registry. A change
to one of them without the others fails here instead of in a live run.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.company_research import briefs, memo, report
from src.company_research.core import ANALYSIS_SECTIONS, OPTIONAL_SECTIONS

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / "workflows"
SKILL = ROOT / "plugins" / "finworkbench_research" / "skills" / "company-research" / "SKILL.md"
NAMES = sorted(p.name for p in WORKFLOWS.iterdir() if (p / "workflow.js").is_file())
# Sections the editor writes over the whole research, not one writer each.
EDITOR_SECTIONS = {"summary", "focus"}


def _script(name: str) -> str:
    return (WORKFLOWS / name / "workflow.js").read_text(encoding="utf-8")


def _tasks() -> dict[str, str]:
    """company-research's TASKS: section key -> its block of the script."""
    script = _script("company-research")
    body = script[script.index("const TASKS = {"): script.index("\n}\n", script.index("const TASKS = {"))]
    return dict(re.findall(r"^  (\w+): (\{.*\}),?$", body, re.MULTILINE))


def test_the_workflow_writes_every_section_the_program_knows():
    tasks = set(_tasks())
    assert tasks | EDITOR_SECTIONS == set(ANALYSIS_SECTIONS) | set(OPTIONAL_SECTIONS)
    assert set(ANALYSIS_SECTIONS) <= tasks


def test_every_section_has_a_brief_title_and_a_report_heading():
    tasks = set(_tasks())
    assert tasks | {"judgments"} <= set(briefs.TASK_TITLES)
    assert {key for key, _ in report.SECTION_TITLES} == tasks
    assert set(ANALYSIS_SECTIONS) | set(OPTIONAL_SECTIONS) <= set(report.SECTION_NAMES)


def test_the_editor_schema_carries_the_editor_sections():
    script = _script("company-research")
    edit = script[script.index("const EDIT"):]
    edit = edit[: edit.index("\n}\n")]
    for key in EDITOR_SECTIONS:
        assert re.search(rf"\b{key}: \{{", edit), key


def test_the_memo_outline_is_the_same_in_the_program_and_the_workflow():
    script = _script("research-memo")
    js = re.findall(r"\['(\w+)', '([^']+)', '([^']+)'\]", script[script.index("const SECTIONS"):])
    assert tuple(js) == memo.SECTIONS
    optional = re.search(r"const missing = .*?\[([^\]]*)\]\.includes", script)[1]
    assert set(re.findall(r"\w+", optional)) == set(memo.SECTION_KEYS) - set(memo.REQUIRED)
    parts = {key: tuple(re.findall(r"'(\w+)'", sections)) for key, sections in re.findall(r"\{ key: '(\w+)', name: '[^']+', sections: \[([^\]]+)\]", script)}
    assert parts == memo.PARTS


@pytest.mark.parametrize("name", NAMES)
def test_a_workflows_card_script_and_skill_name_the_same_params(name):
    card = json.loads((WORKFLOWS / name / "capability.json").read_text(encoding="utf-8"))
    for field in ("purpose", "use_when", "avoid_when", "returns", "side_effects"):
        assert card.get(field), f"{name}: capability.json has no {field}"
    params = set((card.get("params") or {}).get("properties") or {})
    script = _script(name)
    assert re.search(rf"name: '{re.escape(name)}'", script), f"{name}: meta.name differs from its folder"
    # `research` names another thread's delivered research; the host reads it.
    assert set(re.findall(r"\bargs\.(\w+)", script)) == params - {"research"}
    # The open ones are taught with RunWorkflow itself, a research's own with it.
    guide = ROOT / "plugins/finworkbench_service/skills/run-workflow/SKILL.md"
    skill = SKILL.read_text(encoding="utf-8") + guide.read_text(encoding="utf-8")
    assert name in skill, f"the skill never names {name}"
    for param in params:
        assert f'"{param}"' in skill, f"the skill never names {name}'s param {param}"


@pytest.mark.parametrize("name", NAMES)
def test_every_agent_type_a_workflow_dispatches_is_registered(name):
    from ptc_agent.agent.capabilities import SUBAGENT_CARDS
    from ptc_agent.agent.subagents.builtins import BUILTIN_SUBAGENTS

    script = _script(name)
    used = set(re.findall(r"(?:agentType: |roleOf\()'([\w-]+)'", script))
    # Every stand-in a workflow names must be a real role too.
    library = (WORKFLOWS / "_lib" / "gate.js").read_text(encoding="utf-8")
    roles = library[library.index("const roles = {"): library.index("\n  }\n", library.index("const roles = {"))]
    used |= set(re.findall(r"'([\w-]+)'", re.sub(r"//.*", "", roles)))
    assert used, name
    assert used <= set(BUILTIN_SUBAGENTS), used - set(BUILTIN_SUBAGENTS)
    assert used <= set(SUBAGENT_CARDS), used - set(SUBAGENT_CARDS)


@pytest.mark.parametrize("name", NAMES)
def test_every_dispatch_carries_a_task_note(name):
    """Goal, deliverable and acceptance on every task the workflow writes."""
    script = _script(name)
    library = (WORKFLOWS / "_lib" / "gate.js").read_text(encoding="utf-8")
    # Steps run through plan.run get their note from the library.
    assert "gate.taskNote({" in script or "plan.run(" in script, f"{name}: no task note"
    assert "gate.taskNote({" in (WORKFLOWS / "_lib" / "plan.js").read_text(encoding="utf-8")
    note = library[library.index("const taskNote"): library.index("// --- shapes")]
    for field in ("目标", "输入", "范围", "交付", "验收"):
        assert f"- {field}：" in note


@pytest.mark.parametrize("name", NAMES)
def test_no_script_copies_the_shared_library(name):
    """The check, receipt and revision code has one home (Phase 7, F6)."""
    script = _script(name)
    for helper in ("receiptOf", "applyFixes", "withFixes", "mergeFixes", "roleOf", "twice", "remarkOnly"):
        assert not re.search(rf"^const {helper} = |^function {helper}\b", script, re.M), f"{name} defines its own {helper}"
