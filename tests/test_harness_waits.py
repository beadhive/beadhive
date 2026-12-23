"""harness.waits: a bounded wait is reported or charged, whichever way the code waits."""

from __future__ import annotations

import asyncio
import threading
import time
from functools import partial

import pytest

from harness.clock import FakeClock
from harness.waits import waits_charged, waits_held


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


def test_held_waits_last_until_the_event_not_until_their_own_bound(monkeypatch) -> None:
    async def exercise() -> tuple[bool, list[str]]:
        event = threading.Event()
        with waits_held(monkeypatch) as outlasted:
            waiter = asyncio.create_task(asyncio.to_thread(event.wait, 1e-9))
            while not event._cond._waiters:
                await asyncio.sleep(0)
            event.set()
            return await waiter, outlasted

    assert asyncio.run(exercise()) == (True, [])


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


async def _sleep_on_the_loop_thread() -> None:
    partial(time.sleep, 3600)()


@pytest.mark.parametrize(
    "wait",
    [
        _met_deadline,
        lambda: asyncio.wait({asyncio.create_task(asyncio.sleep(0))}, timeout=3600),
        _set_event,
        _sleep_on_the_loop_thread,
        lambda: asyncio.to_thread(time.sleep, 3600),
    ],
)
def test_charged_waits_cost_their_full_length_even_when_they_end_early(wait, monkeypatch) -> None:
    clock = FakeClock()

    async def exercise() -> float:
        started = clock.monotonic()
        with waits_charged(monkeypatch, clock):
            await wait()
        return clock.monotonic() - started

    # A deadline is charged from the loop time left when it is set, hence not exactly 3600.
    assert asyncio.run(exercise()) == pytest.approx(3600, abs=60)
