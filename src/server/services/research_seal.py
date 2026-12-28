"""A delivered research stays as it was delivered, whatever runs beside it.

After delivery its thread may use code, the web and every sub-agent again, and
other threads of the workspace can always run code there. File tools refuse to
write a sealed folder, but a script can still change one, by mistake or on
purpose. So the program keeps a copy when it seals: the manifest's and the
copy's SHA-256 live on the thread's row, out of reach of anything that runs in
the workspace, and a check compares every file with them and puts back what
changed. A copy that was tampered with is never restored from; the research
then shows as changed, which the reader is told.
"""

from __future__ import annotations

import json
import logging
import shlex
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)

#: Top-level thread metadata key: ``{"manifest": sha, "archive": sha}``.
SEAL_KEY = "company_research_seal"
_TIMEOUT_S = 120

# Runs in the sandbox, from the workspace folder: argv is the mode, the
# research id and, for a check, the two hashes the server kept.
_PROGRAM = r'''
import hashlib, io, json, os, sys, tarfile
mode, tid = sys.argv[1], sys.argv[2]
root, copy = os.path.join("research", tid), os.path.join(".agents", "sealed", tid + ".tar.gz")
def sha(data): return hashlib.sha256(data).hexdigest()
def read(path):
    try:
        with open(path, "rb") as f: return f.read()
    except OSError: return None
def changed(manifest):
    out = []
    for name, want in json.loads(manifest).items():
        if name.startswith("/") or ".." in name.split("/"): continue
        data = read(os.path.join(root, name))
        if data is None or sha(data) != want: out.append(name)
    return out
manifest = read(os.path.join(root, "manifest.json"))
if mode == "seal":
    if manifest is None: print(json.dumps({"error": "not sealed"})); sys.exit()
    bad = changed(manifest)
    if bad: print(json.dumps({"error": "changed", "files": bad[:20]})); sys.exit()
    os.makedirs(os.path.dirname(copy), exist_ok=True)
    with tarfile.open(copy + ".tmp", "w:gz", compresslevel=3) as tar:
        for name in ["manifest.json", *json.loads(manifest)]: tar.add(os.path.join(root, name), arcname=name, recursive=False)
    os.replace(copy + ".tmp", copy)
    print(json.dumps({"manifest": sha(manifest), "archive": sha(read(copy))}))
else:
    want_manifest, want_copy = sys.argv[3], sys.argv[4]
    bad = ["manifest.json"] if manifest is None or sha(manifest) != want_manifest else changed(manifest)
    restored = False
    if bad:
        data = read(copy)
        if data is not None and sha(data) == want_copy:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
            bad = [n for n, body in files.items() if read(os.path.join(root, n)) != body]
            for name in bad:
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                if os.path.islink(path): os.unlink(path)
                with open(path, "wb") as f: f.write(files[name])
            restored = True
    print(json.dumps({"changed": bad[:50], "restored": restored}))
'''


class ResearchSeal:
    """Seals and checks the researches of one workspace over its sandbox."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    async def _run(self, *argv: str) -> dict[str, Any] | None:
        # A command opens in the computer's root; researches live in a workspace.
        command = f"cd {shlex.quote(self._backend.workspace_dir)} && python3 -I -c " + " ".join(shlex.quote(a) for a in (_PROGRAM, *argv))
        try:
            response = await self._backend.aexecute(command, timeout=_TIMEOUT_S)
            lines = (getattr(response, "output", "") or "").strip().splitlines()
            answer = json.loads(lines[-1]) if lines else None
        except Exception:  # noqa: BLE001 - reported as unknown, never as intact
            logger.warning("research seal command failed", exc_info=True)
            return None
        return answer if isinstance(answer, dict) else None

    async def seal(self, thread_id: str) -> bool:
        """Copy what the program just sealed and keep the hashes server-side."""
        from src.server.database.conversation.threads_write import set_thread_metadata_key

        thread_id = str(UUID(str(thread_id)))
        answer = await self._run("seal", thread_id)
        if not answer or not answer.get("archive"):
            logger.warning("research %s was not copied: %s", thread_id, (answer or {}).get("error"))
            return False
        return await set_thread_metadata_key(thread_id, SEAL_KEY, {"manifest": answer["manifest"], "archive": answer["archive"]})

    async def check(self, thread_id: str) -> dict[str, Any] | None:
        """``{changed, restored}``, or None when it has no copy to compare
        with or the sandbox did not answer."""
        from src.server.database.conversation.threads_read import get_thread_by_id

        thread_id = str(UUID(str(thread_id)))
        kept = (((await get_thread_by_id(thread_id)) or {}).get("metadata") or {}).get(SEAL_KEY) or {}
        if not kept.get("manifest") or not kept.get("archive"):
            return None
        answer = await self._run("check", thread_id, kept["manifest"], kept["archive"])
        if answer and answer.get("changed"):
            logger.warning("research %s had changed files %s, restored=%s", thread_id, answer["changed"], answer.get("restored"))
        return answer


class ResearchDesk:
    """What one conversation may do with its workspace's delivered researches."""

    def __init__(self, *, user_id: str, workspace_id: str) -> None:
        self._user_id = user_id
        self._workspace_id = workspace_id
        self.seal: ResearchSeal | None = None

    def bind(self, backend: Any) -> None:
        self.seal = ResearchSeal(backend)

    async def open(self, thread_id: str) -> dict[str, Any]:
        """The scope of a delivered research named by a workflow, put back as
        sealed first if something changed it."""
        from src.server.services.research_access import open_research

        try:
            return await open_research(thread_id, user_id=self._user_id, workspace_id=self._workspace_id)
        except ValueError:
            # Not ownership (checked again below): a changed file may be put back.
            if self.seal is None or not await self._mine(thread_id):
                raise
            answer = await self.seal.check(thread_id)
            if not answer or not answer.get("restored"):
                raise
        return await open_research(thread_id, user_id=self._user_id, workspace_id=self._workspace_id)

    async def _mine(self, thread_id: str) -> bool:
        from src.server.database.conversation.threads_read import get_thread_auth_meta

        try:
            owner = await get_thread_auth_meta(str(UUID(str(thread_id))))
        except ValueError:
            return False
        return bool(owner) and owner["user_id"] == self._user_id and str(owner["workspace_id"]) == str(self._workspace_id)
