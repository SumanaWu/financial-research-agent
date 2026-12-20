"""Trim the SEC response cache in the Mac's Docker sandboxes (make research-cache-clean).

Every workspace keeps SEC responses in research/.cache, capped at 1 GB by
each collect. This runs the same trim on demand, in every running sandbox,
with the cap you pass (LIMIT_MB=0 empties it). A trimmed company is fetched
from SEC again the next time a research needs it; delivered research folders
are never touched.
"""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _prune_source():
    """prune_cache's own source, read without importing the backend's packages."""
    text = (ROOT / "src" / "company_research" / "cli.py").read_text()
    node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == "prune_cache")
    return ast.get_source_segment(text, node)


PROGRAM = (
    "import json, sys\nfrom pathlib import Path\n"
    + _prune_source().replace("limit=CACHE_LIMIT", "limit=0")
    + "\nfor folder in sys.argv[2:]:\n"
    "    print(json.dumps({'cache': folder, **prune_cache(Path(folder), int(sys.argv[1]))}))\n"
)


def _run(argv):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=300, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[-300:])
    return done.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit-mb", type=int, default=1024)
    args = parser.parse_args(argv)
    limit = args.limit_mb * 1024 * 1024
    containers = _run(["docker", "ps", "--filter", "name=finworkbench-sandbox-", "--format", "{{.Names}}"]).split()
    if not containers:
        print("No running sandbox container: start the stack first (make up / docker compose up).")
        return 1
    for container in containers:
        find = "find / -xdev -maxdepth 8 -type d -path '*/research/.cache' 2>/dev/null"
        folders = _run(["docker", "exec", container, "sh", "-c", find]).split()
        if not folders:
            continue
        out = _run(["docker", "exec", container, "python3", "-c", PROGRAM, str(limit), *folders])
        for line in out.splitlines():
            row = json.loads(line)
            print(f"{container} {row['cache']}: removed {len(row['removed'])} companies, {row['bytes'] / 1e6:.1f} MB left")
    return 0


if __name__ == "__main__":
    sys.exit(main())
