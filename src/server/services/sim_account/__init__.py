"""A simulated US stock account the project keeps itself.

``book`` is the arithmetic, ``desk`` takes and fills orders at real prices,
``view`` is what a page or an agent reads, ``spend`` the daily limit on its own
scheduled runs and ``autopilot`` those runs. Its orders are ordinary rows of
the order ledger, so the orders page, the receipts and the approval work on
them unchanged.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


async def account_tools(user_id: str | None) -> tuple[Any, ...]:
    """The account's tools for a turn; () for a user who has not opened one,
    whose agent then never hears of it."""
    if not user_id:
        return ()
    from src.server.database.sim_account import of_user
    from src.server.services.sim_account.desk import auto_approves
    from src.tools.sim_account import sim_account_tools

    try:
        account = await of_user(user_id)
    except Exception:  # noqa: BLE001 - the turn runs without the account
        logger.warning("[SIM] could not read the account", exc_info=True)
        return ()
    return tuple(sim_account_tools(user_id, asks=not auto_approves(account))) if account else ()
