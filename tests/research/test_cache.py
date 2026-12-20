import json
import os
from datetime import UTC, datetime, timedelta

from src.company_research.cli import cached_json, prune_cache


def _company(cache, cik, size, used):
    folder = cache / cik
    folder.mkdir(parents=True)
    (folder / "companyfacts.json").write_bytes(b"x" * size)
    (folder / "companyfacts.json.meta").write_text(json.dumps({"fetched_at": datetime.now(UTC).isoformat()}))
    for p in folder.iterdir():
        os.utime(p, (used, used))


def test_the_cache_drops_least_recently_used_companies_down_to_its_cap(tmp_path):
    cache = tmp_path / "research" / ".cache"
    _company(cache, "0000000001", 600, 1000)
    _company(cache, "0000000002", 600, 3000)
    _company(cache, "0000000003", 600, 2000)
    (cache / "pace").write_text("0")
    out = prune_cache(cache, limit=1400)
    assert out["removed"] == ["0000000001"]
    assert sorted(p.name for p in cache.iterdir()) == ["0000000002", "0000000003", "pace"]
    assert prune_cache(cache, limit=10_000)["removed"] == []


def test_a_cache_hit_counts_as_use(tmp_path):
    cache = tmp_path / "c"
    _company(cache, "0000000009", 10, 1000)
    (cache / "0000000009" / "companyfacts.json").write_text("{}")
    data, hit = cached_json("u", "id", cache / "0000000009", "companyfacts.json", datetime.now(UTC) - timedelta(days=1))
    assert hit and data == {}
    assert (cache / "0000000009" / "companyfacts.json.meta").stat().st_mtime > 1000
