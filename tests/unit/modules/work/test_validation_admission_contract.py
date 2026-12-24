"""The validation-admission port's contract, held by its in-memory fake (bh-62a5yj).

Package-local: no files, no env, no root ``beadhive`` module.  The tests that contend from a
second thread request ``runtime_test_scope`` (pure scope refuses thread starts).  The flock
adapter is pinned root-side: ``tests/test_validation_admission.py`` and
``tests/test_validation_admission_port.py``.
"""

from __future__ import annotations

import threading

import pytest

from beadhive.modules.work.application.validation_admission_fake import InMemoryAdmission
from beadhive.modules.work.contracts.validation_admission import (
    Permit,
    Refusal,
    ValidationAdmission,
)

threaded = pytest.mark.usefixtures("runtime_test_scope")


def _run(target) -> threading.Thread:
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread


def test_the_fake_is_a_validation_admission():
    assert isinstance(InMemoryAdmission(), ValidationAdmission)


def test_permit_wait_adds_the_memory_floor_wait_to_the_queue_wait():
    assert Permit(0, 0.25).wait_seconds == 0.25
    assert Permit(0, 0.25, memory={"wait_seconds": 1.5}).wait_seconds == 1.75


def test_capacity_is_the_configured_slots_and_negative_is_refused():
    assert InMemoryAdmission(3).configured_slots({"work": {"validation_slots": 9}}) == 3
    with pytest.raises(ValueError, match="non-negative integer"):
        InMemoryAdmission(-1)


def test_host_slot_hands_out_distinct_permits_and_releases_them():
    admission = InMemoryAdmission(2)
    with admission.host_slot({}, phase="check") as first:
        with admission.host_slot({}, phase="submit") as second:
            assert {first.slot, second.slot} == {0, 1}
            assert admission.held == 2
    assert admission.held == 0
    assert admission.events == [
        ("host-enter", ("check", first.slot)),
        ("host-enter", ("submit", second.slot)),
        ("host-exit", ("submit", second.slot)),
        ("host-exit", ("check", first.slot)),
    ]


def test_a_refusal_is_answered_without_taking_a_permit():
    admission = InMemoryAdmission(1)
    assert admission.refusal({}) is None
    admission.refuses = Refusal("no", 2)
    assert admission.refusal({}) == Refusal("no", 2)
    assert admission.held == 0 and admission.events == []


def test_zero_slots_disables_admission():
    admission = InMemoryAdmission(0)
    with admission.host_slot({}) as one, admission.host_slot({}) as two:
        assert one.slot == two.slot == -1
        assert admission.held == 0


@threaded
def test_a_full_host_admits_the_next_caller_only_after_a_release():
    admission = InMemoryAdmission(1)

    def waiter():
        with admission.host_slot({}, phase="waiter"):
            pass

    with admission.host_slot({}, phase="holder"):
        thread = _run(waiter)
    thread.join(5)
    assert not thread.is_alive()
    # Capacity 1: the waiter's enter can only follow the holder's exit, whatever the scheduling.
    assert admission.events == [
        ("host-enter", ("holder", 0)),
        ("host-exit", ("holder", 0)),
        ("host-enter", ("waiter", 0)),
        ("host-exit", ("waiter", 0)),
    ]


@threaded
def test_identity_lock_serializes_one_identity_without_taking_a_permit():
    admission = InMemoryAdmission(1)
    key = ("/hive", "tree", "cmd")
    follower_done = threading.Event()

    def follower():
        with admission.identity_lock(*key):
            follower_done.set()

    with admission.identity_lock(*key):
        assert admission.held == 0
        thread = _run(follower)
        # A different identity is independent of the held one.
        with admission.identity_lock("/hive", "other-tree", "cmd"):
            pass
        assert not follower_done.is_set()
    thread.join(5)
    assert follower_done.is_set()
    identity_events = [event for event in admission.events if event[1] == key]
    assert identity_events == [
        ("identity-enter", key),
        ("identity-exit", key),
        ("identity-enter", key),
        ("identity-exit", key),
    ]


@threaded
def test_parallel_outer_permits_nest_identity_only_and_never_deadlock():
    """The bh-cesc7 shape: two checks hold both permits, then each key takes identity only."""
    admission = InMemoryAdmission(2)
    cohort = threading.Barrier(2)
    results: list[int] = []

    def check(tree: str) -> None:
        with admission.host_slot({}, phase="check") as permit:
            # Both checks pass the barrier only while each holds its permit: the host is full.
            cohort.wait(5)
            # A nested validation under a held permit takes the identity lock, not a slot.
            with admission.identity_lock("/hive", tree, "cmd"):
                results.append(permit.slot)

    threads = [_run(lambda tree=tree: check(tree)) for tree in ("a", "b")]
    for thread in threads:
        thread.join(5)
    assert all(not thread.is_alive() for thread in threads), "parallel checks deadlocked"
    assert sorted(results) == [0, 1]
    assert admission.held == 0
    host_enters = [event for event in admission.events if event[0] == "host-enter"]
    assert len(host_enters) == 2
