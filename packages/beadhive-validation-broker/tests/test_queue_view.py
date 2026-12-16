"""The read-only queue view: snapshot, observer, publication and rendering (bh-1473w0).

Every test owns time (``ManualClock``), host availability (``FakeAvailability``) and liveness;
nothing sleeps, nothing reads the real host, and publication writes only under ``tmp_path``.
"""

from __future__ import annotations

import json

import pytest

from beadhive_validation_broker import (
    BrakeLevel,
    Capacity,
    FakeAvailability,
    LocalEngine,
    Owner,
    PublishedQueue,
    QueuePublisher,
    QueueSnapshot,
    RunningGrant,
    format_capacity,
    format_duration,
    queue_lines,
    read_published,
    shortfall,
    wait_lines,
)
from beadhive_validation_broker.contract import ManualClock, job

GIB = 1024**3
ME = Owner(pid=111, start_token="t1", host="h")
PEER = Owner(pid=222, start_token="t2", host="h")
GONE = Owner(pid=333, start_token="t3", host="h")
NO_FLOOR = Capacity(0, 0)
SOME_FREE = Capacity(8, 2 * GIB)


def _engine(*, available: Capacity, floor: Capacity = NO_FLOOR, **extra):
    clock = ManualClock(1000.0)
    availability = FakeAvailability(available)
    engine = LocalEngine(
        Capacity(16, 32 * GIB, {"dolt-servers": 4}),
        clock,
        availability=availability,
        floor=floor,
        **extra,
    )
    return engine, clock, availability


def _subject_job(name: str, *, subject: str = "bh-abc", **kw):
    spec = job(name, **kw)
    return type(spec)(**{**spec.__dict__, "subject": subject, "key": name})


# ---- the snapshot ----------------------------------------------------------------------


def test_snapshot_lists_need_wait_free_and_holders_without_probing() -> None:
    engine, clock, availability = _engine(
        available=Capacity(64, 12 * GIB), floor=Capacity(0, 2 * GIB)
    )
    engine.submit(_subject_job("stateful", cpu_min=4, memory_bytes=6 * GIB))
    engine.submit(_subject_job("integration", cpu_min=8, memory_bytes=8 * GIB))
    clock.advance(90.0)
    reads = availability.reads

    snap = engine.snapshot()

    assert availability.reads == reads, "a snapshot never probes the host"
    assert [g.key for g in snap.running] == ["stateful"]
    holder = snap.running[0]
    assert (holder.subject, holder.owner, holder.held_s) == ("bh-abc", job("x").owner, 90.0)
    assert holder.amounts.memory_bytes == 6 * GIB
    (queued,) = snap.queued
    assert (queued.key, queued.subject, queued.waited_s) == ("integration", "bh-abc", 90.0)
    assert queued.need == Capacity(8, 8 * GIB, {})
    # free = min(budget, measured - floor) - in use, from the last probe
    assert snap.free == Capacity(12, 4 * GIB, {"dolt-servers": 4})
    assert snap.measured == Capacity(64, 12 * GIB)
    assert shortfall(queued.need, snap.free) == ["memory"]


def test_snapshot_round_trips_through_its_dict() -> None:
    engine, clock, _ = _engine(available=Capacity(64, 12 * GIB))
    engine.submit(_subject_job("a", cpu_min=4, memory_bytes=6 * GIB, pools={"dolt-servers": 2}))
    engine.submit(_subject_job("b", cpu_min=8, memory_bytes=8 * GIB))
    clock.advance(5.0)
    snap = engine.snapshot()
    assert QueueSnapshot.from_dict(json.loads(json.dumps(snap.to_dict()))) == snap


def test_snapshot_before_any_probe_has_no_free_reading() -> None:
    engine, _, _ = _engine(available=Capacity(64, 12 * GIB))
    assert engine.snapshot().free is None  # nothing submitted, nothing probed


# ---- the observer ----------------------------------------------------------------------


def test_observer_sees_each_change_and_a_waiting_queue_at_a_bounded_rate() -> None:
    seen: list[QueueSnapshot] = []
    engine, clock, _ = _engine(
        available=Capacity(64, 4 * GIB), observer=seen.append, observe_seconds=30.0
    )
    handle = engine.submit(_subject_job("big", memory_bytes=8 * GIB))  # cannot fit: waits
    assert len(seen) == 1 and seen[0].queued[0].key == "big"

    engine.reap()  # an admission pass that changes nothing, before observe_seconds
    clock.advance(29.0)
    engine.reap()
    assert len(seen) == 1

    clock.advance(1.0)  # observe_seconds after the last one, still waiting: refreshed
    engine.reap()
    assert len(seen) == 2 and seen[1].queued[0].waited_s == 30.0

    engine.cancel(handle, "test")  # a change: observed at once
    assert len(seen) == 3 and seen[2].queued == ()

    clock.advance(600.0)  # nothing waits any more: no refresh without a change
    engine.reap()
    assert len(seen) == 3


def test_an_observer_failure_never_reaches_admission() -> None:
    def boom(_snapshot):
        raise RuntimeError("disk full")

    engine, _, _ = _engine(available=Capacity(64, 32 * GIB), observer=boom)
    handle = engine.submit(job("a"))
    assert engine.wait_grant(handle, timeout=0).job_id == "a"


def test_observe_seconds_must_be_positive() -> None:
    with pytest.raises(ValueError):
        _engine(available=Capacity(1, 1), observe_seconds=0)


# ---- publication -----------------------------------------------------------------------


def _snapshot(*, queued=(), running=(), free=SOME_FREE) -> QueueSnapshot:
    return QueueSnapshot(
        backend="local",
        budget=Capacity(16, 32 * GIB),
        floor=Capacity(0, GIB),
        in_use=Capacity(0, 0),
        free=free,
        measured=Capacity(16, 3 * GIB),
        queued=tuple(queued),
        running=tuple(running),
    )


def test_published_snapshots_are_read_back_for_live_owners_only(tmp_path) -> None:
    alive = {ME, PEER}
    owner_alive = alive.__contains__
    QueuePublisher(tmp_path, ME, owner_alive=owner_alive, wall_clock=lambda: 50.0)(_snapshot())
    QueuePublisher(tmp_path, PEER, owner_alive=owner_alive, wall_clock=lambda: 60.0)(_snapshot())
    QueuePublisher(tmp_path, GONE, owner_alive=lambda _o: True)(_snapshot())
    (tmp_path / "999.json").write_text("{not json", encoding="utf-8")

    found = read_published(tmp_path, owner_alive=owner_alive)
    assert [(p.owner, p.published_at) for p in found] == [(ME, 50.0), (PEER, 60.0)]
    assert found[0].snapshot == _snapshot()
    assert (tmp_path / "333.json").exists(), "the read path never deletes"
    assert [
        p.owner for p in read_published(tmp_path, owner_alive=owner_alive, exclude_pid=111)
    ] == [PEER]
    assert PublishedQueue.from_dict(found[1].to_dict()) == found[1]


def test_a_publishers_first_write_prunes_dead_owners_files(tmp_path) -> None:
    QueuePublisher(tmp_path, GONE, owner_alive=lambda _o: True)(_snapshot())
    QueuePublisher(tmp_path, PEER, owner_alive=lambda _o: True)(_snapshot())
    publisher = QueuePublisher(tmp_path, ME, owner_alive=lambda owner: owner != GONE)
    publisher(_snapshot())
    assert sorted(p.name for p in tmp_path.glob("*.json")) == ["111.json", "222.json"]
    publisher.remove()
    assert not (tmp_path / "111.json").exists()


def test_a_missing_directory_reads_as_no_engine(tmp_path) -> None:
    assert read_published(tmp_path / "absent", owner_alive=lambda _o: True) == []
    assert queue_lines([]) == ["no local validation broker engine is running on this host"]


# ---- rendering -------------------------------------------------------------------------


def _waiting_engine():
    engine, clock, _ = _engine(available=Capacity(64, 12 * GIB), floor=Capacity(0, 2 * GIB))
    engine.submit(_subject_job("stateful", subject="bh-one", cpu_min=4, memory_bytes=6 * GIB))
    engine.submit(_subject_job("integration", subject="bh-one", cpu_min=8, memory_bytes=8 * GIB))
    clock.advance(4200.0)
    return engine


def test_wait_lines_name_need_free_short_dimension_and_every_holder() -> None:
    snap = _waiting_engine().snapshot()
    peer_grant = RunningGrant(
        job_id="merge:9/unit",
        group="merge:9",
        owner=PEER,
        lease_id="local-lease-1",
        amounts=Capacity(2, GIB),
        held_s=60.0,
        key="unit",
        subject="bh-two",
    )
    peer = PublishedQueue(PEER, 0.0, _snapshot(running=[peer_grant]))

    lines = wait_lines("integration", snap, waited_s=4200.0, peers=[peer], hint="likely: X")
    text = "\n".join(lines)

    assert lines[0].startswith("  → validation broker: integration has waited 1h10m")
    assert "bead bh-one" in lines[0]
    assert "needs: cpu 8, memory 8.0 GiB" in text
    assert "free: cpu 12, memory 4.0 GiB" in text
    assert "(last probe: 12.0 GiB available, floor 2.0 GiB)" in text
    assert "short: memory" in text
    assert "held by: stateful (bead bh-one, job stateful, pid" in text
    assert "holds cpu 4, memory 6.0 GiB for 1h10m" in text
    assert "held by: unit (bead bh-two, job merge:9/unit, pid 222)" in text
    assert lines[-1] == "    likely: X"


def test_wait_lines_say_when_nothing_holds_the_host() -> None:
    engine, clock, _ = _engine(available=Capacity(64, 3 * GIB))
    engine.submit(_subject_job("big", memory_bytes=8 * GIB))
    clock.advance(12.0)
    text = "\n".join(wait_lines("big", engine.snapshot(), waited_s=12.0))
    assert "no grant is running: the host itself is short" in text
    assert "short: memory" in text


def test_wait_lines_for_a_job_no_longer_queued() -> None:
    lines = wait_lines("gone", _snapshot(), waited_s=3.0)
    assert lines == [
        "  → validation broker: gone has waited 3s for a local grant (no longer queued)"
    ]


def test_wait_lines_report_a_failed_probe_and_a_brake() -> None:
    engine, _, _ = _engine(available=Capacity(64, 3 * GIB))
    engine.submit(_subject_job("big", memory_bytes=8 * GIB))
    snap = engine.snapshot()
    failed = QueueSnapshot(**{**snap.__dict__, "probe_error": "no meminfo"})
    assert any(
        "the host probe failed (no meminfo)" in line
        for line in wait_lines("big", failed, waited_s=1)
    )
    braked = QueueSnapshot(**{**snap.__dict__, "brake": BrakeLevel.AMBER})
    assert any("brake: AMBER" in line for line in wait_lines("big", braked, waited_s=1))


def test_queue_lines_list_queue_and_grants_with_a_hint() -> None:
    snap = _waiting_engine().snapshot()
    lines = queue_lines(
        [PublishedQueue(ME, 100.0, snap)],
        now=160.0,
        hint=lambda job, _snap: f"cause for {job.key}",
    )
    text = "\n".join(lines)
    assert lines[0].startswith("engine pid 111, published 1m00s ago: free cpu 12, memory 4.0 GiB")
    assert "  running: stateful (bead bh-one, job stateful, pid" in text
    assert "  queued: integration (bead bh-one, job integration, pid" in text
    assert "needs cpu 8, memory 8.0 GiB, waiting 1h10m; short: memory" in text
    assert "    cause for integration" in text


def test_an_idle_engine_says_so() -> None:
    assert queue_lines([PublishedQueue(ME, 0.0, _snapshot())])[-1] == (
        "  idle: nothing queued or running"
    )


@pytest.mark.parametrize(
    ("seconds", "text"), [(0, "0s"), (59.9, "59s"), (61, "1m01s"), (4200, "1h10m")]
)
def test_format_duration(seconds, text) -> None:
    assert format_duration(seconds) == text


def test_format_capacity_shows_root_pools_as_disk() -> None:
    capacity = Capacity(2, GIB, {"root:/scratch": 3 * GIB, "dolt-servers": 1})
    assert format_capacity(capacity) == (
        "cpu 2, memory 1.0 GiB, dolt-servers 1, disk on /scratch 3.0 GiB"
    )
