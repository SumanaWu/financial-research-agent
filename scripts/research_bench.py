"""Measure company-research runs: quality, time, model calls, tokens and cost.

Run on the Mac that hosts the stack (``make research-bench THREADS="<id>[:label] ..."``).
Reads, never writes, the research folder in the Docker sandbox and the
``conversation_usages`` rows in the local PostgreSQL. With ``--save`` the
measured rows become the baseline file; otherwise each row is compared with the
baseline row of the same label, and a change for the worse beyond the tolerance
is flagged.

Never prints environment values or secrets.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "docs" / "validation" / "baseline.json"
TOLERANCE = 0.15

# Column -> (label, direction). "up" means bigger is better.
COLUMNS = {
    "state": ("状态", None),
    "claims": ("分析条数", "up"),
    "judgments": ("判断条数", "up"),
    "dropped": ("被删条数", "down"),
    "support_rate": ("引用支撑率", "up"),
    "number_rate": ("数字一致率", "up"),
    "coverage_rate": ("覆盖完成率", "up"),
    "contradictions": ("段落矛盾", "down"),
    "collect_s": ("收集秒", "down"),
    "prepare_s": ("整理秒", "down"),
    "analysis_s": ("分析秒", "down"),
    "finalize_s": ("收尾秒", "down"),
    "total_s": ("流程总秒", "down"),
    "calls": ("模型调用", "down"),
    "input_tokens": ("输入Token", "down"),
    "cache_rate": ("缓存命中", "up"),
    "output_tokens": ("输出Token", "down"),
    "cost_usd": ("费用美元", "down"),
}


def removed_count(analysis, quality):
    dropped, removed = analysis.get("dropped"), quality.get("removed")
    if dropped is None and removed is None:
        return None
    return (dropped or 0) + (len(removed) if isinstance(removed, list) else 0)


def usage_totals(rows):
    """Sum conversation_usages.token_usage payloads: calls, tokens and cost,
    split into the main agent ("ptc") and subagents ("task")."""
    totals = {"calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    by_kind = {}
    for row in rows:
        usage = row.get("token_usage") or {}
        kind = row.get("msg_type") or "ptc"
        part = by_kind.setdefault(kind, {"calls": 0, "cost_usd": 0.0})
        for model in (usage.get("by_model") or {}).values():
            totals["calls"] += int(model.get("call_count") or 0)
            totals["input_tokens"] += int(model.get("input_tokens") or 0)
            totals["cached_tokens"] += int(model.get("cached_tokens") or 0)
            totals["output_tokens"] += int(model.get("output_tokens") or 0)
            part["calls"] += int(model.get("call_count") or 0)
        cost = float(usage.get("total_cost") or 0.0)
        totals["cost_usd"] += cost
        part["cost_usd"] += cost
    totals["cache_rate"] = (
        round(totals["cached_tokens"] / totals["input_tokens"], 3) if totals["input_tokens"] else None
    )
    totals["cost_usd"] = round(totals["cost_usd"], 4)
    totals["by_kind"] = {k: {**v, "cost_usd": round(v["cost_usd"], 4)} for k, v in by_kind.items()}
    return totals


def folder_metrics(files):
    """Quality and timing columns from a research folder's JSON files."""
    progress = files.get("progress.json") or {}
    steps = progress.get("steps") or {}
    validation = files.get("validation.json") or {}
    analysis = files.get("analysis.json") or {}
    judgments = files.get("judgments.json") or {}
    quality = files.get("quality.json") or {}

    def seconds(name):
        value = (steps.get(name) or {}).get("duration_s")
        return round(float(value), 1) if value is not None else None

    total = None
    if progress.get("started_at") and progress.get("ended_at"):
        total = round(progress["ended_at"] - progress["started_at"], 1)
    claims = sum(len(v) for v in analysis.values() if isinstance(v, list))
    return {
        "state": validation.get("state"),
        "errors": len(validation.get("errors") or []),
        "gaps": len(validation.get("gaps") or []),
        "claims": claims,
        "judgments": len(judgments.get("items") or []),
        # Claims the finalize filter dropped plus those the check-and-revise
        # loop removed (quality.json); either alone understates the loss.
        "dropped": removed_count(analysis, quality),
        "support_rate": quality.get("support_rate"),
        "number_rate": quality.get("number_rate"),
        "coverage_rate": quality.get("coverage_rate"),
        "contradictions": quality.get("contradictions"),
        "collect_s": seconds("collect"),
        "prepare_s": seconds("prepare"),
        "analysis_s": seconds("analysis"),
        "finalize_s": seconds("finalize"),
        "total_s": total,
    }


def compare(row, base):
    """Columns that got worse than the baseline by more than the tolerance."""
    worse = []
    for key, (_, direction) in COLUMNS.items():
        new, old = row.get(key), (base or {}).get(key)
        if direction is None or not isinstance(new, (int, float)) or not isinstance(old, (int, float)):
            continue
        if old == 0:
            bad = new > 0 if direction == "down" else False
        else:
            change = (new - old) / abs(old)
            bad = change > TOLERANCE if direction == "down" else change < -TOLERANCE
        if bad:
            worse.append(key)
    return worse


def table(rows, baseline):
    keys = [k for k in COLUMNS if any(r.get(k) is not None for r in rows)]
    lines = ["| 研究 | " + " | ".join(COLUMNS[k][0] for k in keys) + " |"]
    lines.append("|" + " --- |" * (len(keys) + 1))
    for row in rows:
        base = baseline.get(row["label"])
        worse = set(compare(row, base))
        cells = []
        for key in keys:
            value = row.get(key)
            text = "—" if value is None else f"{value:.1%}" if key.endswith("_rate") else str(value)
            if base and base.get(key) is not None and key in worse:
                text += f" ⚠(基线 {base[key]})"
            cells.append(text)
        lines.append(f"| {row['label']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


# --- I/O on the Mac: docker exec into the sandbox, psql in the postgres service.


def _run(argv, timeout=60):
    done = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)
    if done.returncode != 0:
        raise RuntimeError(f"{argv[0]} {argv[1]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout


def _env():
    env = {}
    path = ROOT / ".env"
    if path.is_file():
        for line in path.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def read_folder(thread_id):
    """The research folder's JSON files, from whichever sandbox container holds it."""
    names = ["progress.json", "validation.json", "analysis.json", "judgments.json", "quality.json"]
    containers = _run(["docker", "ps", "--filter", "name=finworkbench-sandbox-", "--format", "{{.Names}}"]).split()
    for container in containers:
        find = f"find / -xdev -maxdepth 8 -type d -path '*/research/{thread_id}' 2>/dev/null | head -1"
        try:
            folder = _run(["docker", "exec", container, "sh", "-c", find]).strip()
        except RuntimeError:
            continue
        if not folder:
            continue
        files = {}
        for name in names:
            try:
                files[name] = json.loads(_run(["docker", "exec", container, "cat", f"{folder}/{name}"]))
            except (RuntimeError, json.JSONDecodeError):
                files[name] = None
        return files
    raise RuntimeError(f"research folder for {thread_id} not found in any running sandbox")


def read_usage(thread_id, run_id=None):
    from uuid import UUID
    thread_id = str(UUID(thread_id))
    env = _env()
    sql = (
        "SELECT coalesce(json_agg(json_build_object('msg_type', msg_type, 'token_usage', token_usage)), '[]') "
        f"FROM conversation_usages WHERE conversation_thread_id = '{thread_id}'"
    )
    if run_id:
        sql += f" AND conversation_response_id = '{UUID(run_id)}'"
    out = _run(
        [
            "docker", "compose", "exec", "-T", "postgres", "psql",
            "-U", env.get("DB_USER", "postgres"), "-d", env.get("DB_NAME", "postgres"),
            "-At", "-c", sql,
        ]
    )
    return json.loads(out.strip() or "[]")


def measure(thread_id, label, run_id=None):
    row = {"label": label, "thread_id": thread_id}
    row.update(folder_metrics(read_folder(thread_id)))
    usage = usage_totals(read_usage(thread_id, run_id))
    if run_id:
        row["usage_run_id"] = run_id
    row.update({k: usage[k] for k in ("calls", "input_tokens", "cache_rate", "output_tokens", "cost_usd")})
    row["by_kind"] = usage["by_kind"]
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("threads", nargs="+", help="research thread id, optionally id:label")
    parser.add_argument("--run-id", help="Restrict usage to one response UUID")
    parser.add_argument("--save", action="store_true", help="write the rows as the baseline")
    parser.add_argument("--baseline", default=str(BASELINE))
    parser.add_argument("--json", action="store_true", help="print the rows as JSON")
    args = parser.parse_args(argv)
    for item in args.threads:
        # A thread id is a UUID; anything after the first colon is the label.
        if len(item.split(":", 1)[0]) != 36:
            parser.error(f"not a thread id: {item}")
    rows = []
    for item in args.threads:
        thread_id, _, label = item.partition(":")
        rows.append(measure(thread_id, label or thread_id[:8], args.run_id))
    path = Path(args.baseline)
    baseline = json.loads(path.read_text()) if path.is_file() else {}
    if args.save:
        path.parent.mkdir(parents=True, exist_ok=True)
        baseline.update({r["label"]: r for r in rows})
        path.write_text(json.dumps(baseline, ensure_ascii=False, indent=2) + "\n")
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        print(table(rows, {} if args.save else baseline))
    return 1 if not args.save and any(compare(r, baseline.get(r["label"])) for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
