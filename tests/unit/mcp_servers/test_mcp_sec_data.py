"""The SEC data server asks the FinWorkbench server with the computer's token."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from mcp_servers import _gateway
from plugins.finworkbench_market_data import sec_data_mcp_server as server


@pytest.fixture
def token(tmp_path, monkeypatch):
    path = tmp_path / "token.json"
    path.write_text(json.dumps({"token": "lac1.c.s", "base_url": "http://host:8000/"}))
    monkeypatch.setenv("FINWORKBENCH_TOKEN_FILE", str(path))
    return path


def test_arguments_and_the_token_go_to_the_server_and_its_answer_comes_back(token, monkeypatch) -> None:
    seen = {}

    def opened(request, timeout):
        seen.update(url=request.full_url, body=json.loads(request.data), auth=request.headers["Authorization"])
        return io.BytesIO(b'{"count": 0, "data": [], "source": "sec"}')

    monkeypatch.setattr(_gateway.urllib.request, "urlopen", opened)
    assert server.get_company_events(["AAPL"]) == {"count": 0, "data": [], "source": "sec"}
    assert seen == {"url": "http://host:8000/api/v1/open-data/sec_events", "body": {"symbols": ["AAPL"]}, "auth": "Bearer lac1.c.s"}


def test_no_token_and_a_refusal_are_error_envelopes(token, monkeypatch) -> None:
    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "x", {}, None)

    monkeypatch.setattr(_gateway.urllib.request, "urlopen", refused)
    assert server.get_segments("AAPL")["error"] == "rate_limited"
    token.unlink()
    assert server.get_segments("AAPL")["error"] == "client_unavailable"
