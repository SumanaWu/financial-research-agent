"""File tools that read a delivered research but never write into one.

``research/<id>/`` belongs to the research program: it writes there itself,
over the backend this one wraps. An agent's Write and Edit are refused, in any
thread, so new work lands beside a sealed research and not in it.
"""

from __future__ import annotations

import re
from typing import Any

from ptc_agent.agent.backends.langgraph_store import ReadOnlyStoreError

SEALED_ERROR = (
    "research/<id>/ holds a sealed company research and is read-only. "
    "Save new work in a folder of its own, and say in it which research and cutoff it builds on."
)
_SEALED = re.compile(r"(?:^|/)research/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}(?:/|$)", re.I)


class SealedResearchView:
    """A filesystem backend whose writes under ``research/<uuid>/`` are refused."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        inner = self.__dict__.get("_inner")
        if inner is None:
            raise AttributeError(name)
        return getattr(inner, name)

    def _sealed(self, path: str) -> bool:
        if _SEALED.search(path):
            return True
        try:
            return bool(_SEALED.search(self._inner.normalize_path(path)))
        except Exception:  # noqa: BLE001 - the inner backend refuses the path itself
            return False

    async def awrite_text(self, file_path: str, content: str) -> Any:
        if self._sealed(file_path):
            raise ReadOnlyStoreError(SEALED_ERROR)
        return await self._inner.awrite_text(file_path, content)

    async def aedit_text(self, file_path: str, *args: Any, **kwargs: Any) -> Any:
        if self._sealed(file_path):
            raise ReadOnlyStoreError(SEALED_ERROR)
        return await self._inner.aedit_text(file_path, *args, **kwargs)
