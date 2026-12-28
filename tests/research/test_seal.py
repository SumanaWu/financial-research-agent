"""A delivered research stays as delivered while its thread works freely."""

from __future__ import annotations

import hashlib
import importlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from ptc_agent.agent.backends.langgraph_store import ReadOnlyStoreError
from ptc_agent.agent.backends.sealed import SealedResearchView
from ptc_agent.agent.middleware.research_seal import ResearchSealMiddleware
from src.server.services import research_access
from src.server.services.research_seal import SEAL_KEY, ResearchDesk, ResearchSeal

TID = "206ca09e-3473-464c-b4c9-1926eb0b5026"


@pytest.fixture
def thread(monkeypatch):
    from src.server.database.conversation import threads_read, threads_write

    row = {"user_id": "u1", "workspace_id": "w1", "metadata": {"company_research": {"cik": "1", "as_of": "2024-12-31"}}}

    async def get(tid):
        return row

    async def put(tid, key, value):
        row["metadata"][key] = value
        return True

    monkeypatch.setattr(threads_read, "get_thread_by_id", get)
    monkeypatch.setattr(threads_read, "get_thread_auth_meta", get)
    monkeypatch.setattr(threads_write, "set_thread_metadata_key", put)
    return row


@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "research" / TID
    (root / "raw").mkdir(parents=True)
    (root / "report.html").write_text("结论")
    (root / "raw" / "10k.htm").write_text("原文")
    names = ["report.html", "raw/10k.htm"]
    (root / "manifest.json").write_text(json.dumps({n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in names}))
    return tmp_path


class Shell:
    """A machine's shell: it opens in the computer's root, above the workspaces."""

    def __init__(self, workspace):
        self.workspace_dir, self.cwd = str(workspace), workspace.parent

    async def aexecute(self, command, timeout=None):
        done = subprocess.run(command, shell=True, cwd=self.cwd, capture_output=True, text=True, timeout=60)
        return SimpleNamespace(output=done.stdout + done.stderr, exit_code=done.returncode)


@pytest.mark.asyncio
async def test_changed_deleted_and_rewritten_files_are_put_back(thread, folder) -> None:
    seal, root = ResearchSeal(Shell(folder)), folder / "research" / TID
    assert await seal.check(TID) is None  # nothing kept yet
    assert await seal.seal(TID) and await seal.check(TID) == {"changed": [], "restored": False}
    (root / "raw" / "10k.htm").unlink()
    (root / "report.html").write_text("改过的结论")
    # Rewriting the manifest to match does not hide it: its hash is the server's.
    (root / "manifest.json").write_text(json.dumps({"report.html": hashlib.sha256("改过的结论".encode()).hexdigest()}))
    answer = await seal.check(TID)
    assert answer["restored"] and set(answer["changed"]) == {"manifest.json", "raw/10k.htm", "report.html"}
    assert (root / "report.html").read_text() == "结论" and (root / "raw" / "10k.htm").exists()


@pytest.mark.asyncio
async def test_a_tampered_copy_restores_nothing(thread, folder) -> None:
    seal, root = ResearchSeal(Shell(folder)), folder / "research" / TID
    await seal.seal(TID)
    (folder / ".agents" / "sealed" / f"{TID}.tar.gz").write_bytes(b"junk")
    (root / "report.html").write_text("改过的结论")
    assert await seal.check(TID) == {"changed": ["report.html"], "restored": False}
    # A research already changed is not copied as if it were the delivery.
    assert not await seal.seal(TID)


@pytest.mark.asyncio
async def test_the_turn_puts_files_back_and_says_so(thread, folder) -> None:
    middleware = ResearchSealMiddleware(ResearchSeal(Shell(folder)), TID)
    assert await middleware.abefore_agent({}, None) is None and thread["metadata"][SEAL_KEY]
    (folder / "research" / TID / "report.html").write_text("改过的结论")
    note = (await middleware.aafter_agent({}, None))["messages"][0]
    assert "report.html" in note.content and "put back" in note.content and note.additional_kwargs["lc_source"]


@pytest.mark.asyncio
async def test_agents_cannot_write_into_a_sealed_folder() -> None:
    written = []

    class Inner:
        def normalize_path(self, path):
            return "/home/workspace/" + path.lstrip("/")

        async def awrite_text(self, path, content):
            written.append(path)
            return True

        async def aread_text(self, path):
            return "ok"

    view = SealedResearchView(Inner())
    for path in (f"research/{TID}/report.html", f"/home/workspace/research/{TID}/new.md", f"./research/{TID}/x"):
        with pytest.raises(ReadOnlyStoreError, match="sealed"):
            await view.awrite_text(path, "x")
        with pytest.raises(ReadOnlyStoreError):
            await view.aedit_text(path, "a", "b")
    assert await view.awrite_text("research/notes.md", "x") and await view.awrite_text(f"after/{TID}/x.md", "x")
    assert written == ["research/notes.md", f"after/{TID}/x.md"] and await view.aread_text(f"research/{TID}/report.html") == "ok"


@pytest.mark.asyncio
async def test_another_thread_opens_only_its_own_workspaces_delivered_research(thread, folder, monkeypatch) -> None:
    company_research = importlib.import_module("src.server.services.company_research")

    state = {"state": "partial", "files": ["report.html"], "company": "Apple Inc."}

    async def result(tid, user_id, **kw):
        return dict(state)

    monkeypatch.setattr(company_research, "research_result", result)
    desk = ResearchDesk(user_id="u1", workspace_id="w1")
    scope = await desk.open(TID)
    assert scope["spec"]["cik"] == "1" and "identity" not in scope
    assert thread["metadata"][research_access.DELIVERY_KEY]["company"] == "Apple Inc."
    for other in (ResearchDesk(user_id="u2", workspace_id="w1"), ResearchDesk(user_id="u1", workspace_id="w2")):
        with pytest.raises(ValueError, match="not a company research delivered"):
            await other.open(TID)
    for bad in ("../secrets", TID.upper(), "x"):
        with pytest.raises(ValueError, match="not a company research"):
            await desk.open(bad)
    state["state"] = "running"
    with pytest.raises(ValueError, match="not been delivered"):
        await desk.open(TID)


@pytest.mark.asyncio
async def test_a_thread_opens_after_delivery_and_closes_while_producing(thread, monkeypatch) -> None:
    company_research = importlib.import_module("src.server.services.company_research")

    now = {"state": "partial", "files": ["report.html"]}

    async def result(tid, user_id, **kw):
        if isinstance(now, dict) and now.get("raise"):
            raise RuntimeError("sandbox asleep")
        return dict(now)

    monkeypatch.setattr(company_research, "research_result", result)
    meta = thread["metadata"]
    assert await research_access.research_is_open(TID, "u1", meta)
    assert not await research_access.research_is_open(TID, "u1", meta, resuming=True)
    for state in ("running", "failed", "pending", "blocked"):
        now["state"] = state
        assert not await research_access.research_is_open(TID, "u1", meta)
    now["raise"] = True
    assert await research_access.research_is_open(TID, "u1", meta)  # the last check said delivered
    assert not await research_access.research_is_open(TID, "u1", {})
    now.clear()
    now.update(state="invalid", files=["report.html"])
    assert not await research_access.research_is_open(TID, "u1", meta)
    assert await research_access.research_is_open(TID, "u1", {**meta, SEAL_KEY: {"manifest": "a", "archive": "b"}})
