"""Time no run could use: the computer asleep, or no model answering.

On a laptop the server runs in a virtual machine that stops with the lid. Its
monotonic clock stops too, so nothing in the process sees a gap: the only sign
is that the wall clock moved further than the monotonic one between two
samples. What did not survive is every open connection, so a model call that
was streaming when the lid closed waits for bytes that never come, until its
own timeout.

``EventLoopLagMonitor`` samples both clocks and calls ``observe``; anything
that counts wall time subtracts ``suspended_since``, and anything that waits
on a connection watches ``next_wake``.

An outage is the other kind: every model a call may use is down and the call
waits for one to come back. Both clocks run on, so a limit on either has to be
moved. ``lost_since`` is the two together, for a limit kept in wall time.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager

logger = logging.getLogger(__name__)

#: Shorter gaps are clock corrections (NTP) or a busy machine, not sleep.
SUSPEND_THRESHOLD_S = 10.0
_KEEP = 200
#: How often a limit is moved on while an outage lasts.
_HOLD_TICK_S = 2.0


class HostClock:
    """The gaps between the wall clock and the monotonic clock."""

    def __init__(self) -> None:
        # (wall time at waking, seconds slept), oldest first.
        self._gaps: list[tuple[float, float]] = []
        self._waiters: set[asyncio.Future[float]] = set()
        # (start, end) of past outages, and the one now with its waiting calls.
        self._outages: list[tuple[float, float]] = []
        self._down_since: float | None = None
        self._held = 0

    def observe(self, wall_delta: float, mono_delta: float, *, now: float | None = None) -> float:
        """Take one sample; returns the seconds slept, 0 when awake.

        A wall clock set back, or forward by less than the threshold, is a
        correction and counts for nothing.
        """
        gap = wall_delta - mono_delta
        if gap < SUSPEND_THRESHOLD_S:
            return 0.0
        self._gaps.append((time.time() if now is None else now, gap))
        del self._gaps[:-_KEEP]
        logger.warning("[host-clock] the computer slept for %.0f s; open model calls are checked and sent again", gap)
        waiters, self._waiters = self._waiters, set()
        for waiter in waiters:
            if not waiter.done():
                waiter.set_result(gap)
        return gap

    def suspended_since(self, started_at: float) -> float:
        """Seconds slept since ``started_at`` (wall time)."""
        return sum(gap for at, gap in self._gaps if at >= started_at)

    @contextmanager
    def outage(self) -> Iterator[float]:
        """Open while a call waits for a model to come back; yields when the
        outage began. Calls that wait at once share one outage."""
        if self._down_since is None:
            self._down_since = time.time()
        self._held += 1
        try:
            yield self._down_since
        finally:
            self._held -= 1
            if not self._held:
                self._outages.append((self._down_since, time.time()))
                del self._outages[:-_KEEP]
                self._down_since = None

    def outage_since(self, started_at: float) -> float:
        """Seconds of outage since ``started_at`` (wall time), one still going included."""
        now = time.time()
        spans = [*self._outages, *([(self._down_since, now)] if self._down_since is not None else [])]
        # The computer asleep during an outage is counted as sleep.
        return sum(
            max(0.0, end - max(start, started_at) - sum(gap for at, gap in self._gaps if max(start, started_at) <= at <= end))
            for start, end in spans
        )

    def lost_since(self, started_at: float) -> float:
        """Seconds since ``started_at`` (wall time) that no run could use."""
        return self.suspended_since(started_at) + self.outage_since(started_at)

    @asynccontextmanager
    async def allows(self, limit: asyncio.Timeout, started_at: float) -> AsyncIterator[None]:
        """Moves ``limit`` on by the outages since ``started_at`` while open.
        It runs on the monotonic clock, which the computer's sleep stops."""
        end = limit.when()

        async def move() -> None:
            while end is not None:
                await asyncio.sleep(_HOLD_TICK_S)
                if limit.expired():
                    return
                limit.reschedule(end + self.outage_since(started_at))

        mover = asyncio.create_task(move())
        try:
            yield
        finally:
            mover.cancel()

    def next_wake(self) -> asyncio.Future[float]:
        """A future that resolves with the gap when the computer next wakes.
        Cancel it when no longer wanted."""
        waiter: asyncio.Future[float] = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        waiter.add_done_callback(self._waiters.discard)
        return waiter


host_clock = HostClock()
