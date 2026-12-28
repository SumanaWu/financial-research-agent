"""Tests for CodeValidationMiddleware.

Verifies that ExecuteCode tool calls referencing protected platform paths
(_internal/, .mcp_tokens, .mcp_secrets) are blocked with a system_warning.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import ToolMessage

from ptc_agent.agent.middleware.tool.code_validation import (
    CodeValidationMiddleware,
    _INTERNAL_PATH_PATTERNS,
)


def _make_request(tool_name: str, code: str = "", tool_call_id: str = "call_1"):
    request = MagicMock()
    request.tool_call = {
        "name": tool_name,
        "id": tool_call_id,
        "args": {"code": code},
    }
    return request


class TestCheckCode:
    """Verify _check_code detects protected path references."""

    def setup_method(self):
        self.mw = CodeValidationMiddleware()

    def test_blocks_internal_path(self):
        result = self.mw._check_code('open("_internal/config.json")')
        assert result is not None
        assert "system_warning" in result

    def test_blocks_mcp_tokens(self):
        result = self.mw._check_code('with open(".mcp_tokens") as f:')
        assert result is not None
        assert ".mcp_tokens" in result

    def test_blocks_mcp_secrets(self):
        result = self.mw._check_code('data = open(".mcp_secrets").read()')
        assert result is not None
        assert ".mcp_secrets" in result

    def test_allows_normal_code(self):
        result = self.mw._check_code(
            'import pandas as pd\ndf = pd.read_csv("data.csv")'
        )
        assert result is None

    def test_allows_empty_code(self):
        assert self.mw._check_code("") is None

    def test_all_internal_patterns_caught(self):
        """Every pattern in _INTERNAL_PATH_PATTERNS triggers a warning."""
        for pattern in _INTERNAL_PATH_PATTERNS:
            result = self.mw._check_code(f'x = "{pattern}"')
            assert result is not None, f"Pattern {pattern!r} was not caught"

    def test_allows_eval_exec_compile(self):
        """Builtins like eval/exec/compile are intentionally allowed."""
        for code in [
            "re.compile(r'\\d+')",
            "result = df.eval('A + B')",
            "executor.submit(fn)",
            "eval('1+1')",
            "exec('print(1)')",
        ]:
            assert self.mw._check_code(code) is None


class TestWrapToolCall:
    """Verify sync wrap_tool_call blocks protected paths in ExecuteCode."""

    def setup_method(self):
        self.mw = CodeValidationMiddleware()

    def test_blocks_execute_code_with_internal_path(self):
        request = _make_request("ExecuteCode", code='open("_internal/secrets")')
        handler = MagicMock()

        result = self.mw.wrap_tool_call(request, handler)

        assert isinstance(result, ToolMessage)
        assert "system_warning" in result.content
        handler.assert_not_called()

    def test_passes_safe_execute_code(self):
        request = _make_request("ExecuteCode", code='print("hello")')
        expected = ToolMessage(content="hello", tool_call_id="call_1")
        handler = MagicMock(return_value=expected)

        result = self.mw.wrap_tool_call(request, handler)

        handler.assert_called_once_with(request)
        assert result.content == "hello"

    def test_ignores_non_execute_code_tools(self):
        """Other tools are not scanned — even if code contains protected paths."""
        request = _make_request("read_file", code="_internal/secret")
        handler = MagicMock(return_value="ok")

        result = self.mw.wrap_tool_call(request, handler)

        handler.assert_called_once_with(request)
        assert result == "ok"


class TestAwrapToolCall:
    """Verify async awrap_tool_call blocks protected paths."""

    def setup_method(self):
        self.mw = CodeValidationMiddleware()

    @pytest.mark.asyncio
    async def test_blocks_execute_code_with_internal_path(self):
        request = _make_request("ExecuteCode", code='open("_internal/tokens")')
        handler = AsyncMock()

        result = await self.mw.awrap_tool_call(request, handler)

        assert isinstance(result, ToolMessage)
        assert "system_warning" in result.content
        handler.assert_not_called()

    @pytest.mark.asyncio
    async def test_passes_safe_execute_code(self):
        request = _make_request("ExecuteCode", code="x = 1 + 2")
        expected = ToolMessage(content="3", tool_call_id="call_1")
        handler = AsyncMock(return_value=expected)

        result = await self.mw.awrap_tool_call(request, handler)

        handler.assert_called_once_with(request)
        assert result.content == "3"

    @pytest.mark.asyncio
    async def test_ignores_non_execute_code_tools(self):
        request = _make_request("bash", code="cat _internal/file")
        handler = AsyncMock(return_value="ok")

        result = await self.mw.awrap_tool_call(request, handler)

        handler.assert_called_once_with(request)


class TestNoDirectSecAccess:
    """Live run: a member fetched SEC some thirty times under a made-up email."""

    URL = "https://www.sec.gov/Archives/edgar/data/1/a.htm"

    @staticmethod
    def _refused(name: str, **args) -> bool:
        refusal = CodeValidationMiddleware()._refusal({"name": name, "id": "c", "args": args})
        return refusal is not None and "SEC is not fetched from here" in refusal.content

    @pytest.mark.parametrize("code", [
        "import requests\nrequests.get('{url}')",
        "from urllib.request import urlopen\nurlopen('{url}')",
        "import subprocess\nsubprocess.run(['curl', '{url}'])",
        "import edgar\nedgar.Company('X')",
    ])
    def test_code_that_fetches_from_sec_is_refused(self, code):
        code = code.replace("{url}", self.URL)
        assert self._refused("ExecuteCode", code=code)
        assert self._refused("Write", file_path="work/get.py", content=code)

    def test_commands_and_scripts_too(self):
        assert self._refused("Bash", command=f"timeout 20 curl -s -A 'Research research@example.com' {self.URL}")
        assert self._refused("Bash", command="curl -s https://data.sec.gov/submissions/CIK1.json | head")
        assert self._refused("Edit", file_path="get.sh", old_string="x", new_string=f"wget {self.URL}")

    def test_a_link_to_a_filing_and_other_sites_are_left_alone(self):
        assert not self._refused("ExecuteCode", code=f"open('r.md', 'w').write('[10-K]({self.URL})')")
        assert not self._refused("ExecuteCode", code=f"import urllib.parse\nfrom tools.scrape import scrape_page\nscrape_page(url='{self.URL}')")
        assert not self._refused("ExecuteCode", code="import requests\nrequests.get('https://api.example.org')")
        assert not self._refused("ExecuteCode", code="from tools.sec_data import get_filing_text\nget_filing_text(symbol='X')")
        assert not self._refused("Write", file_path="report.md", content=f"curl is not used; see {self.URL}")

    @pytest.mark.asyncio
    async def test_a_refused_call_never_runs(self):
        handler = AsyncMock()
        request = MagicMock(tool_call={"name": "Bash", "id": "c", "args": {"command": f"curl {self.URL}"}})
        result = await CodeValidationMiddleware().awrap_tool_call(request, handler)
        assert result.status == "error"
        handler.assert_not_awaited()
