"""Registry of repository-shipped workflows: ``workflows/<name>/``.

A folder holds ``workflow.js`` (a script, with its card in ``capability.json``)
or ``workflow.json`` (declared steps and card in one file, see
``declarative.py``). The folder is read again whenever a file in it changes, so
a workflow added to the repository is there at the next turn, without a restart.
"""

from __future__ import annotations

import json
from pathlib import Path

import structlog

from ptc_agent.agent.capabilities import CapabilityCard, card_from_data, card_from_file

from ptc_agent.agent.middleware.background_subagent.workflow.declarative import (
    compile_plan,
)
from ptc_agent.agent.middleware.background_subagent.workflow.engine import (
    WorkflowMeta,
    WorkflowScriptError,
    compile_check,
)

logger = structlog.get_logger(__name__)

_FILES = ("workflow.js", "workflow.json", "capability.json")


class PrebuiltWorkflowRegistry:
    """Load validated prebuilt workflows from a repository root."""

    def __init__(self, root: Path | None = None) -> None:
        self._scripts: dict[str, str] = {}
        self._metadata: dict[str, WorkflowMeta] = {}
        self._cards: dict[str, CapabilityCard] = {}
        #: Folders that were left out, and why (told to whoever asks for one, and logged).
        self.problems: dict[str, str] = {}
        workflows_dir = (root or Path.cwd()) / "workflows"
        if not workflows_dir.is_dir():
            # cwd-anchored: a process launched outside the repo root gets an
            # empty registry — say so instead of vanishing silently.
            logger.info(
                "No prebuilt workflows directory; registry is empty",
                path=str(workflows_dir),
            )
            return
        for folder in sorted(p for p in workflows_dir.iterdir() if p.is_dir() and not p.name.startswith("_")):
            try:
                self._load(folder)
            except Exception as error:
                self.problems[folder.name] = str(error)
                logger.warning(
                    "Skipping invalid prebuilt workflow",
                    path=str(folder),
                    error=str(error),
                )

    def _load(self, folder: Path) -> None:
        name = folder.name
        script_path, plan_path, card_path = (folder / f for f in _FILES)
        card: CapabilityCard | None = None
        if script_path.is_file():
            source = script_path.read_text(encoding="utf-8")
        elif plan_path.is_file():
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            source = compile_plan(plan)
            card = card_from_data(name, plan, description=str(plan.get("description") or ""), shipped=True)
        else:
            return
        meta = compile_check(source)
        if meta.name != name:
            raise WorkflowScriptError(f"meta.name '{meta.name}' must match directory '{name}'")
        if card is None:
            plain = CapabilityCard(name=name, kind="workflow", purpose=meta.description, use_when=meta.description)
            try:
                card = card_from_file(name, card_path) if card_path.is_file() else plain
            except Exception as error:
                self.problems[name] = str(error)
                logger.warning("Invalid workflow capability card", path=str(card_path), error=str(error))
                card = plain
        self._scripts[name], self._metadata[name], self._cards[name] = source, meta, card

    def get(self, name: str) -> str | None:
        return self._scripts.get(name)

    def meta(self, name: str) -> WorkflowMeta | None:
        return self._metadata.get(name)

    def card(self, name: str) -> CapabilityCard | None:
        return self._cards.get(name)

    def cards(self) -> list[CapabilityCard]:
        return [self._cards[name] for name in self.names() if name in self._cards]

    def names(self) -> list[str]:
        return sorted(self._scripts)

    def files(self) -> dict[str, str]:
        """Mount keys — flat ``<name>.js``, matching the user tier's shape so
        a script edited in the overlay lands on the name it runs under."""
        return {f"{name}.js": self._scripts[name] for name in self.names()}


_loaded: dict[Path, tuple[tuple, PrebuiltWorkflowRegistry]] = {}


def _stamp(root: Path) -> tuple:
    """Every workflow file's name, time and size: what a reload is decided by."""
    rows = []
    for name in _FILES:
        for path in (root / "workflows").glob(f"*/{name}"):
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(sorted(rows))


def get_prebuilt_workflows() -> PrebuiltWorkflowRegistry:
    """The shipped workflows as the files are now; the same object until one changes."""
    root = Path.cwd()
    stamp = _stamp(root)
    known = _loaded.get(root)
    if known is None or known[0] != stamp:
        known = (stamp, PrebuiltWorkflowRegistry(root))
        _loaded[root] = known
    return known[1]
