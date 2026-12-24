"""Every workflow a turn can run, whatever its origin, as one kind of entry.

Four origins, one catalog, no restart for any of them:

- ``builtin``  ``workflows/<name>/`` in the repository, read again when a file changes
- ``plugin``   ``workflows/`` of an installed and enabled plugin
- ``saved``    the user's own (``.agents/workflows/<name>.js``)
- ``inline`` / ``file``  a script the agent hands over for one run (not listed here)

A saved workflow takes a shipped or plugin one's name over, except the name of
a protected one (what produces or delivers a sealed research): that is decided
by the shipped card, not by a list of names. Hosts ask the entry's card what a
workflow may do and where it runs; none compares names.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import structlog

from ptc_agent.agent.backends.workflows import (
    workflow_key,
    workflow_name_from_key,
    workflow_namespace,
    workflow_script_from_value,
)
from ptc_agent.agent.capabilities import CapabilityCard, card_from_data
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowScriptError,
    acompile_check,
)

logger = structlog.get_logger(__name__)

# The budget every other store reader on the agent side carries.
STORE_OP_TIMEOUT_S = 2.0
# Listing compiles what it has not seen; a catalog past this many rows shows
# the first ones and says so.
MAX_LISTED = 60


@dataclass(frozen=True)
class WorkflowEntry:
    name: str
    source: str
    script: str
    card: CapabilityCard


def params_problem(card: CapabilityCard | None, params: Any) -> str | None:
    """Why ``params`` do not fit the card, in plain words; None when they do."""
    schema = getattr(card, "params", None)
    if not schema or not schema.get("type"):
        return None
    from jsonschema import Draft202012Validator

    value = {} if params is None else params
    errors = sorted(Draft202012Validator(schema).iter_errors(value), key=lambda e: list(e.path))
    if not errors:
        return None
    first = errors[0]
    where = ".".join(str(p) for p in first.path) or "params"
    return f"参数不对（{where}：{first.message}）。它接受的参数是：{json.dumps(schema, ensure_ascii=False)}"


class WorkflowCatalog:
    """The workflows one user's turn can run."""

    def __init__(
        self,
        *,
        prebuilt: Any | None = None,
        store: Any | None = None,
        user_id: str | None = None,
        plugins: Callable[[], Awaitable[Mapping[str, str]]] | None = None,
    ) -> None:
        self.prebuilt = prebuilt
        self._store = store if user_id else None
        self._user_id = user_id
        self._plugins = plugins
        self._plugin_scripts: Mapping[str, str] | None = None

    def _card(self, name: str) -> CapabilityCard | None:
        lookup = getattr(self.prebuilt, "card", None)
        return lookup(name) if lookup is not None else None

    def shipped(self, name: str) -> WorkflowEntry | None:
        script = self.prebuilt.get(name) if self.prebuilt is not None else None
        if script is None:
            return None
        card = self._card(name) or CapabilityCard(name=name, kind="workflow", purpose=name, use_when=name)
        return WorkflowEntry(name, "builtin", script, card)

    async def plugin_scripts(self) -> Mapping[str, str]:
        if self._plugins is None:
            return {}
        if self._plugin_scripts is None:
            try:
                self._plugin_scripts = await self._plugins()
            except Exception:  # noqa: BLE001 - a plugin read costs its workflows, not the turn
                logger.warning("plugin workflows could not be read", exc_info=True)
                return {}
        return self._plugin_scripts

    async def resolve(self, name: str) -> WorkflowEntry | None:
        """The workflow ``name`` runs: a protected shipped one, else the
        user's, else a plugin's, else the shipped one.

        A failing, slow or unreadable store read propagates: swallowing it
        would run a different script under the user's name for theirs.
        """
        shipped = self.shipped(name)
        if shipped is not None and shipped.card.protected:
            return shipped
        if self._store is not None and self._user_id:
            item = await asyncio.wait_for(
                self._store.aget(workflow_namespace(self._user_id), workflow_key(name)), timeout=STORE_OP_TIMEOUT_S
            )
            if item is not None:
                return await self._declared(name, "saved", workflow_script_from_value(item.value))
        script = (await self.plugin_scripts()).get(name)
        if script is not None:
            return await self._declared(name, "plugin", script)
        return shipped

    @staticmethod
    async def _declared(name: str, source: str, script: str) -> WorkflowEntry:
        """A one-file workflow with the card its meta declares. One that does
        not compile keeps a plain card: running it reports the error."""
        try:
            meta = await acompile_check(script)
            card = card_from_data(name, meta.card, description=meta.description)
        except (WorkflowScriptError, ValueError) as error:
            card = CapabilityCard(name=name, kind="workflow", purpose=f"(invalid: {error})", use_when="")
        return WorkflowEntry(name, source, script, card)

    async def own_entries(self) -> list[WorkflowEntry]:
        """The user's and the plugins' workflows that can run, by name."""
        scripts: dict[str, tuple[str, str]] = {name: ("plugin", s) for name, s in (await self.plugin_scripts()).items()}
        if self._store is not None and self._user_id:
            items = await asyncio.wait_for(
                self._store.asearch(workflow_namespace(self._user_id), limit=MAX_LISTED), timeout=STORE_OP_TIMEOUT_S
            )
            for item in items:
                name = workflow_name_from_key(item.key)
                if name is None:
                    continue
                try:
                    scripts[name] = ("saved", workflow_script_from_value(item.value))
                except ValueError:
                    continue
        out = []
        for name, (source, script) in sorted(scripts.items())[:MAX_LISTED]:
            shipped = self.shipped(name)
            if shipped is not None and shipped.card.protected:
                continue
            entry = await self._declared(name, source, script)
            if entry.card.use_when:
                out.append(entry)
        return out

    async def cards(self) -> list[CapabilityCard]:
        """Every workflow's card, one per name, the one that would run."""
        shipped = {c.name: c for c in (self.prebuilt.cards() if self.prebuilt is not None else [])}
        try:
            own = {e.name: e.card for e in await self.own_entries()}
        except Exception:  # noqa: BLE001 - the shipped ones still are there
            logger.warning("saved workflows could not be listed", exc_info=True)
            own = {}
        return [card for _, card in sorted({**shipped, **own}.items())]


def own_workflows_text(entries: list[WorkflowEntry]) -> str:
    """The user's and plugins' workflows as the baseline shows them: name,
    when to use it and its params. The script itself is read when needed."""
    if not entries:
        return ""
    lines = []
    for entry in entries:
        card = entry.card
        params = sorted((card.params.get("properties") or {})) if card.params else []
        lines.append(
            f"- {entry.name} ({'your saved workflow' if entry.source == 'saved' else 'from a plugin'}): {card.use_when[:400]}"
            + (f" Params: {', '.join(params)}." if params else "")
        )
    return "\n".join(lines)
