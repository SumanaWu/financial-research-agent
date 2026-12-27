"""Judgment backtest across companies: new research at the first year end,
adopt every judgment, review at each later year end (adopting again), then
read the judgments' statistics from the product API.

    .venv/bin/python scripts/judgment_backtest.py --company aapl:320193 --company jpm:19617 \
        --dates 2022-12-31 2023-12-31 2024-12-31

Each step is a real research (SEC, DeepSeek) through the product, as the
research form and the result card do. The statistics are read back from the
timeline the server builds from the stored versions, and written to --out.
Every research reads only filings accepted before its own cutoff, so no step
sees a later filing or a later adoption.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import research_e2e as e2e  # noqa: E402


def adopt_all(thread_id: str) -> int:
    view = e2e.call("GET", f"/threads/{thread_id}/company-research", timeout=120) or {}
    items = (view.get("judgments") or {}).get("items") or []
    decisions = {i["id"]: "adopted" for i in items if i.get("kind") == "new" or (i.get("kind") == "review" and i.get("sources"))}
    if decisions:
        e2e.call("POST", f"/threads/{thread_id}/company-research/judgments", {"decisions": decisions}, timeout=120)
    return len(decisions)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default="Acceptance")
    parser.add_argument("--company", action="append", required=True, help="label:cik")
    parser.add_argument("--dates", nargs="+", required=True)
    parser.add_argument("--out", default=str(ROOT / "output" / "judgment-backtest.json"))
    args = parser.parse_args()
    workspace = e2e.workspace_id(args.workspace)
    identity = e2e.identity()
    results = []
    for company in args.company:
        label, cik = company.split(":")
        base = None
        steps = []
        for as_of in args.dates:
            spec = {"label": f"{label}-{as_of}", "cik": cik.zfill(10), "as_of": as_of}
            if base:
                spec["base"] = base
            row = e2e.run_one(spec, workspace, identity, argparse.Namespace(followup=None, memo=False))
            adopted = adopt_all(row["thread_id"])
            steps.append({"as_of": as_of, "thread_id": row["thread_id"], "state": row.get("state"), "adopted": adopted,
                          "pending": row.get("pending")})
            print(json.dumps(steps[-1]), flush=True)
            base = row["thread_id"]
        timeline = e2e.call("GET", f"/threads/{base}/company-research/judgments/timeline", timeout=120) or {}
        results.append({"company": label, "cik": cik, "steps": steps, "stats": timeline.get("stats")})
        print(json.dumps({"company": label, "stats": timeline.get("stats")}, ensure_ascii=False), flush=True)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
