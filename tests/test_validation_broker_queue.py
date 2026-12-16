"""A key waiting for a local broker grant says so: the gate's progress line, the queue view in
``bh doctor --section validation_broker`` and the ``--queue`` status view, and the stale-tmpfs
cause (bh-1473w0).

Every port is a fake: a manual clock (the waiting broker advances it by the timeout it is asked
to wait, so no test sleeps), fake host availability, a statfs seam and liveness. Publication and
scratch live under ``tmp_path``; nothing reads the real host's memory or ``/tmp``.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager

import pytest

from beadhive import doctor, validation_broker_engine
from beadhive.config_paths import TMPFS_MAGIC
from beadhive.validation_broker_engine import (
    queue_publisher,
    queue_report,
    render_queue_report,
    scratch_hint,
    stale_scratch,
    subject_of,
    wait_progress,
)
from beadhive.validation_side_by_side import GroupKey, WaitProgress, run_group
from beadhive_validation_broker import (
    Capacity,
    FakeAvailability,
    Grant,
    GrantTimeout,
    InMemoryBroker,
    JobHandle,
    LocalEngine,
    Owner,
    PriorityClass,
    QueuePublisher,
    Reservation,
    current_owner,
)
from beadhive_validation_broker.contract import ManualClock, job

#: ``current_owner`` / ``pid_alive`` read this process's own ``/proc/<pid>/stat``.
pytestmark = pytest.mark.reads_host(kinds=["proc"])

GIB = 1024**3
HOUR = 3600.0
NOW = 1_800_000_000.0  # a fixed wall clock for scratch ages
PEER = Owner(pid=424242, start_token="peer", host="h")


# ---- the gate's progress line: a bounded rate on a fake clock ----------------------------


class SlowBroker:
    """Grants the one job at ``grant_at`` on ``clock``. Each ``wait_grant(timeout)`` advances the
    clock by ``timeout`` (or to the grant) instead of blocking, so waiting costs no real time."""

    name = "slow"

    def __init__(self, clock: ManualClock, grant_at: float) -> None:
        self.clock = clock
        self.grant_at = grant_at
        self.timeouts: list[float | None] = []

    def submit(self, spec):
        self.spec = spec
        return JobHandle(spec.job_id, self.name, "1")

    def wait_grant(self, handle, timeout=None):
        self.timeouts.append(timeout)
        assert timeout is not None, "a reported wait always waits in bounded steps"
        if self.clock.now + timeout >= self.grant_at:
            self.clock.now = self.grant_at
            return Grant("lease-1", handle.job_id, Capacity(1, 0))
        self.clock.advance(timeout)
        raise GrantTimeout(f"{handle.job_id}: still queued")

    def report(self, handle, outcome, usage):
        pass

    def cancel(self, handle, reason):
        pass


class Workspace:
    root = None

    @contextmanager
    def __call__(self, grant):
        yield self

    def execute(self, key, grant, admission=None):
        return 0


def _run(broker, clock, progress, said: list[str], *, subject=None):
    return run_group(
        broker,
        [GroupKey("integration", "just attest-integration", Reservation(1, 1, 0), 60.0)],
        group="gate-1",
        priority=PriorityClass.CHECK_SUBMIT,
        owner=Owner(pid=4242),
        workspace=Workspace(),
        report=lambda _outcome: None,
        clock=clock,
        warn=said.append,
        load=lambda: None,
        progress=progress,
        subject=subject,
    )


def test_a_waiting_key_reports_at_first_after_then_every_interval() -> None:
    clock = ManualClock(0.0)
    broker = SlowBroker(clock, grant_at=1000.0)
    calls: list[tuple[str, float]] = []

    def describe(job_id, waited):
        calls.append((job_id, waited))
        return [f"waiting {job_id} {waited:.0f}s", "  detail"]

    said: list[str] = []
    progress = WaitProgress(describe, first_after_s=10.0, every_s=300.0)
    result = _run(broker, clock, progress, said, subject="bh-x")

    assert result.outcomes["integration"].rc == 0
    assert calls == [("gate-1/integration", t) for t in (10.0, 310.0, 610.0, 910.0)]
    assert said[:2] == ["waiting gate-1/integration 10s", "  detail"]
    assert said[-1] == "  → validation broker: integration granted after 1000s"
    assert broker.spec.subject == "bh-x"


def test_a_key_granted_before_first_after_says_nothing() -> None:
    clock = ManualClock(0.0)
    said: list[str] = []
    progress = WaitProgress(lambda *_a: ["never"], first_after_s=10.0, every_s=300.0)
    _run(SlowBroker(clock, grant_at=4.0), clock, progress, said)
    assert said == []


def test_a_broken_description_never_stops_the_wait() -> None:
    clock = ManualClock(0.0)

    def describe(_job_id, _waited):
        raise RuntimeError("queue unreadable")

    said: list[str] = []
    result = _run(SlowBroker(clock, 20.0), clock, WaitProgress(describe, 10.0, 300.0), said)
    assert result.outcomes["integration"].rc == 0
    assert said[0] == (
        "  → validation broker: integration is still waiting for a grant (queue unreadable)"
    )


def test_wait_progress_rejects_a_zero_interval() -> None:
    with pytest.raises(ValueError):
        WaitProgress(lambda *_a: [], every_s=0)


# ---- wait_progress over the real local engine ------------------------------------------


def _local(available: Capacity, clock: ManualClock, **extra) -> LocalEngine:
    return LocalEngine(
        Capacity(24, 64 * GIB, {"dolt-servers": 28}),
        clock,
        availability=FakeAvailability(available),
        floor=Capacity(0, 4 * GIB),
        **extra,
    )


def _spec(name: str, *, subject: str, owner: Owner, **kw):
    spec = job(f"gate/{name}", owner=owner, **kw)
    return type(spec)(**{**spec.__dict__, "key": name, "subject": subject})


def test_the_local_progress_line_names_need_free_and_holders_here_and_in_peers(tmp_path) -> None:
    clock = ManualClock(100.0)
    engine = _local(Capacity(64, 14 * GIB), clock)
    me = current_owner()
    engine.submit(_spec("stateful", subject="bh-idlp7c", owner=me, cpu_min=8, memory_bytes=6 * GIB))
    engine.submit(
        _spec("integration", subject="bh-idlp7c", owner=me, cpu_min=8, memory_bytes=12 * GIB)
    )
    # Another process's engine on the same host holds a grant too.
    peer_engine = _local(Capacity(64, 64 * GIB), ManualClock(0.0))
    peer_engine.submit(_spec("unit", subject="bh-other", owner=PEER, cpu_min=4, memory_bytes=GIB))
    QueuePublisher(tmp_path, PEER, owner_alive=lambda _o: True)(peer_engine.snapshot())
    clock.advance(4200.0)

    progress = wait_progress(
        engine,
        directory=tmp_path,
        owner_alive=lambda owner: owner == PEER,
        hint=lambda need, free: "likely cause: stale scratch (bh-x2g6v, bh-nw73c)",
    )
    assert progress is not None
    lines = progress.describe("gate/integration", 4200.0)
    text = "\n".join(lines)

    assert "integration has waited 1h10m for a local grant (bead bh-idlp7c" in lines[0]
    assert "needs: cpu 8, memory 12.0 GiB" in text
    assert "free: cpu 16, memory 4.0 GiB" in text  # 14 GiB available - 4 floor - 6 granted
    assert "short: memory" in text
    assert "held by: stateful (bead bh-idlp7c, job gate/stateful" in text
    assert f"held by: unit (bead bh-other, job gate/unit, pid {PEER.pid})" in text
    assert lines[-1].strip() == "likely cause: stale scratch (bh-x2g6v, bh-nw73c)"


def test_engines_without_a_queue_view_report_nothing() -> None:
    assert wait_progress(InMemoryBroker(Capacity(1, 1), ManualClock())) is None


# ---- the stale-tmpfs cause ---------------------------------------------------------------


def _aged(path, age_s: float):
    path.mkdir(parents=True)
    os.utime(path, (NOW - age_s, NOW - age_s))
    return path


@pytest.fixture
def scratch(tmp_path):
    tmp = tmp_path / "tmp"
    leaked = _aged(tmp / "pytest-of-bees" / "pytest-10350", 22 * HOUR)
    hermetic = _aged(tmp / "bh-hermetic-abc", 3 * HOUR)
    _aged(tmp / "pytest-of-bees" / "pytest-10399", 60.0)  # a live run: too recent
    _aged(tmp / "unrelated", 48 * HOUR)  # not bh's: never named
    return tmp, leaked, hermetic


def _hint(tmp, need, free, *, magic=TMPFS_MAGIC):
    return scratch_hint(
        need,
        free,
        tmpdir=tmp,
        statfs_type=lambda _p: magic,
        used_bytes=lambda _p: 7 * GIB,
        now=lambda: NOW,
    )


def test_a_memory_shortfall_on_a_ram_backed_tmp_names_stale_scratch_and_the_sweep(scratch):
    tmp, leaked, hermetic = scratch
    hint = _hint(tmp, Capacity(8, 12 * GIB), Capacity(16, 4 * GIB))
    assert hint is not None
    assert hint.startswith(f"likely cause: memory is short and RAM-backed {tmp} (7.0 GiB in use)")
    assert f"{leaked} (22h00m old), {hermetic} (3h00m old)" in hint
    assert "bh-x2g6v, bh-nw73c" in hint
    assert "pytest-10399" not in hint and "unrelated" not in hint


def test_no_cause_is_named_unless_memory_is_short_on_tmpfs_with_stale_scratch(scratch, tmp_path):
    tmp, _, _ = scratch
    short, enough = Capacity(16, 4 * GIB), Capacity(16, 64 * GIB)
    assert _hint(tmp, Capacity(32, GIB), short) is None  # cpu short, memory fits
    assert _hint(tmp, Capacity(8, 12 * GIB), enough) is None
    assert _hint(tmp, Capacity(8, 12 * GIB), None) is None  # never probed
    assert _hint(tmp, Capacity(8, 12 * GIB), short, magic=0xEF53) is None  # ext4: on disk
    fresh = tmp_path / "fresh"
    _aged(fresh / "bh-hermetic-new", 60.0)
    assert _hint(fresh, Capacity(8, 12 * GIB), short) is None


def test_stale_scratch_never_follows_a_link(tmp_path) -> None:
    tmp = tmp_path / "tmp"
    target = _aged(tmp_path / "elsewhere", 48 * HOUR)
    tmp.mkdir()
    (tmp / "bh-hermetic-link").symlink_to(target)
    assert stale_scratch(tmp, now=NOW) == []


# ---- doctor and the status view ----------------------------------------------------------


@pytest.fixture
def published(tmp_path, monkeypatch):
    """This process's engine, queued and running, published where doctor and --queue read."""
    monkeypatch.setenv("BH_VALIDATION_SLOT_ROOT", str(tmp_path / "slots"))
    clock = ManualClock(0.0)
    engine = _local(Capacity(64, 14 * GIB), clock, observer=queue_publisher())
    me = current_owner()
    engine.submit(_spec("stateful", subject="bh-a", owner=me, cpu_min=8, memory_bytes=6 * GIB))
    clock.advance(90.0)
    engine.submit(_spec("integration", subject="bh-a", owner=me, cpu_min=8, memory_bytes=12 * GIB))
    return engine


def test_doctor_lists_the_queue_and_the_running_grants(published, capsys, monkeypatch) -> None:
    monkeypatch.setattr(validation_broker_engine, "scratch_hint", lambda need, free: None)
    assert "validation_broker" in doctor.SECTION_NAMES  # `bh doctor --section validation_broker`
    data = doctor._data_validation_broker()
    assert (data["queued"], data["running"]) == (1, 1)
    (engine,) = data["engines"]
    assert engine["owner"]["pid"] == os.getpid()
    assert [g["key"] for g in engine["snapshot"]["running"]] == ["stateful"]
    assert [q["key"] for q in engine["snapshot"]["queued"]] == ["integration"]

    doctor._render_validation_broker(data)
    out = capsys.readouterr().out
    assert "# Validation broker (local engine queues)" in out
    assert "  running: stateful (bead bh-a, job gate/stateful" in out
    assert "  queued: integration (bead bh-a, job gate/integration" in out
    assert "short: memory" in out


def test_the_report_carries_the_stale_scratch_cause(published) -> None:
    data = queue_report(hint=lambda need, free: "likely cause: X; sweep (bh-x2g6v, bh-nw73c)")
    assert data["hints"] == {"gate/integration": "likely cause: X; sweep (bh-x2g6v, bh-nw73c)"}
    lines: list[str] = []
    render_queue_report(data, echo=lines.append)
    assert "      likely cause: X; sweep (bh-x2g6v, bh-nw73c)" in lines


def test_the_queue_status_view_prints_text_and_json(published, capsys, monkeypatch) -> None:
    monkeypatch.setattr(validation_broker_engine, "scratch_hint", lambda need, free: None)
    assert validation_broker_engine.main(["--queue"]) == 0
    out = capsys.readouterr().out
    assert "validation broker queues (" in out and "queued: integration" in out

    assert validation_broker_engine.main(["--queue", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert (report["queued"], report["running"]) == (1, 1)


def test_doctor_with_no_engine_says_none_is_running(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("BH_VALIDATION_SLOT_ROOT", str(tmp_path / "slots"))
    data = doctor._data_validation_broker()
    assert data["engines"] == []
    doctor._render_validation_broker(data)
    assert "no local validation broker engine is running on this host" in capsys.readouterr().out


def test_a_dead_engines_file_is_not_listed(tmp_path) -> None:
    QueuePublisher(tmp_path, PEER, owner_alive=lambda _o: True)(
        _local(Capacity(1, GIB), ManualClock()).snapshot()
    )
    assert queue_report(directory=tmp_path, owner_alive=lambda _o: False)["engines"] == []


@pytest.mark.parametrize(
    ("ref", "subject"),
    [
        ("wt/bead/issue/bh-1473w0", "bh-1473w0"),
        ("refs/heads/wt/bead/epic/bh-tv1ave", "bh-tv1ave"),
        ("wt/batch/docs", "docs"),
        ("main", "main"),
        (None, None),
    ],
)
def test_subject_of(ref, subject) -> None:
    assert subject_of(ref) == subject
