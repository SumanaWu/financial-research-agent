"""Owner-scoped company research endpoints."""

from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from src.server.services.company_research import (
    decide_judgments,
    research_result,
    research_updates,
    research_versions,
    resolve_company,
)
from src.server.utils.api import CurrentUserId

router = APIRouter(prefix="/api/v1", tags=["Company research"])


class ResolveRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9.\-]+$")
    identity: str = Field(min_length=3, max_length=200)


@router.post("/company-research/resolve")
async def resolve(request: ResolveRequest, user_id: CurrentUserId):
    return await resolve_company(request)


@router.get("/threads/{thread_id}/company-research")
async def result(thread_id: UUID, user_id: CurrentUserId, fresh: bool = False):
    """The deep check; a finished run's clean check is reused until ``fresh`` (the card's recheck)."""
    return await research_result(str(thread_id), user_id, acquire=True, fresh=fresh)


@router.get("/threads/{thread_id}/company-research/updates")
async def updates(thread_id: UUID, user_id: CurrentUserId):
    """New SEC filings since this research's cutoff (earnings update check)."""
    return await research_updates(str(thread_id), user_id)


@router.get("/threads/{thread_id}/company-research/versions")
async def versions(thread_id: UUID, user_id: CurrentUserId):
    return await research_versions(str(thread_id), user_id)


@router.get("/threads/{thread_id}/company-research/judgments/timeline")
async def timeline(thread_id: UUID, user_id: CurrentUserId):
    """Every judgment of this company's research versions, from proposal through each review."""
    from src.server.services.company_research import judgment_timeline

    return await judgment_timeline(str(thread_id), user_id)


class JudgmentDecisions(BaseModel):
    decisions: dict[str, str | None] = Field(min_length=1, max_length=40)


@router.post("/threads/{thread_id}/company-research/judgments")
async def judgments(thread_id: UUID, request: JudgmentDecisions, user_id: CurrentUserId):
    return await decide_judgments(str(thread_id), user_id, request.decisions)


@router.get("/company-research/alerts")
async def alerts(user_id: CurrentUserId):
    """Researches with a new 10-K / 10-Q the filing watch found and the user has not dismissed."""
    from src.server.services.filing_watch import user_alerts

    return {"alerts": await user_alerts(user_id)}


@router.post("/threads/{thread_id}/company-research/alerts/dismiss")
async def dismiss_alert(thread_id: UUID, user_id: CurrentUserId):
    from src.server.services.filing_watch import dismiss

    return {"dismissed": await dismiss(str(thread_id), user_id)}
