"""How much one subagent's task usually takes: three sizes.

A size is a clock, which ends the run, and a usual number of model calls,
which does not. Tasks that ran far past the usual were mostly looking for
something their sources do not say: one had its answer in twenty calls and
spent a hundred more on ten-year-old filings. So at the usual number, and at
every half of it after, the run is asked to take stock: what the result cannot
do without, what is settled as not found, what to drop. Nothing is refused: a
task that does need more calls takes them.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage
from langgraph.config import get_config

from ptc_agent.agent.transcript.classify import TASK_BUDGET_SOURCE

#: Size -> (seconds, model calls before taking stock). Of 54 real open tasks the
#: median took 43 calls. Told at 60, three tasks of a run all ended at 59 to 63:
#: what they lacked had long been settled, so they are asked sooner.
SIZES: dict[str, tuple[float, int]] = {
    "small": (600.0, 15),
    "standard": (1800.0, 40),
    "large": (3600.0, 80),
}
DEFAULT_SIZE = "standard"
#: A teammate's question is one lookup, not a task.
HELP_CALLS = 30
USUAL_CALLS_KEY = "task_usual_calls"
#: Names the run being counted. The graph's own ``checkpoint_ns`` cannot: inside
#: a step it carries that step's id, so a count kept by it never passes one.
RUN_KEY = "task_budget_run"

_TAKE_STOCK = """<task-budget>
This task has taken {used} model calls; one of its size usually takes about {usual}. More calls seldom make a better result, so take stock before the next one:
1. What can the result not do without that you still lack, and which source would state it? Get that, several steps in one script.
2. What did you look for in the source that would state it, and not find? That is the answer: record it as not disclosed. Older filings, other sites and indirect proof are not a substitute.
3. Drop everything else. Checks you have already made need no second one.
If nothing is left under 1, save the files you owe and give your final answer now.
</task-budget>"""


def size_of(name: Any) -> tuple[float, int]:
    """The clock and usual calls of a size; raises ``ValueError`` for one that does not exist."""
    if name is None:
        return SIZES[DEFAULT_SIZE]
    if name not in SIZES:
        raise ValueError(f"size must be one of {', '.join(SIZES)}")
    return SIZES[name]


class TaskBudgetMiddleware(AgentMiddleware):
    """Counts a run's model calls and has it take stock past its ``USUAL_CALLS_KEY``.

    One instance serves every run of its role in this process, and a run lives
    and ends in one process, so the counts are kept here by its ``RUN_KEY``."""

    def __init__(self) -> None:
        super().__init__()
        self._used: OrderedDict[str, int] = OrderedDict()

    @staticmethod
    def _run() -> tuple[str, int] | None:
        try:
            configurable = get_config().get("configurable") or {}
        except RuntimeError:
            return None
        run, usual = configurable.get(RUN_KEY), configurable.get(USUAL_CALLS_KEY)
        if not run or not isinstance(usual, int) or usual <= 0:
            return None
        return str(run), usual

    async def abefore_model(self, state: Any, runtime: Any = None) -> dict[str, Any] | None:
        run = self._run()
        if run is None:
            return None
        key, usual = run
        used = self._used.pop(key, 0)
        self._used[key] = used + 1
        while len(self._used) > 256:
            self._used.popitem(last=False)
        if used < usual or (used - usual) % max(1, usual // 2):
            return None
        return {"messages": [HumanMessage(
            content=_TAKE_STOCK.format(used=used, usual=usual), additional_kwargs={"lc_source": TASK_BUDGET_SOURCE},
        )]}
