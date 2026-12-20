"""Closed-book dispatches: the model sees no tools and answers in one call.

The shipped research workflows build every piece of evidence a child needs
into its prompt (briefs, cited paragraphs, program checks). A child that could
still open files kept doing so: one revision of a bank's trends took 48 model
calls and 200 seconds. A dispatch marked closed (``opts.closed`` in the
workflow, the ``closed_book`` configurable key here) therefore reaches the
model with an empty tool list, whatever tools its role or another middleware
bound. With no tool to call, the agent loop ends after one model reply.

When the dispatch also asks for a JSON reply (a schema) and the model speaks
the OpenAI wire format with JSON output (DeepSeek, OpenAI), the request asks
for ``response_format: json_object``, so a reply is always parseable JSON and
a malformed one no longer costs another dispatch.

Sits innermost in the subagent stack, so no wrapper inside it adds a tool back.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langgraph.config import get_config

CLOSED_BOOK_KEY = "closed_book"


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


class ClosedBookMiddleware(AgentMiddleware):
    """Empty the tool list (and ask for JSON) for a closed-book dispatch."""

    def _narrow(self, request: ModelRequest) -> ModelRequest:
        marker = closed_book_settings()
        if marker is None:
            return request
        settings = dict(request.model_settings or {})
        if marker.get("json") and "response_format" not in settings and supports_json_object(request.model):
            settings["response_format"] = {"type": "json_object"}
        return request.override(tools=[], model_settings=settings)

    def wrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]
    ) -> ModelResponse:
        return handler(self._narrow(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        return await handler(self._narrow(request))
