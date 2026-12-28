"""Who asks SEC: the user, by the name and email they saved with a research.

SEC asks automated callers for a real contact and may shut out an address that
gives a made-up one, which would stop every research. So nothing here invents
one: without a saved identity a request says plainly what it is, which SEC's
search and data hosts answer and its filing archive does not.
"""

from __future__ import annotations

import os

NO_IDENTITY = "FinWorkbench/1.0 (personal research client)"
IDENTITY_NEEDED = (
    "SEC's filing archive answers only a caller who gives a name and email. The user saves them once with a company "
    "research. Say so; do not make one up or fetch the archive another way."
)


async def saved_identity(user_id: str | None) -> str | None:
    if not user_id:
        return None
    from src.server.database.conversation.threads_read import latest_research_identity

    return await latest_research_identity(user_id)


def use_in_edgartools(identity: str) -> None:
    """Edgartools keeps one identity per process, and drops its connections when told one."""
    if os.environ.get("EDGAR_IDENTITY") != identity:
        from edgar import set_identity

        set_identity(identity)
