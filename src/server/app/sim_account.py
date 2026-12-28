"""``/api/v1/sim-account``: the simulated stock account's page.

Only the signed-in user opens, changes or closes it: an agent reaches the
account through its two tools, and neither can touch these settings.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from src.server.database import sim_account as db
from src.server.services.open_data.source import SourceError
from src.server.services.sim_account import autopilot, desk, spend, view
from src.server.utils.api import CurrentUserId, handle_api_exceptions

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/sim-account", tags=["Simulated account"])


class OpenAccount(BaseModel):
    cash: float | None = Field(default=None, ge=1_000, le=100_000_000)


class Settings(BaseModel):
    """What the owner sets. Every field is optional; the rest stay."""

    model_config = ConfigDict(extra="forbid")

    max_position: float | None = Field(default=None, gt=0, le=1)
    max_sector: float | None = Field(default=None, gt=0, le=1)
    min_cash: float | None = Field(default=None, ge=0, lt=1)
    max_orders_a_day: int | None = Field(default=None, ge=1, le=50)
    max_drawdown: float | None = Field(default=None, gt=0, le=1)
    daily_cny: float | None = Field(default=None, ge=0, le=1000)
    auto_approve: bool | None = None
    auto_run: bool | None = None


async def _account(user_id: str) -> dict[str, Any]:
    account = await db.of_user(user_id)
    if account is None:
        raise HTTPException(status_code=404, detail="There is no simulated account")
    return account


@router.get("")
@handle_api_exceptions("read the simulated account", logger)
async def read(user_id: CurrentUserId) -> dict[str, Any]:
    return {"account": await view.snapshot(user_id), "available": desk.alpaca.configured()}


@router.get("/status")
@handle_api_exceptions("read whether there is a simulated account", logger)
async def status(user_id: CurrentUserId) -> dict[str, Any]:
    """For the navigation: no price is asked for."""
    return {"open": await db.of_user(user_id) is not None, "available": desk.alpaca.configured()}


@router.post("", status_code=201)
@handle_api_exceptions("open the simulated account", logger)
async def open_account(body: OpenAccount, user_id: CurrentUserId) -> dict[str, Any]:
    try:
        await desk.open_account(user_id, body.cash)
    except desk.Refused as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except SourceError as error:
        raise HTTPException(status_code=503, detail=error.detail) from None
    return {"account": await view.snapshot(user_id), "available": True}


@router.patch("")
@handle_api_exceptions("change the simulated account", logger)
async def change(body: Settings, user_id: CurrentUserId) -> dict[str, Any]:
    account = await _account(user_id)
    given = body.model_dump(exclude_none=True)
    auto_run = given.pop("auto_run", None)
    if given:
        await db.change(str(account["account_id"]), settings=given)
    if auto_run is True:
        await autopilot.turn_on(user_id, account)
    elif auto_run is False:
        await autopilot.turn_off(account)
    return {"account": await view.snapshot(user_id), "available": True}


@router.delete("", status_code=204)
@handle_api_exceptions("close the simulated account", logger)
async def close(user_id: CurrentUserId) -> None:
    """Ends the account and keeps its record; another can then be opened."""
    account = await _account(user_id)
    for order in await db.open_orders(str(account["account_id"])):
        await db.end_order(str(order["attempt_id"]), "cancelled", why="the account was closed")
    await autopilot.turn_off(account)
    await db.close(str(account["account_id"]))


@router.get("/curve")
@handle_api_exceptions("read the simulated account's curve", logger)
async def curve(user_id: CurrentUserId) -> dict[str, Any]:
    return await view.curve(user_id)


@router.get("/orders")
@handle_api_exceptions("read the simulated account's orders", logger)
async def orders(user_id: CurrentUserId, limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    account = await _account(user_id)
    return {"orders": [view.order_row(o) for o in await db.recent_orders(str(account["account_id"]), limit)]}


@router.post("/orders/{order_id}/cancel", status_code=204)
@handle_api_exceptions("cancel a simulated order", logger)
async def cancel(order_id: str, user_id: CurrentUserId) -> None:
    if not await desk.cancel(await _account(user_id), order_id, "cancelled by the user"):
        raise HTTPException(status_code=409, detail="That order is no longer open")


_EXPORTS = {
    "ledger": ("at", "day", "kind", "symbol", "qty", "price", "cash"),
    "decisions": ("created_at", "symbol", "action", "reason", "objection", "wrong_if", "review_on", "price", "order_status", "avg_fill_price", "review", "reviewed_at"),
    "spend": ("day", "cny"),
}


@router.get("/export/{what}.csv", response_class=PlainTextResponse)
@handle_api_exceptions("export the simulated account", logger)
async def export(what: str, user_id: CurrentUserId) -> PlainTextResponse:
    if what not in _EXPORTS:
        raise HTTPException(status_code=404, detail="Nothing by that name to export")
    account = await _account(user_id)
    account_id = str(account["account_id"])
    if what == "ledger":
        rows = await db.entries(account_id)
    elif what == "decisions":
        rows = await db.decisions(account_id, limit=10_000)
    else:
        rows = [{"day": day, "cny": cny} for day, cny in (await spend.history(user_id, (date.today() - account["opened_on"]).days + 1)).items()]
    out = io.StringIO()
    writer = csv.DictWriter(out, _EXPORTS[what], extrasaction="ignore")
    writer.writeheader()
    writer.writerows({k: _cell(r.get(k)) for k in _EXPORTS[what]} for r in rows)
    return PlainTextResponse("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="sim-account-{what}.csv"'})


def _cell(value: Any) -> Any:
    """A model wrote some of these texts, and a spreadsheet runs what starts
    like a formula."""
    return f"'{value}" if isinstance(value, str) and value[:1] in "=+-@\t" else value
