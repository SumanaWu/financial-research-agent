"""Which delivered researches a conversation may read, and what it is told of them.

A research thread's files are sealed; other threads of the same workspace can
ask about one or write from it (``research-question``, ``research-memo`` and
any workflow with ``evidence.read``) by naming its thread id. The server, not
the model, decides whether that id is the user's, in this workspace, and
delivered.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from fastapi import HTTPException

logger = logging.getLogger(__name__)

#: Top-level thread metadata key: how the research's last check came out.
DELIVERY_KEY = "company_research_delivery"
_NOT_DELIVERED = ("invalid", "blocked", "failed", "pending", "running")
MAX_LISTED = 20
CHECK_TIMEOUT_S = 6.0


def is_delivered(result: Any) -> bool:
    """Whether ``research_result`` found a sealed research a reader may use."""
    return isinstance(result, dict) and bool(result.get("files")) and result.get("state") not in _NOT_DELIVERED


async def note_delivery(thread_id: str, metadata: dict[str, Any], result: Any) -> None:
    """Remember a finished research's state on its thread, for listings that
    must not read files. Best effort."""
    from src.server.database.conversation.threads_write import set_thread_metadata_key

    if not isinstance(result, dict) or result.get("state") in ("pending", "running", None):
        return
    note = {"delivered": is_delivered(result), "state": result.get("state"), "company": result.get("company")}
    if metadata.get(DELIVERY_KEY) == note:
        return
    try:
        await set_thread_metadata_key(str(thread_id), DELIVERY_KEY, note)
    except Exception:  # noqa: BLE001 - a listing without the state still lists it
        logger.warning("could not note the delivery of research %s", thread_id, exc_info=True)


async def open_research(thread_id: str, *, user_id: str, workspace_id: str) -> dict[str, Any]:
    """The scope of a delivered research another thread asks to read.

    Raises ``ValueError`` in words for the model. The SEC identity is not in
    it: reading a delivered research calls nobody.
    """
    from src.server.database.conversation.threads_read import (
        get_thread_auth_meta,
        get_thread_by_id,
    )
    from src.server.services.company_research import research_result

    missing = f"'{str(thread_id)[:80]}' is not a company research delivered in this workspace; the ids are in the <researches> list"
    try:
        if str(UUID(str(thread_id))) != str(thread_id):
            raise ValueError
    except ValueError:
        raise ValueError(missing) from None
    owner = await get_thread_auth_meta(thread_id)
    if not owner or owner["user_id"] != user_id or str(owner["workspace_id"]) != str(workspace_id):
        raise ValueError(missing)
    metadata = ((await get_thread_by_id(thread_id)) or {}).get("metadata") or {}
    if not metadata.get("company_research"):
        raise ValueError(missing)
    try:
        result = await research_result(thread_id, user_id)
    except HTTPException as error:
        raise ValueError(f"that research cannot be read: {error.detail}") from error
    await note_delivery(thread_id, metadata, result)
    if not is_delivered(result):
        raise ValueError(f"that research has not been delivered (state: {result.get('state')})")
    return {"spec": metadata["company_research"], "version": int(metadata.get("company_research_version") or 1), "read_only": True}


async def research_is_open(thread_id: str, user_id: str, metadata: dict[str, Any], *, resuming: bool = False) -> bool:
    """Whether a research thread is past its delivery, so its turn may use the
    tools every thread has. Unknown is closed: production is the strict case."""
    from src.server.services.research_seal import SEAL_KEY

    if resuming:
        return False
    known = bool((metadata.get(DELIVERY_KEY) or {}).get("delivered"))
    from src.server.services.company_research import research_result

    try:
        result = await asyncio.wait_for(research_result(thread_id, user_id), CHECK_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - files out of reach: what the last check said
        logger.info("research state unread; using the last one", exc_info=True)
        return known
    if is_delivered(result):
        await note_delivery(thread_id, metadata, result)
        return True
    # Changed since it was sealed: open, so the turn's own check puts it back.
    return known and result.get("state") == "invalid" and bool(metadata.get(SEAL_KEY))


async def workspace_researches(workspace_id: str, *, except_thread: str | None = None) -> str:
    """The workspace's researches as the ``<researches>`` block lists them.

    From the thread rows alone, so it costs a turn one query. One whose files
    nobody checked since this list exists says so; naming it checks it.
    """
    from src.server.database.conversation.threads_read import get_workspace_researches

    lines = []
    for row in await get_workspace_researches(workspace_id, limit=MAX_LISTED):
        thread_id, metadata = str(row["conversation_thread_id"]), row.get("metadata") or {}
        spec, note = metadata.get("company_research") or {}, metadata.get(DELIVERY_KEY)
        if thread_id == except_thread or (note and not note.get("delivered")):
            continue
        # A company name is SEC's, a title may be the user's: one line, no tags.
        name = " ".join(str((note or {}).get("company") or row.get("title") or spec.get("cik")).split())
        name = name.replace("<", "‹").replace(">", "›")[:120]
        lines.append(
            f"- {thread_id}: {name}, cutoff {spec.get('as_of')}, version {metadata.get('company_research_version') or 1}, "
            f"folder research/{thread_id}/" + ("" if note else " (delivery not checked yet)")
        )
    return "\n".join(lines)
