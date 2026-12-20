"""Start a research thread's workflow before the model gets a turn.

A company-research thread has exactly one way to begin: run the
company-research workflow. Left to the model, the first turn sometimes
fetched data, probed files or edited scripts before (or instead of) starting
it. This middleware answers that first model call itself with the
``RunWorkflow`` call, so the workflow starts at once through the ordinary
tool path (same admission, ledger, card and report-back) and the model only
speaks once the run is under way.

It fires on the thread's first turn, and on a turn the user asked to resume
a failed run (``research_scope["resume"]``), at most once per user message.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage

from ptc_agent.agent.middleware.runtime_context.durable import is_runtime_update_message

WORKFLOW = "company-research"
_CALL_PREFIX = "call_research_launch_"


def _is_user_message(message: Any) -> bool:
    return isinstance(message, HumanMessage) and not is_runtime_update_message(message)


def launch_call(messages: list[Any], *, resume: bool) -> dict[str, Any] | None:
    """The ``RunWorkflow`` call to answer with, or None to let the model speak."""
    last_user = max((i for i, m in enumerate(messages) if _is_user_message(m)), default=None)
    if last_user is None:
        return None
    since = messages[last_user + 1 :]
    if any(isinstance(m, AIMessage) for m in since):
        # This message already got its launch (or the model's answer).
        return None
    first_turn = not any(isinstance(m, AIMessage) for m in messages[:last_user])
    if not (first_turn or resume):
        return None
    args: dict[str, Any] = {"workflow": WORKFLOW}
    if resume:
        args["params"] = {"resume": True}
        args["description"] = "Resume company research from where it failed"
    return {"name": "RunWorkflow", "args": args, "id": f"{_CALL_PREFIX}{uuid.uuid4().hex[:12]}", "type": "tool_call"}


class ResearchLaunchMiddleware(AgentMiddleware):
    """Answers a research thread's opening model call with the workflow launch."""

    def __init__(self, *, resume: bool = False) -> None:
        super().__init__()
        self.resume = resume

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        call = launch_call(list(request.messages or []), resume=self.resume)
        if call is None:
            return await handler(request)
        return ModelResponse(result=[AIMessage(content="", tool_calls=[call])])
