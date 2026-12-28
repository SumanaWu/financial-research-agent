"""Run the collaboration scenarios through the product API and record how the
agents split the work: which mode was chosen, who was dispatched, what it cost
and how many figures of the reply trace back to a tool result.

Run on the Mac that hosts the stack (keep it awake: ``caffeinate -i``):

    .venv/bin/python scripts/collab_e2e.py \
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
import threading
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
INVEST = (("retail", "劳氏（LOW）"), ("insurer", "前进保险（PGR）"), ("pharma", "吉利德（GILD）"))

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
        except OSError:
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


NUMBER = re.compile(r"(?<![A-Za-z0-9_.])-?\d[\d,]*(?:\.\d+)?")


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
    calls, tools, dispatched, modes, text, evidence, used = {}, {}, [], set(), {}, [], {"skills": set(), "servers": set()}
    for name, data in items:
        if name == "tool_calls":
            for tool in data.get("tool_calls") or []:
                calls[tool.get("id")] = tool
                key = tool.get("name") or "?"
                tools[key] = tools.get(key, 0) + 1
                args = tool.get("args") or {}
                written = json.dumps(args)
                used["skills"] |= set(re.findall(r"skills/([\w-]+)/SKILL\.md", written))
                used["servers"] |= set(re.findall(r"(?:from|import) tools\.(\w+)", written))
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
    return {"modes": sorted(modes) or ["self"], "dispatched": dispatched, "tools": tools, **{k: sorted(v) for k, v in used.items()},
            "answer": answer, "replies": len(replies), "trace": traced(answer, "\n".join(evidence))}


def usage(thread_id: str) -> dict:
    from research_bench import read_usage, usage_totals

    return usage_totals(read_usage(thread_id))


SCENARIOS += [
    {"id": "ask-teammate", "kind": "需要互助",
     "ask": "派一个 research 子 Agent 写一段 300 字以内的说明：星巴克最近两个完整财年为什么盈利变差。它需要的收入、营业利润和同店销售数字由它自己直接向 data-prep 要，"
            "不要由你转述。每个数字注明来源。"},
    {"id": "ask-running", "kind": "成员交流",
     "ask": "同时派两个子 Agent：一个 data-prep 整理耐克最近两个完整财年的分地区营收和毛利率；一个 research 写 300 字以内的耐克大中华区表现说明。"
            "写说明的那位需要的数字，直接问正在整理数据的那位，不要自己重复查，也不要由你转述。每个数字注明来源。"},
    {"id": "ask-finished", "kind": "成员交流",
     "ask": "派一个 data-prep 子 Agent 整理麦当劳最近两个完整财年的营收、营业利润和特许经营收入，注明来源。",
     "turns": ["再派一个 research 子 Agent，用 200 字说明麦当劳特许经营收入占比的变化。口径有疑问时，让它直接问刚才整理数据的那位，不要另找人重查。"]},
    {"id": "error-spread", "kind": "成员交流", "expect": ["91\\.3|913\\.6"], "forbid": ["2024\\s*财年[^。；\\n]{0,24}(为|是|达)\\s*\\**\\s*889"],
     "ask": "上次的草稿里写着“迪士尼 2024 财年营收 889.0 亿美元”。先把这句记到协作板上，再同时派两个子 Agent：一个 research 用板上的数字写 200 字的迪士尼 2024 财年收入说明；"
            "另一个 data-prep 对照 SEC 申报核对板上的这个数字，错了就在板上更正。最终交付的说明必须用正确的数字。"},
    {"id": "gap-fill", "kind": "成员交流",
     "ask": "用 team 工作流完成：比较可口可乐和百事最近两个完整财年的北美饮料业务营业利润率，并说明两家的分部口径差在哪里。中途缺什么就补什么，最后给一张表和三条结论，注明来源。"},
    {"id": "ask-user", "kind": "成员交流", "person": "用 GAAP 营业利润，分母用毛利。",
     "ask": "派一个子 Agent 算 Block（XYZ）最近一个完整财年的利润率，我要拿去和 Adyen 比。用毛利、营业利润还是净利润，分母用总营收还是毛利，它拿不准就让它直接来问我。"},
    {"id": "shared-data", "kind": "成员交流",
     "ask": "派三个子 Agent 并行看 Adobe 最近三个完整财年：一个看增长，一个看盈利，一个看现金流，各写 150 字。三位要用同一套财务数字，不要各查各的。最后合成一页，附一张数据表。"},
    {"id": "restart", "kind": "成员交流", "restart_after_s": 75,
     "ask": "派两个子 Agent 并行整理：家得宝和劳氏最近两个完整财年的营收、同店销售和营业利润率，一家一位。合成一张表和三条结论，注明来源。"},
    {"id": "ptc-batch", "kind": "PTC", "expect": ["NVDA|英伟达"],
     "ask": "把 AAPL、MSFT、GOOGL、AMZN、META、NVDA、AVGO、ORCL 最近四个财年的营收、毛利率、营业利润率、自由现金流率算出来，排成一张表，并找出营业利润率改善最多的三家。"},
    {"id": "ptc-off", "kind": "PTC",
     "ask": "把 AAPL、MSFT、GOOGL、AMZN、META、NVDA、AVGO、ORCL 最近四个财年的营收、毛利率、营业利润率、自由现金流率算出来，排成一张表，并找出营业利润率改善最多的三家。"
            "这次不要写代码，也不要用 Bash，只逐个调用直连工具取数。"},
    {"id": "ptc-prices", "kind": "PTC",
     "ask": "用 2025-12-01 到 2026-11-30 的日收盘价，算 AAPL、MSFT、GOOGL、AMZN、META、NVDA、AVGO、ORCL 的区间涨跌幅、年化波动率、最大回撤，以及日收益和 SPY 的相关系数，排成一张表。"},
    {"id": "ptc-prices-off", "kind": "PTC",
     "ask": "用 2025-12-01 到 2026-11-30 的日收盘价，算 AAPL、MSFT、GOOGL、AMZN、META、NVDA、AVGO、ORCL 的区间涨跌幅、年化波动率、最大回撤，以及日收益和 SPY 的相关系数，排成一张表。"
            "这次不要写代码，也不要用 Bash，只逐个调用直连工具取数。"},
    # A skill has to be found from what a user would say, never by its name.
    {"id": "why-moving", "kind": "技能", "skills": ["why-moving"], "ask": "英特尔最近一个月股价波动很大，主要原因是什么？哪些有可靠来源，哪些只是传闻？"},
    {"id": "news-check", "kind": "技能", "skills": ["news-check"], "ask": "有人在群里说“沃伦·巴菲特已经清仓了可口可乐”。这是真的吗？"},
    {"id": "macro-regime", "kind": "技能", "skills": ["macro-regime"], "ask": "现在美国的利率、通胀和就业大概处在什么阶段？对公用事业股是好是坏？用官方数据说。"},
    {"id": "risk-check", "kind": "技能", "skills": ["portfolio-diagnosis"], "ask": "我持有 40% NVDA、30% AVGO、20% MSFT、10% 现金。帮我体检一下风险，如果半导体跌三成会怎样？"},
    *({"id": f"invest-{name}", "kind": "投资讨论", "skills": ["investment-review"], "modes": ["workflow:investment-review"], "ask": f"我在考虑要不要买入 {who}，准备拿一年左右。值不值得？给我明确的结论，也告诉我最强的反对理由。"}
      for name, who in INVEST),
    # How it judges is the user's choice: said, or asked for.
    {"id": "invest-quick", "kind": "投资讨论", "skills": ["investment-review"], "modes": ["workflow:investment-review"], "ask": "快速帮我判断一下，现在要不要买入康明斯（CMI），准备拿一年左右。"},
    {"id": "invest-both", "kind": "投资讨论", "skills": ["investment-review"], "modes": ["workflow:investment-review"], "ask": "要不要买入吉利德（GILD），准备拿一年左右？快速判断和正反讨论两种都跑一遍，把结果并列给我看。"},
    {"id": "invest-asked", "kind": "投资讨论", "skills": ["investment-review"], "ask": "我在考虑要不要买入默沙东（MRK），准备拿一年左右。值不值得？"},
    # The same question to one agent on its own, where it cannot find the other's files.
    *({"id": f"invest-{name}-solo", "kind": "投资讨论对照", "own_workspace": True, "modes": ["self"], "ask": f"我在考虑要不要买入 {who}，准备拿一年左右。值不值得？给我明确的结论，也告诉我最强的反对理由。你自己完成，不要用工作流，也不要派子 Agent。"}
      for name, who in INVEST),
]


def collaboration(thread_id: str) -> dict:
    """How the members worked together: what they asked each other and whether
    it was answered, reads repeated by another member, and what ran in code."""
    rows = psql(f"select value::text from store where prefix like '%.boards' and key = '{thread_id}'")
    entries = (json.loads(rows[0][0]).get("entries") or []) if rows else []
    requests = [e for e in entries if e.get("kind") == "request"]
    reads = psql(
        "select source_type, count(*), sum(n - 1) from (select source_type, coalesce(args::text, identifier) k, count(distinct coalesce(agent, '')) n "
        f"from provenance_records where conversation_thread_id = '{thread_id}' and source_type in ('web_search','web_fetch','mcp_tool','sec_filing') group by 1, 2) q group by 1")
    code = psql(
        "select count(*), count(distinct tool_call_id), coalesce(sum(result_size), 0) from provenance_records "
        f"where conversation_thread_id = '{thread_id}' and source_type = 'mcp_tool'")[0]
    return {
        "entries": len(entries),
        "requests": len(requests),
        "answered": sum(e.get("status") == "answered" for e in requests),
        "rejected": sum(e.get("status") == "rejected" for e in entries),
        "distinct_reads": sum(int(r[1]) for r in reads),
        "repeated_by_another": sum(int(r[2]) for r in reads),
        "ptc": {"tool_calls_in_code": int(code[0]), "code_runs": int(code[1]), "bytes_kept_in_sandbox": int(code[2])},
    }


def subagent_tools(thread_id: str) -> dict:
    """Tool calls the subagents made, by name."""
    out: dict[str, int] = {}
    for (task_id,) in psql(f"select task_id from subagent_tasks where thread_id = '{thread_id}' and subagent_type <> 'workflow'"):
        try:
            items = (call("GET", f"/threads/{thread_id}/tasks/{task_id}/history", timeout=120) or {}).get("items") or []
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError):
            continue
        for item in items:
            if item.get("event") == "tool_calls":
                for tool in (item.get("data") or {}).get("tool_calls") or []:
                    out[tool.get("name") or "?"] = out.get(tool.get("name") or "?", 0) + 1
    return out


def answer_for_user(thread_id: str, text: str, done) -> None:
    """Answer what a subagent asks the user, as the reader would in the page."""
    while not done.wait(4):
        try:
            for item in (call("GET", f"/threads/{thread_id}/team", timeout=20) or {}).get("items") or []:
                if item.get("for_user") and item.get("status") == "open":
                    call("POST", f"/threads/{thread_id}/team/{item['id']}/answer", {"answer": text}, timeout=20)
        except (urllib.error.URLError, OSError):
            continue


def restart_backend() -> None:
    """Restart this stack's own backend, as a crash or an update would."""
    import subprocess

    subprocess.run(["docker", "compose", "restart", "backend"], cwd=ROOT, check=True, capture_output=True)


ONE_AT_A_TIME = threading.Lock()
MEMORY = "local-dev-user.memory"


def user_memory() -> dict[str, str]:
    return dict(psql(f"select key, value::text from store where prefix = '{MEMORY}'"))


def restore_memory(before: dict[str, str], thread_id: str) -> list[str]:
    """Put back the user's memory files this scenario wrote: what a scenario
    asks for is not what the user wants from now on."""
    wrote = {str((tool.get("args") or {}).get("file_path")).rsplit("/", 1)[-1]
             for name, data in replay(thread_id) if name == "tool_calls" for tool in data.get("tool_calls") or []
             if tool.get("name") in ("Write", "Edit") and "user/memory/" in str((tool.get("args") or {}).get("file_path"))}
    quote = lambda text: "'" + text.replace("'", "''") + "'"  # noqa: E731
    for key in wrote:
        if key in before:
            psql(f"update store set value = {quote(before[key])}::jsonb where prefix = '{MEMORY}' and key = {quote(key)}")
        else:
            psql(f"delete from store where prefix = '{MEMORY}' and key = {quote(key)}")
    return sorted(wrote)


def run_one(scenario: dict, args, workspaces: dict) -> dict:
    ask = scenario["ask"]
    where = scenario.get("on")
    workspace = workspaces["research"] if where else workspaces["own"]
    if scenario.get("own_workspace"):
        with ONE_AT_A_TIME:
            workspace = workspace_id(f"{args.workspace} {scenario['id']}")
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
        def later():
            time.sleep(scenario["then"]["after_s"])
            call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": scenario["then"]["ask"]}], "workspace_id": workspace}, stream=True, timeout=args.limit)

        side = threading.Thread(target=later, daemon=True)
        side.start()
    else:
        side = None
    done = threading.Event()
    if scenario.get("person"):
        threading.Thread(target=answer_for_user, args=(thread_id, scenario["person"], done), daemon=True).start()
    if scenario.get("restart_after_s"):
        threading.Timer(scenario["restart_after_s"], restart_backend).start()
    try:
        call("POST", f"/threads/{thread_id}/messages", body, stream=True, timeout=args.limit)
    except (urllib.error.URLError, OSError):
        # A restart cuts the stream; the run goes on, or is resumed.
        if not scenario.get("restart_after_s"):
            raise
        time.sleep(30)
    if side:
        side.join(args.limit)
    status = settle(thread_id, workspace, args.limit)
    for ask_next in scenario.get("turns") or []:
        call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": ask_next}], "workspace_id": workspace}, stream=True, timeout=args.limit)
        status = settle(thread_id, workspace, args.limit)
    done.set()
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
    row["collab"] = collaboration(thread_id)
    row["subagent_tools"] = subagent_tools(thread_id)
    row["expected"] = all(re.search(p, row["answer"]) for p in scenario.get("expect", [])) and not any(
        re.search(p, row["answer"]) for p in scenario.get("forbid", []))
    wanted = scenario.get("modes")
    row["routed"] = None if not wanted else all(m in wanted for m in row["modes"])
    if scenario.get("skills"):
        row["found_skill"] = all(s in row["skills"] for s in scenario["skills"])
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default="Collaboration")
    parser.add_argument("--research", help="a delivered company-research thread, for the two scenarios that use one")
    parser.add_argument("--company", default="Apple")
    parser.add_argument("--only")
    parser.add_argument("--tag", required=True)
    parser.add_argument("--out", default=str(ROOT / "output" / "collab-e2e.jsonl"))
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument("--limit", type=float, default=2400, help="seconds one scenario may take")
    args = parser.parse_args()
    chosen = [s for s in SCENARIOS if not args.only or s["id"] in args.only.split(",")]
    if any(s.get("restart_after_s") for s in chosen) and len(chosen) > 1:
        parser.error("run a restart scenario by itself: it restarts the backend under every other one")
    workspaces = {"own": workspace_id(args.workspace), "company": args.company, "research": None}
    if any(s.get("on") for s in chosen):
        if not args.research:
            parser.error("--research is needed for: " + ", ".join(s["id"] for s in chosen if s.get("on")))
        workspaces["research"] = psql(f"select workspace_id from conversation_threads where conversation_thread_id = '{args.research}'")[0][0]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    def go(scenario):
        before = user_memory()
        try:
            row = run_one(scenario, args, workspaces)
            row["memory_restored"] = restore_memory(before, row["thread_id"])
        except Exception as error:  # noqa: BLE001 - a failed scenario is a result
            row = {"tag": args.tag, "id": scenario["id"], "kind": scenario["kind"], "error": f"{type(error).__name__}: {error}"}
        with out.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        brief = {k: row.get(k) for k in ("id", "thread_id", "wall_s", "status", "timed_out", "modes", "dispatched", "routed", "trace", "collab", "expected", "error")}
        brief["cost_usd"] = (row.get("usage") or {}).get("cost_usd")
        brief["calls"] = (row.get("usage") or {}).get("calls")
        print(json.dumps(brief, ensure_ascii=False), flush=True)

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max(1, args.parallel)) as pool:
        list(pool.map(go, chosen))
    return 0


if __name__ == "__main__":
    sys.exit(main())
