"""The JavaScript library every workflow script runs with: ``workflows/_lib``.

One text, evaluated between the prelude and the script, so a script of any
origin (shipped, plugin, saved by the user, written on the spot) has the same
quality gate without copying it. Read from disk again whenever a file changes:
adding to it needs no restart.
"""

from __future__ import annotations

from pathlib import Path

_cache: dict[Path, tuple[tuple[tuple[str, int, int], ...], str]] = {}


def library_source(root: Path | None = None) -> str:
    """The library's files, in name order; "" where the repository ships none."""
    folder = (root or Path.cwd()) / "workflows" / "_lib"
    files = sorted(folder.glob("*.js")) if folder.is_dir() else []
    stamp = tuple((f.name, (s := f.stat()).st_mtime_ns, s.st_size) for f in files)
    # The semicolon keeps a file that ends in `})()` from calling the next one.
    known = _cache.get(folder)
    if known is None or known[0] != stamp:
        known = (stamp, "\n;\n".join(f.read_text(encoding="utf-8") for f in files))
        _cache[folder] = known
    return known[1]
