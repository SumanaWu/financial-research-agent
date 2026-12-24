"""StartCompanyResearch: scope from the arguments, SEC's list, and the dispatch."""

from __future__ import annotations

import pytest

from src.tools.secretary import start_research as sr

LIST = {"0": {"cik_str": 320193, "ticker": "AAPL"}, "1": {"cik_str": 1067983, "ticker": "BRK-B"}}
CONFIG = {"configurable": {"user_id": "u", "workspace_id": "w"}}


@pytest.fixture
def world(monkeypatch):
    calls = []
    state = {"identity": "Someone someone@example.com"}

    async def identity(user_id):
        return state["identity"]

    async def tickers(identity):
        if state.get("down"):
            raise OSError("no network")
        return LIST

    async def dispatch(question, config, workspace, *args, **kwargs):
        calls.append({"question": question, "workspace": workspace, **kwargs})
        return "dispatched"

    monkeypatch.setattr("src.server.database.conversation.threads_read.latest_research_identity", identity)
    monkeypatch.setattr("src.server.services.sec_client.tickers", tickers)
    monkeypatch.setattr(sr, "dispatch", dispatch)
    return state, calls


async def _start(config=CONFIG, **args):
    return await sr.start_company_research.coroutine(config=config, tool_call_id="c", **args)


def _said(command):
    return str(command.update["messages"][0].content)


@pytest.mark.asyncio
async def test_a_ticker_and_its_peers_become_a_scope_in_this_workspace(world):
    _, calls = world
    out = await _start(company="aapl", as_of="2025-06-30", focus="现金流", peers=["brk.b", "789019"])
    assert out == "dispatched"
    (call,) = calls
    assert call["workspace"] == "w" and call["own_workspace"] is True
    assert call["company_research"] == {
        "cik": "0000320193", "as_of": "2025-06-30", "focus": "现金流", "peers": ["0001067983", "0000789019"],
    }


@pytest.mark.asyncio
async def test_what_cannot_be_started_says_why_and_starts_nothing(world):
    state, calls = world
    assert "not a ticker SEC lists" in _said(await _start(company="ZZZZ"))
    assert "not a ticker SEC lists" in _said(await _start(company="AAPL", peers=["ZZZZ"]))
    state["down"] = True
    assert "CIK" in _said(await _start(company="AAPL"))
    state["identity"] = None
    assert "No SEC identity" in _said(await _start(company="AAPL"))
    assert "signed-in user" in _said(await _start(config={"configurable": {}}, company="AAPL"))
    assert calls == []
    # A CIK needs neither the list nor the identity to be read.
    await _start(company="320193")
    assert calls[0]["company_research"]["cik"] == "0000320193"
