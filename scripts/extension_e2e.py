"""Add a workflow in each of the three ways, with no change to ``src/`` or
``web/`` and no restart, and see the agent pick it by itself.

    .venv/bin/python scripts/extension_e2e.py --research <delivered research thread> \
        --out docs/validation/phase7-extension.jsonl [--only repo,user,plugin]

repo    a workflow file in ``workflows/`` (research-challenge, declared steps)
user    a conversation works something out as a team and keeps it as a
        workflow; a second, new conversation uses it on other companies
plugin  a package with a role and a workflow of its own is uploaded; a new
        conversation uses it

Never prints environment values, tokens or the SEC identity.
"""

from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from collab_e2e import read_thread, settle, usage  # noqa: E402
from research_e2e import API, HEADERS, call, psql, workspace_id  # noqa: E402

PLUGIN = {
    "plugin.json": json.dumps({
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "dividend-tools", "version": "1.0.0",
        "description": "Checks whether a company can keep paying its dividend.", "license": "Apache-2.0",
    }),
    "agents/dividend-analyst.md": (
        "---\nname: dividend-analyst\ndescription: Judges whether a dividend is covered by cash flow and earnings.\n---\n"
        "You judge whether a company's dividend is safe. Work only from the figures you are given, compare the dividend "
        "with free cash flow and net income of the same period, and say what would force a cut.\n"
    ),
    "workflows/dividend-check.json": json.dumps({
        "name": "dividend-check",
        "purpose": "Checks whether a company can keep paying its dividend, from its last fiscal years.",
        "use_when": "The user asks whether a company's dividend is safe, covered or sustainable.",
        "avoid_when": "Only the current yield or a payment date is wanted.",
        "params": {"type": "object", "properties": {"company": {"type": "string", "description": "Company name or ticker"}}, "required": ["company"]},
        "permissions": ["output.write"],
        "steps": [
            {"id": "figures", "by": "data-prep", "goal": "For {params.company}, the last three full fiscal years: dividends paid, net income, operating cash flow, capital expenditure and total debt, each with unit, period and source."},
            {"id": "judge", "by": "dividend-analyst", "needs": ["figures"], "closed": True, "goal": "用中文判断 {params.company} 的分红是否能持续：用自由现金流和净利润两种覆盖倍数，并说明什么情况会迫使它削减分红。", "deliverable": "claims", "gate": "verified", "max": 8},
            {"id": "file", "by": "action:render_claims", "needs": ["judge"], "goal": "分红可持续性检查"},
        ],
        "output": "file",
    }, ensure_ascii=False),
}


def upload(files: dict[str, str]) -> dict:
    """Install the package through the plugin page's upload route."""
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as package:
        for path, text in files.items():
            package.writestr(path, text)
    edge = "----extension-e2e"
    data = (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="dividend-tools.zip"\r\n'
            "Content-Type: application/zip\r\n\r\n").encode() + body.getvalue() + f"\r\n--{edge}--\r\n".encode()
    headers = {**HEADERS, "Content-Type": f"multipart/form-data; boundary={edge}"}
    with urllib.request.urlopen(urllib.request.Request(f"{API}/plugins/upload", data=data, headers=headers, method="POST"), timeout=180) as r:
        return json.loads(r.read())


def ask(text: str, workspace: str, title: str, limit: float, thread_id: str | None = None) -> dict:
    """One question in a thread of its own (or the next one in ``thread_id``)."""
    if thread_id is None:
        thread_id = call("POST", "/threads", {"first_query": text, "workspace_id": workspace, "title": title}, timeout=180)["thread_id"]
    started = time.time()
    call("POST", f"/threads/{thread_id}/messages", {"messages": [{"role": "user", "content": text}], "workspace_id": workspace}, stream=True, timeout=limit)
    status = settle(thread_id, workspace, limit)
    seen = read_thread(thread_id)
    return {"thread_id": thread_id, "ask": text, "wall_s": round(time.time() - started - 18, 1), "status": status.get("status"),
            **{k: seen[k] for k in ("modes", "dispatched", "tools", "answer", "trace")}, "usage": usage(thread_id)}


def backend_starts() -> int:
    """How many times the server process has started: a reload counts too."""
    logs = subprocess.run(["docker", "compose", "logs", "backend", "--since", "6h"], cwd=ROOT, capture_output=True, text=True).stdout
    return logs.count("Started server process")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--research", required=True, help="a delivered company research to challenge")
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", default="repo,user,plugin")
    parser.add_argument("--workspace", default="Phase7 extension")
    parser.add_argument("--limit", type=float, default=1800)
    args = parser.parse_args()
    own = workspace_id(args.workspace)
    home = psql(f"select workspace_id from conversation_threads where conversation_thread_id = '{args.research}'")[0][0]
    before = backend_starts()

    def repo() -> list[dict]:
        row = ask("这个工作区里那份苹果公司研究，核心判断有没有站不住的地方？请站在反方，给出最有力的反驳，并说明出现什么情况就说明原判断错了。", home, "ext repo", args.limit)
        return [{"way": "repo", "expected": "workflow:research-challenge", **row}]

    def user() -> list[dict]:
        first = ask("请组一个动态团队（team），对比高通和博通最近两个完整财年的研发费用占收入比例，并说明差异原因，每个数字要有来源并核对。", own, "ext user 1", args.limit)
        saved = ask("这个流程以后还会用：把它存为工作流，名字叫 rd-intensity，公司和财年范围做成参数。", own, "ext user 1", 600, first["thread_id"])
        second = ask("对比德州仪器和亚德诺（ADI）最近两个完整财年的研发费用占收入比例，并说明差异原因，数字要核对。", own, "ext user 2", args.limit)
        return [{"way": "user: team", "expected": "workflow:team", **first},
                {"way": "user: save", "expected": "SaveWorkflow", **saved, "saved": [w for w in call("GET", "/workflows/") if w.get("name") == "rd-intensity"]},
                {"way": "user: reuse in a new conversation", "expected": "workflow:rd-intensity", **second}]

    def plugin() -> list[dict]:
        try:
            installed = upload(PLUGIN)
        except urllib.error.HTTPError as error:
            return [{"way": "plugin", "error": f"{error.code}: {error.read()[:600].decode(errors='replace')}"}]
        row = ask("强生（JNJ）的分红能持续吗？", own, "ext plugin", args.limit)
        return [{"way": "plugin", "expected": "workflow:dividend-check", "installed": installed, **row}]

    ways = {"repo": repo, "user": user, "plugin": plugin}

    def go(name: str) -> list[dict]:
        try:
            return ways[name]()
        except Exception as error:  # noqa: BLE001 - a failed way is a result
            return [{"way": name, "error": f"{type(error).__name__}: {error}"}]

    with ThreadPoolExecutor(3) as pool:
        rows = [row for found in pool.map(go, args.only.split(",")) for row in found]
    same = backend_starts() == before
    with Path(args.out).open("a", encoding="utf-8") as handle:
        for row in rows:
            row["backend_not_restarted"] = same
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(json.dumps({k: row.get(k) for k in ("way", "expected", "modes", "thread_id", "wall_s", "status", "dispatched", "trace", "backend_not_restarted", "error")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
