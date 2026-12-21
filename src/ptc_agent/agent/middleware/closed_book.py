"""Closed-book dispatches: the model sees no tools and answers in one call.

The shipped research workflows build every piece of evidence a child needs
into its prompt (briefs, cited paragraphs, program checks). A child that could
still open files kept doing so: one revision of a bank's trends took 48 model
calls and 200 seconds. A dispatch marked closed (``opts.closed`` in the
workflow, the ``closed_book`` configurable key here) therefore reaches the
model with an empty tool list, whatever tools its role or another middleware
bound. With no tool to call, the agent loop ends after one model reply.

A closed-book request also leaves out the runtime rows a subagent's stack
writes into its history (the turn anchor with the minute the child started,
surface rules): the task states its own dates, and a row that differs for
every child sat ahead of the shared brief, so the provider's prefix cache
missed the brief on every dispatch.

Its reply is capped (``MAX_OUTPUT_TOKENS``). JSON output mode for a reply
with a schema is available (``JSON_OUTPUT``) but off; see there.

Sits inside every wrapper that binds tools and outside the row carrier, which
folds runtime rows into the request where they could no longer be told apart.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langgraph.config import get_config

logger = logging.getLogger(__name__)

CLOSED_BOOK_KEY = "closed_book"
# While this file exists, each closed-book request logs the shape of what it
# sends (role, length, hash and opening of every message): how to see where
# two requests that should share a cached prefix first differ.
TRACE_FLAG = "/tmp/closed_book_trace"
# The most a closed-book reply may spend, thinking included. The longest seen
# in the Phase 6 runs was about 33K tokens; a reply that runs away (a model
# streaming filler until the 384K model limit) ends here in seconds instead of
# flooding the server with chunks for minutes.
MAX_OUTPUT_TOKENS = 65_536
# JSON output mode for replies with a schema. Off: in the Phase 6 runs a
# Microsoft trends prompt hung three times for five minutes each with it on
# (no output, the whole backend stalled), which JSON mode's known habit of
# streaming blanks would explain. A malformed reply is sent once more instead.
JSON_OUTPUT = False


def closed_book_settings() -> dict[str, Any] | None:
    """The closed-book marker of the running dispatch, or None."""
    try:
        configurable = get_config().get("configurable") or {}
    except RuntimeError:  # outside a graph run
        return None
    marker = configurable.get(CLOSED_BOOK_KEY)
    return marker if isinstance(marker, dict) else ({} if marker is True else None)


def supports_json_object(model: Any) -> bool:
    """Whether ``response_format: json_object`` is safe for this model."""
    seen = 0
    while hasattr(model, "bound") and seen < 5:  # a RunnableBinding around the chat model
        model = model.bound
        seen += 1
    try:
        from langchain_openai.chat_models.base import BaseChatOpenAI
    except ImportError:  # pragma: no cover - the OpenAI integration is a core dependency
        return False
    if not isinstance(model, BaseChatOpenAI):
        return False
    name = str(getattr(model, "model_name", "") or getattr(model, "model", "")).lower()
    base = str(getattr(model, "openai_api_base", "") or getattr(model, "api_base", "") or "").lower()
    return "deepseek" in name or "deepseek" in base or "gpt" in name


def _trace(request: ModelRequest) -> None:
    def text(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(b if isinstance(b, str) else str(b.get("text") or "") for b in content if isinstance(b, (str, dict)))
        return str(content or "")

    parts = []
    system = getattr(request, "system_message", None)
    sys_text = text(getattr(system, "content", None)) if system is not None else str(getattr(request, "system_prompt", "") or "")
    parts.append(("system", sys_text))
    for message in request.messages or []:
        parts.append((getattr(message, "type", "?"), text(getattr(message, "content", ""))))
    logger.warning(
        "[CLOSED_BOOK_TRACE] %s",
        " | ".join(f"{role}:{len(body)}:{hashlib.sha256(body.encode()).hexdigest()[:10]}:{body[:60]!r}:...{body[-80:]!r}" for role, body in parts),
    )


def is_runtime_row(message: Any) -> bool:
    """A row the runtime context writes into history (turn anchor, changes)."""
    from ptc_agent.agent.middleware.runtime_context.durable import RUNTIME_UPDATE_SOURCE

    kwargs = getattr(message, "additional_kwargs", None) or {}
    return kwargs.get("lc_source") == RUNTIME_UPDATE_SOURCE


class ClosedBookMiddleware(AgentMiddleware):
    """Empty the tool list (and ask for JSON) for a closed-book dispatch."""

    def _narrow(self, request: ModelRequest) -> ModelRequest:
        marker = closed_book_settings()
        if marker is None:
            return request
        settings = dict(request.model_settings or {})
        if JSON_OUTPUT and marker.get("json") and "response_format" not in settings and supports_json_object(request.model):
            settings["response_format"] = {"type": "json_object"}
        current = settings.get("max_tokens")
        if not isinstance(current, int) or current > MAX_OUTPUT_TOKENS:
            settings["max_tokens"] = MAX_OUTPUT_TOKENS
        messages = [m for m in (request.messages or []) if not is_runtime_row(m)]
        changes: dict[str, Any] = {"tools": [], "model_settings": settings}
        if messages and len(messages) != len(request.messages or []):
            changes["messages"] = messages
        narrowed = request.override(**changes)
        if os.path.exists(TRACE_FLAG):
            _trace(narrowed)
        return narrowed

    def wrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]
    ) -> ModelResponse:
        return handler(self._narrow(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        return await handler(self._narrow(request))
