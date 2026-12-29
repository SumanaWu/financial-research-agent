import asyncio
import hashlib
import json
import re
import time

from fastapi import HTTPException

from src.company_research.core import (
    ResearchRequest,
    filer_kind,
    fold_delivery,
    peer_reference_ids,
    valuation_reference_ids,
    quarter_source_ids,
    validate_analysis,
    validate_bundle,
)
from src.server.services import sec_client
from src.server.utils.api import require_workspace_owner


async def resolve_company(request):
    try:
        data = await sec_client.tickers(request.identity)
    except (OSError, ValueError):
        raise HTTPException(503, "SEC unavailable or access identity invalid")
    symbol = request.symbol.upper()
    matches = [
        {"cik": str(r["cik_str"]).zfill(10), "name": r["title"], "ticker": r["ticker"]}
        for r in data.values()
        if r["ticker"].upper() == symbol
        or str(r["cik_str"]).zfill(10) == symbol.zfill(10)
    ]
    # A foreign private issuer files 20-F/40-F: researched from its annual
    # reports (no quarters, no multiples); the form shows which kind it is.
    async def mark(match):
        try:
            submissions = await sec_client.submissions(match["cik"], request.identity)
            match["filer"] = filer_kind(submissions)
        except (OSError, ValueError):
            pass

    if len(matches) <= 3:
        await asyncio.gather(*(mark(m) for m in matches))
    return {
        "candidates": matches,
        "note": "Ticker mapping is current; use CIK to identify a historical issuer.",
    }


UPDATE_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A", "20-F", "20-F/A", "40-F", "40-F/A")


def filings_after(submissions, cutoff_at):
    """10-K / 10-Q filings SEC accepted after ``cutoff_at``, oldest first."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    recent = (submissions.get("filings") or {}).get("recent") or {}
    rows = [dict(zip(recent, values)) for values in zip(*recent.values())] if recent else []
    found = []
    for row in rows:
        accepted = row.get("acceptanceDateTime")
        if row.get("form") not in UPDATE_FORMS or not accepted:
            continue
        stamp = datetime.fromisoformat(accepted.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ZoneInfo("America/New_York"))
        if stamp > cutoff_at:
            found.append(
                {
                    "accession": row.get("accessionNumber"),
                    "form": row["form"],
                    "report_date": row.get("reportDate"),
                    "accepted": stamp.isoformat(),
                    "accepted_date": stamp.astimezone(ZoneInfo("America/New_York")).date().isoformat(),
                }
            )
    found.sort(key=lambda f: f["accepted"])
    return found


async def research_updates(thread_id, user_id):
    """New 10-K / 10-Q filings since a research's cutoff: what a review would add.

    Earnings update, step one: a deterministic check against SEC submissions.
    The review itself is the existing flow, started by the user with the
    suggested cutoff (the latest new filing's acceptance date).
    """
    from datetime import datetime

    from src.company_research.core import cutoff
    from src.server.database.conversation.threads_read import (
        get_thread_auth_meta,
        get_thread_by_id,
    )

    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    metadata = ((await get_thread_by_id(str(thread_id))) or {}).get("metadata") or {}
    spec = metadata.get("company_research")
    identity = metadata.get("company_research_identity")
    if not spec:
        raise HTTPException(404, "Not a company research thread")
    if not identity:
        raise HTTPException(409, "This research has no SEC identity to check with")
    request = ResearchRequest(**spec)
    try:
        submissions = await sec_client.submissions(request.cik, identity)
    except (OSError, ValueError):
        raise HTTPException(503, "SEC unavailable")
    found = filings_after(submissions, cutoff(request))
    return {
        "cik": request.cik,
        "as_of": str(request.as_of),
        "checked_at": datetime.now().astimezone().isoformat(),
        "filings": found,
        "suggested_as_of": found[-1]["accepted_date"] if found else None,
    }


_STALE_RUN_S = 6 * 3600


def run_progress(progress):
    """Normalize progress.json; a run "running" for hours was interrupted.

    A cancelled run (a server restart stops the workflow mid-run) is
    interrupted too, so the card offers to continue it from where it stopped.
    """
    if not isinstance(progress, dict) or "status" not in progress:
        return None
    if progress["status"] == "cancelled":
        return {**progress, "status": "interrupted", "error": progress.get("error") or "cancelled"}
    started = progress.get("started_at") or 0
    if progress["status"] == "running" and time.time() - started > _STALE_RUN_S:
        progress = {**progress, "status": "interrupted", "error": progress.get("current") or "interrupted"}
    return progress


async def base_research_scope(base_thread_id, user_id, *, workspace_id, spec, repair=False):
    """Check that a base version is the caller's research of the same company,
    in the same workspace, at an earlier cutoff."""
    from uuid import UUID

    from src.server.database.conversation.threads_read import (
        get_thread_auth_meta,
        get_thread_by_id,
    )

    try:
        base_thread_id = str(UUID(str(base_thread_id)))
    except ValueError:
        raise HTTPException(422, "Invalid base research")
    owner = await get_thread_auth_meta(base_thread_id)
    if (
        not owner
        or owner["user_id"] != user_id
        or str(owner["workspace_id"]) != str(workspace_id)
    ):
        raise HTTPException(404, "Base research not found")
    thread = await get_thread_by_id(base_thread_id)
    metadata = (thread or {}).get("metadata") or {}
    base_spec = metadata.get("company_research")
    if not base_spec:
        raise HTTPException(422, "Base thread is not a company research")
    base = ResearchRequest(**base_spec)
    if base.cik != spec.cik:
        raise HTTPException(422, "Base research covers a different company")
    if repair:
        if spec.as_of != base.as_of:
            raise HTTPException(422, "Repair must preserve the original cutoff")
        delivery = await research_result(base_thread_id, user_id, acquire=True, fresh=True)
        if delivery.get("state") != "partial" or not (delivery.get("quality") or {}).get("pending"):
            raise HTTPException(409, "No pending items on this delivery")
        return {
            "company_research": base_spec,
            "company_research_repair": base_thread_id,
            "company_research_version": int(metadata.get("company_research_version") or 1) + 1,
            "company_research_base": metadata.get("company_research_base"),
            "company_research_base_judgments": metadata.get("company_research_base_judgments") or [],
            "company_research_identity": metadata.get("company_research_identity"),
        }
    if base.as_of >= spec.as_of:
        raise HTTPException(422, "A review needs a later cutoff date than its base")
    return {
        "thread_id": base_thread_id,
        "version": int(metadata.get("company_research_version") or 1),
        "identity": metadata.get("company_research_identity"),
        "judgments": (metadata.get("company_research_judgments") or {}).get("confirmed") or [],
    }


# One level of sealed subfolders; everything else in a manifest is a plain name.
_SEALED_NAME = re.compile(r"^(?:(?:raw|evidence|analysis|briefs|memo)/)?[A-Za-z0-9][A-Za-z0-9._#\-]{0,200}$")
_MAX_MANIFEST_ENTRIES = 400
_SMALL_FILE = 2_000_000
_RAW_FILE = 100_000_000  # a large bank's annual report runs to 36 MB, read here only to be hashed
_REQUIRED = {
    "request.json",
    "sources.json",
    "observations.json",
    "metrics.json",
    "validation.json",
    "report.html",
    "research.xlsx",
    "calculate.py",
    "research_core.py",
    "snapshot.json",
}


_RESULT_TTL_S = 24 * 3600


def _result_key(thread_id, manifest, metadata):
    """The cached deep check's key: the sealed manifest and the thread's research
    metadata (judgment decisions, alerts, version) as they are now."""
    research_meta = {k: v for k, v in metadata.items() if str(k).startswith("company_research") and k != "company_research_identity"}
    digest = hashlib.sha256(manifest + json.dumps(research_meta, sort_keys=True, default=str).encode()).hexdigest()[:32]
    return f"research_result:{thread_id}:{digest}"


async def _cache_client():
    try:
        from src.utils.cache.redis_cache import get_cache_client

        cache = get_cache_client()
        return cache.client if getattr(cache, "enabled", False) and cache.client is not None else None
    except Exception:  # noqa: BLE001 - no cache: check every time
        return None


_PENDING_LABELS = {
    "business": "业务", "trends": "财务趋势", "risks": "风险", "valuation": "估值", "peers": "同业对比",
    "changes": "本次变化", "judgments": "核心判断", "summary": "执行摘要", "focus": "研究重点的回答",
}


def pending_label(key):
    """A pending item as a reader names it: a section, the summary, or one judgment."""
    key = str(key)
    if key in _PENDING_LABELS:
        return _PENDING_LABELS[key]
    if re.fullmatch(r"reviews\d*", key):
        return "判断复核"
    if re.fullmatch(r"J\d+", key):
        return f"核心判断 {key}"
    return key


_CHECK_FAILURES = {
    "balance_sheet_mismatch": "资产负债表加总不平",
    "calculation_mismatch": "指标重算结果不一致",
    "mixed_currency": "数据里混有不同币种",
    "future_source": "有截止日之后的数据",
    "invalid_value": "有无法识别的数值",
}


def failure_message(result):
    """Why a research did not deliver, written by the program: a model asked to
    report a failure has set about working round it instead."""
    lines = ["**研究没有完成，没有交付报告。**"]
    found: dict[str, list[str]] = {}
    for error in (result or {}).get("errors") or []:
        code, _, detail = str(error).partition(":")
        found.setdefault(_CHECK_FAILURES.get(code, code)[:120], []).append(detail[:60])
    for label, details in list(found.items())[:5]:
        periods = "、".join(d for d in details[:4] if d)
        lines.append(f"- {label}" + (f"（{periods}）" if periods else ""))
    error = ((result or {}).get("progress") or {}).get("error")
    if error and not found:
        lines.append(f"- {str(error)[:300]}")
    lines.append(
        "取到的数据都保留着，但这属于数据校验问题，直接重跑多半还会停在这里。"
        if found
        else "已经完成的部分都保留着，可以在结果卡点“继续”，从中断处接着做。"
    )
    return "\n".join(lines)


UNCHECKED_DELIVERY = (
    "**研究已经跑完，但交付前的复查没有做成，所以还不能算交付。**\n"
    "文件都保留着。请在结果卡上重新检查一次；如果还是不行，重新运行这份研究。"
)


def delivery_message(result):
    """A notification reads the same verified fields as the research card."""
    if result.get("state") != "partial" or result.get("errors") or (result.get("progress") or {}).get("status", "completed") != "completed":
        return failure_message(result)
    quality = result.get("quality") or {}
    pending = quality.get("pending") or []
    status = "部分交付" if pending else "已交付"
    lines = [f"**{result.get('company') or result['spec']['cik']} · {status}**  v{result.get('version', 1)} · 截至 {result['spec']['as_of']}"]
    if result.get("highlight"):
        lines.append(result["highlight"])
    verdicts = quality.get("verdicts") or {}
    labels = {"support": "支持", "mixed": "证据不一", "weaken": "削弱", "insufficient": "证据不足", "pending": "待核实"}
    counts = [f"{verdicts[k]} 条{label}" for k, label in labels.items() if verdicts.get(k)]
    if counts:
        lines.append(" · ".join(counts))
    if pending:
        lines.append("待核实项：" + "、".join(pending_label(p) for p in pending))
    late = [str(m)[:300] for m in (result.get("run") or {}).get("unread_messages") or []]
    if late:
        lines.append("下面的补充要求到得太晚，没有写进这份研究，可以作为追问再提一次：\n" + "\n".join(f"- {m}" for m in late))
    lines.append(f"[查看报告]({result['root']}/report.html)")
    return "\n\n".join(lines)


_REPORT_RUN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def followup_message(report, root):
    """The report of a follow-up answer or a memo, from what the program wrote."""
    unverified = [str(u) for u in (report.get("unverified") or []) if str(u).strip()]
    if report.get("kind") == "question":
        lines = [str(report.get("markdown") or "").strip() or "这次追问没有得到可交付的回答。"]
        if unverified:
            lines.append("以下句子没有通过核对，没有写进回答：\n" + "\n".join(f"- {u}" for u in unverified))
        if report.get("qid"):
            lines.append(f"[查看回答]({root}/answers/{report['qid']}/answer.md)")
        return "\n\n".join(lines)
    if report.get("kind") == "memo" and report.get("file"):
        title = str(report.get("title") or "投资备忘录")
        lines = [f"**{title}** 已生成" + ("（由已核对的版本另存，没有重新撰写）" if report.get("converted") else "")]
        numbers = report.get("numbers") or {}
        if isinstance(numbers, dict) and numbers.get("checked"):
            lines.append(f"{numbers.get('matched', 0)}/{numbers['checked']} 个数字与来源一致。")
        if unverified:
            lines.append("以下句子没有通过核对，已从备忘录中删除：\n" + "\n".join(f"- {u}" for u in unverified))
        lines.append(f"[打开备忘录]({root}/{report['file']})")
        return "\n\n".join(lines)
    return None


async def workflow_report(thread_id, user_id, run_id):
    """The program-written report of a finished follow-up or memo run, or None.

    The research host saves reports/<run>.json when such a run delivers; a
    company-research run has none and is reported from its sealed files.
    """
    from src.server.database.conversation.threads_read import get_thread_auth_meta
    from src.server.database.workspace import get_workspace
    from src.server.services.artifacts.reader import ReadMode, snapshot_reader

    if not run_id or not _REPORT_RUN.match(str(run_id)):
        return None
    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        return None
    workspace = await get_workspace(str(owner["workspace_id"]))
    require_workspace_owner(workspace, user_id=user_id)
    root = f"research/{thread_id}"
    async with snapshot_reader(workspace, user_id, ReadMode.WARM_OR_STORED) as reader:
        data = await reader.files.read(f"{root}/reports/{run_id}.json")
    if not data or len(data) > _SMALL_FILE:
        return None
    try:
        report = json.loads(data)
    except ValueError:
        return None
    return followup_message(report, root) if isinstance(report, dict) else None


async def research_result(thread_id, user_id, *, acquire=False, fresh=False):
    """Independently re-check a research delivery.

    ``acquire`` is the owner's explicit check: it also re-hashes the raw SEC
    documents and evidence files, which are large; the routine end-of-run
    check verifies the delivered top-level files only. A deep check of a
    finished run is kept against its sealed manifest, so opening the card
    again reuses it; ``fresh`` (the card's recheck) always recomputes.
    """
    from src.server.database.conversation.threads_read import (
        get_thread_auth_meta,
        get_thread_by_id,
    )
    from src.server.database.workspace import get_workspace
    from src.server.services.artifacts.reader import ReadMode, snapshot_reader

    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    thread = await get_thread_by_id(str(thread_id))
    metadata = (thread or {}).get("metadata") or {}
    spec = metadata.get("company_research")
    if not spec:
        raise HTTPException(404, "Not a company research thread")
    workspace = await get_workspace(str(owner["workspace_id"]))
    require_workspace_owner(workspace, user_id=user_id)
    root = f"research/{thread_id}"
    version = {
        "version": int(metadata.get("company_research_version") or 1),
        "base_thread_id": metadata.get("company_research_base"),
    }
    async with snapshot_reader(
        workspace, user_id, ReadMode.OWNER if acquire else ReadMode.WARM_OR_STORED
    ) as reader:

        async def read(name, limit=_SMALL_FILE):
            data = await reader.files.read(root + "/" + name)
            if data is None:
                return None
            if len(data) > limit:
                raise HTTPException(422, "Research metadata too large")
            return data

        async def read_json(name, default=None, limit=_SMALL_FILE):
            data = await read(name, limit)
            return default if data is None else json.loads(data)

        progress = run_progress(await read_json("progress.json"))
        if progress and progress["status"] == "running":
            # Files sealed by an earlier step look finished; the run is not.
            return {"spec": spec, "state": "running", "root": root, "progress": progress, **version}
        observations, metrics, manifest = (
            await read("observations.json"),
            await read("metrics.json"),
            await read("manifest.json"),
        )
        # The run ledger lands after the seal, so it is read on every load and
        # never baked into the cached deep check.
        try:
            run = _ledger_view(await read_json("run_ledger.json"))
        except (ValueError, TypeError):
            run = None
        cache_key = None
        if acquire and progress and progress["status"] in ("completed", "failed", "interrupted") and manifest:
            cache_key = _result_key(thread_id, manifest if isinstance(manifest, bytes) else str(manifest).encode(), metadata)
            client = await _cache_client() if not fresh else None
            if client is not None:
                try:
                    cached = await client.get(cache_key)
                    if cached:
                        return {**json.loads(cached), "run": run, "cached": True}
                except Exception:  # noqa: BLE001 - a cache error means a full check
                    pass
        if not observations or not metrics or not manifest:
            failed = bool(progress) and progress["status"] != "completed"
            return {
                "spec": spec,
                "state": "failed" if failed else "pending",
                "root": root,
                "progress": progress,
                **version,
            }
        try:
            observations = json.loads(observations)
            metrics = json.loads(metrics)
            checks = validate_bundle(ResearchRequest(**spec), observations, metrics)
            entries = json.loads(manifest)
            if not isinstance(entries, dict) or len(entries) > _MAX_MANIFEST_ENTRIES:
                raise TypeError("Invalid manifest")
            if not _REQUIRED <= entries.keys():
                raise ValueError("Incomplete manifest")
            stored_request = await read("request.json")
            if ResearchRequest(**json.loads(stored_request)) != ResearchRequest(**spec):
                checks["errors"].append(
                    "scope_mismatch: 研究文件中的截止时间与提交的范围不一致，请重新创建研究。"
                )
            for name, sha in entries.items():
                if not isinstance(name, str) or not _SEALED_NAME.match(name) or ".." in name:
                    raise ValueError("Invalid path")
                nested = "/" in name
                if nested and not acquire:
                    continue
                body = await read(name, _RAW_FILE if nested else _SMALL_FILE)
                if body is None or hashlib.sha256(body).hexdigest() != sha:
                    checks["errors"].append("file_changed:" + name)
            sources = await read_json("sources.json", [])
            analysis = await read_json("analysis.json")
            quarters = await read_json("quarters.json")
            peers = await read_json("peers.json")
            valuation = await read_json("valuation.json")
            if analysis is not None:
                ids = (
                    set(await read_json("evidence/ids.json", [], _RAW_FILE))  # every cell of ten filings
                    | quarter_source_ids(quarters)
                    | peer_reference_ids(peers)
                    | valuation_reference_ids(valuation)
                )
                checks["errors"].extend(
                    validate_analysis(analysis, observations, sources, ids)
                )
            if progress and progress["status"] != "completed":
                checks["gaps"].append(
                    "Workflow did not finish: " + (progress.get("error") or progress["status"])
                )
            snapshot = await read_json("snapshot.json", {}) or {}
            fold_delivery(
                checks,
                snapshot=snapshot,
                quarters=quarters,
                peers=peers,
                valuation=valuation,
                workbook=await read_json("workbook_check.json"),
                analysis=analysis,
            )
            if checks["errors"]:
                checks["state"] = "invalid"
            company = snapshot.get("company")
            # What its amounts are stated in; they are never converted.
            currency = next((o["unit"] for o in observations if isinstance(o, dict) and o.get("unit")), "USD")
            from src.company_research.core import industry_from

            industry = industry_from(snapshot.get("sic"), {o.get("metric") for o in observations if isinstance(o, dict)})
            judgments = await read_json("judgments.json")
            comparison = await read_json("comparison.json")
            quality = await read_json("quality.json")
            if (quality or {}).get("schema") == 5 and any(
                r.get("status") != "supported" for r in quality.get("receipts", [])
            ):
                checks["errors"].append("receipt_mismatch: 最终稿与核验回执不一致，请重新核验。")
                checks["state"] = "invalid"
        except (ValueError, KeyError, TypeError):
            raise HTTPException(422, "Research files are invalid")
    result = {
        "spec": spec,
        **checks,
        "root": root,
        "company": company,
        "currency": currency,
        "judgments": _judgment_view(judgments, metadata),
        "comparison": _comparison_view(comparison),
        "peers": _peers_view(peers),
        "valuation": _valuation_view(valuation),
        "industry": industry,
        "fundamentals": _fundamentals_view(metrics, industry),
        "quality": _quality_view(quality),
        "highlight": ((analysis or {}).get("focus") or (analysis or {}).get("summary") or [{}])[0].get("text") if checks["state"] == "partial" else None,
        "files": [name for name in entries if "/" not in name],
        "latest": _latest_view(metrics),
        # The filing watch's alert: new filings since the cutoff, until dismissed.
        "alerts": _alert_view(metadata.get("company_research_alerts")),
        # The investment memo, when one was written (memo/memo.docx or .pdf).
        "memos": [name for name in entries if re.fullmatch(r"memo/memo\.(?:docx|pdf)", name)],
        "progress": progress,
        "deep_checked": bool(acquire),
        **version,
    }
    if cache_key:
        # Only a clean check is kept; a failing one drops any earlier clean copy,
        # so every later load checks again.
        client = await _cache_client()
        if client is not None:
            try:
                if checks["errors"]:
                    await client.delete(cache_key)
                else:
                    await client.set(cache_key, json.dumps(result, default=str), ex=_RESULT_TTL_S)
            except Exception:  # noqa: BLE001
                pass
    return {**result, "run": run}


async def research_versions(thread_id, user_id):
    """The research versions of this thread's company in its workspace."""
    from src.server.database.conversation.threads_read import (
        get_research_versions,
        get_thread_auth_meta,
        get_thread_by_id,
    )

    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    thread = await get_thread_by_id(str(thread_id))
    spec = ((thread or {}).get("metadata") or {}).get("company_research")
    if not spec:
        raise HTTPException(404, "Not a company research thread")
    from src.server.database.workspace import get_workspace
    from src.server.services.artifacts.reader import ReadMode, snapshot_reader

    rows = await get_research_versions(str(owner["workspace_id"]), spec["cik"])
    workspace = await get_workspace(str(owner["workspace_id"]))
    require_workspace_owner(workspace, user_id=user_id)
    statuses = {}
    try:
        async with snapshot_reader(workspace, user_id, ReadMode.WARM_OR_STORED) as reader:
            # Every version's status at once, not one after another.
            ids = [str(row["conversation_thread_id"]) for row in rows]
            found = await asyncio.gather(*(_version_status(reader, f"research/{tid}") for tid in ids))
            statuses = dict(zip(ids, found))
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - a listing without status beats no listing
        statuses = {}
    versions = []
    for row in rows:
        metadata = row.get("metadata") or {}
        research = metadata.get("company_research") or {}
        versions.append(
            {
                "thread_id": str(row["conversation_thread_id"]),
                "title": row.get("title"),
                "as_of": research.get("as_of"),
                "start": research.get("start"),
                "version": int(metadata.get("company_research_version") or 1),
                "base_thread_id": metadata.get("company_research_base"),
                "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
                "status": statuses.get(str(row["conversation_thread_id"]), "unknown"),
            }
        )
    versions.sort(key=lambda v: (v["as_of"] or "", v["created_at"] or ""))
    return {"cik": spec["cik"], "current": str(thread_id), "versions": versions}


async def _version_status(reader, root):
    """delivered / running / failed / pending, from progress.json and the seal."""
    raw = await reader.files.read(root + "/progress.json")
    progress = run_progress(json.loads(raw)) if raw else None
    if progress and progress["status"] == "running":
        return "running"
    if progress and progress["status"] != "completed":
        return "failed"
    validation = await reader.files.read(root + "/validation.json")
    if validation and json.loads(validation).get("state") in ("invalid", "blocked"):
        return "failed"
    if await reader.files.read(root + "/manifest.json") is None:
        return "pending"
    return "delivered"


def _ledger_view(ledger):
    """The run ledger beside the quality numbers: time, model calls and cost,
    in total and by workflow phase, and the slowest agents."""
    if not isinstance(ledger, dict) or not isinstance(ledger.get("totals"), dict):
        return None
    totals = ledger["totals"]
    phases = ledger.get("by_phase") if isinstance(ledger.get("by_phase"), dict) else {}
    children = [c for c in ledger.get("children") or [] if isinstance(c, dict)]
    slowest = sorted(children, key=lambda c: c.get("duration_s") or 0, reverse=True)[:5]
    return {
        "duration_s": ledger.get("duration_s"),
        "agents": totals.get("children"),
        "calls": totals.get("calls"),
        "cost_usd": totals.get("cost_usd"),
        "cache_rate": totals.get("cache_rate"),
        "suspended_s": ledger.get("suspended_s"),
        "unread_messages": ledger.get("unread_messages") or [],
        "phases": [
            {"phase": name, "seconds": row.get("seconds"), "agents": row.get("children"), "calls": row.get("calls"), "cost_usd": row.get("cost_usd")}
            for name, row in phases.items() if isinstance(row, dict)
        ],
        "slowest": [
            {"label": c.get("label"), "agent_type": c.get("agent_type"), "seconds": c.get("duration_s"), "calls": c.get("calls"), "cost_usd": c.get("cost_usd")}
            for c in slowest
        ],
    }


def _quality_view(quality):
    """The result card's quality tab: how the text was checked."""
    if not isinstance(quality, dict):
        return None
    editor = quality.get("editor") or {}
    return {
        "pending": quality.get("pending"),
        "verdicts": quality.get("verdicts"),
        "schedule": quality.get("schedule"),
        "claims": quality.get("claims"),
        "numbers": quality.get("numbers") or {},
        "number_rate": quality.get("number_rate"),
        "coverage_rate": quality.get("coverage_rate"),
        "support_rate": quality.get("support_rate"),
        "first_issues": quality.get("first_issues"),
        "revised": quality.get("revised") or [],
        "removed": (quality.get("removed") or [])[:30],
        "dropped": (editor.get("drop") or [])[:30],
        "judgment_conflicts": editor.get("judgment_conflicts") or [],
        "uncovered": quality.get("uncovered") or {},
        "unchecked": quality.get("unchecked") or [],
    }


def _judgment_view(judgments, metadata):
    if not isinstance(judgments, dict):
        return None
    record = metadata.get("company_research_judgments") or {}
    return {
        "items": judgments.get("items") or [],
        "base_judgments": judgments.get("base_judgments") or [],
        "decisions": record.get("decisions") or {},
        "confirmed": record.get("confirmed") or [],
    }


_PEER_FIELDS = ("revenue", "revenue_growth", "gross_margin", "operating_margin", "net_margin", "free_cashflow", "roe", "debt_ratio")


def _peers_view(peers):
    """The card's comparison table: one row per company, a few headline figures."""
    if not isinstance(peers, dict) or not peers.get("companies"):
        return None
    rows = []
    for company in peers["companies"][:5]:
        market = company.get("valuation") or {}
        rows.append(
            {
                "cik": company.get("cik"),
                "name": company.get("name"),
                "primary": bool(company.get("primary")),
                "missing": bool(company.get("missing")),
                "period": company.get("period"),
                "values": {k: (company.get("values") or {}).get(k) for k in _PEER_FIELDS},
                "pe": market.get("pe"),
                "ps": market.get("ps"),
            }
        )
    return {"companies": rows}


_LATEST_FIELDS = (
    "period", "revenue", "revenue_growth", "net_income", "gross_margin",
    "operating_margin", "free_cashflow", "net_debt", "roe",
)


def _alert_view(alert):
    if not isinstance(alert, dict) or alert.get("dismissed") or not alert.get("new"):
        return None
    return {k: alert.get(k) for k in ("filings", "new", "suggested_as_of", "checked_at")}


def _latest_view(metrics):
    """The latest annual period's headline figures (for batch summaries)."""
    rows = metrics if isinstance(metrics, list) else []
    last = next((r for r in reversed(rows) if isinstance(r, dict) and r.get("period")), None)
    return {k: last.get(k) for k in _LATEST_FIELDS if k in last} if last else None


# The latest fiscal year's measures the card shows beside the multiples,
# by kind of company; a measure the company's filings do not give is left out.
_FUNDAMENTALS = {
    "general": ("gross_margin", "operating_margin", "net_margin", "net_debt"),
    "bank": ("efficiency_ratio", "roe", "roa", "loan_to_deposit"),
    "lender": ("efficiency_ratio", "roe", "roa", "provision_ratio"),
    "broker": ("efficiency_ratio", "net_margin", "roe", "roa"),
    "insurance": ("loss_ratio", "net_margin", "roe", "roa"),
}


def _fundamentals_view(metrics, industry):
    rows = metrics if isinstance(metrics, list) else []
    last = next((r for r in reversed(rows) if isinstance(r, dict) and r.get("period")), None)
    if not last:
        return None
    keys = _FUNDAMENTALS.get(industry or "general", _FUNDAMENTALS["general"])
    values = {k: last[k] for k in keys if last.get(k) is not None}
    if "net_debt" in values and last.get("net_debt_basis"):
        values["net_debt_basis"] = last["net_debt_basis"]
    return {"period": last["period"], **values} if values else None


def _valuation_view(valuation):
    """The as-of multiples, or why there are none."""
    if not isinstance(valuation, dict):
        return None
    now = next((r for r in valuation.get("rows") or [] if r.get("id") == "valuation:as_of"), None)
    if not now:
        return {"reason": valuation.get("reason")}
    return {k: now.get(k) for k in ("price_date", "price", "market_cap", "pe", "ps", "fcf_yield", "ev_ebitda")} | {"ticker": valuation.get("ticker")}


def _comparison_view(comparison):
    if not isinstance(comparison, dict):
        return None
    return {
        "base_as_of": (comparison.get("base") or {}).get("as_of"),
        "summary": comparison.get("summary") or {},
        "new_filings": (comparison.get("new_filings") or [])[:20],
        "headline": comparison.get("headline") or {},
        "changes": (comparison.get("changes") or [])[:200],
    }


async def decide_judgments(thread_id, user_id, decisions):
    """Record the user's adopt/reject decisions and the resulting formal judgments."""
    from datetime import UTC, datetime

    from src.company_research.core import confirmed_judgments
    from src.server.database.conversation.threads_read import (
        get_thread_auth_meta,
        get_thread_by_id,
    )
    from src.server.database.conversation.threads_write import set_thread_metadata_key
    from src.server.database.workspace import get_workspace
    from src.server.services.artifacts.reader import ReadMode, snapshot_reader

    if not isinstance(decisions, dict) or not decisions:
        raise HTTPException(422, "No decisions given")
    if any(value not in ("adopted", "rejected", None) for value in decisions.values()):
        raise HTTPException(422, "A decision is adopted, rejected or null")
    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    thread = await get_thread_by_id(str(thread_id))
    metadata = (thread or {}).get("metadata") or {}
    if not metadata.get("company_research"):
        raise HTTPException(404, "Not a company research thread")
    if "adopted" in decisions.values():
        delivery = await research_result(thread_id, user_id, acquire=True, fresh=True)
        if delivery.get("state") != "partial" or (delivery.get("progress") or {}).get("status", "completed") != "completed":
            raise HTTPException(409, "Only verified research can be adopted")
    workspace = await get_workspace(str(owner["workspace_id"]))
    require_workspace_owner(workspace, user_id=user_id)
    async with snapshot_reader(workspace, user_id, ReadMode.OWNER) as reader:
        data = await reader.files.read(f"research/{thread_id}/judgments.json")
    if data is None:
        raise HTTPException(409, "This research has no judgments to decide yet")
    saved = json.loads(data)
    items = saved.get("items") or []
    if any(decisions.get(item["id"]) == "adopted" and not item.get("sources") for item in items):
        raise HTTPException(422, "Pending judgments cannot be adopted")
    known = {item["id"] for item in items}
    if not set(decisions) <= known:
        raise HTTPException(422, "Unknown judgment")
    record = metadata.get("company_research_judgments") or {}
    merged = {**(record.get("decisions") or {}), **decisions}
    merged = {key: value for key, value in merged.items() if value is not None}
    updated = {
        "decisions": merged,
        "confirmed": confirmed_judgments(items, merged, saved.get("base_judgments") or []),
        "updated_at": datetime.now(UTC).isoformat(),
    }
    await set_thread_metadata_key(str(thread_id), "company_research_judgments", updated)
    return {"items": items, **updated}


def build_timeline(versions):
    """Each judgment's line across versions: proposed, decided, then every review.

    ``versions`` is [{thread_id, as_of, version, judgments (judgments.json or None),
    decisions}] oldest first. A review names its base judgment's id, so the line
    follows that id from the version that proposed it.
    """
    lines = {}
    for v in versions:
        items = (v.get("judgments") or {}).get("items") or []
        decisions = v.get("decisions") or {}
        for item in items:
            event = {
                "thread_id": v["thread_id"],
                "as_of": v.get("as_of"),
                "version": v.get("version"),
                "decision": decisions.get(item.get("id")),
            }
            if item.get("kind") == "new":
                line = lines.setdefault(item["id"], {"id": item["id"], "statement": item.get("statement"), "events": [], "counts": {}})
                line["events"].append({**event, "kind": "proposed", "statement": item.get("statement")})
            elif item.get("kind") == "review" and item.get("base_id"):
                line = lines.setdefault(item["base_id"], {"id": item["base_id"], "statement": item.get("statement"), "events": [], "counts": {}})
                verdict = item.get("verdict")
                line["events"].append({**event, "kind": "review", "verdict": verdict, "reason": item.get("reason"), "proposed_statement": item.get("proposed_statement")})
                line["counts"][verdict] = line["counts"].get(verdict, 0) + 1
                if event["decision"] == "adopted" and item.get("proposed_statement"):
                    line["statement"] = item["proposed_statement"]
    return sorted(lines.values(), key=lambda line: (len(line["id"]), line["id"]))


# Windows after a judgment was proposed, by the review's as-of date (days).
BACKTEST_WINDOWS = (("0-6m", 0, 183), ("6-12m", 184, 366), ("12-24m", 367, 731), ("24m+", 732, None))
DECIDED = ("support", "weaken", "mixed")


def backtest_stats(lines):
    """How later evidence treated the judgments: per window after proposal,
    each judgment's latest reviewed verdict (a same-date re-check counts
    once). Supported, weakened and mixed make the denominator; insufficient,
    pending and never reviewed are listed apart. This measures support by
    later filings, not investment returns."""
    from datetime import date

    def day(value):
        try:
            return date.fromisoformat(str(value)[:10])
        except ValueError:
            return None

    windows = {name: {"support": 0, "weaken": 0, "mixed": 0, "insufficient": 0, "pending": 0} for name, *_ in BACKTEST_WINDOWS}
    never = 0
    for line in lines:
        proposed = next((e for e in line.get("events") or [] if e.get("kind") == "proposed"), None)
        reviews = [e for e in line.get("events") or [] if e.get("kind") == "review"]
        if not reviews:
            never += 1
            continue
        start = day((proposed or {}).get("as_of")) or day(reviews[0].get("as_of"))
        latest = {}
        for event in reviews:  # oldest first: a later one in the window replaces it
            at = day(event.get("as_of"))
            if not (start and at):
                continue
            elapsed = (at - start).days
            for name, low, high in BACKTEST_WINDOWS:
                if elapsed >= low and (high is None or elapsed <= high):
                    latest[name] = event
        for name, event in latest.items():
            verdict = event.get("verdict")
            key = verdict if verdict in windows[name] else "pending"
            windows[name][key] += 1
    out = []
    for name, *_ in BACKTEST_WINDOWS:
        counts = windows[name]
        decided = sum(counts[k] for k in DECIDED)
        if not decided and not counts["insufficient"] and not counts["pending"]:
            continue
        out.append({"window": name, **counts, "decided": decided,
                    "support_rate": round(counts["support"] / decided, 4) if decided else None})
    total = {k: sum(w[k] for w in out) for k in ("support", "weaken", "mixed", "insufficient", "pending", "decided")}
    return {
        "windows": out,
        "total": {**total, "support_rate": round(total["support"] / total["decided"], 4) if total["decided"] else None},
        "judgments": len(lines),
        "never_reviewed": never,
        "note": "后续申报对判断的支持程度，不代表投资收益或预测胜率。",
    }


async def judgment_timeline(thread_id, user_id):
    """The judgment timeline of this thread's company in its workspace."""
    from src.server.database.conversation.threads_read import (
        get_research_versions,
        get_thread_auth_meta,
        get_thread_by_id,
    )
    from src.server.database.workspace import get_workspace
    from src.server.services.artifacts.reader import ReadMode, snapshot_reader

    owner = await get_thread_auth_meta(str(thread_id))
    if not owner or owner["user_id"] != user_id:
        raise HTTPException(404, "Thread not found")
    spec = (((await get_thread_by_id(str(thread_id))) or {}).get("metadata") or {}).get("company_research")
    if not spec:
        raise HTTPException(404, "Not a company research thread")
    workspace = await get_workspace(str(owner["workspace_id"]))
    require_workspace_owner(workspace, user_id=user_id)
    rows = await get_research_versions(str(owner["workspace_id"]), spec["cik"])
    # Only follow the selected branch. J1 is local to its originating study.
    by_id = {str(row["conversation_thread_id"]): row for row in rows}
    rows = []
    cursor = str(thread_id)
    while cursor in by_id:
        row = by_id.pop(cursor)
        rows.append(row)
        meta = row.get("metadata") or {}
        cursor = str(meta.get("company_research_repair") or meta.get("company_research_base"))
    rows.sort(key=lambda r: (((r.get("metadata") or {}).get("company_research") or {}).get("as_of") or "", r.get("created_at") or ""))

    async def read(reader, tid):
        try:
            raw = await reader.files.read(f"research/{tid}/judgments.json")
            return json.loads(raw) if raw else None
        except (ValueError, TypeError):
            return None

    async with snapshot_reader(workspace, user_id, ReadMode.WARM_OR_STORED) as reader:
        ids = [str(r["conversation_thread_id"]) for r in rows]
        files = await asyncio.gather(*(read(reader, tid) for tid in ids))
    versions = []
    for row, judgments in zip(rows, files):
        metadata = row.get("metadata") or {}
        versions.append({
            "thread_id": str(row["conversation_thread_id"]),
            "as_of": (metadata.get("company_research") or {}).get("as_of"),
            "version": int(metadata.get("company_research_version") or 1),
            "judgments": judgments,
            "decisions": (metadata.get("company_research_judgments") or {}).get("decisions") or {},
        })
    lines = build_timeline(versions)
    return {"cik": spec["cik"], "current": str(thread_id), "judgments": lines, "stats": backtest_stats(lines)}
