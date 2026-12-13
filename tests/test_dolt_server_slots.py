"""bh-wa3ch — the ceiling on how many tests may hold a real dolt sql-server at once.

`-n auto` is 24 workers for 54 integration tests on the box this was measured on, and before this
nothing bounded how many real servers they stood up simultaneously: no lock, no xdist group, no
constant. These tests cover the slot itself — that it actually excludes, that it releases on every
path including an exception, and that the documented `BH_DOLT_SLOTS=0` arm really is unbounded
(the A of the A/B the bead's acceptance asks to measure).
"""

from __future__ import annotations

import json
import tempfile
import threading
import time

import pytest

from harness.world import MAX_CONCURRENT_DOLT_SERVER_TESTS, dolt_server_slot


def _hold(
    slots: int,
    holders: int,
    hold_for: float = 0.3,
    *,
    require_overlap: int = 0,
):
    """Run *holders* threads that each take a slot and sleep. Returns the peak concurrency seen."""
    peak = 0
    live = 0
    condition = threading.Condition()
    failures = []
    start_gate = threading.Barrier(holders)

    def _worker():
        nonlocal peak, live
        try:
            start_gate.wait(timeout=10)
            with dolt_server_slot(slots):
                with condition:
                    live += 1
                    peak = max(peak, live)
                    condition.notify_all()
                try:
                    with condition:
                        deadline = time.monotonic() + 10
                        while require_overlap and peak < require_overlap:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise AssertionError(
                                    f"only {peak} of {require_overlap} holders overlapped"
                                )
                            condition.wait(remaining)
                    time.sleep(hold_for)
                finally:
                    with condition:
                        live -= 1
                        condition.notify_all()
        except BaseException as exc:  # surface worker failures in the owning test thread
            failures.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(holders)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not [thread for thread in threads if thread.is_alive()]
    if failures:
        raise failures[0]
    return peak


def test_the_slot_actually_excludes():
    """Six would-be server tests, two slots: never more than two at once. The property the
    integration suite gets for free by marking a file `dolt_server`."""
    assert _hold(slots=2, holders=6) <= 2


def test_a_released_slot_is_reusable():
    """Serial reuse, not just exclusion — a bound that leaked slots would deadlock the suite after
    the first N server tests rather than merely slowing it down."""
    for _ in range(3):
        with dolt_server_slot(1):
            pass
    assert _hold(slots=1, holders=2) == 1


def test_the_slot_is_released_when_the_test_raises():
    """The failure path is the one that matters: an integration test that dies mid-server must not
    take a permit with it."""
    with pytest.raises(RuntimeError):
        with dolt_server_slot(1):
            raise RuntimeError("the test blew up")

    assert _hold(slots=1, holders=1) == 1


def test_zero_slots_is_the_unbounded_arm():
    """`BH_DOLT_SLOTS=0` takes no lock at all — how the unbounded half of the bead's measurement
    was run (peak 9 run-owned servers unbounded vs 6 at the default of 4)."""
    assert _hold(slots=0, holders=4) > 1


def test_the_default_bound_is_a_named_constant():
    """Acceptance: 'the bound is a named constant … discoverable by grep', not a literal buried in
    a fixture."""
    assert MAX_CONCURRENT_DOLT_SERVER_TESTS >= 1


def test_slot_events_separate_queue_from_hold(monkeypatch, tmp_path):
    events = tmp_path / "slots.jsonl"
    monkeypatch.setenv("BH_DOLT_SLOT_EVENTS", str(events))
    assert _hold(slots=2, holders=4, hold_for=0.05, require_overlap=2) == 2

    rows = [json.loads(line) for line in events.read_text().splitlines()]
    acquired = [row for row in rows if row["event"] == "acquired"]
    released = [row for row in rows if row["event"] == "released"]
    assert len(acquired) == len(released) == 4
    assert max(row["queue_seconds"] for row in acquired) >= 0.03
    assert min(row["hold_seconds"] for row in released) >= 0.04


def test_unbounded_slot_still_records_release_on_failure(monkeypatch, tmp_path):
    events = tmp_path / "slots.jsonl"
    monkeypatch.setenv("BH_DOLT_SLOT_EVENTS", str(events))
    with pytest.raises(RuntimeError):
        with dolt_server_slot(0, "failure-case"):
            raise RuntimeError
    assert [json.loads(line)["event"] for line in events.read_text().splitlines()] == [
        "acquired",
        "released",
    ]


def test_nested_acquisition_in_one_thread_does_not_take_a_second_slot():
    """The marker fixture plus an explicit `dolt_server_slot` must cost ONE slot, not two —
    otherwise N tests each holding one slot and wanting another deadlock until the wait timeout."""
    with dolt_server_slot(1, "outer") as outer:
        started = time.monotonic()
        with dolt_server_slot(1, "inner") as inner:
            assert inner == outer
        assert time.monotonic() - started < 5
    # fully released: a different thread can now take the only slot immediately
    with dolt_server_slot(1, "after") as again:
        assert again == 0


def test_the_slot_directory_is_rooted_at_the_runs_tmpdir_not_a_later_repoint(tmp_path, monkeypatch):
    """bh-1e1b9k: a test that repoints ``tempfile.tempdir`` for its own children must not move
    this worker's permits to a directory no other worker of the run can see (that would silently
    unbound the cap)."""
    from harness import world

    before = world._slot_dir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    with dolt_server_slot(1):
        assert world._slot_dir() == before
        assert before.is_dir() and not (tmp_path / before.name).exists()
