"""Start a research thread's workflow before the model gets a turn.

A company-research thread has exactly one way to begin: run the
company-research workflow. Left to the model, the first turn sometimes
fetched data, probed files or edited scripts before (or instead of) starting
it. This middleware answers that first model call itself with the
``RunWorkflow`` call, so the workflow starts at once through the ordinary
tool path (same admission, ledger, card and report-back) and the model only
speaks once the run is under way.

It fires on the thread's first turn, on a turn the user asked to resume
a failed run (``research_scope["resume"]``), and on a turn the user asked for
an investment memo from the result card (``research_scope["memo"]``, the
format), at most once per user message.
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
# How the server names the research runs it launches, so a restart can tell a
# stopped company-research run from a follow-up or memo on the same thread.
LAUNCH_DESCRIPTION = "Company research"
RESUME_DESCRIPTION = "Resume company research from where it failed"
AUTO_RESUME_DESCRIPTION = "后端重启后已自动继续：从中断处恢复公司研究"
RESEARCH_DESCRIPTIONS = (LAUNCH_DESCRIPTION, RESUME_DESCRIPTION, AUTO_RESUME_DESCRIPTION, "SEC point-in-time company research")




def is_research_run(description: str | None) -> bool:
    """Whether a workflow run with this description is the company research
    itself (not a follow-up answer or a memo)."""
    return any(str(description or "").startswith(prefix) for prefix in RESEARCH_DESCRIPTIONS)


_CALL_PREFIX = "call_research_launch_"
_STARTED = "Workflow run started"
_RUNNING_ZH = "研究已在后台运行，完成后我会在这里汇报结果。"
_RUNNING_EN = "The research is running in the background; I will report here when it finishes."


def _is_user_message(message: Any) -> bool:
    """A message the user wrote: rows middleware injects carry an ``lc_source``."""
    return (
        isinstance(message, HumanMessage)
        and not is_runtime_update_message(message)
        and not (message.additional_kwargs or {}).get("lc_source")
    )


_ASKED_ZH = "已在后台运行，完成后我会在这里汇报。"
_ASKED_EN = "It is running in the background; I will report here when it is done."


def memo_request(memo_format: str | None) -> dict[str, Any] | None:
    """The result card's memo menu, as a request to start its workflow."""
    if memo_format not in ("docx", "pdf"):
        return None
    return {"name": "research-memo", "params": {"format": memo_format}, "description": f"Investment memo ({memo_format})"}


def _request_args(request: dict[str, Any]) -> dict[str, Any]:
    args = {"workflow": request.get("name"), "params": request.get("params"), "description": request.get("description"),
            "resume_from": request.get("resume_from"), "answers": request.get("answers")}
    return {k: v for k, v in args.items() if v}


def launch_call(messages: list[Any], *, resume: bool, request: dict[str, Any] | None = None, auto: bool = False, research: bool = True) -> dict[str, Any] | None:
    """The ``RunWorkflow`` call to answer with, or None to let the model speak."""
    last_user = max((i for i, m in enumerate(messages) if _is_user_message(m)), default=None)
    if last_user is None:
        return None
    since = messages[last_user + 1 :]
    if any(isinstance(m, AIMessage) for m in since):
        # This message already got its launch (or the model's answer).
        return None
    if request:
        return {"name": "RunWorkflow", "args": _request_args(request), "id": f"{_CALL_PREFIX}{uuid.uuid4().hex[:12]}", "type": "tool_call"}
    if not research:
        return None
    first_turn = not any(isinstance(m, AIMessage) for m in messages[:last_user])
    if not (first_turn or resume):
        return None
    args: dict[str, Any] = {"workflow": WORKFLOW, "description": LAUNCH_DESCRIPTION}
    if resume:
        args["params"] = {"resume": True}
        args["description"] = AUTO_RESUME_DESCRIPTION if auto else RESUME_DESCRIPTION
    return {"name": "RunWorkflow", "args": args, "id": f"{_CALL_PREFIX}{uuid.uuid4().hex[:12]}", "type": "tool_call"}


def _text(content: Any) -> str:
    """A message's text, whether a string or a list of content blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b if isinstance(b, str) else str(b.get("text") or "") for b in content if isinstance(b, (str, dict))
        )
    return str(content or "")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def launched_reply(messages: list[Any], *, asked: bool = False) -> str | None:
    """The fixed line closing a turn whose launch started the run, else None.

    Only when the turn's model and tool messages since the user's message are
    the launch call and its started result: a refused or failed launch, or
    anything else the turn did, is left to the model. Rows the middleware
    writes between them (runtime context, tool changes) do not count.
    """
    last_user = max((i for i, m in enumerate(messages) if _is_user_message(m)), default=None)
    if last_user is None:
        return None
    since = [m for m in messages[last_user + 1 :] if isinstance(m, (AIMessage, ToolMessage))]
    if len(since) != 2:
        return None
    call, result = since
    if not (
        isinstance(call, AIMessage)
        and len(call.tool_calls or []) == 1
        and str(call.tool_calls[0].get("id") or "").startswith(_CALL_PREFIX)
        and isinstance(result, ToolMessage)
        and _text(result.content).startswith(_STARTED)
    ):
        return None
    chinese = _has_cjk(_text(messages[last_user].content))
    if asked:
        return _ASKED_ZH if chinese else _ASKED_EN
    return _RUNNING_ZH if chinese else _RUNNING_EN


class ResearchLaunchMiddleware(AgentMiddleware):
    """Answers a turn's opening model call with the launch the server owes: a
    research thread's own workflow, or the one the user asked for (``request``)."""

    def __init__(
        self,
        *,
        resume: bool = False,
        request: dict[str, Any] | None = None,
        delivery_message: str | None = None,
        auto: bool = False,
        research: bool = True,
    ) -> None:
        super().__init__()
        self.research = research
        self.delivery_message = delivery_message
        self.resume = resume
        self.auto = auto
        self.request = request

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        if self.delivery_message:
            return ModelResponse(result=[AIMessage(content=self.delivery_message)])
        messages = list(request.messages or [])
        call = launch_call(messages, resume=self.resume, request=self.request, auto=self.auto, research=self.research)
        if call is not None:
            return ModelResponse(result=[AIMessage(content="", tool_calls=[call])])
        reply = launched_reply(messages, asked=bool(self.request))
        if reply is not None:
            return ModelResponse(result=[AIMessage(content=reply)])
        return await handler(request)
