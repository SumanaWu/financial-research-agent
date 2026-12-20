import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "research_bench", Path(__file__).resolve().parents[2] / "scripts" / "research_bench.py"
)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_usage_totals_sums_models_and_splits_main_and_subagents():
    rows = [
        {"msg_type": "ptc", "token_usage": {"total_cost": 0.01, "by_model": {"m": {"call_count": 3, "input_tokens": 100, "cached_tokens": 90, "output_tokens": 10}}}},
        {"msg_type": "task", "token_usage": {"total_cost": 0.02, "by_model": {"m": {"call_count": 5, "input_tokens": 300, "cached_tokens": 210, "output_tokens": 30}, "n": {"call_count": 1, "input_tokens": 0}}}},
        {"msg_type": "task", "token_usage": None},
    ]
    totals = bench.usage_totals(rows)
    assert totals["calls"] == 9
    assert totals["input_tokens"] == 400
    assert totals["cache_rate"] == 0.75
    assert totals["cost_usd"] == 0.03
    assert totals["by_kind"]["ptc"]["calls"] == 3 and totals["by_kind"]["task"]["calls"] == 6


def test_folder_metrics_reads_steps_claims_and_quality():
    files = {
        "progress.json": {"started_at": 100.0, "ended_at": 220.5, "steps": {"collect": {"duration_s": 5.25}, "analysis": {"duration_s": 100}}},
        "validation.json": {"state": "partial", "errors": [], "gaps": ["x"]},
        "analysis.json": {"business": [{}, {}], "trends": [{}], "dropped": 1, "missing_sections": []},
        "judgments.json": {"items": [{}, {}, {}]},
        "quality.json": {"support_rate": 1.0},
    }
    row = bench.folder_metrics(files)
    assert row["claims"] == 3 and row["judgments"] == 3 and row["dropped"] == 1
    assert row["collect_s"] == 5.2 or row["collect_s"] == 5.3
    assert row["total_s"] == 120.5 and row["support_rate"] == 1.0 and row["prepare_s"] is None


def test_compare_flags_only_changes_for_the_worse_beyond_tolerance():
    base = {"analysis_s": 100, "claims": 20, "support_rate": 0.9, "dropped": 0, "state": "partial"}
    assert bench.compare({"analysis_s": 110, "claims": 19, "support_rate": 0.95, "dropped": 0}, base) == []
    worse = bench.compare({"analysis_s": 130, "claims": 15, "support_rate": 0.7, "dropped": 2}, base)
    assert set(worse) == {"analysis_s", "claims", "support_rate", "dropped"}


def test_table_marks_regressions():
    text = bench.table([{"label": "aapl", "analysis_s": 200, "claims": 20}], {"aapl": {"analysis_s": 100, "claims": 20}})
    assert "⚠(基线 100)" in text and "分析秒" in text


def test_dropped_counts_claims_the_check_loop_removed():
    files = {
        "analysis.json": {"business": [{}], "dropped": 1},
        "quality.json": {"removed": [{"section": "risks"}, {"section": "valuation"}]},
    }
    assert bench.folder_metrics(files)["dropped"] == 3
    assert bench.folder_metrics({"analysis.json": {}})["dropped"] is None
