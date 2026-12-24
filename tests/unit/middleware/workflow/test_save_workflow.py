"""Saving a workflow from a conversation (Phase 7 step 7)."""

from __future__ import annotations

import pytest
from langgraph.store.memory import InMemoryStore

from ptc_agent.agent.middleware.background_subagent.workflow.prebuilt import PrebuiltWorkflowRegistry
from ptc_agent.agent.middleware.background_subagent.workflow.registry import WorkflowCatalog, own_workflows_text
from ptc_agent.agent.middleware.background_subagent.workflow.save import create_save_workflow_tool

from .conftest import FakeBackend
from .test_open_workflows import PLAN, ROLES


def _tool(files=None):
    store = InMemoryStore()
    catalog = WorkflowCatalog(prebuilt=PrebuiltWorkflowRegistry(), store=store, user_id="u1")
    return create_save_workflow_tool(
        store=store, user_id="u1", catalog=catalog, roles=ROLES, backend=FakeBackend(files), short_thread_id="short-1",
    ), catalog


@pytest.mark.asyncio
async def test_a_plan_is_rehearsed_saved_and_known_on_the_next_turn() -> None:
    save, catalog = _tool()
    said = await save.ainvoke({"name": "compare-capex", "plan": {**PLAN, "use_when": "比较几家公司的资本开支"}})
    assert said.startswith("Saved workflow 'compare-capex'") and '"dispatches": 4' in said and "quality gate" not in said
    entries = await catalog.own_entries()
    assert "compare-capex (your saved workflow): 比较几家公司的资本开支 Params: tickers." in own_workflows_text(entries)
    assert "already has" in await save.ainvoke({"name": "compare-capex", "plan": PLAN})
    assert (await save.ainvoke({"name": "compare-capex", "plan": PLAN, "replace": True})).startswith("Replaced")


@pytest.mark.asyncio
@pytest.mark.parametrize(("args", "said"), [
    ({"name": "bad name", "plan": PLAN}, "letters"),
    ({"name": "x"}, "either plan"),
    ({"name": "research-memo", "plan": PLAN}, "protected"),
    ({"name": "x", "plan": {**PLAN, "steps": [{"id": "a", "by": "nobody", "goal": "g"}]}}, "unknown sub-agent"),
    ({"name": "x", "plan": {**PLAN, "permissions": ["research.produce"]}}, "only for the workflows shipped"),
    ({"name": "x", "plan": {**PLAN, "permissions": []}}, "output.write"),
    ({"name": "x", "script": "export const meta = {name: 'y', description: 'd'}; return 1"}, "must equal 'x'"),
    ({"name": "x", "script": "export const meta = {name: 'x', description: 'd'}; return nope.x"}, "rehearsal failed"),
    ({"name": "x", "from_run": "zz"}, "no workflow run"),
])
async def test_what_would_not_run_is_not_saved(args, said) -> None:
    save, catalog = _tool()
    answer = await save.ainvoke(args)
    assert answer.startswith("Error") and said in answer and await catalog.own_entries() == []


@pytest.mark.asyncio
async def test_a_run_of_this_conversation_can_be_kept_as_it_was() -> None:
    script = "export const meta = {name: 'kept', description: 'd', use_when: 'again'}; return await agent('x');"
    save, catalog = _tool({".agents/threads/short-1/workflows/abc123/workflow.js": script})
    assert "Saved" in await save.ainvoke({"name": "kept", "from_run": "Task-abc123"})
    assert (await catalog.resolve("kept")).script == script


@pytest.mark.asyncio
async def test_a_workflow_nobody_checks_is_saved_with_a_warning() -> None:
    save, _ = _tool()
    steps = [{"id": "data", "by": "data-prep", "goal": "g"}, {"id": "own", "by": "verifier", "goal": "核对", "needs": ["data"]}]
    said = await save.ainvoke({"name": "loose", "plan": {**PLAN, "name": "loose", "params": {}, "permissions": [], "steps": steps}})
    assert said.startswith("Saved") and "quality gate" in said
