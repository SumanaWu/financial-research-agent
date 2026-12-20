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
Once the launch has started the run, the next model call is answered too,
with a fixed line saying the research runs in the background, and the turn
ends: left to the model, it slept and polled the run files until the run
finished, holding the turn open for the whole research. The run's report-back
wakes the thread when it is done.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ptc_agent.agent.middleware.runtime_context.durable import is_runtime_update_message

WORKFLOW = "company-research"
_CALL_PREFIX = "call_research_launch_"
_STARTED = "Workflow run started"
_RUNNING_ZH = "研究已在后台运行，完成后我会在这里汇报结果。"
_RUNNING_EN = "The research is running in the background; I will report here when it finishes."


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


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def launched_reply(messages: list[Any]) -> str | None:
    """The fixed line closing a turn whose launch started the run, else None.

    Only when everything since the user's message is the launch call and its
    started result: a refused or failed launch, or anything else the turn
    did, is left to the model.
    """
    last_user = max((i for i, m in enumerate(messages) if _is_user_message(m)), default=None)
    if last_user is None:
        return None
    since = messages[last_user + 1 :]
    if len(since) != 2:
        return None
    call, result = since
    if not (
        isinstance(call, AIMessage)
        and len(call.tool_calls or []) == 1
        and str(call.tool_calls[0].get("id") or "").startswith(_CALL_PREFIX)
        and isinstance(result, ToolMessage)
        and str(result.content).startswith(_STARTED)
    ):
        return None
    user_text = messages[last_user].content
    return _RUNNING_ZH if _has_cjk(str(user_text)) else _RUNNING_EN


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
        messages = list(request.messages or [])
        call = launch_call(messages, resume=self.resume)
        if call is not None:
            return ModelResponse(result=[AIMessage(content="", tool_calls=[call])])
        reply = launched_reply(messages)
        if reply is not None:
            return ModelResponse(result=[AIMessage(content=reply)])
        return await handler(request)
