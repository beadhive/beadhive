"""Make the bounded waits of the code under test visible, without timing them.

A test that asserts "this never waits" cannot see a wait that gives up after three seconds: the
answer is right, only late. Measuring the delay would bound the host's speed instead. These two
context managers look at the waits themselves, inside a running event loop:

- ``waits_held``: a bounded wait that runs out is reported. Threads wait for their own bound; loop
  timers cannot fire until one hang ceiling, shared by the whole block, has passed.
- ``waits_charged``: every bounded wait costs its full length on a ``FakeClock`` when it is
  requested, whether or not it runs out.

Both see loop timers (``asyncio.sleep``, ``wait_for``, ``timeout``), ``time.sleep``, and timed
``threading.Condition`` waits with what is built on them (``Event``, ``Queue``, ``Future.result``).

They do not see waits that block in C or the kernel: ``Lock.acquire(timeout=)``,
``Thread.join(timeout)``, ``SimpleQueue.get(timeout=)``, ``select``, a child process, or a
``sleep`` imported by name before the block. ``time.sleep`` counts only on the loop's own thread
and its default executor (``asyncio.to_thread``), so an unrelated thread that polls is ignored;
``subprocess`` polling for a child's exit is ignored too, because the host sets its length.
``waits_held`` also misses a ``Condition.wait_for`` that is notified after its own bound has passed
with its predicate still false: the last wait inside it was notified, so it did not run out.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
import time
from collections.abc import Callable, Iterator

from harness.clock import FakeClock


def _on_loop_threads() -> Callable[[], bool]:
    """Whether the calling thread is this one or belongs to an asyncio default executor.

    By name: the executor lists a worker only after starting it, so its first call would be missed.
    """
    owner = threading.current_thread()

    def on_loop_threads() -> bool:
        thread = threading.current_thread()
        return thread is owner or thread.name.startswith("asyncio_")

    return on_loop_threads


@contextlib.contextmanager
def waits_held(
    monkeypatch, *, ceiling: float = 30.0, source: threading.Event | None = None
) -> Iterator[list[str]]:
    """Yield a list of the bounded waits that ran out; assert that it is empty.

    The loop clock stands still, so no deadline runs out on a slow host. If the block is still
    running after ``ceiling`` seconds, the clock is reported and catches up, and the timers fire.
    A thread's wait or sleep keeps its own length, so several in a row cost their sum, no more.
    A wait with a bound of 0 is a poll and is not reported. ``source`` is the event on which the
    test's own blocking source waits; that wait has a hang ceiling and is not the product's.
    """
    loop = asyncio.get_running_loop()
    ours = _on_loop_threads()
    real_time, real_sleep, real_wait = loop.time, time.sleep, threading.Condition.wait
    source_condition = source._cond if source is not None else None
    held_at = real_time()
    outlasted: list[str] = []

    def held_time() -> float:
        now = real_time()
        if now - held_at < ceiling:
            return held_at
        if "loop clock" not in outlasted:
            outlasted.append("loop clock")
        return now

    def sleep(seconds: float) -> None:
        if seconds > 0 and ours() and sys._getframe(1).f_globals["__name__"] != "subprocess":
            outlasted.append(f"time.sleep({seconds})")
        real_sleep(seconds)

    def wait(self, timeout: float | None = None) -> bool:
        ended = real_wait(self, timeout)
        if not ended and timeout is not None and timeout > 0 and self is not source_condition:
            outlasted.append(f"wait({timeout})")
        return ended

    with monkeypatch.context() as patch:
        patch.setattr(loop, "time", held_time)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(threading.Condition, "wait", wait)
        yield outlasted


@contextlib.contextmanager
def waits_charged(monkeypatch, clock: FakeClock) -> Iterator[None]:
    """Charge the bounded waits of the loop's threads to ``clock``; ``time.sleep`` only charges."""
    loop = asyncio.get_running_loop()
    ours = _on_loop_threads()
    real_call_at, real_sleep, real_wait = loop.call_at, time.sleep, threading.Condition.wait

    # call_later goes through call_at.
    def call_at(when: float, *args, **kwargs):
        clock.advance(max(0.0, when - loop.time()))
        return real_call_at(when, *args, **kwargs)

    def sleep(seconds: float) -> None:
        if ours() and sys._getframe(1).f_globals["__name__"] != "subprocess":
            clock.sleep(seconds)
        else:
            real_sleep(seconds)

    def wait(self, timeout: float | None = None) -> bool:
        if timeout is not None and timeout > 0 and ours():
            clock.advance(timeout)
        return real_wait(self, timeout)

    with monkeypatch.context() as patch:
        patch.setattr(loop, "call_at", call_at)
        patch.setattr(time, "sleep", sleep)
        patch.setattr(threading.Condition, "wait", wait)
        yield
