"""Data the server fetches for a tool that runs inside a computer.

Some sources need a key, or the name and email SEC asks of every caller, and
neither may be on a computer. Such a tool asks the server
(``/api/v1/open-data/<call>``) with the token every computer holds for the
``la`` CLI, and the server answers in the standard envelope.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from mcp_servers._envelope import make_error
except ModuleNotFoundError:  # script launch: mcp_servers/ is sys.path[0]
    from _envelope import make_error

_TIMEOUT_S = 90
#: Beside ``mcp_servers/`` on a computer. The server that runs these tools
#: may have started before any command set the variable.
_TOKEN_FILE = Path(__file__).resolve().parents[1] / "_internal" / ".cli_token.json"


def call(name: str, /, **args: Any) -> dict[str, Any]:
    """The server's answer to the data call ``name``; an error envelope when
    there is none."""
    try:
        held = json.loads(Path(os.environ.get("FINWORKBENCH_TOKEN_FILE") or _TOKEN_FILE).read_text())
        url = f"{held['base_url'].rstrip('/')}/api/v1/open-data/{name}"
        token = held["token"]
    except (OSError, ValueError, KeyError):
        return make_error("client_unavailable", "This computer holds no token for the FinWorkbench server yet. Try again in a moment.")
    request = urllib.request.Request(
        url, data=json.dumps({k: v for k, v in args.items() if v is not None}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        code = {401: "auth_failed", 403: "auth_failed", 429: "rate_limited"}.get(error.code, "upstream_error")
        return make_error(code, f"The FinWorkbench server answered HTTP {error.code}.")
    except (OSError, ValueError):
        return make_error("upstream_error", "The FinWorkbench server could not be reached from this computer.")
