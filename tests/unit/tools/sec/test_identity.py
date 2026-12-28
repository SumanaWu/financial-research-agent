"""SEC is asked in the user's own name, or in none: never in a made-up one."""

import re
from pathlib import Path

import pytest

from src.tools.sec import identity, tool

SRC = Path(__file__).parents[4] / "src"


def test_no_module_that_reads_sec_carries_a_made_up_contact() -> None:
    invented = [
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if re.search(r"""["'][^"'\n]*\b[\w.]+@example\.(?:com|org)["']""", text := path.read_text(encoding="utf-8")) and ("sec.gov" in text or "edgar" in text)
    ]
    assert invented == []


@pytest.mark.asyncio
async def test_without_a_saved_identity_the_archive_is_not_asked(monkeypatch) -> None:
    async def none(user_id):
        return None

    async def asked(**_):
        raise AssertionError("SEC was asked")

    monkeypatch.setattr(tool, "saved_identity", none)
    monkeypatch.setattr(tool, "get_sec_filing_async", asked)
    assert await tool.get_sec_filing.ainvoke({"symbol": "AAPL"}, {"configurable": {"user_id": "u"}}) == identity.IDENTITY_NEEDED


@pytest.mark.asyncio
async def test_the_saved_identity_is_the_one_edgartools_uses(monkeypatch) -> None:
    used = []

    async def saved(user_id):
        return "Jane jane@real.com" if user_id == "u" else None

    async def fetched(**_):
        return "filing", {}

    monkeypatch.setattr(tool, "saved_identity", saved)
    monkeypatch.setattr(tool, "use_in_edgartools", used.append)
    monkeypatch.setattr(tool, "get_sec_filing_async", fetched)
    assert await tool.get_sec_filing.ainvoke({"symbol": "AAPL"}, {"configurable": {"user_id": "u"}}) == "filing"
    assert used == ["Jane jane@real.com"]
