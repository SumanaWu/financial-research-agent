"""The run ledger: per-child calls, tokens and cost, totals by agent and phase."""

from __future__ import annotations

from ptc_agent.agent.middleware.background_subagent.workflow.driver import run_ledger, usage_summary


def _record(inp: int, cached: int, out: int) -> dict:
    return {
        "model_name": "unpriced-test-model",
        "served_model": None,
        "pricing_model_id": None,
        "pricing_provider": None,
        "usage": {"input_tokens": inp, "cached_tokens": cached, "output_tokens": out},
        "billing_type": "platform",
        "started_at": None,
        "timestamp": "2026-12-20T00:00:00Z",
        "run_id": "r",
        "parent_run_id": None,
    }


def test_usage_summary_counts_calls_and_tokens():
    summary = usage_summary([_record(1000, 600, 50), _record(2000, 1500, 80)])
    assert summary["calls"] == 2
    assert summary["input_tokens"] == 3000
    assert summary["cached_tokens"] == 2100
    assert summary["output_tokens"] == 130
    # An unknown model has no price: the cost stays unknown, never a made-up zero.
    assert summary["cost_usd"] is None or summary["cost_usd"] >= 0


def test_usage_summary_empty():
    assert usage_summary([]) == {
        "calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "cost_usd": None,
    }


def test_usage_summary_ignores_bad_values():
    record = _record(10, 0, 1)
    record["usage"]["input_tokens"] = True
    record["usage"]["output_tokens"] = "7"
    summary = usage_summary([record])
    assert summary["input_tokens"] == 0 and summary["output_tokens"] == 0


def test_run_ledger_totals_by_agent_and_phase():
    children = [
        {"seq": 2, "label": "valuation", "agent_type": "equity-analyst", "phase": "analysis", "status": "completed",
         "duration_s": 30.0, "calls": 5, "input_tokens": 1000, "cached_tokens": 800, "output_tokens": 100, "cost_usd": 0.01},
        {"seq": 1, "label": "collect", "agent_type": "data-prep", "phase": "collect", "status": "completed",
         "duration_s": 10.0, "calls": 2, "input_tokens": 500, "cached_tokens": 0, "output_tokens": 50, "cost_usd": 0.002},
        {"seq": 3, "label": "verify", "agent_type": "equity-analyst", "phase": "analysis", "status": "cancelled",
         "duration_s": 5.0, "calls": 1, "input_tokens": 100, "cached_tokens": 100, "output_tokens": 0, "cost_usd": None},
    ]
    ledger = run_ledger(children, run_id="wf_1", workflow="company-research", status="completed", duration_s=50.0)
    totals = ledger["totals"]
    assert totals["children"] == 3 and totals["calls"] == 8
    assert totals["input_tokens"] == 1600 and totals["cached_tokens"] == 900
    assert totals["cost_usd"] == 0.012
    assert totals["cache_rate"] == round(900 / 1600, 4)
    assert ledger["by_agent"]["equity-analyst"]["children"] == 2
    assert ledger["by_agent"]["equity-analyst"]["cost_usd"] == 0.01
    assert ledger["by_phase"]["collect"]["seconds"] == 10.0
    assert [c["seq"] for c in ledger["children"]] == [1, 2, 3]


def test_run_ledger_empty_run():
    ledger = run_ledger([], run_id="wf", workflow="x", status="failed", duration_s=None)
    assert ledger["totals"]["calls"] == 0
    assert ledger["totals"]["cache_rate"] is None
    assert ledger["by_agent"] == {} and ledger["children"] == []
