"""Code validation middleware: what an agent's own code may not reach.

``ExecuteCode`` may not read the platform's files (_internal/, .mcp_tokens,
.mcp_secrets). And no code an agent writes, runs or saves as a script may
fetch from SEC itself: SEC wants the caller's real name and email, which the
server sends and an agent never sees. A live run made one up and sent it
again and again, which can get this machine's address shut out, and every
research with it.
"""

from __future__ import annotations

import re

import structlog
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage

from ptc_agent.core.paths import SandboxLayout

logger = structlog.get_logger(__name__)

# Patterns that indicate attempts to access protected internal files
_INTERNAL_PATH_PATTERNS = (
    f"{SandboxLayout.INTERNAL_DIR}/",
    ".mcp_tokens",
    ".mcp_secrets",
    ".vault_secrets",
)

_SEC_HOST = re.compile(r"(?<![\w-])sec\.gov\b", re.IGNORECASE)
# A report may link to a filing; only code that also fetches is stopped.
_FETCHES = re.compile(
    r"\b(?:curl|wget|aria2c|lynx|w3m|requests|httpx|aiohttp|urllib3|urllib\.request|urlopen|urlretrieve|http\.client|HTTPSConnection|"
    r"pycurl|playwright|selenium|puppeteer|axios|set_identity|read_html|company_research\.cli)\b|\bfetch\(",
)
_EDGAR_LIBRARY = re.compile(r"^\s*(?:from|import)\s+(?:edgar|sec_edgar\w*|sec_api)\b", re.MULTILINE)
_SCRIPT = re.compile(r"\.(?:py|sh|bash|js|mjs|ts|rb|pl|ipynb)$", re.IGNORECASE)

_SEC_REFUSAL = (
    "<system_warning>Not run: SEC is not fetched from here. It answers only a caller who gives a real name and email; "
    "the server sends the user's, and a made-up one can get every research shut out. Take filings, their text, "
    "statements and dates from the sec_data tools in ExecuteCode (get_filing_text also reads an older filing by its "
    "accession number) or from get_sec_filing. What they do not have is a gap: report it as one.</system_warning>"
)


def _code_of(call: dict) -> str:
    """The code a call would run, or save as a script; empty for any other call."""
    args = call.get("args") or {}
    name = call.get("name", "")
    if name == "ExecuteCode":
        code = args.get("code")
    elif name == "Bash":
        code = args.get("command")
    elif name in ("Write", "Edit") and _SCRIPT.search(str(args.get("file_path") or "")):
        code = args.get("content") if name == "Write" else args.get("new_string")
    else:
        code = None
    return code if isinstance(code, str) else ""


class CodeValidationMiddleware(AgentMiddleware):
    """Refuses calls whose code reaches the platform's files or SEC directly.

    Returns a system_warning so the model can go another way or explain,
    rather than hard-failing silently.
    """

    def _check_code(self, code: str) -> str | None:
        """Return a warning message if code references protected paths, else None."""
        for pattern in _INTERNAL_PATH_PATTERNS:
            if pattern in code:
                logger.warning("Internal path reference in code", pattern=pattern)
                return (
                    "<system_warning>Code validation failed: references to internal "
                    "system paths (_internal/, .mcp_tokens, .mcp_secrets, "
                    ".vault_secrets) are not allowed. These are protected platform "
                    "files that must not be accessed directly.</system_warning>"
                )
        return None

    def _refusal(self, call: dict) -> ToolMessage | None:
        code = _code_of(call)
        warning = self._check_code(code) if call.get("name") == "ExecuteCode" else None
        if warning is None and (_EDGAR_LIBRARY.search(code) or (_SEC_HOST.search(code) and _FETCHES.search(code))):
            logger.warning("Direct SEC access in code", tool=call.get("name"))
            warning = _SEC_REFUSAL
        if warning is None:
            return None
        return ToolMessage(content=warning, tool_call_id=call["id"], status="error")

    def wrap_tool_call(self, request, handler):
        return self._refusal(request.tool_call) or handler(request)

    async def awrap_tool_call(self, request, handler):
        return self._refusal(request.tool_call) or await handler(request)
