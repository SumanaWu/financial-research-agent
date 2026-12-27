"""``SimAccount`` and ``SimOrder``: the simulated stock account, for the main agent.

An order is a brokerage order to the rest of the system: the stamp below puts
it behind ``OrderGovernanceMiddleware``, which records it, asks the user when
the account says so, and lets it run once. The limits are checked by
``services/sim_account``; no argument here can change them.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, StructuredTool

from ptc_agent.agent.middleware.direct_mcp import METADATA_KEY
from ptc_agent.agent.middleware.order_governance import execution_token
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account import desk, view

VENDOR = "simulated"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _thread(config: RunnableConfig | None) -> str | None:
    return ((config or {}).get("configurable") or {}).get("thread_id")


def _for_agent(account: dict[str, Any]) -> dict[str, Any]:
    """The account without what only the page needs."""
    return {k: v for k, v in account.items() if k not in ("account_id", "settings", "spend", "realized", "fees", "decisions_due")} | {
        "order_limits": {k: account["settings"][k] for k in desk.LIMITS}, "asks_user_before_an_order": not account["settings"]["auto_approve"],
    }


def sim_account_tools(user_id: str, *, asks: bool) -> list[BaseTool]:
    """The tools for ``user_id``'s open account; ``asks`` puts each order to the user."""

    async def account(
        action: Literal["view", "due", "record", "review", "cancel"] = "view",
        symbol: str | None = None, decision: Literal["hold", "avoid"] | None = None,
        reason: str | None = None, objection: str | None = None, wrong_if: str | None = None, review_on: str | None = None,
        decision_id: str | None = None, verdict: Literal["right", "wrong", "unclear"] | None = None,
        because: Literal["judgment", "luck", "both"] | None = None, lesson: str | None = None, order_id: str | None = None,
        config: RunnableConfig = None,  # type: ignore[assignment]
    ) -> str:
        """The user's simulated stock account: real prices, no real money.

        Args:
            action: "view": value, holdings, open orders and how much room each limit
                leaves. "due": decisions whose review day has come, with what the stock
                and SPY did since. "record": a decision to hold or not to buy; one that
                trades is recorded by SimOrder. "review": the verdict on a due decision.
                "cancel": an open order.
            symbol, decision, reason, objection, wrong_if, review_on: For "record", as in SimOrder.
            decision_id, verdict, because, lesson: For "review". because: whether the
                outcome came from the judgment or from luck. lesson: what to repeat or change.
            order_id: For "cancel".
        """
        try:
            if action == "view":
                found = await view.snapshot(user_id)
                return _json(_for_agent(found)) if found else "Refused: there is no simulated account; the user opens one on the account page."
            if action == "due":
                return _json({"due": await view.due_reviews(user_id)})
            if action == "record":
                made = await view.decide(user_id, {
                    "symbol": symbol, "action": decision, "reason": reason, "objection": objection, "wrong_if": wrong_if, "review_on": review_on,
                }, thread_id=_thread(config))
                return _json({"recorded": made})
            if action == "review":
                await view.review(user_id, {"decision_id": decision_id, "verdict": verdict, "because": because, "lesson": lesson})
                return _json({"reviewed": decision_id})
            held = await desk.db.of_user(user_id)
            done = bool(held) and await desk.cancel(held, str(order_id or ""), "cancelled by the agent")
            return _json({"cancelled": order_id}) if done else "Refused: that order is not open."
        except (desk.Refused, SourceError) as error:
            return f"Refused: {error}"

    async def order(
        symbol: str, side: Literal["buy", "sell"], reason: str, objection: str, wrong_if: str, review_on: str,
        quantity: float | None = None, amount: float | None = None, limit_price: float | None = None,
        config: RunnableConfig = None,  # type: ignore[assignment]
    ) -> str:
        """Place one order in the simulated stock account. US stocks and ETFs, whole
        shares, regular session. It fills at the next real trade, or at the next open.

        Args:
            symbol: US ticker.
            quantity: Shares; or give amount.
            amount: US dollars to spend or raise, turned into whole shares.
            limit_price: Leave out for a market order. Either lasts one session.
            reason: Why now, in one to three sentences with the figures it rests on.
            objection: The strongest case against it.
            wrong_if: What would show the decision was wrong; something that can be observed.
            review_on: YYYY-MM-DD, when to judge it.

        Returns:
            "working" with when it fills, or every limit it breaks. The user sets the
            limits; size the order to them, or leave it.
        """
        attempt_id = execution_token.get()
        if attempt_id is None:
            return "Refused: this order has no approved execution."
        try:
            why = view.written({"reason": reason, "objection": objection, "wrong_if": wrong_if, "review_on": review_on})
            return _json(await desk.place(
                user_id, attempt_id, {"symbol": symbol, "side": side, "quantity": quantity, "amount": amount, "limit_price": limit_price, **why}, thread_id=_thread(config),
            ))
        except (desk.Refused, SourceError) as error:
            return f"Refused: {error}"

    placing = StructuredTool.from_function(coroutine=order, name="SimOrder", description=order.__doc__)
    placing.metadata = {METADATA_KEY: {
        "server": VENDOR, "vendor": VENDOR, "tool": "SimOrder", "approval": asks, "order": {"action": "place", "mode": "paper"},
    }}
    return [StructuredTool.from_function(coroutine=account, name="SimAccount", description=account.__doc__), placing]
