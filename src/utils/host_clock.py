"""How long the computer under this server has slept, and who wants to know.

On a laptop the server runs in a virtual machine that stops with the lid. Its
monotonic clock stops too, so nothing in the process sees a gap: the only sign
is that the wall clock moved further than the monotonic one between two
samples. What did not survive is every open connection, so a model call that
was streaming when the lid closed waits for bytes that never come, until its
own timeout.

``EventLoopLagMonitor`` samples both clocks and calls ``observe``; anything
that counts wall time subtracts ``suspended_since``, and anything that waits
on a connection watches ``next_wake``.
"""

from __future__ import annotations

import asyncio
import logging
import time

logger = logging.getLogger(__name__)

#: Shorter gaps are clock corrections (NTP) or a busy machine, not sleep.
SUSPEND_THRESHOLD_S = 10.0
_KEEP = 200


class HostClock:
    """The gaps between the wall clock and the monotonic clock."""

    def __init__(self) -> None:
        # (wall time at waking, seconds slept), oldest first.
        self._gaps: list[tuple[float, float]] = []
        self._waiters: set[asyncio.Future[float]] = set()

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

    def next_wake(self) -> asyncio.Future[float]:
        """A future that resolves with the gap when the computer next wakes.
        Cancel it when no longer wanted."""
        waiter: asyncio.Future[float] = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        waiter.add_done_callback(self._waiters.discard)
        return waiter


host_clock = HostClock()
