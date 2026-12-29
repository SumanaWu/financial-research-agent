"""The program actions any workflow can call with ``act(name, opts)``.

One set for both kinds of evidence, so a workflow is written once and works on
either: a delivered company research (its briefs, filings and figures, through
the same programs that check the report) when the run names one, and the
collaboration board otherwise. None of them calls a model.
"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import TYPE_CHECKING, Any

from ptc_agent.agent.capabilities import DATA_READ, OUTPUT_WRITE
from ptc_agent.agent.middleware.background_subagent.board import cell_of
from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
    MAX_TEAM_STEPS,
    plan_problems,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowUsageError,
)

if TYPE_CHECKING:
    from ptc_agent.agent.middleware.background_subagent.workflow.driver import (
        RunFrame,
        WorkflowDriver,
    )

MAX_CLAIMS = 60
OUTPUT_DIR = "reports"
_BAD_SEGMENT = re.compile(r"(^|/)(\.|\.\.|\.[^/]+)(/|$)")


def _claims(opts: dict[str, Any], action: str) -> list[dict[str, Any]]:
    claims = opts.get("claims")
    if not isinstance(claims, list):
        raise WorkflowUsageError(f"act('{action}', {{claims}}) needs a list of {{text, sources}}")
    return [c for c in claims[:MAX_CLAIMS] if isinstance(c, dict)]


async def evidence(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """The material on a topic: ``{id, text}``."""
    topic = str(opts.get("topic") or "").strip()
    if not topic:
        raise WorkflowUsageError("act('evidence', {topic}) needs a topic")
    if run.reads_research(frame, opts):
        qid = (await run.research_step(frame, "ask", {**opts, "question": topic[:500]}))["qid"]
        brief = await run.research_step(frame, "answer_brief", {**opts, "qid": qid})
        return {"id": qid, "text": brief["text"]}
    found = await run.board.read(topic=opts.get("only_topic"), query=None if opts.get("only_topic") else topic)
    return {"id": None, "text": found["text"]}


async def lookup(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """What the material says on what a writer lacks: ``{text, paragraphs}``."""
    needs = [str(n) for n in (opts.get("needs") or []) if str(n or "").strip()]
    if not needs:
        raise WorkflowUsageError("act('lookup', {needs}) needs a non-empty list of strings")
    if run.reads_research(frame, opts):
        return await run.research_step(frame, "supplement", {**opts, "task": opts.get("id"), "needs": needs[:6]})
    found = await run.board.read(query=" ".join(needs), limit=8000)
    return {"text": found["text"], "paragraphs": len(found["ids"])}


async def check_claims(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """Citations exist and figures match them: ``{issues, fixes}``."""
    claims = _claims(opts, "check_claims")
    if run.reads_research(frame, opts):
        return await run.research_step(frame, "check_answer", {**opts, "qid": opts.get("id"), "claims": claims})
    return await run.board.check_claims(claims)


async def render_claims(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """The checked sentences as Markdown with numbered sources: ``{file, markdown}``."""
    if not frame.card.allows(OUTPUT_WRITE):
        raise WorkflowUsageError(f"act('render_claims') needs the permission {OUTPUT_WRITE}, which this workflow's card does not hold")
    claims = _claims(opts, "render_claims")
    notes = opts.get("notes") if isinstance(opts.get("notes"), dict) else {}
    removed = [str(x) for x in notes.get("removed") or []][:40]
    gaps = [str(x) for x in notes.get("gaps") or []][:20]
    if run.reads_research(frame, opts):
        qid = opts.get("id")
        done = await run.research_step(frame, "answer", {
            **opts, "qid": qid, "claims": claims, "notes": {"checked": True, "unverified": removed, "open": gaps},
        })
        return {"file": f"{done['root']}/answers/{qid}/answer.md", "markdown": done["markdown"]}
    title = str(opts.get("title") or frame.name).strip()[:120]
    origin = await run.board.sources_of({s for c in claims for s in c.get("sources") or [] if isinstance(s, str)})
    numbers: dict[str, int] = {}
    body: list[Any] = []
    tables: dict[str, dict[str, Any]] = {}
    for claim in claims:
        marks = []
        for source in claim.get("sources") or []:
            for leads_to in origin.get(source) or [source]:
                marks.append(numbers.setdefault(leads_to, len(numbers) + 1))
        refs = "".join(f"[{n}]" for n in dict.fromkeys(marks))
        cell = cell_of(claim)
        if cell is None:
            # The writer's own reading is told from what the sources say.
            body.append(("【分析】" if claim.get("view") is True else "") + str(claim.get("text") or "").strip() + refs)
            continue
        if cell["table"] not in tables:
            tables[cell["table"]] = {"title": cell["table"], "cells": {}}
            body.append(tables[cell["table"]])
        tables[cell["table"]]["cells"].setdefault((cell["row"], cell["col"]), cell["value"] + refs)
    body = [part if isinstance(part, str) else _table(part["title"], part["cells"]) for part in body]
    parts = [f"# {title}", *body]
    disputes = await run.board.disputes({s for c in claims for s in c.get("sources") or [] if isinstance(s, str)})
    if disputes:
        parts.append("## 来源之间有出入\n" + "\n".join(f"- {x}" for x in disputes[:20]))
    if unmatched := await run.board.unmatched(claims):
        parts.append("## 这些数字不在所引的文件里（可能引错了文件，重要的请核对原文）\n" + "\n".join(f"- {x}" for x in unmatched[:20]))
    alone = set(await run.board.single_sourced({s for c in claims for s in c.get("sources") or [] if isinstance(s, str)}))
    thin = [str(c.get("text") or "").strip() for c in claims if set(c.get("sources") or []) and set(c.get("sources") or []) <= alone]
    if thin:
        parts.append("## 只有一家来源、没有得到印证\n" + "\n".join(f"- {x}" for x in thin[:20]))
    if removed:
        parts.append("## 未能核实、已去掉的内容\n" + "\n".join(f"- {x}" for x in removed))
    if gaps:
        parts.append("## 没有覆盖到的部分\n" + "\n".join(f"- {x}" for x in gaps))
    if numbers:
        parts.append("## 来源\n" + "\n".join(f"[{n}] {s}  " for s, n in numbers.items()))
    markdown = "\n\n".join(parts) + "\n"
    path = output_path(opts.get("file"), title, run.wf_task_id)
    if await run.spec.backend.awrite_text(path, markdown) is False:
        raise WorkflowHostError(f"Could not write {path}")
    return {"file": path, "markdown": markdown}


def _table(title: str, cells: dict[tuple[str, str], str]) -> str:
    """Checked cells as a Markdown table, rows and columns as first named."""
    def plain(text: str) -> str:
        return text.replace("|", "/")

    rows, cols = list(dict.fromkeys(r for r, _ in cells)), list(dict.fromkeys(c for _, c in cells))
    lines = [f"|  | {' | '.join(map(plain, cols))} |", f"| --- |{' ---: |' * len(cols)}"]
    lines += [f"| {plain(r)} | {' | '.join(plain(cells.get((r, c), '—')) for c in cols)} |" for r in rows]
    if len(cells) < len(rows) * len(cols):
        lines.append("\n— 表示没有数据，或没有通过核对。")
    return (f"**{title}**\n\n" if title else "") + "\n".join(lines)


def output_path(wanted: Any, title: str, run_id: str) -> str:
    """Where a rendered result goes: ``wanted`` when it is a plain path of the
    workspace, else a name made from the title. Never a hidden folder, and
    never the research folders, whose reports are sealed."""
    if wanted:
        path = str(wanted).strip()
        if path.startswith("/") or _BAD_SEGMENT.search(path) or path.split("/", 1)[0] == "research" or len(path) > 200:
            raise WorkflowUsageError(f"'{path}' is not a place a workflow can write to: give a path such as {OUTPUT_DIR}/name.md")
        return path if path.endswith(".md") else f"{path}.md"
    slug = re.sub(r"[^\w-]+", "-", unicodedata.normalize("NFKC", title)).strip("-_")[:40] or "result"
    return f"{OUTPUT_DIR}/{slug}-{run_id}.md"


async def board_read(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    return await run.board.read(
        ids=[str(i) for i in opts.get("ids") or []], steps=[str(s) for s in opts.get("steps") or []],
        run=run.wf_task_id if opts.get("steps") else None, topic=opts.get("topic"), query=opts.get("query"),
        limit=int(opts.get("limit") or 24_000),
    )


async def board_post(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    def rows(key: str) -> list[Any]:
        value = opts.get(key)
        return value[:60] if isinstance(value, list) else []

    return await run.board.post(
        author=str(opts.get("author") or frame.name)[:80], step=str(opts["step"])[:60] if opts.get("step") else None, run=run.wf_task_id,
        findings=rows("findings"), files=rows("files"), needs=rows("needs"), conflicts=rows("conflicts"), decisions=rows("decisions"),
    )


async def capabilities(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """Who and what a plan can name in this run, as text for the planner."""
    from ptc_agent.agent.capabilities import SUBAGENT_CARDS

    # A role that only works inside the research pipeline is no use to a plan.
    roles = [r for r in run.spec.dispatcher.subagent_types if r not in PIPELINE_ROLES]
    cards = [c for c in await run.workflow_cards() if c.name not in ("team", frame.name)]
    lines = ["## 可以派的角色（by 填名字）"]
    for role in roles:
        card = SUBAGENT_CARDS.get(role)
        lines.append(f"- {role}：{card.purpose if card else run.role_description(role)}" + (f" 不做：{card.avoid_when}" if card and card.avoid_when else ""))
    if cards:
        lines.append("## 可以调用的现成流程（by 填 workflow:<名字>，参数放在 with）")
        lines += [f"- {c.name}：{c.use_when} 参数：{sorted((c.params.get('properties') or {}))}" for c in cards]
    return {"text": "\n".join(lines), "roles": roles, "workflows": [c.name for c in cards]}


#: Subagents whose evidence is a research folder's own briefs, and the one
#: only the program sends.
PIPELINE_ROLES = frozenset({"sec-analyst", "valuation-analyst", "research-editor"})


async def check_plan(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """Every problem of a plan a model wrote: ``{ok, problems}``."""
    known = await capabilities(run, frame, {})
    problems = plan_problems(
        opts.get("plan"), roles=set(run.spec.dispatcher.subagent_types), workflows=set(known["workflows"]), max_steps=MAX_TEAM_STEPS,
    )
    return {"ok": not problems, "problems": problems}


async def show_plan(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """Tell the run's viewer which steps there are and what each waits for."""
    steps = [s for s in opts.get("steps") or [] if isinstance(s, dict) and s.get("id")][:MAX_TEAM_STEPS * 2]
    inner = f"{frame.name} › " if frame.depth else ""
    await run.show_plan([{
        "id": inner + str(s["id"])[:60], "title": inner + str(s.get("title") or s["id"])[:120], "by": str(s.get("by") or "")[:60],
        "needs": [inner + str(n)[:60] for n in (s.get("needs") or [])[:MAX_TEAM_STEPS]],
    } for s in steps])
    return {"ok": True}


async def data(run: "WorkflowDriver", frame: "RunFrame", opts: dict[str, Any]) -> dict[str, Any]:
    """One of the server's data calls, as code in the sandbox gets it from
    ``tools.*``: ``{data, count, source, ...}`` or ``{error, detail}``. The
    program collects what a step needs without a model writing the code."""
    from src.server.services import open_data

    if not frame.card.allows(DATA_READ):
        raise WorkflowUsageError(f"act('data') needs the permission {DATA_READ}, which this workflow's card does not hold")
    name, args = str(opts.get("call") or ""), opts.get("args")
    if name not in open_data.CALLS:
        raise WorkflowUsageError(f"act('data', {{call, args}}): '{name}' is not a call (available: {', '.join(open_data.CALLS)})")
    # Through JSON, as the sandbox's copy comes: dates and exact numbers as text.
    answer = await open_data.call(name, args if isinstance(args, dict) else {}, run.spec.base_configurable.get("user_id"))
    return json.loads(json.dumps(answer, default=str))


ACTIONS = {
    "evidence": evidence, "lookup": lookup, "check_claims": check_claims, "render_claims": render_claims,
    "board_read": board_read, "board_post": board_post, "capabilities": capabilities, "check_plan": check_plan,
    "show_plan": show_plan, "data": data,
}
