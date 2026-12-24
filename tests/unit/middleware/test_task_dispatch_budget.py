"""A turn's new Task dispatches are capped; the agent is told to wrap up."""

from types import SimpleNamespace

import pytest

from ptc_agent.agent.middleware.background_subagent import task_actions


class Registry:
    def __init__(self, tasks):
        self.tasks = tasks
        self.current_run_id = "run-1"

    async def get_all_tasks(self):
        return self.tasks

    async def register(self, **kwargs):
        raise AssertionError("over budget: must not register")


def task(run_id, kind="research", call="c", owner=None):
    return SimpleNamespace(spawned_run_id=run_id, subagent_type=kind, tool_call_id=call, owner_task_id=owner)


@pytest.mark.asyncio
async def test_a_turn_over_budget_is_refused_and_told_to_wrap_up() -> None:
    tasks = [task("run-1", call=f"c{i}") for i in range(3)] + [task("run-0", call="old")]
    mw = SimpleNamespace(registry=Registry(tasks), max_dispatches_per_run=3)
    reply = await task_actions._handle_init(
        mw, None, None, subagent_type="research", description="d", prompt="p",
        tool_call_id="new", current_run_id="run-1",
    )
    assert reply.status == "error"
    assert "Wrap up" in reply.content


@pytest.mark.asyncio
async def test_a_workflows_own_steps_leave_the_agent_its_budget() -> None:
    """A team of 16 left the agent unable to send its report to a verifier."""
    tasks = [task("run-1", call=f"c{i}", owner="wf1") for i in range(16)]
    mw = SimpleNamespace(registry=Registry(tasks), max_dispatches_per_run=3)
    with pytest.raises(AssertionError, match="must not register"):
        await task_actions._handle_init(
            mw, None, None, subagent_type="verifier", description="d", prompt="p",
            tool_call_id="new", current_run_id="run-1",
        )


def test_the_default_budget_leaves_room_for_wide_fan_outs() -> None:
    assert task_actions.DEFAULT_MAX_DISPATCHES_PER_RUN >= 12
