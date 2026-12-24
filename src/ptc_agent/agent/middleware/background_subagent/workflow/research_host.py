"""The ``research()`` workflow host function: fixed company-research program steps.

A workflow calls ``research('collect')`` and friends instead of asking a model
to type shell commands. The host owns every argument: the research folder comes
from the thread (or from a delivered research of the same workspace, resolved
by the server), the SEC identity from the thread's server-side metadata, and
only the actions below can run, each only for a workflow whose card holds the
permission it needs. Producing a research (collect, prepare, finalize) is the
shipped pipeline's alone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shlex
import time
from typing import Any

from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowHostError,
    WorkflowUsageError,
)
from ptc_agent.agent.capabilities import (
    EVIDENCE_READ,
    OUTPUT_WRITE,
    PERMISSIONS,
    RESEARCH_PRODUCE,
)
from src.company_research.core import ANALYSIS_SECTIONS as _BASE
from src.company_research.core import OPTIONAL_SECTIONS as _OPTIONAL
from src.company_research.briefs import needs_path

# Action -> sandbox timeout in seconds.
RESEARCH_ACTIONS: dict[str, int] = {
    "collect": 900,
    "collect_peer": 600,
    "prepare": 600,
    "check": 180,
    "supplement": 120,
    "ask": 120,
    "check_answer": 120,
    "answer": 120,
    "memo_brief": 120,
    "check_memo": 120,
    "convert_memo": 180,
    "memo": 300,
    "finalize": 300,
}
# Host-only actions, no sandbox command: read a brief the program wrote, and
# save or read back a stage of the workflow's own work (for resuming a run).
READ_ACTIONS = ("brief", "save", "stage", "answer_brief", "memo_text", "scope")
#: The permission each action needs. Reading includes the program's own checks
#: and lookups, which write only drafts; what a reader sees needs the other.
ACTION_PERMISSION: dict[str, str] = {
    **dict.fromkeys(("collect", "collect_peer", "prepare", "check", "finalize", "save", "stage", "scope"), RESEARCH_PRODUCE),
    **dict.fromkeys(("brief", "ask", "answer_brief", "supplement", "check_answer", "memo_brief", "memo_text", "check_memo"), EVIDENCE_READ),
    **dict.fromkeys(("answer", "memo", "convert_memo"), OUTPUT_WRITE),
}
# Steps shown on the result card; check and brief run inside "analysis".
TRACKED_ACTIONS = ("collect", "collect_peer", "prepare", "finalize")
ANALYSIS_SECTIONS = _BASE + _OPTIONAL
_BRIEF_NAME = re.compile(r"^(common|[a-z]+|review-J\d{1,3})$")
MAX_BRIEF_CHARS = 400_000
MAX_QUALITY_CHARS = 200_000
MAX_STAGE_CHARS = 600_000
_STAGE_KEY = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_QID = re.compile(r"^q\d{10,16}$")
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_QUESTION_CHARS = 500
MAX_ANSWER_CLAIMS = 12
MAX_MEMO_CLAIMS = 40
MEMO_FORMATS = ("docx", "pdf")
MEMO_PARTS = ("business", "valuation", "risks", "thesis")
MEMO_SECTIONS = ("thesis", "business", "financials", "valuation", "risks", "watch")
MAX_NEEDS = 6
MAX_NEED_CHARS = 300
MAX_JUDGMENTS = 12
MAX_CLAIMS = 60
MAX_CLAIM_CHARS = 2000
MAX_REFS = 128
_OUTPUT_TAIL = 800


def research_root(thread_id: str) -> str:
    return f"research/{thread_id}"


def _sources(refs):
    if len(refs) > MAX_REFS or any(not isinstance(r, str) or len(r) > 200 for r in refs):
        raise WorkflowUsageError("Invalid citation or more than 128 sources. Split the claim.")
    return list(dict.fromkeys(refs))


def _clean_claims(value: Any) -> list[dict[str, Any]] | None:
    """Shape-check one section; content checks happen in ``finalize``."""
    if not isinstance(value, list):
        return None
    claims = []
    for claim in value[:MAX_CLAIMS]:
        if not isinstance(claim, dict):
            continue
        text, refs = claim.get("text"), claim.get("sources")
        if not isinstance(text, str) or not isinstance(refs, list):
            continue
        claims.append(
            {
                "text": text[:MAX_CLAIM_CHARS],
                "sources": _sources(refs),
            }
        )
    return claims


def _clean_judgments(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    cleaned = []
    for item in value[:MAX_JUDGMENTS]:
        if not isinstance(item, dict):
            continue
        cleaned.append(
            {
                key: (
                    _sources(item[key])
                    if key == "sources" and isinstance(item.get(key), list)
                    else str(item[key])[:MAX_CLAIM_CHARS]
                )
                for key in ("base_id", "statement", "verdict", "reason", "proposed_statement", "sources")
                if key in item and item[key] is not None
            }
        )
    return cleaned


def _sandbox_paths(backend: Any, project: Any) -> tuple[str | None, str | None, str | None]:
    """(workspace dir, PYTHONPATH, xlsx scripts dir) when a real sandbox backs the run."""
    # RunWorkflow hands over the composite filesystem backend, whose .sandbox
    # is the SandboxBackend adapter; the PTCSandbox with the layout is one
    # level further down. Unwrap until something knows its workspace.
    sandbox = getattr(backend, "sandbox", None)
    for _ in range(3):
        if sandbox is None or callable(getattr(sandbox, "workspace", None)):
            break
        sandbox = getattr(sandbox, "sandbox", None)
    if sandbox is None or not callable(getattr(sandbox, "workspace", None)):
        return None, None, None
    try:
        layout = sandbox.workspace(project)
        computer = sandbox.layout
        pythonpath = ":".join(layout.pythonpath(computer))
        return layout.workspace, pythonpath, f"{computer.skills}/xlsx/scripts"
    except Exception:  # noqa: BLE001 - no sandbox layout means no paths
        return None, None, None


def build_command(
    action: str,
    root: str,
    *,
    workspace: str | None,
    pythonpath: str | None,
    xlsx_scripts: str | None,
    base_root: str | None = None,
    cik: str | None = None,
    task: str | None = None,
    qid: str | None = None,
    memo_format: str | None = None,
) -> str:
    parts = []
    if workspace:
        parts.append(f"cd {shlex.quote(workspace)}")
    if pythonpath:
        parts.append(f"export PYTHONPATH={shlex.quote(pythonpath)}${{PYTHONPATH:+:$PYTHONPATH}}")
    argv = ["python3", "-m", "company_research.cli", action, "--root", root]
    if action == "prepare" and xlsx_scripts:
        argv += ["--xlsx-scripts", xlsx_scripts]
    if action == "prepare" and base_root:
        argv += ["--base-root", base_root]
    if action == "collect_peer" and cik:
        argv += ["--cik", cik]
    if action in ("supplement", "check", "check_memo") and task:
        argv += ["--task", task]
    if action in ("ask", "check_answer", "answer") and qid:
        # The CLI names the first step "question".
        argv[3] = "question" if action == "ask" else action
        argv += ["--qid", qid]
    if action in ("memo", "convert_memo") and memo_format:
        argv += ["--format", memo_format]
    parts.append(" ".join(shlex.quote(a) for a in argv))
    return " && ".join(parts)


def parse_output(output: str) -> dict[str, Any] | None:
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                return value
    return None


async def run_research_action(
    *,
    backend: Any,
    project: Any,
    source: str,
    scope: dict[str, Any] | None,
    thread_id: str,
    action: str,
    opts: dict[str, Any],
    run_id: str | None = None,
    permissions: Any = None,
) -> dict[str, Any]:
    if action not in RESEARCH_ACTIONS and action not in READ_ACTIONS:
        raise WorkflowUsageError(
            f"research(action): unknown action '{action}'. "
            f"Available: {', '.join([*RESEARCH_ACTIONS, *READ_ACTIONS])}"
        )
    held = permissions if permissions is not None else (PERMISSIONS if source == "builtin" else ())
    needed = ACTION_PERMISSION[action]
    # A memo keeps its handoff note among the stages; nothing else there is its own.
    note = action == "save" and str(opts.get("key") or "").startswith("memo-") and OUTPUT_WRITE in held
    if needed not in held and not note:
        raise WorkflowUsageError(f"research('{action}') needs the permission {needed}, which this workflow's card does not hold")
    if needed == RESEARCH_PRODUCE and not note and source != "builtin":
        raise WorkflowUsageError(f"research('{action}') is only for the workflows shipped with the product")
    if scope is None:
        raise WorkflowUsageError(
            "research() needs a company research: run it in a company-research thread, or name a "
            "delivered one of this workspace with the param 'research'"
        )
    root = research_root(thread_id)
    base_thread = scope.get("base_thread_id")

    if action == "brief":
        return await _read_brief(backend, root, opts)
    if action in ("save", "stage"):
        stage = await _stage(backend, root, action, opts)
        if action == "stage" and not stage.get("data") and scope.get("repair_thread_id") and stage["key"].startswith("done-"):
            old = research_root(scope["repair_thread_id"])
            manifest = await backend.aread_text(f"{old}/manifest.json")
            receipt = await backend.aread_text(f"{old}/quality.json")
            try:
                if not receipt or hashlib.sha256(receipt.encode()).hexdigest() != json.loads(manifest or "{}").get("quality.json"):
                    return stage
                prior = json.loads(receipt)
                expected = prior.get("stage_hashes", {}).get(stage["key"])
                pending = set(prior.get("pending") or ())
                if stage["key"].removeprefix("done-") in pending:
                    return stage
            except (ValueError, AttributeError):
                return stage
            if not expected:
                return stage
            stage = await _stage(backend, old, action, opts, expected=expected)
            data = stage.get("data") or {}
            quality = data.get("q") or {}
            if any(quality.get(k) for k in ("unchecked", "removed", "uncovered")) or not data.get("items") or any(
                not item.get("sources") or item.get("base_id") in pending for item in data["items"]
            ):
                return {"key": stage["key"], "data": None}
        return stage
    if action == "answer_brief":
        qid = _qid(opts)
        reader = getattr(backend, "aread_text", None)
        text = await reader(f"{root}/answers/{qid}/brief.md") if reader else None
        if text is None:
            raise WorkflowHostError(f"No brief for question {qid}")
        return {"qid": qid, "text": text[:MAX_BRIEF_CHARS]}
    if action == "scope":
        # The peers to collect, known before the main collect so both start together.
        peers = [str(p).zfill(10) for p in ((scope.get("spec") or {}).get("peers") or [])]
        return {"peers": peers}
    if action == "memo_text":
        reader = getattr(backend, "aread_text", None)
        text = await reader(f"{root}/memo/brief.md") if reader else None
        if text is None:
            raise WorkflowHostError("The memo brief was not written: run research('memo_brief') first")
        return {"text": text[:MAX_BRIEF_CHARS]}

    qid = None
    memo_format = memo_part = None
    if action == "convert_memo":
        memo_format = opts.get("format")
        if memo_format not in MEMO_FORMATS:
            raise WorkflowUsageError("Unsupported memo format")
    elif action in ("check_memo", "memo"):
        memo_format = await _write_memo(backend, root, action, opts)
        memo_part = opts.get("part") if action == "check_memo" else None
    if action == "ask":
        question = opts.get("question")
        if not isinstance(question, str) or not question.strip():
            raise WorkflowUsageError("research('ask', {question}) needs the question text")
        qid = f"q{time.time_ns() // 1_000_000}"
        await _write(backend, f"{root}/answers/{qid}/question.json", {"question": question.strip()[:MAX_QUESTION_CHARS]})
    elif action in ("check_answer", "answer"):
        qid = _qid(opts)
        claims = _clean_claims(opts.get("claims"))
        if claims is None:
            raise WorkflowUsageError(f"research('{action}', {{qid, claims}}) needs the answer's claims")
        await _write(backend, f"{root}/answers/{qid}/draft.json", {"claims": claims[:MAX_ANSWER_CLAIMS]})
        if action == "answer":
            notes = opts.get("notes") if isinstance(opts.get("notes"), dict) else {}
            await _write(backend, f"{root}/answers/{qid}/notes.json", {
                "checked": bool(notes.get("checked")),
                "unverified": [str(u)[:MAX_CLAIM_CHARS] for u in (notes.get("unverified") or [])[:MAX_ANSWER_CLAIMS]],
                "open": [str(u)[:MAX_NEED_CHARS] for u in (notes.get("open") or [])[:MAX_NEEDS]],
            })

    if action == "prepare":
        # The base judgments a review re-tests, ahead of prepare so their briefs
        # can carry the paragraphs each one cited.
        ok = await backend.awrite_text(
            f"{root}/analysis/base_judgments.json",
            json.dumps(scope.get("base_judgments") or [], ensure_ascii=False, indent=1),
        )
        if ok is False:
            raise WorkflowHostError("Could not save the base judgments")
        if scope.get("judgment_history"):
            await backend.awrite_text(
                f"{root}/analysis/judgment_history.json",
                json.dumps(scope["judgment_history"], ensure_ascii=False, indent=1),
            )
        # Earnings-call transcripts (optional): fetched here, on the server,
        # so the provider key never reaches the research sandbox.
        await _attach_earnings_calls(backend, root, scope)

    task = memo_part
    if action == "check" and opts.get("unit"):
        task = str(opts["unit"])
        if not task.isalnum() or len(task) > 32:
            raise WorkflowUsageError("Invalid check unit")
        draft = opts.get("judgments") or {}
        await _write(backend, f"{root}/analysis/stages/check-{task}.json", {
            "analysis": {k: _clean_claims(v) for k, v in opts.get("analysis", {}).items() if k in ANALYSIS_SECTIONS},
            "judgments": {k: _clean_judgments(draft.get(k)) for k in ("candidates", "reviews")},
        })
    if not task and action in ("check", "finalize"):
        analysis = opts.get("analysis")
        if analysis is not None:
            if not isinstance(analysis, dict):
                raise WorkflowUsageError("research('finalize', {analysis}) must be an object of sections")
            for section in ANALYSIS_SECTIONS:
                claims = _clean_claims(analysis.get(section, []) if opts.get("quality", {}).get("verified") is not None else analysis.get(section))
                if claims is None:
                    continue
                ok = await backend.awrite_text(
                    f"{root}/analysis/{section}.json",
                    json.dumps({"claims": claims}, ensure_ascii=False, indent=1),
                )
                if ok is False:
                    raise WorkflowHostError(f"Could not save the {section} analysis draft")

    if not task and action in ("check", "finalize") and isinstance(opts.get("judgments"), dict):
        draft = opts["judgments"]
        payload = {
            "candidates": _clean_judgments(draft.get("candidates")),
            "reviews": _clean_judgments(draft.get("reviews")),
        }
        for name, content in (
            ("judgments", payload),
            ("base_judgments", scope.get("base_judgments") or []),
        ):
            ok = await backend.awrite_text(
                f"{root}/analysis/{name}.json", json.dumps(content, ensure_ascii=False, indent=1)
            )
            if ok is False:
                raise WorkflowHostError("Could not save the judgment drafts")

    if action == "finalize" and isinstance(opts.get("quality"), dict):
        # What the workflow's checks found and did; finalize folds it into quality.json.
        text = json.dumps(opts["quality"], ensure_ascii=False, indent=1)
        if len(text) > MAX_QUALITY_CHARS:
            raise WorkflowUsageError("research('finalize', {quality}) is too large")
        ok = await backend.awrite_text(f"{root}/analysis/quality_inputs.json", text)
        if ok is False:
            raise WorkflowHostError("Could not save the quality record")

    if action == "supplement":
        task = str(opts.get("task") or "")
        needs = opts.get("needs")
        if not (_BRIEF_NAME.match(task) or _QID.match(task)) or task == "common":
            raise WorkflowUsageError("research('supplement', {task, needs}) needs a task brief name such as 'trends'")
        if not isinstance(needs, list) or not needs or not all(isinstance(n, str) for n in needs):
            raise WorkflowUsageError("research('supplement', {task, needs}) needs a non-empty list of strings")
        ok = await backend.awrite_text(
            f"{root}/{needs_path(task)}",
            json.dumps([n[:MAX_NEED_CHARS] for n in needs[:MAX_NEEDS]], ensure_ascii=False),
        )
        if ok is False:
            raise WorkflowHostError("Could not save what the subagent needs")

    peer = None
    if action == "collect_peer":
        peers = [str(p).zfill(10) for p in ((scope.get("spec") or {}).get("peers") or [])]
        peer = str(opts.get("cik") or "").strip()
        if not peer.isdigit() or peer.zfill(10) not in peers:
            raise WorkflowUsageError("research('collect_peer', {cik}) needs one of this research's peer CIKs")
        peer = peer.zfill(10)

    env = ""
    if action in ("collect", "collect_peer"):
        # A cached snapshot needs no identity; a fresh download without one
        # fails in the collector with a readable message.
        identity = (scope.get("identity") or "").strip()
        if identity:
            env = f"SEC_IDENTITY={shlex.quote(identity)} "

    workspace, pythonpath, xlsx_scripts = _sandbox_paths(backend, project)
    command = build_command(
        action,
        root,
        workspace=workspace,
        pythonpath=pythonpath,
        xlsx_scripts=xlsx_scripts,
        base_root=research_root(base_thread) if base_thread else None,
        cik=peer,
        task=task,
        qid=qid,
        memo_format=memo_format,
    )
    if env:
        # The identity rides in the environment of the last command only.
        head, _, last = command.rpartition(" && ")
        command = f"{head} && {env}{last}" if head else env + last

    started = time.monotonic()
    response = await backend.aexecute(command, timeout=RESEARCH_ACTIONS[action])
    elapsed = round(time.monotonic() - started, 1)
    output = getattr(response, "output", "") or ""
    exit_code = getattr(response, "exit_code", 1)
    result = parse_output(output)
    if exit_code != 0 or result is None or "error" in result:
        detail = (result or {}).get("error") or output.strip()[-_OUTPUT_TAIL:]
        raise WorkflowHostError(f"research('{action}') failed (exit {exit_code}): {detail}")
    result.setdefault("duration_s", elapsed)
    result["wall_s"] = elapsed
    result["root"] = root
    result["version"] = scope.get("version") or 1
    result["base_thread_id"] = base_thread
    if action == "prepare":
        result["repair"] = bool(scope.get("repair_thread_id"))
        result["base_judgments"] = scope.get("base_judgments") or []
    if action in ("answer", "memo", "convert_memo") and run_id and _RUN_ID.match(run_id):
        await _write_report(backend, root, run_id, action, opts, result)
    return result


MAX_CALL_CHARS = 200_000


async def _attach_earnings_calls(backend: Any, root: str, scope: dict[str, Any]) -> None:
    """raw/transcripts.json: the earnings calls of the latest annual and
    quarterly filing, held before the research cutoff (a call on or after the
    as-of date is left out: nothing proves its transcript was out then). No
    FMP key, no ticker or no matching call is recorded as such; the research
    goes on without it. Errors never fail the research."""
    import os
    from datetime import date

    record: dict[str, Any] = {"status": "ok", "calls": []}
    try:
        if not os.environ.get("FMP_API_KEY"):
            record = {"status": "not_configured", "calls": []}
        else:
            from src.tools.sec.earnings_call import fetch_matching_earnings_call
            from src.tools.sec.types import FilingType

            market = json.loads(await backend.aread_text(f"{root}/raw/market.json") or "{}")
            sources = json.loads(await backend.aread_text(f"{root}/sources.json") or "[]")
            ticker = market.get("ticker")
            as_of = str(((scope.get("spec") or {}).get("as_of")) or "")[:10]
            if not ticker:
                record = {"status": "no_ticker", "calls": []}
            else:
                latest = {}
                for source in sorted(sources, key=lambda x: x.get("reportDate") or "", reverse=True):
                    form = (source.get("form") or "").split("/")[0]
                    if form in ("10-K", "10-Q") and form not in latest and source.get("reportDate"):
                        latest[form] = source
                for form, source in latest.items():
                    kind = FilingType.FORM_10K if form == "10-K" else FilingType.FORM_10Q
                    call = await fetch_matching_earnings_call(ticker, kind, source["reportDate"])
                    if call is None or not call.transcript:
                        continue
                    if as_of and call.call_date >= date.fromisoformat(as_of):
                        continue
                    record["calls"].append({
                        "accession": source["id"], "form": form, "period_end": source["reportDate"],
                        "fiscal_year": call.fiscal_year, "quarter": call.quarter,
                        "call_date": call.call_date.isoformat(), "content": call.transcript[:MAX_CALL_CHARS],
                    })
                if not record["calls"]:
                    record["status"] = "no_match"
    except Exception as error:  # noqa: BLE001 - optional evidence never fails a research
        record = {"status": "error", "error": type(error).__name__, "calls": []}
    await backend.awrite_text(f"{root}/raw/transcripts.json", json.dumps(record, ensure_ascii=False))


async def _write_report(backend: Any, root: str, run_id: str, action: str, opts: dict[str, Any], result: dict[str, Any]) -> None:
    """reports/<run>.json: what a follow-up or memo run delivered, for the
    server to report from without a model call. Best effort: the answer or
    memo itself is already written."""
    notes = opts.get("notes") if isinstance(opts.get("notes"), dict) else {}
    unverified = [str(u)[:300] for u in (notes.get("unverified") or [])[:MAX_MEMO_CLAIMS]]
    if action == "answer":
        report = {"kind": "question", "qid": result.get("qid"), "markdown": str(result.get("markdown") or "")[:20_000],
                  "unverified": unverified}
    else:
        report = {"kind": "memo", "file": result.get("file"), "title": result.get("title"),
                  "numbers": result.get("numbers"), "converted": bool(result.get("converted")), "unverified": unverified,
                  "missing": [str(m)[:40] for m in (notes.get("missing") or [])[:len(MEMO_SECTIONS)]]}
    try:
        await _write(backend, f"{root}/reports/{run_id}.json", report)
    except WorkflowHostError:
        pass


async def _write_memo(backend: Any, root: str, action: str, opts: dict[str, Any]) -> str | None:
    """Save the memo draft (and, for the final step, its check notes)."""
    raw = opts.get("claims")
    claims = _clean_claims(raw)
    if not claims:
        raise WorkflowUsageError(f"research('{action}', {{title, claims}}) needs the memo's claims")
    # Keep each claim's section; _clean_claims keeps only text and sources.
    for claim, original in zip(claims, [c for c in raw if isinstance(c, dict) and isinstance(c.get("text"), str) and isinstance(c.get("sources"), list)]):
        section = original.get("section")
        claim["section"] = section if section in MEMO_SECTIONS else str(section)[:40]
    title = str(opts.get("title") or "")[:120]
    part = opts.get("part") if action == "check_memo" else None
    if part is not None and part not in MEMO_PARTS:
        raise WorkflowUsageError(f"research('check_memo', {{part}}) knows the parts {', '.join(MEMO_PARTS)}")
    await _write(backend, f"{root}/memo/draft{f'-{part}' if part else ''}.json", {"title": title, "claims": claims[:MAX_MEMO_CLAIMS]})
    if action != "memo":
        return None
    fmt = opts.get("format")
    if fmt not in MEMO_FORMATS:
        raise WorkflowUsageError("research('memo', {format}) needs 'docx' or 'pdf'")
    notes = opts.get("notes") if isinstance(opts.get("notes"), dict) else {}
    first = notes.get("first_issues")
    await _write(backend, f"{root}/memo/notes.json", {
        "checked": bool(notes.get("checked")),
        "first_issues": first if isinstance(first, int) else 0,
        "missing": [str(m)[:40] for m in (notes.get("missing") or [])[:len(MEMO_SECTIONS)]],
        "unverified": [str(u)[:MAX_CLAIM_CHARS] for u in (notes.get("unverified") or [])[:MAX_MEMO_CLAIMS]],
    })
    return fmt


async def _read_brief(backend: Any, root: str, opts: dict[str, Any]) -> dict[str, Any]:
    """The text of one brief prepare wrote: briefs/<task>.md."""
    task = str(opts.get("task") or "")
    if not _BRIEF_NAME.match(task):
        raise WorkflowUsageError("research('brief', {task}) needs a brief name such as 'common' or 'trends'")
    reader = getattr(backend, "aread_text", None)
    text = await reader(f"{root}/briefs/{task}.md") if reader else None
    if text is None:
        raise WorkflowHostError(f"Brief '{task}' was not written by prepare")
    return {"task": task, "text": text[:MAX_BRIEF_CHARS]}


def _qid(opts: dict[str, Any]) -> str:
    qid = str(opts.get("qid") or "")
    if not _QID.match(qid):
        raise WorkflowUsageError("research(...) needs the qid that research('ask') returned")
    return qid


async def _write(backend: Any, path: str, value: Any) -> None:
    if await backend.awrite_text(path, json.dumps(value, ensure_ascii=False)) is False:
        raise WorkflowHostError(f"Could not write {path.rsplit('/', 1)[-1]}")


async def _stage(backend: Any, root: str, action: str, opts: dict[str, Any], *, expected=None) -> dict[str, Any]:
    """Save or read one stage of the workflow's work: analysis/stages/<key>.json.

    A resumed run reads these back and skips what an earlier run finished.
    """
    key = str(opts.get("key") or "")
    if not _STAGE_KEY.match(key):
        raise WorkflowUsageError(f"research('{action}', {{key}}) needs a key of lowercase letters, digits and dashes")
    path = f"{root}/analysis/stages/{key}.json"
    if action == "save":
        text = json.dumps(opts.get("data"), ensure_ascii=False)
        if len(text) > MAX_STAGE_CHARS:
            raise WorkflowUsageError(f"research('save') data for '{key}' is too large")
        if await backend.awrite_text(path, text) is False:
            raise WorkflowHostError(f"Could not save stage '{key}'")
        return {"key": key, "saved": True}
    reader = getattr(backend, "aread_text", None)
    text = await reader(path) if reader else None
    if not text or (expected and hashlib.sha256(text.encode()).hexdigest() != expected):
        return {"key": key, "data": None}
    try:
        return {"key": key, "data": json.loads(text)}
    except json.JSONDecodeError:
        return {"key": key, "data": None}


# Steps the result card shows, in order. "analysis" spans the gap between the
# end of prepare and the start of finalize, where the evidence analysts work.
PROGRESS_STEPS = ("collect", "prepare", "analysis", "finalize")


class ResearchProgress:
    """progress.json in the research folder: what runs now and how long each step took.

    The result card reads it to tell "still running" from "delivered" — the
    folder's files alone look finished as soon as prepare has sealed them.
    """

    def __init__(self, backend: Any, thread_id: str, run_id: str) -> None:
        self.backend = backend
        self.path = f"{research_root(thread_id)}/progress.json"
        self._write_lock = asyncio.Lock()
        self.state: dict[str, Any] = {
            "run_id": run_id,
            "status": "running",
            "started_at": time.time(),
            "ended_at": None,
            "current": None,
            "error": None,
            "steps": {name: {"status": "waiting"} for name in PROGRESS_STEPS},
        }

    def _mark(self, name: str, status: str) -> None:
        step = self.state["steps"].setdefault(name, {"status": "waiting"})
        now = time.time()
        if status == "running":
            step.update(status="running", started_at=now)
            self.state["current"] = name
        else:
            step["status"] = status
            step["ended_at"] = now
            if step.get("started_at"):
                step["duration_s"] = round(now - step["started_at"], 1)

    async def save(self) -> None:
        try:
            async with self._write_lock:
                await self.backend.awrite_text(self.path, json.dumps(self.state, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - progress is advisory; the run goes on
            pass

    async def started(self, action: str) -> None:
        if action == "collect_peer":
            # Peers download in parallel under one "peers" step.
            self._peers_running = getattr(self, "_peers_running", 0) + 1
            if self._peers_running == 1 and self.state["steps"].get("peers", {}).get("status") != "running":
                self._mark("peers", "running")
            await self.save()
            return
        if action == "finalize" and self.state["steps"]["analysis"]["status"] == "running":
            self._mark("analysis", "done")
        self._mark(action, "running")
        await self.save()

    async def finished(self, action: str, ok: bool) -> None:
        if action == "collect_peer":
            # A peer that fails is a gap in the comparison, not a failed run.
            self._peers_running = max(0, getattr(self, "_peers_running", 1) - 1)
            step = self.state["steps"]["peers"]
            step["failed"] = step.get("failed", 0) + (0 if ok else 1)
            step["done"] = step.get("done", 0) + (1 if ok else 0)
            if self._peers_running == 0:
                self._mark("peers", "done")
            await self.save()
            return
        self._mark(action, "done" if ok else "failed")
        if ok and action == "prepare":
            self._mark("analysis", "running")
        if not ok:
            self.state["error"] = action
        await self.save()

    async def ended(self, status: str, error: str | None = None) -> None:
        for step in self.state["steps"].values():
            if step["status"] == "running":
                step["status"] = "done" if status == "completed" else "failed"
                step["ended_at"] = time.time()
                if step.get("started_at"):
                    step["duration_s"] = round(step["ended_at"] - step["started_at"], 1)
        self.state["status"] = status
        self.state["ended_at"] = time.time()
        self.state["current"] = None
        if error and not self.state["error"]:
            self.state["error"] = error[:300]
        await self.save()
