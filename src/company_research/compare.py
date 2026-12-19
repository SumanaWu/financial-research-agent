"""Old-vs-new comparison between a research version and its base version.

Deterministic: reads the two sealed research folders and lists what changed —
filings that are new since the base cutoff, values a later filing restated,
periods that did not exist before, and items that cannot be compared (a value
reported under a different XBRL tag, or no longer reported).
"""

import json
from pathlib import Path

from .core import calculate

HEADLINE = (
    "revenue",
    "net_income",
    "operating_cashflow",
    "free_cashflow",
    "net_margin",
    "revenue_growth",
    "debt_ratio",
    "cash_conversion",
)


def _load(root: Path, name: str, default):
    path = root / name
    return json.loads(path.read_text()) if path.exists() else default


def _annual(observations):
    return {(o["metric"], o["end"]): o for o in observations}


def _quarterly(series):
    found = {}
    for quarter in (series or {}).get("quarters", []):
        for metric, value in quarter["values"].items():
            found[(metric, quarter["end"])] = {**value, "label": quarter["label"]}
    return found


def _diff(base, new, scope, tag_of):
    changes = []
    base_ends = {end for _, end in base}
    newest_base = max(base_ends) if base_ends else ""
    for key in sorted(set(base) | set(new), key=lambda k: (k[1], k[0])):
        metric, end = key
        old, cur = base.get(key), new.get(key)
        if old and cur:
            if tag_of(old) and tag_of(cur) and tag_of(old) != tag_of(cur):
                changes.append(
                    {
                        "kind": "incomparable",
                        "scope": scope,
                        "metric": metric,
                        "end": end,
                        "reason": f"reported under {tag_of(cur)} instead of {tag_of(old)}",
                        "from": old["value"],
                        "to": cur["value"],
                        "sources": _sources(cur),
                    }
                )
            elif old["value"] != cur["value"]:
                changes.append(
                    {
                        "kind": "revision",
                        "scope": scope,
                        "metric": metric,
                        "end": end,
                        "from": old["value"],
                        "to": cur["value"],
                        "sources": _sources(cur),
                    }
                )
        elif cur and end > newest_base:
            changes.append(
                {
                    "kind": "new_period",
                    "scope": scope,
                    "metric": metric,
                    "end": end,
                    "to": cur["value"],
                    "sources": _sources(cur),
                    **({"label": cur["label"]} if "label" in cur else {}),
                }
            )
        elif cur and not old and base_ends and end < min(base_ends):
            changes.append(
                {
                    "kind": "incomparable",
                    "scope": scope,
                    "metric": metric,
                    "end": end,
                    "reason": "outside the base version's research range",
                    "to": cur["value"],
                    "sources": _sources(cur),
                }
            )
        elif old and not cur and end >= min((e for _, e in new), default=end):
            changes.append(
                {
                    "kind": "incomparable",
                    "scope": scope,
                    "metric": metric,
                    "end": end,
                    "reason": "no longer reported in the eligible filings",
                    "from": old["value"],
                    "sources": [],
                }
            )
    return changes


def _sources(item):
    if "sources" in item:
        return list(item["sources"])
    return [item["source_id"]] if item.get("source_id") else []


def compare(root: Path, base_root: Path) -> dict:
    if not (base_root / "request.json").is_file() or not (base_root / "observations.json").is_file():
        raise ValueError("Base research has no sealed snapshot to compare with")
    base_request = _load(base_root, "request.json", {})
    request = _load(root, "request.json", {})
    if base_request.get("cik") != request.get("cik"):
        raise ValueError("Base research covers a different company")
    base_sources = {s["id"] for s in _load(base_root, "sources.json", [])}
    new_filings = [
        {
            "id": s["id"],
            "form": s.get("form"),
            "report_date": s.get("reportDate"),
            "accepted": s.get("acceptanceDateTime"),
            "url": s.get("url"),
        }
        for s in _load(root, "sources.json", [])
        if s["id"] not in base_sources
    ]
    new_filings.sort(key=lambda f: f.get("accepted") or "")
    annual = _diff(
        _annual(_load(base_root, "observations.json", [])),
        _annual(_load(root, "observations.json", [])),
        "annual",
        lambda item: item.get("tag"),
    )
    quarterly = _diff(
        _quarterly(_load(base_root, "quarters.json", None)),
        _quarterly(_load(root, "quarters.json", None)),
        "quarterly",
        lambda item: (item.get("sources") or [""])[0].split(":")[1] if ":" in (item.get("sources") or [""])[0] else None,
    )
    base_metrics = _load(base_root, "metrics.json", [])
    new_metrics = calculate(_load(root, "observations.json", []), request.get("start"))
    headline = {
        "base_period": base_metrics[-1]["period"] if base_metrics else None,
        "period": new_metrics[-1]["period"] if new_metrics else None,
        "values": {
            key: {
                "from": base_metrics[-1].get(key) if base_metrics else None,
                "to": new_metrics[-1].get(key) if new_metrics else None,
            }
            for key in HEADLINE
        },
    }
    changes = annual + quarterly
    result = {
        "base": {
            "root": str(base_root),
            "as_of": base_request.get("as_of"),
            "cutoff_at": base_request.get("cutoff_at"),
        },
        "as_of": request.get("as_of"),
        "new_filings": new_filings,
        "changes": changes,
        "headline": headline,
        "summary": {
            "new_filings": len(new_filings),
            "revisions": sum(c["kind"] == "revision" for c in changes),
            "new_periods": sum(c["kind"] == "new_period" for c in changes),
            "incomparable": sum(c["kind"] == "incomparable" for c in changes),
        },
    }
    (root / "comparison.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return result
