"""Drive company research through the product API, the way the research form
and the result card do, and record what each run cost and delivered.

Run on the Mac that hosts the stack:

    .venv/bin/python scripts/research_e2e.py --workspace "Acceptance" \
        --scenario aapl:320193:2024-12-31 --scenario jpm:19617:2025-06-30 ...

A scenario is ``label:cik:as_of[:start][:focus=...][:peers=cik,cik]``. Each
creates a research thread (the SEC identity is taken from the newest earlier
research thread of the same user, never printed), sends the first message,
waits for the delivery, and then reads quality.json and the run ledger from
the research folder and the usage rows from PostgreSQL. ``--followup`` and
``--memo`` add a follow-up question and a memo on the delivered research.
Rows are appended to ``--out`` (JSON lines) as each run finishes.

Never prints environment values, tokens or the SEC identity.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "http://localhost:8000/api/v1"
HEADERS = {"Content-Type": "application/json"}


def call(method: str, path: str, body: dict | None = None, *, stream: bool = False, timeout: float = 60):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data=data, method=method, headers=HEADERS)
    response = urllib.request.urlopen(request, timeout=timeout)
    if stream:
        # The launching turn's SSE stream: read it to its end (the workflow
        # keeps running in the background afterwards).
        for _ in response:
            pass
        return None
    raw = response.read()
    return json.loads(raw) if raw else None


def psql(sql: str) -> list[list[str]]:
    out = subprocess.run(
        ["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "postgres", "-At", "-F", "\t", "-c", sql],
        cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout
    return [line.split("\t") for line in out.splitlines() if line.strip()]


def workspace_id(name: str) -> str:
    rows = psql(f"select workspace_id from workspaces where name = '{name}' and status <> 'deleted' limit 1")
    if rows:
        return rows[0][0]
    created = call("POST", "/workspaces", {"name": name}, timeout=300)
    return created["workspace_id"]


def identity() -> str | None:
    rows = psql(
        "select metadata->>'company_research_identity' from conversation_threads "
        "where metadata ? 'company_research_identity' order by created_at desc limit 1"
    )
    return rows[0][0] if rows and rows[0][0] else None


def parse(scenario: str) -> dict:
    parts = scenario.split(":")
    out = {"label": parts[0], "cik": parts[1].zfill(10), "as_of": parts[2]}
    for extra in parts[3:]:
        if extra.startswith("focus="):
            out["focus"] = extra[6:]
        elif extra.startswith("peers="):
            out["peers"] = [p.zfill(10) for p in extra[6:].split(",") if p]
        elif extra.startswith("base="):
            out["base"] = extra[5:]
        elif extra:
            out["start"] = extra
    return out


def wait_for(thread_id: str, *, since: float, limit_s: float = 2400) -> dict:
    """The research card's view once its run has settled."""
    deadline = time.time() + limit_s
    interrupted_at = None
    while time.time() < deadline:
        time.sleep(10)
        try:
            view = call("GET", f"/threads/{thread_id}/company-research", timeout=120)
        except urllib.error.HTTPError:
            continue
        progress = (view or {}).get("progress") or {}
        status = progress.get("status")
        if (progress.get("started_at") or 0) < since - 5:
            continue
        if status == "interrupted":
            # A backend restart: the server resumes the research by itself
            # once (restart resume); wait for that before calling it settled.
            interrupted_at = interrupted_at or time.time()
            if time.time() - interrupted_at < 180:
                continue
            return view
        interrupted_at = None
        if status in ("completed", "failed", "blocked"):
            return view
    raise TimeoutError(f"research {thread_id} did not settle in {limit_s}s")


def workflow_after(thread_id: str, since: float, limit_s: float = 1200) -> dict:
    """The thread's workflow run started after ``since`` (a follow-up or a
    memo), once it has ended: its status, seconds and model calls."""
    deadline = time.time() + limit_s
    while time.time() < deadline:
        time.sleep(5)
        rows = psql(
            "select r.status, extract(epoch from r.started_at), extract(epoch from r.finalized_at) "
            "from subagent_tasks t join subagent_runs r on r.task_run_id = t.latest_run_id "
            f"where t.thread_id = '{thread_id}' and t.subagent_type = 'workflow' "
            f"and r.started_at >= to_timestamp({since - 2}) order by r.started_at desc limit 1"
        )
        if rows and rows[0][0] not in ("in_progress", "") and rows[0][2]:
            started, ended = float(rows[0][1]), float(rows[0][2])
            usage = psql(
                "select coalesce(sum((m.value->>'call_count')::int), 0), coalesce(sum((u.token_usage->>'total_cost')::numeric), 0) "
                "from conversation_usages u left join lateral jsonb_each(u.token_usage->'by_model') m on true "
                f"where u.conversation_thread_id = '{thread_id}' and u.msg_type = 'task' and u.created_at >= to_timestamp({since - 2})"
            )
            return {"status": rows[0][0], "seconds": round(ended - started, 1), "turn_to_end_s": round(ended - since, 1),
                    "calls": int(usage[0][0]) if usage else None}
    return {"status": "timeout"}


def measured(thread_id: str, label: str) -> tuple[dict, dict]:
    """research_bench's row (quality, timings, usage) and the folder's quality.json."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import research_bench

    files = research_bench.read_folder(thread_id)
    return research_bench.measure(thread_id, label), files.get("quality.json") or {}


def run_one(spec: dict, workspace: str, sec_identity: str | None, args) -> dict:
    research = {"cik": spec["cik"], "as_of": spec["as_of"]}
    for key in ("start", "focus", "peers"):
        if spec.get(key):
            research[key] = spec[key]
    first = f"研究 CIK {int(spec['cik'])}，截至 {spec['as_of']}" + (f"，研究重点：{spec['focus']}" if spec.get("focus") else "")
    body = {"first_query": first, "company_research": research, "workspace_id": workspace, "title": f"{spec['label']} {spec['as_of']}"}
    if sec_identity:
        body["company_research_identity"] = sec_identity
    if spec.get("base"):
        body["company_research_base"] = spec["base"]
    thread = call("POST", "/threads", body, timeout=120)
    thread_id = thread["thread_id"]
    print(f"[{spec['label']}] thread {thread_id}", flush=True)
    started = time.time()
    call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": first}], "workspace_id": workspace}, stream=True, timeout=900)
    view = wait_for(thread_id, since=started)
    row = {
        "label": spec["label"], "thread_id": thread_id, "scenario": spec,
        "wall_s": round(time.time() - started, 1),
        "progress": view.get("progress"), "state": (view.get("delivery") or {}).get("state") or view.get("state"),
        "quality": view.get("quality"), "ledger": view.get("ledger"),
    }
    try:
        bench, quality = measured(thread_id, spec["label"])
        row["bench"] = bench
    except Exception as error:  # noqa: BLE001 - recorded with the run
        row["bench_error"] = str(error)
        quality = {}
    if quality:
        row["pending"] = quality.get("pending")
        row["timeline"] = quality.get("timeline")
        row["rates"] = {k: quality.get(k) for k in ("number_rate", "support_rate", "coverage_rate", "claims")}
        row["removed"] = len(quality.get("removed") or [])
        row["fill_in"] = quality.get("fill_in")
    if args.followup:
        t0 = time.time()
        call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": args.followup}], "workspace_id": workspace}, stream=True, timeout=900)
        row["followup"] = {"question": args.followup, **workflow_after(thread_id, t0)}
    if args.memo:
        t0 = time.time()
        call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": "写一份投资备忘录"}], "workspace_id": workspace,
                                                     "additional_context": [{"type": "company_research", "action": "memo", "format": "docx"}]}, stream=True, timeout=900)
        row["memo"] = workflow_after(thread_id, t0)
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default="Acceptance")
    parser.add_argument("--scenario", action="append", required=True)
    parser.add_argument("--followup")
    parser.add_argument("--memo", action="store_true")
    parser.add_argument("--out", default=str(ROOT / "output" / "research-e2e.jsonl"))
    parser.add_argument("--parallel", type=int, default=1, help="runs at once (each in its own thread)")
    args = parser.parse_args()
    workspace = workspace_id(args.workspace)
    sec_identity = identity()
    specs = [parse(s) for s in args.scenario]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def go(spec):
        try:
            row = run_one(spec, workspace, sec_identity, args)
        except Exception as error:  # noqa: BLE001 - a failed run is recorded, not hidden
            row = {"label": spec["label"], "scenario": spec, "error": f"{type(error).__name__}: {error}"}
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        bench = row.get("bench") or {}
        brief = {**{k: row.get(k) for k in ("label", "thread_id", "wall_s", "state", "pending", "removed", "error")},
                 **{k: bench.get(k) for k in ("analysis_s", "calls", "cost_usd")},
                 "critical_path": ((row.get("timeline") or {}).get("critical_path") or {}).get("layers")}
        print(json.dumps(brief, ensure_ascii=False), flush=True)
        return row

    if args.parallel > 1:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(args.parallel) as pool:
            list(pool.map(go, specs))
    else:
        for spec in specs:
            go(spec)
    return 0


if __name__ == "__main__":
    sys.exit(main())
