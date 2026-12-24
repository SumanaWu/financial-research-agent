"""Keep a delivered research unchanged while its thread collaborates freely.

On a turn of a research thread after delivery: a copy is made if there is none
yet, and the sealed files are checked against it before the first model call
and after the last. What changed is put back, and the turn says so.
"""

from __future__ import annotations

from typing import Any

import structlog
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

logger = structlog.get_logger(__name__)


class ResearchSealMiddleware(AgentMiddleware):
    def __init__(self, seal: Any, thread_id: str) -> None:
        super().__init__()
        self._seal = seal
        self._thread_id = thread_id

    async def _checked(self) -> dict[str, Any] | None:
        try:
            answer = await self._seal.check(self._thread_id)
            if answer is None:
                await self._seal.seal(self._thread_id)
            return answer
        except Exception:  # noqa: BLE001 - the delivery check still reports a change
            logger.warning("research seal check failed", thread_id=self._thread_id, exc_info=True)
            return None

    async def abefore_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        answer = await self._checked()
        return self._note(answer)

    async def aafter_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self._note(await self._checked())

    @staticmethod
    def _note(answer: dict[str, Any] | None) -> dict[str, Any] | None:
        changed = (answer or {}).get("changed") or []
        if not changed:
            return None
        outcome = "They were put back from the sealed copy." if answer.get("restored") else "They could not be put back; tell the user this delivery is no longer intact."
        return {"messages": [HumanMessage(
            content=f"<system-reminder>Sealed research files had been changed: {', '.join(changed[:10])}. {outcome} Save new work outside research/.</system-reminder>",
            additional_kwargs={"lc_source": "research_seal"},
        )]}
