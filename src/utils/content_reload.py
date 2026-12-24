"""Reload the development server when code changed, not when a file was touched.

A synced folder (iCloud's Desktop, Dropbox) rewrites a file's attributes minutes
after it was saved and leaves copies such as ``name 2.py`` beside it. Uvicorn
restarts for each of those, and a restart cuts every conversation in progress.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

_SYNC_COPY = re.compile(r" \d+$")
_SKIPPED = {"node_modules", "__pycache__", "site-packages"}


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


class ContentChanged:
    """Which of the reported paths hold other code than when last seen."""

    def __init__(self, root: Path, ignored: tuple[str, ...] = ()) -> None:
        self.root = root.resolve()
        self.ignored = ignored
        self.seen = {p: _digest(p) for p in self._files(self.root)}

    def _files(self, folder: Path):
        for path in folder.iterdir():
            if path.name.startswith(".") or path.name in _SKIPPED or path.is_symlink():
                continue
            if path.is_dir():
                yield from self._files(path)
            elif path.suffix == ".py":
                yield path

    def __call__(self, paths: list[Path]) -> list[Path]:
        changed = []
        for path in {p.resolve() for p in paths}:
            if _SYNC_COPY.search(path.stem) or self._ignored(path):
                continue
            now = _digest(path)
            if now != self.seen.get(path):
                self.seen[path] = now
                changed.append(path)
        return changed

    def _ignored(self, path: Path) -> bool:
        return any(path.is_relative_to(self.root / name) for name in self.ignored)


def install(root: Path, ignored: tuple[str, ...] = ()) -> None:
    """Have uvicorn's file watcher restart for changed content only."""
    from uvicorn.supervisors import watchfilesreload

    changed = ContentChanged(root, ignored)
    reported = watchfilesreload.WatchFilesReload.should_restart

    def should_restart(self):
        return changed(reported(self) or []) or None

    watchfilesreload.WatchFilesReload.should_restart = should_restart
