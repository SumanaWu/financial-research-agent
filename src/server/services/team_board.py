"""What a conversation's agents asked and told each other, for its reader.

The board (``background_subagent/board.py``) is the record; this shapes it and
takes the reader's own answers. The timeline is polled: a question is on
the board before anyone could answer it, so there is nothing a stream would
know earlier.
"""

from __future__ import annotations

from typing import Any

from ptc_agent.agent.middleware.background_subagent.board import Board
from ptc_agent.agent.middleware.background_subagent.team_mail import MAIN, USER

MAX_ITEMS = 60


def _party(task_id: str | None, roles: dict[str, str]) -> dict[str, Any] | None:
    if not task_id:
        return None
    if task_id in (MAIN, USER):
        return {"kind": task_id}
    if task_id in roles:
        return {"kind": "task", "task_id": task_id, "role": roles[task_id]}
    return {"kind": "role", "role": task_id}


def timeline(entries: list[dict[str, Any]], tasks: list[dict[str, Any]]) -> dict[str, Any]:
    """Questions with their answers, and findings that fell, oldest first."""
    roles = {t["task_id"]: t["subagent_type"] for t in tasks}
    running = {t["task_id"] for t in tasks if t.get("status") == "in_progress"}
    known = {e["id"]: e for e in entries}
    items: list[dict[str, Any]] = []
    for e in entries:
        if e["kind"] == "request" and e.get("askers"):
            asker = e["askers"][0]
            items.append({
                "id": e["id"], "kind": "question", "text": e["text"], "from": _party(asker, roles),
                "to": _party(e.get("helper") or e.get("to"), roles), "status": e.get("status"), "assume": e.get("assume"),
                "at": e.get("at"), "answer": e.get("answer"), "answered_at": e.get("answered_at"), "answered_by": e.get("answered_by"),
                "for_user": e.get("to") == USER, "asker_running": any(a in running for a in e["askers"]),
            })
        elif e["kind"] == "finding" and e.get("status") in ("rejected", "disputed"):
            by = known.get(e.get("settled_by") or "") if e["status"] == "rejected" else known.get((e.get("against") or [""])[-1])
            # A dispute is one item, told from the side that came later.
            if by is None or (e["status"] == "disputed" and int(e["id"][1:]) < int(by["id"][1:])):
                continue
            readers = [r for r in e.get("read_by") or [] if r in roles or r == MAIN]
            items.append({
                "id": e["id"], "kind": "correction" if e["status"] == "rejected" else "dispute", "text": e["text"],
                "other": {"id": by["id"], "text": by["text"], "sources": by.get("sources") or []}, "at": max(e.get("at") or 0, by.get("at") or 0),
                "told": [_party(r, roles) for r in readers],
            })
    items.sort(key=lambda i: i["at"] or 0)
    return {
        "items": items[-MAX_ITEMS:],
        "waiting_for_user": sum(i["kind"] == "question" and i["for_user"] and i["status"] == "open" for i in items),
    }


async def read_timeline(thread_id: str, user_id: str, store: Any) -> dict[str, Any]:
    from src.server.database.runs import subagent_runs as sr_db

    entries = await Board(thread_id=thread_id, user_id=user_id, store=store).entries()
    if not entries:
        return {"items": [], "waiting_for_user": 0}
    return timeline(entries, await sr_db.list_thread_tasks([thread_id]))


async def answer_question(thread_id: str, user_id: str, store: Any, entry_id: str, text: str) -> dict[str, Any] | None:
    """The user's answer to a question put to them (or to the main agent).

    ``delivered``: an agent at work reads it before its next step. ``late``:
    everyone who asked has ended, so the caller sends it as a message.
    ``already``: it was answered first by someone else. None: no such question."""
    from src.server.database.runs import lifecycle
    from src.server.database.runs import subagent_runs as sr_db

    board = Board(thread_id=thread_id, user_id=user_id, store=store)
    entry = next((e for e in await board.entries() if e["id"] == entry_id and e["kind"] == "request"), None)
    if entry is None or entry.get("to") not in (USER, MAIN):
        return None
    if entry.get("status") == "answered":
        return {"state": "already", "answer": entry.get("answer")}
    closed = await board.answer(entry_id, text, by=USER)
    if closed is None:
        return None
    if closed.get("answered_by") != USER or closed.get("answer") != _as_kept(text):
        return {"state": "already", "answer": closed.get("answer")}
    running = {r["task_id"] for r in await sr_db.list_open_runs_for_thread(thread_id)}
    at_work = running & set(entry.get("askers") or []) or await lifecycle.get_active_run(thread_id) is not None
    return {"state": "delivered" if at_work else "late", "question": entry["text"], "assume": entry.get("assume")}


def _as_kept(text: str) -> str:
    from ptc_agent.agent.middleware.background_subagent.board import _clean

    return _clean(text, 6000)
