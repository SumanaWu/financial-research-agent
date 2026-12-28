"""A dispatched turn refused before its run began gives the thread its status back.

Live run: a finished research's report turn was refused after the thread had
been marked as running, and the research was shown as running for good.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from src.server.handlers.chat.ptc_run import astream_ptc_workflow
from src.server.handlers.chat.request_prep import PriorThread
from src.server.models.chat import ChatRequest
from src.server.services.turn_runtime import TurnRoute

PTC = "src.server.handlers.chat.ptc_run"


@pytest.mark.asyncio
@pytest.mark.parametrize("dispatched", [True, False])
async def test_a_refused_dispatch_restores_the_thread_s_status(dispatched) -> None:
    config = MagicMock()
    config.subagents.enabled = False
    refused = HTTPException(422, "Research metadata too large")
    with (
        patch(f"{PTC}.setup"),
        patch(f"{PTC}.WorkspaceManager") as workspaces,
        patch(f"{PTC}.wait_or_steer", new=AsyncMock(return_value=(True, None))),
        patch(f"{PTC}.ensure_thread", new=AsyncMock(return_value=PriorThread())),
        patch(f"{PTC}.retried_on_its_surface", new=AsyncMock(side_effect=refused)),
        patch(f"{PTC}.restore_thread_status", new=AsyncMock()) as restore,
    ):
        workspaces.get_instance.return_value.has_ready_session.return_value = True
        run = astream_ptc_workflow(
            request=ChatRequest(workspace_id="ws-1", messages=[{"role": "user", "content": "Q"}]), thread_id="t-1", run_id="r-1",
            user_input="Q", user_id="u-1", route=TurnRoute("ws-1", "analyst"), is_byok=False, config=config, dispatched=dispatched,
        )
        if dispatched:
            with pytest.raises(HTTPException) as raised:
                async for _ in run:
                    pass
            assert raised.value is refused
            restore.assert_awaited_once_with("t-1")
        else:
            with pytest.raises(BaseException):  # noqa: B017 - told on the stream first, then raised
                async for _ in run:
                    pass
            restore.assert_not_awaited()
