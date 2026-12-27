"""When no model answers: the call waits where it stands, and the wait counts against nobody's time."""

import asyncio
import time

import pytest
from langchain.agents.middleware.types import ModelResponse
from langchain_core.messages import AIMessage

from ptc_agent.agent.middleware import model_resilience as resilience
from src.utils.concurrency import iterate_until
from src.utils.host_clock import HostClock

from .test_model_resilience import _FakeModel, _FakeRequest, _make_middleware, _status_error, events  # noqa: F401

pytestmark = pytest.mark.asyncio
OK = ModelResponse(result=[AIMessage(content="ok")])


@pytest.fixture
def clock(monkeypatch):
    clock = HostClock()
    monkeypatch.setattr(resilience, "host_clock", clock)
    monkeypatch.setattr(resilience, "OUTAGE_PROBES_S", (0.01, 0.02))
    return clock


def _calls(*outcomes):
    """A handler that gives each outcome in turn, by any model; the last repeats."""
    left, asked = list(outcomes), []

    async def handler(request):
        asked.append(request.model.model)
        outcome = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return handler, asked


async def test_a_run_waits_out_an_outage_and_goes_on_from_the_same_call(events, clock):  # noqa: F811
    primary, other = _FakeModel("primary"), _FakeModel("other")
    mw = _make_middleware(primary, [("other", other)], max_retries=1, outage_wait=5)
    down = _status_error("overloaded", 503)
    handler, asked = _calls(*[down] * 8, OK)
    started = time.time()
    assert (await mw.awrap_model_call(_FakeRequest(primary), handler)).result[0].content == "ok"
    # Two tries of each, then one of each per probe.
    assert asked == ["primary"] * 2 + ["other"] * 2 + ["primary", "other"] * 2 + ["primary"]
    waits = [e for e in events if e.get("type") == "model_retry" and "waiting_since" in e]
    assert len(waits) == 3 and waits[0]["waiting_since"] == waits[-1]["waiting_since"]
    assert 0.03 < clock.lost_since(started) < 2 and clock.lost_since(time.time() + 1) == 0


@pytest.mark.parametrize(("error", "tries"), [
    (_status_error("bad key", 401), 1),  # not an outage: waiting cures nothing
    (_status_error("internal", 500), 4),  # may be the request's own doing
])
async def test_only_a_model_that_is_down_is_waited_for(events, clock, error, tries):  # noqa: F811
    primary = _FakeModel("primary")
    handler, asked = _calls(error)
    with pytest.raises(Exception, match=str(error)):
        await _make_middleware(primary, max_retries=0, outage_wait=5).awrap_model_call(_FakeRequest(primary), handler)
    assert len(asked) == tries


async def test_the_wait_ends_and_a_stop_ends_it_sooner(events, clock):  # noqa: F811
    primary = _FakeModel("primary")
    handler, _ = _calls(_status_error("down", 503))
    with pytest.raises(Exception, match="down"):
        await _make_middleware(primary, max_retries=0, outage_wait=0.05).awrap_model_call(_FakeRequest(primary), handler)
    call = asyncio.create_task(_make_middleware(primary, max_retries=0, outage_wait=60).awrap_model_call(_FakeRequest(primary), handler))
    await asyncio.sleep(0.05)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert clock._down_since is None


async def test_calls_that_wait_at_once_share_one_outage():
    clock, started = HostClock(), time.time()

    async def wait(seconds):
        with clock.outage():
            await asyncio.sleep(seconds)

    await asyncio.gather(wait(0.1), wait(0.05), wait(0.1))
    assert 0.09 < clock.outage_since(started) < 0.2
    assert clock.outage_since(started + 0.05) < clock.outage_since(started)


async def test_limits_move_on_by_what_was_lost(monkeypatch):
    monkeypatch.setattr("src.utils.host_clock._HOLD_TICK_S", 0.02)
    clock, started = HostClock(), time.time()

    async def slow():
        with clock.outage():
            await asyncio.sleep(0.2)
        yield "late"

    end = started + 0.1
    got = [x async for x in iterate_until(
        slow(), lambda: end + clock.lost_since(started), on_deadline=lambda: TimeoutError(), close_timeout=1, label="t",
    )]
    assert got == ["late"]
    async with asyncio.timeout(0.1) as limit, clock.allows(limit, time.time()):
        with clock.outage():
            await asyncio.sleep(0.2)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.1) as limit, clock.allows(limit, time.time()):
            await asyncio.sleep(0.3)
