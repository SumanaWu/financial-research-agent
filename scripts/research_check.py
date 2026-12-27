"""Read-only Mac readiness check. Never prints environment values or secrets."""

import json
import subprocess
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def answers(url, headers=None):
    try:
        with urlopen(Request(url, headers=headers or {}), timeout=20) as response:
            return "PASS" if response.status == 200 else "FAIL"
    except HTTPError as error:
        return f"FAIL (HTTP {error.code})"
    except (OSError, ValueError):
        return "FAIL (no answer)"


def sources(env):
    """Whether each outside source takes our key; a key is sent only to its own host."""
    out = {}
    if env.get("DEEPSEEK_API_KEY"):
        out["deepseek"] = answers("https://api.deepseek.com/models", {"Authorization": f"Bearer {env['DEEPSEEK_API_KEY']}"})
    if env.get("FRED_API_KEY"):
        out["fred"] = answers(f"https://api.stlouisfed.org/fred/series?series_id=DGS10&file_type=json&api_key={env['FRED_API_KEY']}")
    else:
        out["fred"] = "no key (public CSV only: no release calendar)"
    if env.get("ALPACA_API_KEY_ID") and env.get("ALPACA_API_SECRET_KEY"):
        out["alpaca"] = answers(
            "https://data.alpaca.markets/v2/stocks/snapshots?symbols=SPY&feed=iex",
            {"APCA-API-KEY-ID": env["ALPACA_API_KEY_ID"], "APCA-API-SECRET-KEY": env["ALPACA_API_SECRET_KEY"]},
        )
    else:
        out["alpaca"] = "no key (quotes fall back to Yahoo)"
    return out


def main():
    root = Path(__file__).resolve().parents[1]
    env = {}
    for line in (root / ".env").read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            env[key] = value.strip()
    checks = {
        "deepseek_key_configured": bool(env.get("DEEPSEEK_API_KEY")),
        "docker_provider": env.get("SANDBOX_PROVIDER") == "docker",
        "infra_profile": "infra" in env.get("COMPOSE_PROFILES", "").split(","),
    }
    try:
        with urlopen("http://localhost:8000/health", timeout=10) as response:
            checks["backend"] = json.load(response).get("status") == "healthy"
    except (OSError, ValueError):
        checks["backend"] = False
    try:
        with urlopen("http://localhost:5173", timeout=10) as response:
            checks["frontend"] = response.status == 200
    except (OSError, ValueError):
        checks["frontend"] = False
    try:
        result = subprocess.run(
            ["docker", "compose", "ps", "--format", "json"],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=15,
        )
        checks["docker_access"] = result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        checks["docker_access"] = False
    for name, passed in checks.items():
        print(f"{name}: {'PASS' if passed else 'FAIL'}")
    # Data sources answer for themselves and fail nothing: the stack runs without them.
    for name, state in sources(env).items():
        print(f"{name}: {state}")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
