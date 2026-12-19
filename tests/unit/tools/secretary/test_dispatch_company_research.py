"""A research hand-off is born as a company research thread.

The analyst's company-research workflow runs its research() steps only in a
thread created with a scope; a hand-off that put the company in the question
alone failed at its first step.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from src.tools.secretary.chief_of_staff import delegate_to_analyst
from tests.unit.server.handlers.chat.redis_fakes import FakeCache

from .conftest import FakeResp, FakeSession

USER_ID = "user-1"
WORKSPACE_ID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "test-internal-service-token")
    monkeypatch.setattr("src.utils.cache.redis_cache.get_cache_client", lambda: FakeCache())


async def _delegate(args: dict, identity: str | None = "Tester t@example.org"):
    created = AsyncMock(return_value={})
    with patch(
        "src.tools.secretary._commands.interrupt", return_value={"decisions": [{"type": "approve"}]}
    ), patch(
        "src.server.database.workspace.get_workspace",
        AsyncMock(return_value={"user_id": USER_ID, "name": "Banks"}),
    ), patch(
        "src.server.database.conversation.threads_read.latest_research_identity",
        AsyncMock(return_value=identity),
    ), patch(
        "src.tools.secretary.dispatch._sec_tickers",
        AsyncMock(return_value={"0000019617": "JPM"}),
    ), patch("src.server.database.conversation.create_thread", created), patch(
        "aiohttp.ClientSession", return_value=FakeSession(FakeResp())
    ):
        result = await delegate_to_analyst.ainvoke(
            {
                "name": "delegate_to_analyst",
                "args": {"question": "Run company-research", "state": {}, **args},
                "id": "call-1",
                "type": "tool_call",
            },
            config={"configurable": {"user_id": USER_ID, "thread_id": "cos-1"}},
        )
    return json.loads(result.update["messages"][0].content), created


@pytest.mark.asyncio
async def test_research_hand_off_creates_a_scoped_thread():
    payload, created = await _delegate(
        {"workspace_id": WORKSPACE_ID, "company_research": {"cik": "19617", "as_of": "2025-06-30"}}
    )
    assert payload["success"] is True
    meta = created.await_args.kwargs["metadata"]
    assert meta["company_research"]["cik"] == "0000019617"
    assert meta["company_research"]["cutoff_at"]
    assert meta["company_research_identity"] == "Tester t@example.org"
    assert created.await_args.kwargs["conversation_thread_id"] == payload["thread_id"]


@pytest.mark.asyncio
async def test_research_hand_off_without_a_saved_identity_is_refused():
    payload, created = await _delegate(
        {"workspace_id": WORKSPACE_ID, "company_research": {"cik": "19617", "as_of": "2025-06-30"}},
        identity=None,
    )
    assert "SEC identity" in json.dumps(payload)
    created.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_bad_scope_is_refused_before_anything_runs():
    payload, created = await _delegate(
        {"workspace_id": WORKSPACE_ID, "company_research": {"cik": "19617"}}
    )
    assert "not a valid scope" in json.dumps(payload)
    created.assert_not_awaited()


def test_hand_off_title_names_tickers_and_falls_back_to_cik():
    from src.tools.secretary.dispatch import _research_title

    spec = {"cik": "19617", "as_of": "2025-06-30", "start": None, "peers": ["70858", "72971"]}
    assert _research_title(spec, {"0000019617": "JPM", "0000070858": "BAC"}) == (
        "JPM vs BAC, CIK 72971 · 2025-06-30"
    )
    assert _research_title({"cik": "19617", "as_of": "2025-06-30"}) == "CIK 19617 · 2025-06-30"
