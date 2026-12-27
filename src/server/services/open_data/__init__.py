"""Public data the server fetches for agents' code and for its own tools.

One place holds the keys and the SEC identity, the pacing each source asks
for, the cached copies every worker shares and the record of what is working.
The sandbox's MCP servers reach it through ``app/open_data.py`` with their
computer's own token, so no key ever enters a sandbox.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from src.server.services.open_data import alpaca, brief, checks, fred, sec
from src.server.services.open_data.source import SourceError

#: Call name -> (what serves it, the source named in the answer).
CALLS: dict[str, tuple[Callable[[dict[str, Any], str | None], Awaitable[dict[str, Any]]], str]] = {
    "sec_financials": (sec.financials, "sec"),
    "sec_segments": (sec.segments, "sec"),
    "sec_events": (sec.events, "sec"),
    "sec_filing_text": (sec.filing_text, "sec"),
    "sec_insiders": (sec.insiders, "sec"),
    "macro_series": (fred.series, "fred"),
    "macro_curve": (fred.curve, "fred"),
    "macro_calendar": (fred.calendar, "fred"),
    "quotes": (alpaca.quotes, "alpaca"),
    "verify_news": (checks.verify_news, "deepseek, alpaca, sec"),
    "event_study": (checks.event_study, "market data"),
    "decision_brief": (brief.decision_brief, "sec, market data"),
    "portfolio_risk": (checks.portfolio_risk, "market data"),
}


async def call(name: str, args: dict[str, Any], user_id: str | None) -> dict[str, Any]:
    """The envelope of ``AGENT_CONTRACT.md``: data, or a code and a reason."""
    if name not in CALLS:
        return {"error": "invalid_argument", "detail": f"there is no data call named {name}"}
    serve, source = CALLS[name]
    try:
        answer = await serve(args, user_id)
    except SourceError as error:
        return {"error": error.code, "detail": error.detail}
    return {**answer, "count": len(answer["data"]), "source": source}
