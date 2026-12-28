"""Server-side delivery check: sealed raw evidence, workbook and narrative status."""

import asyncio
import json
import sys
import types
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from test_pipeline import ACC, bundle

from src.company_research.cli import finalize, prepare, write


@pytest.fixture(autouse=True)
def _fresh_service_module():
    original = sys.modules.pop("src.server.services.company_research", None)
    yield
    sys.modules.pop("src.server.services.company_research", None)
    if original is not None:
        sys.modules["src.server.services.company_research"] = original


THREAD = "11111111-2222-3333-4444-555555555555"
SPEC = {"cik": "0000320193", "as_of": "2024-12-31", "focus": ""}


def _install_fakes(monkeypatch, root: Path, metadata=None):
    threads = types.ModuleType("threads_read")

    async def get_thread_auth_meta(thread_id, **_):
        return {"user_id": "u", "workspace_id": "w"}

    async def get_thread_by_id(thread_id):
        return {"metadata": metadata or {"company_research": SPEC}}

    threads.get_thread_auth_meta = get_thread_auth_meta
    threads.get_thread_by_id = get_thread_by_id
    workspace = types.ModuleType("workspace")

    async def get_workspace(_):
        return {"user_id": "u"}

    workspace.get_workspace = get_workspace
    reader_mod = types.ModuleType("reader")

    class ReadMode:
        OWNER = "owner"
        WARM_OR_STORED = "warm"

    class Files:
        async def read(self, path):
            p = root / path.split("/", 2)[2]
            return p.read_bytes() if p.is_file() else None

    @asynccontextmanager
    async def snapshot_reader(*_args):
        yield types.SimpleNamespace(files=Files())

    reader_mod.ReadMode = ReadMode
    reader_mod.snapshot_reader = snapshot_reader
    for name, module in {
        "src.server.database.conversation.threads_read": threads,
        "src.server.database.workspace": workspace,
        "src.server.services.artifacts.reader": reader_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    utils = types.ModuleType("api")
    utils.require_workspace_owner = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "src.server.utils.api", utils)
    import importlib

    return importlib.import_module("src.server.services.company_research")


def _sealed(tmp_path):
    bundle(tmp_path)
    write(tmp_path / "request.json", {**SPEC, "cutoff_at": None})
    prepare(tmp_path, xlsx_scripts=None)
    (tmp_path / "analysis").mkdir()
    write(
        tmp_path / "analysis" / "risks.json",
        {"claims": [{"text": "Competition.", "sources": [f"{ACC}#risk-p1"]}]},
    )
    finalize(tmp_path)


def test_paragraph_citations_pass_and_status_gaps_are_reported(tmp_path, monkeypatch):
    _sealed(tmp_path)
    service = _install_fakes(monkeypatch, tmp_path)
    result = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert result["errors"] == []
    assert result["state"] == "partial"
    assert result["company"] == "Apple Inc."
    assert "Analysis section unavailable:business" in result["gaps"]
    assert "Workbook recalculation not verified" in result["gaps"]
    assert result["version"] == 1
    assert "raw" not in "".join(result["files"])


def test_the_citable_ids_of_a_large_bank_s_filings_can_be_read(tmp_path, monkeypatch):
    """Live run: ten bank filings gave 2.2 MB of cell ids, past the limit of a
    small file, and a finished research was never delivered."""
    _sealed(tmp_path)
    ids = tmp_path / "evidence" / "ids.json"
    ids.write_text(json.dumps([*json.loads(ids.read_text()), *(f"{ACC}#table-p{n}:r1c1" for n in range(60_000))]))
    assert ids.stat().st_size > 2_000_000
    service = _install_fakes(monkeypatch, tmp_path)
    assert asyncio.run(service.research_result(THREAD, "u"))["state"] == "partial"


def test_a_sealed_memo_is_listed_and_checked(tmp_path, monkeypatch):
    from src.company_research.memo import seal_memo

    _sealed(tmp_path)
    (tmp_path / "memo").mkdir()
    (tmp_path / "memo" / "memo.pdf").write_bytes(b"%PDF-1.4 memo")
    (tmp_path / "memo" / "draft.json").write_text("{}")
    seal_memo(tmp_path)
    service = _install_fakes(monkeypatch, tmp_path)
    result = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert result["errors"] == [] and result["memos"] == ["memo/memo.pdf"]
    (tmp_path / "memo" / "memo.pdf").write_bytes(b"%PDF-1.4 edited")
    result = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert result["errors"] == ["file_changed:memo/memo.pdf"]


def test_tampered_raw_filing_is_caught_only_by_the_deep_check(tmp_path, monkeypatch):
    _sealed(tmp_path)
    (tmp_path / "raw" / f"{ACC}.html").write_text("<p>edited</p>")
    service = _install_fakes(monkeypatch, tmp_path)
    shallow = asyncio.run(service.research_result(THREAD, "u", acquire=False))
    deep = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert shallow["errors"] == []
    assert deep["errors"] == [f"file_changed:raw/{ACC}.html"]
    assert deep["state"] == "invalid"


def test_manifest_path_escape_is_rejected(tmp_path, monkeypatch):
    _sealed(tmp_path)
    manifest = json.loads((tmp_path / "manifest.json").read_text())
    manifest["../secret"] = "0"
    write(tmp_path / "manifest.json", manifest)
    service = _install_fakes(monkeypatch, tmp_path)
    with pytest.raises(Exception) as caught:
        asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert getattr(caught.value, "status_code", None) == 422


def test_pending_until_the_workflow_starts(tmp_path, monkeypatch):
    service = _install_fakes(monkeypatch, tmp_path)
    result = asyncio.run(service.research_result(THREAD, "u"))
    assert result["state"] == "pending"
    assert result["progress"] is None


def test_running_progress_hides_sealed_intermediate_files(tmp_path, monkeypatch):
    import time

    _sealed(tmp_path)
    write(tmp_path / "progress.json", {"status": "running", "started_at": time.time(), "current": "analysis"})
    service = _install_fakes(monkeypatch, tmp_path)
    result = asyncio.run(service.research_result(THREAD, "u"))
    assert result["state"] == "running"
    assert result["progress"]["current"] == "analysis"


def test_failed_run_without_files_is_failed_and_stale_runs_are_interrupted(tmp_path, monkeypatch):
    write(tmp_path / "progress.json", {"status": "running", "started_at": 1, "current": "collect"})
    service = _install_fakes(monkeypatch, tmp_path)
    result = asyncio.run(service.research_result(THREAD, "u"))
    assert result["state"] == "failed"
    assert result["progress"]["status"] == "interrupted"


def _versions(monkeypatch, root, progress):
    if progress is not None:
        write(root / "progress.json", progress)
    service = _install_fakes(monkeypatch, root)
    threads = sys.modules["src.server.database.conversation.threads_read"]

    async def get_research_versions(workspace_id, cik):
        return [{"conversation_thread_id": THREAD, "title": "AAPL", "created_at": None, "metadata": {"company_research": SPEC}}]

    threads.get_research_versions = get_research_versions
    return asyncio.run(service.research_versions(THREAD, "u"))["versions"]


def test_versions_mark_a_sealed_completed_run_as_delivered(monkeypatch, tmp_path):
    _sealed(tmp_path)
    import time

    versions = _versions(monkeypatch, tmp_path, {"status": "completed", "started_at": time.time()})
    assert versions[0]["status"] == "delivered"


def test_versions_mark_a_failed_run(monkeypatch, tmp_path):
    _sealed(tmp_path)
    import time

    versions = _versions(monkeypatch, tmp_path, {"status": "failed", "started_at": time.time(), "error": "x"})
    assert versions[0]["status"] == "failed"


class _FakeRedis:
    def __init__(self):
        self.store = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None):
        self.store[key] = value

    async def delete(self, key):
        self.store.pop(key, None)


def test_a_clean_finished_check_is_reused_until_a_fresh_one(tmp_path, monkeypatch):
    _sealed(tmp_path)
    write(tmp_path / "progress.json", {"status": "completed", "steps": {}})
    service = _install_fakes(monkeypatch, tmp_path)
    redis = _FakeRedis()

    async def client():
        return redis

    monkeypatch.setattr(service, "_cache_client", client)
    first = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert "cached" not in first and len(redis.store) == 1
    (tmp_path / "raw" / f"{ACC}.html").write_text("<p>edited</p>")
    again = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert again["cached"] is True and again["errors"] == []
    fresh = asyncio.run(service.research_result(THREAD, "u", acquire=True, fresh=True))
    assert fresh["errors"] == [f"file_changed:raw/{ACC}.html"]
    later = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert "cached" not in later and later["errors"] == [f"file_changed:raw/{ACC}.html"]


def test_the_run_ledger_rides_beside_the_result_and_the_cached_check(tmp_path, monkeypatch):
    from ptc_agent.agent.middleware.background_subagent.workflow.driver import run_ledger

    _sealed(tmp_path)
    write(tmp_path / "progress.json", {"status": "completed", "steps": {}})
    service = _install_fakes(monkeypatch, tmp_path)
    redis = _FakeRedis()

    async def client():
        return redis

    monkeypatch.setattr(service, "_cache_client", client)
    first = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert first["run"] is None
    # The ledger is written after the seal, outside the manifest.
    children = [
        {"seq": 1, "label": "valuation", "agent_type": "equity-analyst", "phase": "analysis", "status": "ok",
         "duration_s": 40.0, "calls": 6, "input_tokens": 100, "cached_tokens": 50, "output_tokens": 10, "cost_usd": 0.02},
    ]
    write(tmp_path / "run_ledger.json", run_ledger(children, run_id="wf", workflow="company-research", status="completed", duration_s=50.0))
    again = asyncio.run(service.research_result(THREAD, "u", acquire=True))
    assert again["cached"] is True and again["errors"] == []
    assert again["run"]["calls"] == 6 and again["run"]["cost_usd"] == 0.02
    assert again["run"]["phases"][0] == {"phase": "analysis", "seconds": 40.0, "agents": 1, "calls": 6, "cost_usd": 0.02}
    assert again["run"]["slowest"][0]["label"] == "valuation"
