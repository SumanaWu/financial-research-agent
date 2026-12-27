"""How much one subagent may spend on its task: three sizes.

A subagent's only bound used to be the turn's wall clock, six hours, so a
narrow question could take a hundred model calls. Each run now gets a size,
which is a clock and a number of model calls. At ``ASK_AT`` of the calls it is
told once to wrap up; past the last one its tools are refused and it answers
with what it has. A task that ends short says what is left, and the main agent
may resume it, which is a new run with a new budget.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.config import get_config
from langgraph.types import Command

from ptc_agent.agent.limits import REFUSAL_KEY
from ptc_agent.agent.transcript.classify import TASK_BUDGET_SOURCE

#: Size -> (seconds, model calls). From 54 real open tasks: the median took 43
#: calls, three in four took 62 or fewer, the longest 137.
SIZES: dict[str, tuple[float, int]] = {
    "small": (600.0, 20),
    "standard": (1800.0, 60),
    "large": (3600.0, 120),
}
DEFAULT_SIZE = "standard"
#: A teammate's question is one lookup, not a task.
HELP_CALLS = 30
ASK_AT = 0.7
CALL_LIMIT_KEY = "task_call_limit"
CALLS_REFUSAL_TAG = "time_up"

_REFUSAL = (
    "Not run: this task has used all its model calls. Give your final answer now with what you have, in the form "
    "your task asks for, and say plainly what is left undone."
)


def size_of(name: Any) -> tuple[float, int]:
    """The limits of a size; raises ``ValueError`` for one that does not exist."""
    if name is None:
        return SIZES[DEFAULT_SIZE]
    if name not in SIZES:
        raise ValueError(f"size must be one of {', '.join(SIZES)}")
    return SIZES[name]


class TaskBudgetMiddleware(AgentMiddleware):
    """Counts a run's model calls against its ``CALL_LIMIT_KEY``.

    One instance serves every run of its role in this process, and a run lives
    and ends in one process, so the counts are kept here by the run's own
    deadline, which no other run shares."""

    def __init__(self) -> None:
        super().__init__()
        self._used: OrderedDict[tuple[str, float], int] = OrderedDict()

    @staticmethod
    def _run() -> tuple[tuple[str, float], int] | None:
        from ptc_agent.agent.middleware.runtime_context.turn import TURN_DEADLINE_KEY

        try:
            configurable = get_config().get("configurable") or {}
        except RuntimeError:
            return None
        limit = configurable.get(CALL_LIMIT_KEY)
        if not isinstance(limit, int) or limit <= 0:
            return None
        return (str(configurable.get("checkpoint_ns") or ""), float(configurable.get(TURN_DEADLINE_KEY) or 0)), limit

    async def abefore_model(self, state: Any, runtime: Any = None) -> dict[str, Any] | None:
        run = self._run()
        if run is None:
            return None
        key, limit = run
        used = self._used[key] = self._used.pop(key, 0) + 1
        while len(self._used) > 256:
            self._used.popitem(last=False)
        # This call is the one that is told, so the count before it is what is spent.
        if used - 1 != math.floor(limit * ASK_AT):
            return None
        return {"messages": [HumanMessage(
            content=(
                f"<task-budget>\nThis task has used {used - 1} of its {limit} model calls. Finish what the result needs, "
                "drop what it does not, save the files you owe, and give your final answer before they run out. "
                "Put several steps into one script. Say what is left undone.\n</task-budget>"
            ),
            additional_kwargs={"lc_source": TASK_BUDGET_SOURCE},
        )]}

    async def awrap_tool_call(
        self, request: Any, handler: Callable[[Any], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        run = self._run()
        if run is None or self._used.get(run[0], 0) < run[1]:
            return await handler(request)
        return ToolMessage(
            content=_REFUSAL, tool_call_id=request.tool_call.get("id"), name=request.tool_call.get("name", ""),
            status="error", additional_kwargs={REFUSAL_KEY: CALLS_REFUSAL_TAG},
        )
