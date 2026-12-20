"""Files every collect writes, for test folders built by hand."""

import json
from pathlib import Path


def complete(root: Path) -> None:
    """Add the market snapshot and quarterly series a real collect always writes."""
    (root / "raw").mkdir(parents=True, exist_ok=True)
    if not (root / "raw" / "market.json").is_file():
        (root / "raw" / "market.json").write_text(json.dumps({"ticker": None, "error": "no prices in tests"}))
    if not (root / "quarters.json").is_file():
        (root / "quarters.json").write_text(json.dumps({"quarters": [], "revisions": [], "gaps": [], "notes": []}))
