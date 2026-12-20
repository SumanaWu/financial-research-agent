"""The server's SEC reads share one cached copy across workers."""

from __future__ import annotations

import pytest

from src.server.services import sec_client


class _Redis:
    def __init__(self):
        self.store, self.ttl = {}, {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key], self.ttl[key] = value, ex


@pytest.mark.asyncio
async def test_reads_are_cached_with_their_ttl_and_never_keyed_by_identity(monkeypatch):
    redis, calls = _Redis(), []

    async def client():
        return redis

    monkeypatch.setattr(sec_client, "_redis", client)
    monkeypatch.setattr("src.company_research.cli.get_json", lambda url, identity: calls.append(url) or {"url": url})
    first = await sec_client.submissions("320193", "Jane jane@x.org")
    again = await sec_client.submissions("0000320193", "Other other@y.org")
    await sec_client.tickers("Jane jane@x.org")
    assert first == again and len(calls) == 2
    assert redis.ttl == {
        "sec:data.sec.gov/submissions/CIK0000320193.json": sec_client.SUBMISSIONS_TTL_S,
        "sec:www.sec.gov/files/company_tickers.json": sec_client.TICKERS_TTL_S,
    }
    assert not any("jane" in k or "jane" in v for k, v in redis.store.items())
