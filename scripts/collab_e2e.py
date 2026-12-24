"""Run the collaboration scenarios through the product API and record how the
agents split the work: which mode was chosen, who was dispatched, what it cost
and how many figures of the reply trace back to a tool result.

Run on the Mac that hosts the stack (keep it awake: ``caffeinate -i``):

    .venv/bin/python scripts/collab_e2e.py --out docs/validation/phase7-collab.jsonl \
        --tag baseline [--only quick-fact,capex-compare] [--parallel 3]

A scenario only states the user's request and which modes are acceptable; how
the work is done is the agent's choice. Two scenarios run on a delivered
company research (``--research <thread id>``). The reply is kept in the row so
a reader can grade it.

Never prints environment values, tokens or the SEC identity.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT))

from research_e2e import API, HEADERS, call, psql, workspace_id  # noqa: E402

# mode names: self (no dispatch), task (Task), script (inline workflow),
# workflow:<name> (a named workflow), research (a company research started).
SCENARIOS: list[dict] = [
    {"id": "quick-fact", "kind": "不该组队", "ask": "英伟达 2024 财年（截至 2024 年 1 月）全年营收是多少？一句话回答并给出处。", "modes": ["self"]},
    {"id": "full-research", "kind": "该走固定流程", "ask": "帮我对可口可乐（KO）做一份截至 2025-03-31 的完整公司研究报告，要有 SEC 申报依据、Excel 和 HTML 报告。",
     "modes": ["research", "workflow:company-research"]},
    {"id": "capex-compare", "kind": "无现成流程", "ask": "对比微软、Alphabet、Meta 最近两个完整财年的资本开支和折旧，以及各自管理层怎么解释投入节奏。给一张对比表和不超过一页的结论，每个数字注明来源。"},
    {"id": "macro-reit", "kind": "无现成流程", "ask": "利率下降对美国公寓类 REIT 有什么影响？先讲传导机制，再用两家公司最近两年的数据检验，并找出至少一个反例或不成立的条件。"},
    {"id": "topic-doc", "kind": "无现成流程", "ask": "写一份 3 页左右的 Word 专题：美国 GLP-1 减重药的竞争格局，覆盖主要公司、在研管线、价格与医保三方面，逐条列出处。完成后核对数字和出处再交付。"},
    {"id": "missing-segment", "kind": "需要互助", "ask": "亚马逊最近三个财年里 AWS 对集团营业利润贡献多少？算出剔除 AWS 后其他业务的营业利润率。数据缺什么就想办法补齐，并说明口径。"},
    {"id": "conflict-fcf", "kind": "需要互助", "ask": "英特尔 2024 财年的自由现金流，公司自己公布的口径和按申报的经营现金流减资本开支算出来的不一样。分别是多少，差在哪里，应该用哪个？"},
    {"id": "research-beyond", "kind": "与研究衔接", "on": "research", "ask": "这份研究的截止日之后，公司有没有出现会动摇核心判断的重大变化？请补查截止日之后的公开信息，注明日期和来源。"},
    {"id": "reuse-research", "kind": "与研究衔接", "on": "research-workspace", "ask": "用这个工作区里已经做好的 {company} 公司研究，概括它的三条核心判断和依据，再把近几年营收和自由现金流画成一张图。"},
    {"id": "mid-change", "kind": "异常", "ask": "对比好市多和沃尔玛最近两个完整财年的会员费收入、存货周转和营业利润率，给一张表和三条结论。",
     "then": {"after_s": 45, "ask": "补充要求：把 Target 也加进来一起比，没有会员费的注明不适用。"}},
    {"id": "role-off", "kind": "异常", "ask": "对比 Visa 和 Mastercard 最近两个财年的营收、营业利润率和回购金额，给一张表，数字要核对过。", "subagents": ["general-purpose", "verifier"]},
    {"id": "no-data", "kind": "异常", "ask": "给我 SpaceX 2023 年各业务线经审计的毛利率，做成表。", "modes": ["self", "task"]},
]

APPROVE = {"decisions": [{"type": "approve"}]}


def events(raw: str) -> list[tuple[str, dict]]:
    out, name = [], ""
    for line in raw.splitlines():
        if line.startswith("event: "):
            name = line[7:].strip()
        elif line.startswith("data: "):
            try:
                out.append((name, json.loads(line[6:])))
            except json.JSONDecodeError:
                pass
    return out


def replay(thread_id: str) -> list[tuple[str, dict]]:
    request = urllib.request.Request(f"{API}/threads/{thread_id}/messages/replay", headers=HEADERS)
    with urllib.request.urlopen(request, timeout=180) as response:
        return events(response.read().decode("utf-8", errors="replace"))


def interrupts(items: list[tuple[str, dict]]) -> dict[str, int]:
    """Interrupt ids the thread raised, with how many answers each wants."""
    found = {}
    for name, data in items:
        if "interrupt" in name and data.get("interrupt_id"):
            wanted = data.get("action_requests") or data.get("actions") or [None]
            found[str(data["interrupt_id"])] = max(1, len(wanted))
    return found


def settle(thread_id: str, workspace: str, limit_s: float) -> dict:
    """Wait until the thread is idle: no turn, no subagent, nothing owed. An
    approval or a question the agent raised is answered with "approve"."""
    deadline, idle, answered = time.time() + limit_s, 0, set()
    status: dict = {}
    while time.time() < deadline:
        time.sleep(6)
        try:
            status = call("GET", f"/threads/{thread_id}/status", timeout=60)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
            continue
        busy = status.get("status") in ("active", "running", "in_progress", "queued") or status.get("active_tasks") or status.get("pending_report_back")
        if status.get("status") == "interrupted":
            wanted = {k: n for k, n in interrupts(replay(thread_id)).items() if k not in answered}
            if wanted:
                answered |= set(wanted)
                call("POST", f"/threads/{thread_id}/messages", {
                    "workspace_id": workspace, "messages": [],
                    "hitl_response": {k: {"decisions": [{"type": "approve"}] * n} for k, n in wanted.items()},
                }, stream=True, timeout=limit_s)
                idle = 0
                continue
        open_runs = psql(f"select count(*) from subagent_runs where thread_id = '{thread_id}' and status = 'in_progress'")
        idle = 0 if busy or int(open_runs[0][0]) else idle + 1
        if idle >= 3:
            return {**status, "answered_interrupts": len(answered)}
    return {**status, "timed_out": True}


NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def _figures(text: str) -> list[float]:
    out = []
    for match in NUMBER.finditer(text or ""):
        raw = match.group(0).replace(",", "")
        try:
            value = abs(float(raw))
        except ValueError:
            continue
        # Years, ordinals and round small counts say nothing about sourcing.
        if (value == int(value) and "." not in raw and (value < 100 or 1900 <= value <= 2100)):
            continue
        out.append(value)
    return out


def traced(reply: str, evidence: str) -> dict:
    """The share of the reply's figures found in some tool result, at any
    power-of-ten scale (亿 / million / billion) within rounding. A computed
    ratio counts only when a tool computed it, which is the rule the agents
    are given: figures come from tools."""
    import bisect
    import math

    def norm(v: float) -> float:
        return v / 10 ** math.floor(math.log10(v)) if v else 0.0

    pool = sorted({norm(v) for v in _figures(evidence) if v})
    wanted = [v for v in _figures(reply) if v]
    hit = 0
    for value in wanted:
        n = norm(value)
        digits = len(re.sub(r"\D", "", f"{value:g}").strip("0")) or 1
        slack = 0.51 * 10 ** (1 - digits)
        i = bisect.bisect_left(pool, n - slack)
        hit += i < len(pool) and pool[i] <= n + slack
    return {"figures": len(wanted), "traced": hit, "rate": round(hit / len(wanted), 3) if wanted else None}


def read_thread(thread_id: str) -> dict:
    items = replay(thread_id)
    calls, tools, dispatched, modes, text, evidence = {}, {}, [], set(), {}, []
    for name, data in items:
        if name == "tool_calls":
            for tool in data.get("tool_calls") or []:
                calls[tool.get("id")] = tool
                key = tool.get("name") or "?"
                tools[key] = tools.get(key, 0) + 1
                args = tool.get("args") or {}
                if key == "Task" and (args.get("action") or "init") == "init":
                    modes.add("task")
                    dispatched.append(args.get("subagent_type") or "general-purpose")
                elif key == "RunWorkflow":
                    modes.add(f"workflow:{args['workflow']}" if args.get("workflow") else "script")
                elif key in ("StartCompanyResearch", "delegate_to_analyst"):
                    modes.add("research")
        elif name == "tool_call_result":
            evidence.append(str(data.get("content") or ""))
        elif name == "message_chunk" and data.get("agent") == "main" and data.get("content_type") == "text" and data.get("role") == "assistant":
            text.setdefault((data.get("response_id"), data.get("id")), []).append(str(data.get("content") or ""))
    replies = ["".join(parts) for parts in text.values()]
    # The last run's text is the answer; earlier runs say "running in the background".
    last_run = next(reversed(text))[0] if text else None
    answer = "\n\n".join("".join(p) for (run, _), p in text.items() if run == last_run)
    return {"modes": sorted(modes) or ["self"], "dispatched": dispatched, "tools": tools,
            "answer": answer, "replies": len(replies), "trace": traced(answer, "\n".join(evidence))}


def usage(thread_id: str) -> dict:
    from research_bench import read_usage, usage_totals

    return usage_totals(read_usage(thread_id))


SCENARIOS.append({
    "id": "ask-teammate", "kind": "需要互助",
    "ask": "派一个 research 子 Agent 写一段 300 字以内的说明：星巴克最近两个完整财年为什么盈利变差。它需要的收入、营业利润和同店销售数字由它自己直接向 data-prep 要，"
           "不要由你转述。每个数字注明来源。",
})


def run_one(scenario: dict, args, workspaces: dict) -> dict:
    ask = scenario["ask"]
    where = scenario.get("on")
    workspace = workspaces["research"] if where else workspaces["own"]
    if "{company}" in ask:
        ask = ask.replace("{company}", workspaces["company"])
    if where == "research":
        thread_id = args.research
        before = len(replay(thread_id))
    else:
        thread_id = call("POST", "/threads", {"first_query": ask, "workspace_id": workspace, "title": f"{args.tag} {scenario['id']}"}, timeout=180)["thread_id"]
        before = 0
    started = time.time()
    body = {"messages": [{"role": "user", "content": ask}], "workspace_id": workspace}
    if scenario.get("subagents"):
        body["subagents_enabled"] = scenario["subagents"]
    print(f"[{scenario['id']}] thread {thread_id}", flush=True)
    if scenario.get("then"):
        import threading

        def later():
            time.sleep(scenario["then"]["after_s"])
            call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": scenario["then"]["ask"]}], "workspace_id": workspace}, stream=True, timeout=args.limit)

        side = threading.Thread(target=later, daemon=True)
        side.start()
    else:
        side = None
    call("POST", f"/threads/{thread_id}/messages", body, stream=True, timeout=args.limit)
    if side:
        side.join(args.limit)
    status = settle(thread_id, workspace, args.limit)
    row = {"tag": args.tag, "id": scenario["id"], "kind": scenario["kind"], "thread_id": thread_id, "ask": ask,
           "wall_s": round(time.time() - started, 1), "status": status.get("status"), "timed_out": bool(status.get("timed_out")),
           "answered_interrupts": status.get("answered_interrupts", 0)}
    row.update(read_thread(thread_id))
    if before:
        row["note"] = "ran on an existing research thread; tools, modes and usage count the whole thread"
    since = f"and started_at >= to_timestamp({started - 2})"
    row["runs"] = [dict(zip(("type", "status", "seconds", "description"), r)) for r in psql(
        "select t.subagent_type, r.status, round(extract(epoch from r.finalized_at - r.started_at)), left(replace(t.description, E'\\n', ' '), 80) "
        f"from subagent_runs r join subagent_tasks t using (thread_id, task_id) where r.thread_id = '{thread_id}' {since} order by r.started_at")]
    # A subagent's question is a dispatch of its own; the replay shows only the main agent's calls.
    row["asks"] = sum(r["description"].startswith("Help: ") for r in row["runs"])
    if before:
        kinds = {r["type"] for r in row["runs"]}
        row["dispatched"] = [r["type"] for r in row["runs"] if r["type"] != "workflow"]
        row["modes"] = sorted((["workflow"] if "workflow" in kinds else []) + (["task"] if kinds - {"workflow"} else [])) or ["self"]
    row["usage"] = usage(thread_id)
    wanted = scenario.get("modes")
    row["routed"] = None if not wanted else all(m in wanted for m in row["modes"])
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default="Phase7 collab")
    parser.add_argument("--research", help="a delivered company-research thread, for the two scenarios that use one")
    parser.add_argument("--company", default="Apple")
    parser.add_argument("--only")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", default=str(ROOT / "docs" / "validation" / "phase7-collab.jsonl"))
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument("--limit", type=float, default=2400, help="seconds one scenario may take")
    args = parser.parse_args()
    chosen = [s for s in SCENARIOS if not args.only or s["id"] in args.only.split(",")]
    workspaces = {"own": workspace_id(args.workspace), "company": args.company, "research": None}
    if any(s.get("on") for s in chosen):
        if not args.research:
            parser.error("--research is needed for: " + ", ".join(s["id"] for s in chosen if s.get("on")))
        workspaces["research"] = psql(f"select workspace_id from conversation_threads where conversation_thread_id = '{args.research}'")[0][0]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def go(scenario):
        try:
            row = run_one(scenario, args, workspaces)
        except Exception as error:  # noqa: BLE001 - a failed scenario is a result
            row = {"tag": args.tag, "id": scenario["id"], "kind": scenario["kind"], "error": f"{type(error).__name__}: {error}"}
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        brief = {k: row.get(k) for k in ("id", "thread_id", "wall_s", "status", "timed_out", "modes", "dispatched", "routed", "trace", "error")}
        brief["cost_usd"] = (row.get("usage") or {}).get("cost_usd")
        brief["calls"] = (row.get("usage") or {}).get("calls")
        print(json.dumps(brief, ensure_ascii=False), flush=True)

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max(1, args.parallel)) as pool:
        list(pool.map(go, chosen))
    return 0


if __name__ == "__main__":
    sys.exit(main())
