"""``StartCompanyResearch``: an ordinary conversation starts a company research.

The research runs in a thread of its own in the same workspace, born with its
scope, exactly as one from the form or from the Chief of Staff; it reports back
to the conversation that asked. The user confirms the scope before it starts.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolCallId, tool
from langgraph.types import Command

from src.tools.secretary.dispatch import dispatch, error_command


async def _cik(company: str, user_id: str) -> tuple[str | None, str | None]:
    """``(cik, problem)`` for a ticker or a CIK."""
    text = str(company or "").strip().upper()
    if text.isascii() and text.isdigit() and len(text) <= 10:
        return text.zfill(10), None
    from src.server.database.conversation.threads_read import latest_research_identity
    from src.server.services.sec_client import tickers

    identity = await latest_research_identity(user_id)
    if not identity:
        return None, (
            "No SEC identity saved yet: the user has to start one research from the company "
            "research form first (it asks for the identity SEC requires). Tell the user."
        )
    try:
        rows = (await tickers(identity)).values()
    except Exception:  # noqa: BLE001 - the CIK still works
        return None, "SEC's ticker list could not be read. Pass the company's CIK instead."
    wanted = text.replace(".", "-")
    for row in rows:
        if str(row.get("ticker", "")).upper() == wanted:
            return str(row.get("cik_str", "")).zfill(10), None
    return None, f"'{company}' is not a ticker SEC lists. Only companies that file with SEC can be researched; pass the ticker or CIK."


@tool("StartCompanyResearch")
async def start_company_research(
    company: str,
    config: RunnableConfig,
    as_of: str | None = None,
    start: str | None = None,
    focus: str = "",
    peers: list[str] | None = None,
    tool_call_id: Annotated[str, InjectedToolCallId] = "",
) -> Command:
    """Start a full company research: SEC filings up to a cutoff, checked figures, valuation, peers, a sealed report and workbook.

    Use it when the user wants a whole-company, point-in-time research. Not for a
    single figure or question, and not when <researches> already lists one for the
    same company and cutoff. It runs in a thread of its own in this workspace
    after the user confirms, and reports back here; then use research-question or
    research-memo with its id. End your turn once it has started.

    When it reports back, read a state of "partial" as delivered: the word only
    says the evidence had gaps, which the report lists. It is a part delivery
    only when quality.pending names something.

    Args:
        company: The US-listed company's ticker, or its CIK.
        as_of: The cutoff date, YYYY-MM-DD; today when left out.
        start: Where the research period starts, YYYY-MM-DD, one to ten years before as_of.
        focus: What the user cares about most, in their words.
        peers: Tickers or CIKs to compare with, at most 4.
    """
    configurable = config.get("configurable", {})
    user_id = configurable.get("user_id")
    if not user_id or not configurable.get("workspace_id"):
        return error_command("a company research needs a signed-in user and a workspace", tool_call_id)
    ciks = []
    for name in [company, *(peers or [])]:
        cik, problem = await _cik(name, user_id)
        if problem:
            return error_command(problem, tool_call_id)
        ciks.append(cik)
    scope = {"cik": ciks[0], "as_of": as_of or date.today().isoformat(), "focus": focus, "peers": ciks[1:]}
    if start:
        scope["start"] = start
    question = f"请对 {company} 做一次公司研究，截止日 {scope['as_of']}。" + (f"重点：{focus}" if focus else "")
    return await dispatch(
        question, config, str(configurable["workspace_id"]), None, True, tool_call_id,
        company_research=scope, own_workspace=True,
    )
