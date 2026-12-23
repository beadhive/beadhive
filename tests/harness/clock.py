"""Deterministic test clock on the ``StateClock`` seam (bh-j4v0l).

One object, three views of the same virtual time: ``now()`` (the ``StateClock`` wall view),
``wall()`` (epoch seconds) and ``monotonic()`` (never decreases). ``advance()`` moves time
forward; ``sleep()`` and ``wait()`` advance it instead of blocking, so loops that wait on a
clock finish instantly and reproducibly.

See docs/TEST_PROCESS_POLICY.md for when to use this vs ``time-machine`` or data-driven expiry.
"""

from __future__ import annotations

import asyncio
import math
from datetime import UTC, datetime, timedelta

_DEFAULT_START = datetime(2026, 1, 1, tzinfo=UTC)


class FakeClock:
    """Satisfies ``beadhive.modules.state.contracts.ports.StateClock``."""

    def __init__(self, start: datetime = _DEFAULT_START, *, monotonic_start: float = 1000.0):
        if start.tzinfo is None:
            raise ValueError("FakeClock start must be timezone-aware")
        self._now = start
        self._monotonic = float(monotonic_start)
        self.sleeps: list[float] = []

    def now(self) -> datetime:
        return self._now

    def wall(self) -> float:
        return self._now.timestamp()

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, seconds: float | timedelta) -> None:
        """Move both views forward; time never runs backwards."""
        delta = seconds.total_seconds() if isinstance(seconds, timedelta) else float(seconds)
        if not math.isfinite(delta) or delta < 0:
            raise ValueError("FakeClock can only advance by a finite, non-negative amount")
        self._now += timedelta(seconds=delta)
        self._monotonic += delta

    def sleep(self, seconds: float) -> None:
        """Advance instead of blocking; records the request in ``sleeps``."""
        self.sleeps.append(float(seconds))
        self.advance(max(0.0, float(seconds)))

    def wait(self, seconds: float) -> bool:
        """``SessionRenewer.run(stop=...)`` shape: advance, never stop (returns False)."""
        self.sleep(seconds)
        return False

    def stop_after(self, ticks: int):
        """A ``stop`` callable that advances by the wait and returns True after ``ticks`` calls."""
        remaining = ticks

        def stop(wait_s: float) -> bool:
            nonlocal remaining
            self.sleep(wait_s)
            remaining -= 1
            return remaining <= 0

        return stop


class _ModuleTime:
    """Stand-in for the ``time`` module global of one module under test: the clock reads and
    ``sleep`` come from a ``FakeClock``; every other attribute defers to the real ``time``."""

    def __init__(self, clock: FakeClock):
        self._clock = clock

    def monotonic(self) -> float:
        return self._clock.monotonic()

    def time(self) -> float:
        return self._clock.wall()

    def sleep(self, seconds: float) -> None:
        self._clock.sleep(seconds)

    def __getattr__(self, name: str):
        import time

        return getattr(time, name)


def patch_module_time(monkeypatch, clock: FakeClock, *modules) -> None:
    """Point each module's ``time`` global at ``clock`` for this test only.

    For code that reads ``time.monotonic()`` with no injectable seam: scoped to the named
    modules (no process-wide patching), so a deadline budget is exhausted by ``clock.sleep()``
    rather than by waiting on a loaded host.
    """
    for module in modules:
        monkeypatch.setattr(module, "time", _ModuleTime(clock))


class ClockedEventLoop(asyncio.SelectorEventLoop):
    """An event loop on a ``FakeClock``: every ``asyncio`` deadline, timer and sleep in the code
    under test (``asyncio.timeout``, ``asyncio.wait(timeout=...)``, ``httpx`` timeouts) comes due
    when the test advances the clock, and never because the host was slow.

    I/O stays real. Run with ``asyncio.run(main(), loop_factory=lambda: ClockedEventLoop(clock))``.
    """

    def __init__(self, clock: FakeClock) -> None:
        super().__init__()
        self._fake_clock = clock

    def time(self) -> float:
        return self._fake_clock.monotonic()
