"""harness.waits: a bounded wait is reported or charged, whichever way the code waits."""

from __future__ import annotations

import asyncio
import threading
import time
from functools import partial

import pytest

from harness.clock import FakeClock
from harness.waits import waits_charged, waits_held

# Only a hang ceiling: a timer that never fires fails its own test, not the whole pytest process.
pytestmark = pytest.mark.timeout(60, method="signal")


# Each waits a bounded time for something that never happens.
@pytest.mark.parametrize(
    ("wait", "reported"),
    [
        (lambda: asyncio.wait({asyncio.Future()}, timeout=0.001), "loop clock"),
        (lambda: asyncio.to_thread(time.sleep, 0.001), "time.sleep(0.001)"),
        (lambda: asyncio.to_thread(threading.Event().wait, 0.001), "wait(0.001)"),
    ],
)
def test_held_waits_report_a_bounded_wait_and_let_it_end(wait, reported, monkeypatch) -> None:
    async def exercise() -> list[str]:
        with waits_held(monkeypatch, ceiling=0.01) as outlasted:
            await wait()
        return outlasted

    assert reported in asyncio.run(exercise())


def test_held_waits_in_a_row_each_run_for_their_own_length(monkeypatch) -> None:
    clock = FakeClock()

    def run_out(_condition, timeout: float) -> bool:
        clock.advance(timeout)
        return False

    async def exercise() -> list[str]:
        with monkeypatch.context() as patch:
            patch.setattr(threading.Condition, "wait", run_out)
            with waits_held(monkeypatch) as outlasted:
                for _ in range(30):
                    threading.Event().wait(0.01)
        return outlasted

    started = clock.monotonic()
    assert asyncio.run(exercise()) == ["wait(0.01)"] * 30
    # Thirty hang ceilings would be 900 s of silence, not a failure.
    assert clock.monotonic() - started == pytest.approx(0.3)


async def _met_deadline() -> None:
    async with asyncio.timeout(3600):
        pass


async def _set_event() -> None:
    event = threading.Event()
    waiter = asyncio.create_task(asyncio.to_thread(event.wait, 3600))
    while not event._cond._waiters:
        await asyncio.sleep(0)
    event.set()
    await waiter


@pytest.mark.parametrize(
    "wait",
    [
        lambda _source: _set_event(),
        lambda _source: asyncio.to_thread(threading.Event().wait, 0),
        lambda source: asyncio.to_thread(source.wait, 0.001),
    ],
    ids=["met", "poll", "source"],
)
def test_held_waits_do_not_report_a_met_wait_a_poll_or_the_tests_own_source(
    wait, monkeypatch
) -> None:
    async def exercise() -> list[str]:
        source = threading.Event()
        with waits_held(monkeypatch, source=source) as outlasted:
            await wait(source)
        return outlasted

    assert asyncio.run(exercise()) == []


async def _sleep_on_the_loop_thread() -> None:
    partial(time.sleep, 0.5)()


@pytest.mark.parametrize(
    ("wait", "cost"),
    [
        (_met_deadline, 3600),
        (lambda: asyncio.wait({asyncio.create_task(asyncio.sleep(0))}, timeout=3600), 3600),
        (_set_event, 3600),
        (_sleep_on_the_loop_thread, 0.5),
        (lambda: asyncio.to_thread(time.sleep, 0.5), 0.5),
    ],
)
def test_charged_waits_cost_their_full_length_even_when_they_end_early(
    wait, cost, monkeypatch
) -> None:
    clock = FakeClock()

    async def exercise() -> float:
        started = clock.monotonic()
        with waits_charged(monkeypatch, clock):
            await wait()
        return clock.monotonic() - started

    # A deadline is charged from the loop time left when it is set, hence not exactly 3600.
    assert asyncio.run(exercise()) == pytest.approx(cost, rel=1 / 60)
