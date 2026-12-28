"""Tests for the run-workflow skill, its gated SaveWorkflow tool, and
RunWorkflow, which is in the main agent's tools from the first request.

Both are per-thread factory tools (created in agent.py), so a skill gates by
name via SkillDefinition.tool_names rather than a tool object."""

import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from langchain_core.messages import ToolMessage
from langgraph.types import Command

import ptc_agent.agent.middleware.skills.middleware as middleware_module
import ptc_agent.agent.middleware.skills.registry as registry
from ptc_agent.agent.middleware.skills.middleware import SkillsMiddleware
from ptc_agent.agent.middleware.skills.registry import (
    SKILL_REGISTRY,
    get_skill,
    get_skill_registry,
    list_skills,
    skills_outside_sandbox,
)

SKILL_NAME = "run-workflow"
TOOL_NAME = "SaveWorkflow"

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class _FakeRequest:
    """Minimal stand-in for ModelRequest as consumed by _filter_tools."""

    def __init__(self, tools, state, system_message=None):
        self.tools = tools
        self.state = state
        self.system_message = system_message

    def override(self, **kwargs):
        new = _FakeRequest(self.tools, self.state, self.system_message)
        for key, value in kwargs.items():
            setattr(new, key, value)
        return new


def _tool_names(request):
    return [t.name for t in request.tools]


def test_skill_registered_as_name_gated_skill():
    skill = SKILL_REGISTRY[SKILL_NAME]
    assert skill.name == SKILL_NAME
    assert skill.tool_names == (TOOL_NAME,)
    assert skill.skill_md_path == f"skills/{SKILL_NAME}/SKILL.md"
    assert not skill.hidden
    assert SKILL_NAME in get_skill_registry()
    assert SKILL_NAME not in skills_outside_sandbox()


def test_skill_md_frontmatter_matches_registry(shipped_skill_md):
    """SKILL.md exists and its frontmatter description stays in sync with the registry."""
    skill = SKILL_REGISTRY[SKILL_NAME]
    skill_md = shipped_skill_md(SKILL_NAME)

    match = _FRONTMATTER_RE.match(skill_md.read_text(encoding="utf-8"))
    assert match, f"no YAML frontmatter in {skill_md}"
    frontmatter = yaml.safe_load(match.group(1))
    assert frontmatter["name"] == SKILL_NAME
    assert frontmatter["description"] == skill.description


def test_tool_hidden_until_skill_loaded():
    middleware = SkillsMiddleware()
    assert SKILL_NAME in middleware._tool_to_skills[TOOL_NAME]

    run_workflow = SimpleNamespace(name=TOOL_NAME)
    plain = SimpleNamespace(name="execute_code")

    hidden = middleware._filter_tools(
        _FakeRequest(tools=[run_workflow, plain], state={})
    )
    assert _tool_names(hidden) == ["execute_code"]

    visible = middleware._filter_tools(
        _FakeRequest(
            tools=[run_workflow, plain],
            state={"loaded_skills": [SKILL_NAME]},
        )
    )
    assert _tool_names(visible) == [TOOL_NAME, "execute_code"]


def test_manifest_advertises_skill_and_gated_tool():
    middleware = SkillsMiddleware()
    manifest = middleware.build_manifest({})
    assert f"**{SKILL_NAME}**" in manifest
    assert f"(tools: {TOOL_NAME})" in manifest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "args", "loads"),
    [
        ("Read", {"file_path": f".agents/skills/{SKILL_NAME}/SKILL.md"}, [SKILL_NAME]),
        ("Read", {"file_path": f"/home/workspace/A b/.agents/skills/{SKILL_NAME}/SKILL.md"}, [SKILL_NAME]),
        ("Bash", {"command": f"cat agent.md; echo ---; cat .agents/skills/{SKILL_NAME}/SKILL.md | head -60"}, [SKILL_NAME]),
        ("Bash", {"command": f'sed -n 1,80p "/home/workspace/A b/.agents/skills/{SKILL_NAME}/SKILL.md"'}, [SKILL_NAME]),
        ("Bash", {"command": f"ls -la .agents/skills/{SKILL_NAME}/"}, []),
        ("Bash", {"command": "cat notes/SKILL.md"}, []),
        ("Write", {"file_path": f".agents/skills/{SKILL_NAME}/SKILL.md"}, []),
    ],
)
async def test_reading_the_skill_md_unlocks_its_tools(tool, args, loads):
    """However the file was read: an agent that printed it with ``cat`` follows
    its instructions and would find the tool they name missing."""
    middleware = SkillsMiddleware()

    async def handler(_):
        return ToolMessage(content="...", tool_call_id="c1")

    out = await middleware.awrap_tool_call(
        SimpleNamespace(tool_call={"name": tool, "args": args, "id": "c1"}, state={}), handler
    )
    assert (out.update["loaded_skills"] if isinstance(out, Command) else []) == loads
    said = (out.update["messages"][0] if isinstance(out, Command) else out).content
    assert (TOOL_NAME in said) == bool(loads)


@pytest.mark.asyncio
async def test_a_tool_already_there_is_not_announced_again():
    async def handler(_):
        return ToolMessage(content="...", tool_call_id="c1")

    out = await SkillsMiddleware().awrap_tool_call(SimpleNamespace(
        tool_call={"name": "Read", "args": {"file_path": f".agents/skills/{SKILL_NAME}/SKILL.md"}, "id": "c1"},
        state={"loaded_skills": [SKILL_NAME]},
    ), handler)
    assert out.update["messages"][0].content == "..."


def test_run_workflow_is_there_before_any_skill_is_read():
    """Shown only after a read, it was looked for and not found, and the
    workflow it runs was rebuilt by hand."""
    request = _FakeRequest([SimpleNamespace(name="RunWorkflow")], {})
    assert _tool_names(SkillsMiddleware()._filter_tools(request)) == ["RunWorkflow"]


def test_build_gate_drop_ungates_nothing():
    """agent.py pops the skill on a build that registers no RunWorkflow tool
    (the recursion gate) — no gate entry remains."""
    build_registry = {
        name: skill for name, skill in get_skill_registry().items() if TOOL_NAME not in skill.tool_names
    }
    middleware = SkillsMiddleware(skill_registry=build_registry)
    assert TOOL_NAME not in middleware._tool_to_skills
    manifest = middleware.build_manifest({})
    assert f"**{SKILL_NAME}**" not in manifest


def test_kill_switch_drops_the_skill_from_every_accessor(monkeypatch):
    """The deployment switch must reach sandbox sync too: leaving the skill in
    that set keeps uploading its SKILL.md, which the agent then reads."""
    monkeypatch.setattr(
        registry,
        "get_workflow_orchestration_config",
        lambda: SimpleNamespace(enabled=False),
    )

    assert get_skill(SKILL_NAME) is None
    assert SKILL_NAME not in get_skill_registry()
    assert SKILL_NAME in skills_outside_sandbox()
    assert SKILL_NAME not in {s["name"] for s in list_skills()}
    assert "pdf" in SKILL_REGISTRY
    assert "pdf" not in skills_outside_sandbox()


@pytest.mark.asyncio
async def test_gated_skill_is_not_rediscovered_from_the_sandbox(monkeypatch):
    """The sandbox still carries the SKILL.md of a skill this build gated off;
    filesystem discovery must not advertise it back as a user-installed skill."""

    async def _fake_discover(backend, source, known):
        return [{"name": SKILL_NAME, "description": "placeholder", "confirmed": True}]

    monkeypatch.setattr(middleware_module, "adiscover_skills", _fake_discover)

    build_registry = get_skill_registry()
    build_registry.pop(SKILL_NAME, None)
    middleware = SkillsMiddleware(
        skill_registry=build_registry,
        backend=MagicMock(),
        sources=[".agents/skills/"],
    )

    update = await middleware.abefore_agent({}, MagicMock(), config=None)
    assert update["discovered_skills"] == []
    assert f"**{SKILL_NAME}**" not in (middleware.build_manifest(update) or "")
