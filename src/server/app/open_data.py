"""``POST /api/v1/open-data/{call}``: public market, company and macro data.

Asked by the MCP servers inside a computer with its own token (scope
``data:read``), and by a signed-in user's page. What each call takes and gives
is in ``services/open_data``."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body

from src.server.dependencies.principal import DataReadUserId
from src.server.services import open_data

router = APIRouter(prefix="/api/v1/open-data", tags=["Open data"])


@router.post("/{call}")
async def read(call: str, user_id: DataReadUserId, args: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return await open_data.call(call, args, user_id)
