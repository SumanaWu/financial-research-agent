"""Why a dispatch gave no value, and what the computer's sleep does to one (Phase 7)."""

from __future__ import annotations

import asyncio
import json

import pytest

from ptc_agent.agent.middleware.background_subagent.workflow import driver as driver_module
from ptc_agent.agent.middleware.background_subagent.workflow.driver import failure_reason
from src.utils import host_clock as clock_module
from src.utils.host_clock import HostClock

from .test_driver import Hang, Immediate, _caps, _make_driver, _script


@pytest.fixture
def clock(monkeypatch) -> HostClock:
    fresh = HostClock()
    monkeypatch.setattr(driver_module, "host_clock", fresh)
    monkeypatch.setattr(driver_module, "WAKE_GRACE_S", 0.05)
    return fresh


# --- the clock itself.


def test_only_a_wall_clock_running_ahead_is_sleep() -> None:
    clock = HostClock()
    assert clock.observe(0.5, 0.5) == 0
    assert clock.observe(3.5, 0.5) == 0  # an NTP step forward
    assert clock.observe(-60.0, 0.5) == 0  # a clock set back
    assert clock.observe(20.0, 20.0) == 0  # a stalled loop: both clocks moved
    assert clock.observe(300.5, 0.5, now=1000.0) == 300
    assert clock.suspended_since(900.0) == 300 and clock.suspended_since(1001.0) == 0


@pytest.mark.asyncio
async def test_the_lag_monitor_feeds_the_clock(monkeypatch) -> None:
    from src.observability import loop_lag

    seen = []
    monkeypatch.setattr(loop_lag, "_INTERVAL_S", 0.01)
    monkeypatch.setattr(loop_lag.host_clock, "observe", lambda wall, mono: seen.append((wall, mono)) or 0.0)
    monitor = loop_lag.EventLoopLagMonitor()
    monitor.start()
    await asyncio.sleep(0.08)
    await monitor.stop()
    assert seen and all(abs(wall - mono) < 1 for wall, mono in seen)


# --- a child cut off by sleep.


async def _sleep_once(clock: HostClock, started: asyncio.Event, seconds: float = 300.0) -> None:
    await started.wait()
    await asyncio.sleep(0.02)
    clock.observe(seconds + 0.5, 0.5)


@pytest.mark.asyncio
async def test_a_child_whose_call_was_lost_is_sent_again_outside_the_cap(clock) -> None:
    started = asyncio.Event()
    driver, _, dispatcher, backend = await _make_driver(
        _script("const r = await agentResult('one'); return r.value + ':' + r.ok;"),
        behaviors=[Hang(started), Immediate({"success": True, "result": "again"})],
        caps=_caps(max_dispatches_per_run=1),
    )
    _, summary = await asyncio.gather(_sleep_once(clock, started), driver.run())
    assert "again:true" in summary and len(dispatcher.calls) == 2
    ledger = json.loads(backend.writes[f"{driver.base_rel}/ledger.json"])
    assert ledger["suspended_s"] == 300 and ledger["resent"] == 1
    assert ledger["totals"]["failures"] == {"suspended": 1}


@pytest.mark.asyncio
async def test_a_child_still_streaming_after_waking_is_left_alone(clock) -> None:
    started = asyncio.Event()
    driver, _, dispatcher, _ = await _make_driver(
        _script("return await agent('one');"), behaviors=[Hang(started)], caps=_caps(child_timeout=1),
    )

    async def stream() -> None:
        await _sleep_once(clock, started)
        for _ in range(5):
            dispatcher.tasks[0].captured_event_count += 1
            await asyncio.sleep(0.02)

    await asyncio.gather(stream(), driver.run())
    assert len(dispatcher.calls) == 1


@pytest.mark.asyncio
async def test_a_child_that_may_have_written_is_not_run_twice(clock) -> None:
    started = asyncio.Event()
    driver, _, dispatcher, _ = await _make_driver(
        _script("return (await agentResult('one')).reason;"), behaviors=[Hang(started)], caps=_caps(child_timeout=1),
    )

    async def wrote() -> None:
        await started.wait()
        dispatcher.tasks[0].tool_call_counts = {"Read": 2, "Write": 1}
        await _sleep_once(clock, started)

    _, summary = await asyncio.gather(wrote(), driver.run())
    assert len(dispatcher.calls) == 1 and "timeout" in summary


@pytest.mark.asyncio
async def test_time_asleep_does_not_shorten_the_children_after_it(clock) -> None:
    driver, _, _, _ = await _make_driver(_script("return 1;"), caps=_caps(child_timeout=1800, run_timeout=600))
    import time

    driver._started_at = time.time() - 500
    clock.observe(450.0, 0.0)
    assert driver._child_time_limit() > 540


# --- the reason a script sees.


@pytest.mark.parametrize(("status", "error", "reason"), [
    ("ok", None, None),
    ("timeout", "Timed out after 5s", "timeout"),
    ("invalid_schema", "x", "invalid_schema"),
    ("cancelled", None, "cancelled"),
    ("error", "Error code: 429 - rate limit reached", "rate_limited"),
    ("error", "Error code: 503 service unavailable", "provider_error"),
    ("error", "peer closed connection without sending complete message body", "provider_error"),
    ("error", "KeyError: 'x'", "error"),
])
def test_reasons(status, error, reason) -> None:
    assert failure_reason(status, error) == reason


@pytest.mark.asyncio
async def test_agent_result_names_a_failed_child_and_a_spent_cap() -> None:
    driver, _, _, _ = await _make_driver(
        _script("const a = await agentResult('one'); const b = await agentResult('two'); return [a, b];"),
        behaviors=[Immediate({"success": False, "error": "Error code: 429"})],
        caps=_caps(max_dispatches_per_run=1),
    )
    await driver.run()
    a, b = json.loads(driver.spec.backend.writes[f"{driver.base_rel}/result.json"])
    assert (a["ok"], a["value"], a["reason"]) == (False, None, "rate_limited") and "429" in a["detail"]
    assert b["reason"] == "cap_reached"


@pytest.mark.asyncio
async def test_agent_keeps_answering_null_and_misuse_still_throws() -> None:
    driver, _, _, _ = await _make_driver(
        _script("const v = await agent('one'); let bug = ''; try { await agentResult('x', {model: 'y'}) } catch (e) { bug = e.constructor.name } return [v, bug];"),
        behaviors=[Immediate({"success": False, "error": "boom"})],
    )
    await driver.run()
    assert json.loads(driver.spec.backend.writes[f"{driver.base_rel}/result.json"]) == [None, "TypeError"]


def test_the_module_clock_is_shared() -> None:
    assert clock_module.host_clock is not None
