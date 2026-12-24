"""Does the verifier need its high reasoning effort? A labelled trial.

Takes delivered research folders, puts one known error into about half of the
sentences of each section, keeps only the errors the program check lets
through (those are the verifier's to find), and sends each section to the
verifier exactly as the workflow does: the same shared system prompt, evidence,
task note and role. Two efforts, each run twice, on the same drafts.

    python scripts/verifier_trial.py build --out trial.json RESEARCH_DIR [RESEARCH_DIR ...]
    # read trial.json; delete or relabel cases that are not really wrong
    python scripts/verifier_trial.py run --cases trial.json --out docs/validation/phase7-verifier.jsonl
    python scripts/verifier_trial.py report --cases trial.json --out docs/validation/phase7-verifier.jsonl

The controls are sentences a high-effort verifier passed when the research was
made, so the false-alarm comparison leans towards high effort.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

SECTIONS = ("business", "trends", "risks", "valuation", "peers")
PAIRS = [("增长", "下降"), ("上升", "下降"), ("提高", "降低"), ("增加", "减少"), ("升至", "降至"), ("高于", "低于"), ("扩大", "收窄"),
         ("改善", "恶化"), ("回升", "回落"), ("超过", "不及")]
REASON = re.compile(r"(?:主要)?(?:由于|因为|得益于|受益于|原因是|归因于)[^。；，、（）\d]{6,50}(?=[。；，])")
CAUSE = re.compile(r"[，；](?:主要)?(?:由于|因为|得益于|受益于|原因是|主要受|归因于|主因)[^。；，\d]{6,60}(?=[。；，])")
YEAR = re.compile(r"(20[12]\d)(?=\s*(?:财年|年))")
AMOUNT = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:%|亿[^\s，。；、（）()]{0,3}|倍)")


def _year(text, _others, rng):
    found = list(YEAR.finditer(text))
    if len({m[1] for m in found}) != 1:  # with two years in it, the sentence would contradict itself
        return None
    year = found[0][1]
    return YEAR.sub(str(int(year) - 1), text)


def _direction(text, _others, rng):
    # Only a word that says how a stated figure moved: "收入增长" as a topic
    # turned round often means the same.
    options = [(a, b) for a, b in PAIRS + [(b, a) for a, b in PAIRS]
               if text.count(a) == 1 and re.search(re.escape(a) + r"[^，。；]{0,14}?\d", text)]
    if not options:
        return None
    a, b = rng.choice(options)
    return text.replace(a, b)


def _swap(text, _others, rng):
    by_unit = defaultdict(list)
    for m in AMOUNT.finditer(text):
        by_unit[re.sub(r"[\d.,\s]", "", m[0])].append(m)
    pairs = [ms[:2] for ms in by_unit.values() if len({m[0] for m in ms[:2]}) == 2]
    if not pairs:
        return None
    a, b = rng.choice(pairs)
    return text[: a.start()] + b[0] + text[a.end(): b.start()] + a[0] + text[b.end():]


CHANGE = re.compile(r"增长|下降|升至|降至|增加|减少|上升|回落|回升|提高|改善")
SCOPE = [(re.compile(p), b) for p, b in (
    (r"大部分", "全部"), (r"(?<![两二三四五六化期一余的])部分(?=被|源于|归因|来自|抵消|由于|国家|客户|门店|监管|最终)", "全部"),
    (r"主要(?=由于|因为|因|来自|是因|是由|归因于|由|受|使用|反映)", "全部"), (r"(?<![不尽])可能(?=导致|影响|损害|被|受|削减|限制|推迟|缩短|失去|耗时|临时)", "必然"),
    (r"(?<=最大的)([^，。；]{2,14})之一", r"\1，没有之一"))]


def _cause(text, others, rng):
    """The reason given for one change, attached to another; each used once."""
    if not CHANGE.search(text):
        return None
    causes = [c for c in others if _used_causes[c] < REUSE and c.strip("，；") not in text]
    if not causes:
        return None
    cause = min(causes, key=lambda c: (_used_causes[c], rng.random()))
    _used_causes[cause] += 1
    return CAUSE.sub("", text, count=1).rstrip("。") + "，" + cause + "。"


_used_causes: Counter = Counter()
REUSE = 1  # sentences one cause may be attached to


def _scope(text, _others, rng):
    options = [(rx, to) for rx, to in SCOPE if len(rx.findall(text)) == 1]
    if not options:
        return None
    rx, to = rng.choice(options)
    return rx.sub(to, text)


KINDS = {"year": _year, "direction": _direction, "swap": _swap, "cause": _cause, "scope": _scope}


def build(folders, seed=7, only=()):
    from company_research.check import References, check_claims
    from company_research.evidence import paragraph_lookup

    rng = random.Random(seed)
    tally: Counter = Counter()
    drafts = []
    for folder in folders:
        folder = Path(folder)
        analysis = json.loads((folder / "analysis.json").read_text())
        company = json.loads((folder / "snapshot.json").read_text()).get("company")
        common = (folder / "briefs/common.md").read_text()
        refs = References(folder)
        paragraphs = paragraph_lookup(folder)
        # A company's own causes, wherever its report gives them.
        causes = sorted({m[0] for section in SECTIONS for c in analysis.get(section) or [] for m in REASON.finditer(str(c.get("text")))})
        for section in SECTIONS:
            claims = [{"text": c["text"], "sources": c["sources"]} for c in analysis.get(section) or [] if c.get("text") and c.get("sources")]
            brief = folder / f"briefs/{section}.md"
            if len(claims) < 3 or not brief.exists():
                continue
            wrong = {x["claim"] for x in check_claims(refs, section, claims) if x.get("claim") is not None}
            rows = []
            for i, claim in enumerate(claims):
                row = {**claim, "label": "ok"}
                if i in wrong:
                    continue
                if i % 2 == 0:
                    # The kind seen least so far goes first, so the kinds come out even.
                    for kind in sorted(only or KINDS, key=lambda k: (tally[k], rng.random())):
                        text = KINDS[kind](claim["text"], causes, rng)
                        if not text or text == claim["text"]:
                            continue
                        if any(x.get("claim") == 0 for x in check_claims(refs, section, [{**claim, "text": text}])):
                            continue  # the program finds it: not the verifier's to find
                        tally[kind] += 1
                        row = {**claim, "text": text, "label": kind, "original": claim["text"]}
                        break
                rows.append(row)
            evidence = f"{common}\n{brief.read_text()}"
            # What the workflow looked up while the section was written is part
            # of its evidence: paragraphs the sentences cite beyond the brief.
            cited = dict.fromkeys(s for row in rows for s in row["sources"] if s.split(":r")[0] not in evidence and s in paragraphs)
            if cited:
                evidence += "\n## 补充证据\n" + "\n".join(f"[{s}] {paragraphs[s]['text']}" for s in cited)
            drafts.append({"folder": str(folder.resolve()), "company": company, "section": section, "rows": rows,
                           "evidence": evidence})
    print(dict(tally), "controls", sum(r["label"] == "ok" for d in drafts for r in d["rows"]))
    return drafts


# --- sending --------------------------------------------------------------------

SCRIPT = """export const meta = { name: 'verifier-trial', description: 'one receipt' }
const got = await gate.verify({ label: args.label, evidence: args.evidence }, args.claims.map((c, i) => [i, c]), [], 1)
return got && { confirmed: [...got.confirmed], issues: got.issues, missing: got.missing }"""


class Host:
    """Answers the workflow's dispatch with one real model call, composed as
    the closed-book middleware composes it."""

    def __init__(self, effort: str):
        self.effort = effort
        self.usage: list[dict] = []

    async def agent(self, prompt, opts):
        from langchain_core.messages import HumanMessage, SystemMessage

        from ptc_agent.agent.middleware.background_subagent.workflow.validation import (
            compose_child_prompt,
            parse_schema_result,
        )
        from ptc_agent.agent.middleware.closed_book import MAX_OUTPUT_TOKENS, SHARED_SYSTEM
        from src.llms.llm import create_llm

        role = (ROOT / "src/ptc_agent/agent/prompts/templates/subagents/roles/verifier.md.j2").read_text().strip()
        body = f"{compose_child_prompt(prompt, opts['schema']).rstrip()}\n\n<your_role>\n{role}\n</your_role>"
        model = create_llm(os.environ.get("TRIAL_MODEL", "deepseek-flash"), reasoning_effort=self.effort)
        started = time.monotonic()
        reply = await model.ainvoke([SystemMessage(content=SHARED_SYSTEM), HumanMessage(content=body)], max_tokens=MAX_OUTPUT_TOKENS)
        used = dict(reply.usage_metadata or {})
        self.usage.append({"seconds": round(time.monotonic() - started, 1), "input": used.get("input_tokens"), "output": used.get("output_tokens"),
                           "cached": (used.get("input_token_details") or {}).get("cache_read")})
        text = reply.content if isinstance(reply.content, str) else "".join(b.get("text", "") for b in reply.content if isinstance(b, dict))
        ok, value, _ = parse_schema_result(text, opts["schema"])
        return value if ok else None

    def phase(self, title):
        pass

    def log(self, message):
        pass


async def _one(draft, effort, limit):
    from ptc_agent.agent.middleware.background_subagent.workflow.engine import WorkflowLimits, run_workflow_script

    host = Host(effort)
    async with limit:
        outcome = await run_workflow_script(SCRIPT, {
            "label": draft["section"], "evidence": draft["evidence"],
            "claims": [{"text": r["text"], "sources": r["sources"]} for r in draft["rows"]],
        }, host, WorkflowLimits())
    got = outcome.result if outcome.status == "completed" else None
    failed = {x["claim"]: x["problem"] for x in (got or {}).get("issues") or [] if x.get("claim") is not None}
    return {
        "answered": bool(got), "error": outcome.error, "usage": host.usage,
        "verdicts": [{"label": r["label"], "flagged": i in failed, "ruled": bool(got) and i not in got["missing"], "why": str(failed.get(i, ""))[:300]}
                     for i, r in enumerate(draft["rows"])],
    }


async def run(cases, out, efforts=("high", "low"), rounds=2):
    limit = asyncio.Semaphore(6)
    done = set()
    if out.exists():
        done = {(r["folder"], r["section"], r["effort"], r["round"]) for r in map(json.loads, out.read_text().splitlines()) if r["answered"]}

    async def job(draft, effort, n):
        key = (Path(draft["folder"]).name, draft["section"], effort, n)
        if key in done:
            return
        row = await _one(draft, effort, limit)
        with out.open("a") as f:
            f.write(json.dumps({"folder": key[0], "company": draft["company"], "section": key[1], "effort": effort, "round": n, **row}, ensure_ascii=False) + "\n")
        print(effort, n, draft["company"], draft["section"], "ok" if row["answered"] else row["error"], flush=True)

    for n in range(1, rounds + 1):
        await asyncio.gather(*(job(d, e, n) for d in cases for e in efforts))


# --- reading ---------------------------------------------------------------------


def report(cases, out):
    """Labels come from the cases file as it stands: it may have been corrected."""
    truth = {(Path(d["folder"]).name, d["section"]): [r["label"] for r in d["rows"]] for d in cases}
    found, total, use = defaultdict(Counter), defaultdict(Counter), defaultdict(list)
    for row in map(json.loads, out.read_text().splitlines()):
        labels = truth.get((row["folder"], row["section"]))
        if not labels or not row["answered"]:
            continue
        use[row["effort"]] += row["usage"]
        for label, v in zip(labels, row["verdicts"]):
            if label == "skip" or not v["ruled"]:
                continue
            for effort in (row["effort"], f"{row['effort']} #{row['round']}"):
                total[effort][label] += 1
                found[effort][label] += v["flagged"]
    result = {}
    for effort in sorted(total):
        wrong = [k for k in total[effort] if k != "ok"]
        n = sum(total[effort][k] for k in wrong)
        calls = use.get(effort) or []
        result[effort] = {
            "detected": round(sum(found[effort][k] for k in wrong) / n, 4) if n else None, "wrong": n,
            "false_alarms": round(found[effort]["ok"] / total[effort]["ok"], 4) if total[effort]["ok"] else None, "controls": total[effort]["ok"],
            "by_kind": {k: f"{found[effort][k]}/{total[effort][k]}" for k in sorted(wrong)},
            **({"median_s": sorted(c["seconds"] for c in calls)[len(calls) // 2], "output_tokens": sum(c["output"] or 0 for c in calls), "calls": len(calls)} if calls else {}),
        }
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return result


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["build", "run", "report"])
    parser.add_argument("folders", nargs="*")
    parser.add_argument("--cases")
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", help="build: only these kinds of error (comma separated), each cause used up to four times")
    args = parser.parse_args()
    if args.action == "build":
        globals()["REUSE"] = 4 if args.only else 1
        Path(args.out).write_text(json.dumps(build(args.folders, only=tuple((args.only or "").split(",")) if args.only else ()), ensure_ascii=False, indent=1))
        return
    cases = json.loads(Path(args.cases).read_text())
    if args.action == "report":
        report(cases, Path(args.out))
        return
    env = ROOT / ".env"
    if not os.environ.get("DEEPSEEK_API_KEY") and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("DEEPSEEK_API_KEY="):
                os.environ["DEEPSEEK_API_KEY"] = line.split("=", 1)[1].strip().strip("\"'")
    if not os.environ.get("DEEPSEEK_API_KEY") and "TRIAL_MODEL" not in os.environ:
        sys.exit("no DEEPSEEK_API_KEY in the environment or .env: nothing would be answered")
    asyncio.run(run(cases, Path(args.out)))


if __name__ == "__main__":
    main()
