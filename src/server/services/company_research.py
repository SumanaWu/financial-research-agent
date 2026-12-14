import asyncio
import hashlib
import json
import re
import time

from fastapi import HTTPException

from src.company_research.cli import get_json
from src.company_research.core import (
    ResearchRequest,
    fold_delivery,
    quarter_source_ids,
    validate_analysis,
    validate_bundle,
)
from src.server.utils.api import require_workspace_owner


async def resolve_company(request):
    try:
        data = await asyncio.to_thread(
            get_json, "https://www.sec.gov/files/company_tickers.json", request.identity
        )
    except (OSError, ValueError):
        raise HTTPException(503, "SEC unavailable or access identity invalid")
    symbol = request.symbol.upper()
    matches = [
        {"cik": str(r["cik_str"]).zfill(10), "name": r["title"], "ticker": r["ticker"]}
        for r in data.values()
        if r["ticker"].upper() == symbol
        or str(r["cik_str"]).zfill(10) == symbol.zfill(10)
    ]
    return {
        "candidates": matches,
        "note": "Ticker mapping is current; use CIK to identify a historical issuer.",
    }


_STALE_RUN_S = 6 * 3600


def run_progress(progress):
    """Normalize progress.json; a run "running" for hours was interrupted."""
    if not isinstance(progress, dict) or "status" not in progress:
        return None
    started = progress.get("started_at") or 0
    if progress["status"] == "running" and time.time() - started > _STALE_RUN_S:
        progress = {**progress, "status": "interrupted", "error": progress.get("current") or "interrupted"}
    return progress


async def base_research_scope(base_thread_id, user_id, *, workspace_id, spec):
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
    if base.as_of >= spec.as_of:
        raise HTTPException(422, "A review needs a later cutoff date than its base")
    return {
        "thread_id": base_thread_id,
        "version": int(metadata.get("company_research_version") or 1),
        "identity": metadata.get("company_research_identity"),
    }


# One level of sealed subfolders; everything else in a manifest is a plain name.
_SEALED_NAME = re.compile(r"^(?:(?:raw|evidence|analysis)/)?[A-Za-z0-9][A-Za-z0-9._#\-]{0,200}$")
_MAX_MANIFEST_ENTRIES = 400
_SMALL_FILE = 2_000_000
_RAW_FILE = 25_000_000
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


async def research_result(thread_id, user_id, *, acquire=False):
    """Independently re-check a research delivery.

    ``acquire`` is the owner's explicit check: it also re-hashes the raw SEC
    documents and evidence files, which are large; the routine end-of-run
    check verifies the delivered top-level files only.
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

        async def read_json(name, default=None):
            data = await read(name)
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
            checks = validate_bundle(
                ResearchRequest(**spec), observations, json.loads(metrics)
            )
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
            if analysis is not None:
                ids = set(await read_json("evidence/ids.json", [])) | quarter_source_ids(quarters)
                checks["errors"].extend(
                    validate_analysis(analysis, observations, sources, ids)
                )
            if progress and progress["status"] != "completed":
                checks["gaps"].append(
                    "Workflow did not finish: " + (progress.get("error") or progress["status"])
                )
            fold_delivery(
                checks,
                quarters=quarters,
                workbook=await read_json("workbook_check.json"),
                analysis=analysis,
            )
            if checks["errors"]:
                checks["state"] = "invalid"
            company = (await read_json("snapshot.json", {}) or {}).get("company")
        except (ValueError, KeyError, TypeError):
            raise HTTPException(422, "Research files are invalid")
    return {
        "spec": spec,
        **checks,
        "root": root,
        "company": company,
        "files": [name for name in entries if "/" not in name],
        "progress": progress,
        "deep_checked": bool(acquire),
        **version,
    }
