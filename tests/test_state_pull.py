"""When claim, resume and next may skip their state pull (bh-izfwlg).

The three reads of the proof (the local writer row, the local head, the HQ lease) are fakes; no
network, store or clock is involved. The end-to-end rows drive the real verbs over the fake bd.
"""

from __future__ import annotations

import json
import subprocess
import threading
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from beadhive import (
    bd,
    engine,
    fence_data,
    fence_data_port,
    fleet_reader_guard,
    guard,
    host_lease,
    registry,
    state_push,
    work,
    work_lifecycle,
    write_policy,
)
from beadhive.modules.work.adapters import state_pull
from beadhive.modules.work.application import state_pull as proof
from test_work import _wt, fakebd, hive
from test_work_next import FakeBd as NextBd
from test_work_next import _fake_bd, _open, _run_next, nexthive

__all__ = ["fakebd", "hive", "nexthive"]

#: Some fixtures stub the refresh out; the rows about it put the real one back.
REAL_PULL_STATE = work._pull_state
ME, OTHER = "frame-me", "frame-other"
HEAD = "a" * 32
REMOTE = "file:///remote"
BOOT = "boot-1"


@dataclass
class Fakes:
    """The hive as the proof sees it: local ``bh_writer``, local head, HQ lease record."""

    frame: str = ME
    epoch: int = 7
    revision: str = "rev-7"
    writes_here: bool = True
    head: str = HEAD
    rewound: bool = False
    remote: str = REMOTE
    tracked: bool = True
    boot: str = BOOT
    lease: tuple[str, str, int] | None = ("lease-7", ME, 7)
    broken: str = ""
    lease_reads: int = 0
    writer_reads: list[str] = field(default_factory=list)

    def _check(self, step: str) -> None:
        if self.broken == step:
            raise RuntimeError(f"{step} unreadable")

    def writer(self, cfg, main):
        self._check("writer")
        if not self.writes_here:
            return None
        return proof.Writer("mr", self.frame, self.epoch, self.revision)

    def local_head(self, main, prefix, since="", ref="main"):
        self._check("head")
        descends = not (since and self.rewound)
        return proof.Head(self.head, descends, self.remote, self.tracked)

    def hq(self, prefix):
        self._check("lease")
        self.lease_reads += 1
        return self.lease

    def reads(self) -> proof.Reads:
        return proof.Reads(
            writer=self.writer, head=self.local_head, lease=self.hq, boot=lambda: self.boot
        )

    def adopt(self, frame: str, epoch: int, *, pulled: bool = True) -> None:
        """``frame`` adopts. HQ moves at once; the local row only with ``pulled``."""
        self.lease = (f"lease-{epoch}", frame, epoch)
        if pulled:
            self.epoch, self.revision, self.writes_here = epoch, f"rev-{epoch}", frame == ME


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    monkeypatch.setattr(registry, "entry_for_dir", lambda cfg, main: {"prefix": "mr"})
    main = tmp_path / "hive"
    main.mkdir()
    return SimpleNamespace(main=main, fakes=Fakes())


def refresh(world, *, ok: bool = True, cfg=None) -> bool:
    """One claim refresh; returns whether it pulled."""
    gate = state_pull.gate(cfg or {}, world.main, reads=world.fakes.reads())
    if not gate.skip and ok:
        gate.succeeded()
    return not gate.skip


# ---- the outcome table ----------------------------------------------------------------------


def test_the_writer_skips_once_a_pull_has_succeeded(world):
    assert refresh(world) is True
    assert refresh(world) is False
    assert refresh(world) is False


def test_the_first_claim_after_becoming_writer_pulls_then_skips(world):
    refresh(world)
    world.fakes.adopt(ME, 8)
    assert refresh(world) is True
    assert refresh(world) is False


def test_a_takeover_this_store_has_not_seen_pulls_every_time(world):
    """The local row still names this frame; only HQ shows the other writer."""
    refresh(world)
    world.fakes.adopt(OTHER, 8, pulled=False)
    assert refresh(world) is True
    assert refresh(world) is True
    assert not state_push.pull_record_path(world.main).exists()


def test_writer_changed_to_another_host_and_back_pulls(world):
    refresh(world)
    world.fakes.adopt(OTHER, 8, pulled=False)
    world.fakes.adopt(ME, 9)
    assert refresh(world) is True
    assert refresh(world) is False


def test_a_rewritten_hq_record_at_the_same_epoch_pulls(world):
    refresh(world)
    world.fakes.lease = ("lease-7-again", ME, 7)
    assert refresh(world) is True


def test_another_hosts_hive_pulls_and_never_reads_hq(world):
    world.fakes.writes_here = False
    assert refresh(world) is True
    assert refresh(world) is True
    assert world.fakes.lease_reads == 0


@pytest.mark.parametrize("lease", [None, ("l", OTHER, 7), ("l", ME, 8), ("l", ME, 6), ("l", "", 7)])
def test_an_hq_lease_that_is_not_this_writer_pulls(world, lease):
    refresh(world)
    world.fakes.lease = lease
    assert refresh(world) is True
    assert refresh(world) is True


@pytest.mark.parametrize("broken", ["writer", "lease", "head"])
def test_an_unreadable_input_pulls(world, broken):
    refresh(world)
    world.fakes.broken = broken
    assert refresh(world) is True


def _record_text(**changed) -> str:
    """A complete record of the current version with ``changed`` fields."""
    fields = {
        "version": proof.RECORD_VERSION,
        "prefix": "mr",
        "frame": ME,
        "epoch": 7,
        "revision": "rev-7",
        "lease": "lease-7",
        "head": HEAD,
        "remote": REMOTE,
        "boot": BOOT,
    }
    return json.dumps({**fields, **changed})


@pytest.mark.parametrize("version", [1, proof.RECORD_VERSION + 1])
def test_a_complete_record_of_another_version_pulls(world, version):
    refresh(world)
    path = state_push.pull_record_path(world.main)
    path.write_text(_record_text())
    assert refresh(world) is False  # the same record at this version is accepted
    path.write_text(_record_text(version=version))
    assert proof.read_record(path) is None
    assert refresh(world) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        "null",
        '{"version": 2}',
        '{"version": 2, "frame": "frame-me"}',
        _record_text(epoch="7"),
        _record_text(head="x'); DROP TABLE issues; --"),
        _record_text(remote=""),
    ],
)
def test_a_corrupt_record_pulls(world, text):
    refresh(world)
    state_push.pull_record_path(world.main).write_text(text)
    assert proof.read_record(state_push.pull_record_path(world.main)) is None
    assert refresh(world) is True


def test_a_missing_record_pulls(world):
    refresh(world)
    state_push.pull_record_path(world.main).unlink()
    assert refresh(world) is True


def test_a_store_rewound_since_the_pull_pulls(world):
    refresh(world)
    world.fakes.rewound = True
    assert refresh(world) is True


@pytest.mark.parametrize("url", ["file:///elsewhere", ""])
def test_a_changed_or_missing_remote_pulls(world, url):
    refresh(world)
    world.fakes.remote = url
    assert refresh(world) is True


def test_a_reboot_since_the_pull_pulls(world):
    refresh(world)
    world.fakes.boot = "boot-2"
    assert refresh(world) is True
    assert refresh(world) is False


def test_an_unreadable_boot_id_pulls_every_time(world):
    refresh(world)
    world.fakes.boot = ""
    assert refresh(world) is True
    assert refresh(world) is True
    assert not state_push.pull_record_path(world.main).exists()


def test_the_boot_id_is_empty_where_it_cannot_be_read():
    assert state_pull.host_boot_id("sunos5") == ""


def test_a_tracking_ref_ahead_of_local_main_pulls(world):
    refresh(world)
    world.fakes.tracked = False
    assert refresh(world) is True


def test_the_recorded_remote_carries_no_credentials():
    shown = state_pull.remote_identity("https://user:hunter2@host/org/repo?token=planted")
    assert "hunter2" not in shown and "planted" not in shown and "user" not in shown
    assert shown != state_pull.remote_identity("https://host2/org/repo")
    assert state_pull.remote_identity(None) == ""


def test_a_failed_pull_leaves_no_record(world):
    refresh(world)
    world.fakes.adopt(ME, 8)
    assert refresh(world, ok=False) is True
    assert refresh(world) is True


def test_a_crashed_pull_leaves_no_record(world):
    refresh(world)
    world.fakes.rewound = True
    state_pull.gate({}, world.main, reads=world.fakes.reads())  # the pull never returns
    world.fakes.rewound = False
    assert refresh(world) is True


def test_a_writer_that_changes_during_the_pull_is_not_recorded(world):
    gate = state_pull.gate({}, world.main, reads=world.fakes.reads())
    world.fakes.adopt(ME, 8)
    gate.succeeded()
    assert not state_push.pull_record_path(world.main).exists()


def test_setting_always_pulls_every_time(world):
    refresh(world)
    cfg = {"work": {"state_pull": "always"}}
    assert refresh(world, cfg=cfg) is True
    assert refresh(world, cfg=cfg) is True


def test_the_setting_is_layered_per_hive_and_a_typo_reads_as_always():
    cfg = {"work": {"state_pull": "always"}}
    assert state_pull.mode({}, {}) == "auto"
    assert state_pull.mode(cfg, {}) == "always"
    assert state_pull.mode(cfg, {"work": {"state_pull": "auto"}}) == "auto"
    assert state_pull.mode({"work": {"state_pull": "Auto"}}, {}) == "auto"
    assert state_pull.mode({"work": {"state_pull": "atuo"}}, {}) == "always"


def test_the_new_fleet_key_has_a_reader_floor():
    assert fleet_reader_guard.minimum_for("work.state_pull") == "0.54.14"


# ---- the live reads -------------------------------------------------------------------------


def _writer_row(frame=ME):
    return SimpleNamespace(frame=frame, epoch=7, revision="rev-7")


@pytest.mark.parametrize(
    ("forwarded", "policy_open", "state", "writes"),
    [
        (False, False, ("mr", ME, _writer_row()), True),
        (True, False, ("mr", ME, _writer_row()), False),  # forwarded checkout
        (False, True, ("mr", ME, _writer_row()), False),  # open, on the writer
        (False, True, ("mr", ME, _writer_row(OTHER)), False),  # open, off the writer
        (False, None, ("mr", ME, _writer_row()), False),  # no registered policy
        (False, False, ("mr", ME, _writer_row(OTHER)), False),  # replica
        (False, False, ("mr", "", _writer_row("")), False),  # no frame identity
        (False, False, None, False),  # no writer fence
    ],
)
def test_who_counts_as_the_single_writer(monkeypatch, forwarded, policy_open, state, writes):
    policy = None if policy_open is None else SimpleNamespace(open=policy_open)
    monkeypatch.setattr(engine, "forwarded", lambda main: forwarded)
    monkeypatch.setattr(write_policy, "for_dir", lambda main, cfg: policy)
    monkeypatch.setattr(guard, "writer_state", lambda **kw: state)
    assert (state_pull.local_writer({}, "/hive") is not None) is writes


def test_the_local_head_is_checked_for_descent(monkeypatch):
    asked = []

    class Node:
        def query(self, sql):
            asked.append(sql)
            row = {"head": "b" * 32, "base": HEAD, "url": REMOTE}
            return [{**row, "tip": "d" * 32, "under": "d" * 32}]

    monkeypatch.setattr(fence_data_port, "fence_data_for", lambda prefix, main: Node())
    assert state_pull.local_head("/hive", "mr", HEAD) == proof.Head("b" * 32, True, REMOTE, True)
    assert state_pull.local_head("/hive", "mr", "c" * 32).descends is False
    assert f"DOLT_MERGE_BASE('{HEAD}', 'main')" in asked[0]


def test_the_hq_lease_read_is_live(monkeypatch):
    lease = SimpleNamespace(host_id=ME, epoch=7)
    monkeypatch.setattr(host_lease, "read_record", lambda remote, prefix, cwd: ("sha1", lease))
    assert state_pull.hq_lease("mr") == ("sha1", ME, 7)
    monkeypatch.setattr(host_lease, "read_record", lambda remote, prefix, cwd: ("", None))
    assert state_pull.hq_lease("mr") is None


# ---- the HQ read's total limit --------------------------------------------------------------


@dataclass
class Clock:
    """An injected waiter: a wait that "times out" passes its whole limit at once."""

    now: float = 0.0
    waits: list[float] = field(default_factory=list)

    def never_answers(self, done: threading.Event, seconds: float) -> bool:
        self.waits.append(seconds)
        self.now += seconds
        return False


def test_a_hanging_hq_is_waited_for_once_and_only_up_to_the_limit():
    clock, release = Clock(), threading.Event()
    with pytest.raises(TimeoutError):
        state_pull.within(release.wait, 5.0, wait=clock.never_answers)
    release.set()
    assert clock.waits == [5.0] and clock.now == 5.0


def test_an_answer_or_an_error_within_the_limit_comes_through():
    def answered(done, seconds):
        return done.wait()

    def fails():
        raise ValueError("refused")

    assert state_pull.within(lambda: 3, 5.0, wait=answered) == 3
    with pytest.raises(ValueError, match="refused"):
        state_pull.within(fails, 5.0, wait=answered)


def test_a_claim_with_hq_past_the_limit_pulls(world, monkeypatch):
    refresh(world)
    clock, release = Clock(), threading.Event()
    bounded = state_pull.within
    monkeypatch.setattr(
        state_pull, "within", lambda call, s: bounded(call, s, wait=clock.never_answers)
    )
    monkeypatch.setattr(state_pull, "hq_lease", lambda prefix: release.wait())
    live = state_pull.live_reads(2.5)
    reads = proof.Reads(world.fakes.writer, world.fakes.local_head, live.lease, lambda: BOOT)
    assert state_pull.gate({}, world.main, reads=reads).skip is False
    release.set()
    assert clock.waits == [2.5]
    assert not state_push.pull_record_path(world.main).exists()


def test_the_limit_is_configurable_and_a_bad_value_reads_as_the_default():
    assert state_pull.hq_seconds({}, {}) == 5.0
    assert state_pull.hq_seconds({"work": {"state_pull_hq_timeout": 2}}, {}) == 2.0
    entry = {"work": {"state_pull_hq_timeout": "1.5"}}
    assert state_pull.hq_seconds({"work": {"state_pull_hq_timeout": 2}}, entry) == 1.5
    for bad in ("soon", 0, -1, "inf", "nan", None):
        assert state_pull.hq_seconds({"work": {"state_pull_hq_timeout": bad}}, {}) == 5.0
    assert fleet_reader_guard.minimum_for("work.state_pull_hq_timeout") == "0.54.14"


# ---- pushes, restores -----------------------------------------------------------------------

NEW = "c" * 32


def _push(world, *, ok: bool = True, sends: str = NEW, advances=True, during=None) -> None:
    """One managed push: local ``main`` moves to ``sends``, the tracking ref names it after."""
    world.fakes.head = sends
    order = {HEAD: 0, NEW: 1, "d" * 32: 2}
    tracking = {"head": sends}

    def head(main, prefix, since="", ref="main"):
        at = (
            world.fakes.head
            if ref == "main"
            else tracking["head"]
            if ref == proof.TRACKING
            else ref
        )
        if not advances and ref == proof.TRACKING:
            at = HEAD
        return proof.Head(at, not since or order[at] >= order[since], world.fakes.remote, True)

    with state_pull.pushing(world.main, head=head) as sent:
        if during:
            during()
        sent(ok)


def _recorded(world) -> str:
    record = proof.read_record(state_push.pull_record_path(world.main))
    return record.head if record else ""


def test_a_successful_push_moves_the_record_to_what_it_sent(world):
    refresh(world)
    _push(world)
    assert _recorded(world) == NEW


def test_an_older_push_finishing_late_never_moves_the_record_back(world):
    refresh(world)
    _push(world, sends="d" * 32)
    path = state_push.pull_record_path(world.main)

    def older(main, prefix, since="", ref="main"):
        return proof.Head(NEW, since != "d" * 32, REMOTE, True)

    proof.push_sent(path, world.main, older, HEAD)
    assert _recorded(world) == "d" * 32


def test_a_push_never_brings_back_a_removed_record(world):
    refresh(world)
    _push(world, during=lambda: state_push.forget_pull_record(world.main))
    assert not _recorded(world)
    _push(world)
    assert not _recorded(world)


@pytest.mark.parametrize("kind", ["failed", "tracking-unmoved", "remote-changed"])
def test_a_push_in_doubt_removes_the_record(world, kind):
    refresh(world)
    during = None
    if kind == "remote-changed":
        during = lambda: setattr(world.fakes, "remote", "file:///elsewhere")  # noqa: E731
    _push(world, ok=kind != "failed", advances=kind != "tracking-unmoved", during=during)
    assert not _recorded(world)


def test_a_push_that_raises_removes_the_record(world):
    refresh(world)

    def raises():
        raise RuntimeError("push died")

    with pytest.raises(RuntimeError, match="push died"):
        _push(world, during=raises)
    assert not _recorded(world)


def test_a_marker_that_cannot_be_written_removes_the_record(world, monkeypatch):
    refresh(world)

    def refused(path, *args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(proof.Path, "touch", refused)
    with proof.push_window(state_push.pull_record_path(world.main)):
        assert not _recorded(world)


def test_a_push_with_no_starting_head_removes_the_record(world):
    refresh(world)
    path = state_push.pull_record_path(world.main)
    proof.push_sent(path, world.main, world.fakes.local_head, "")
    assert not _recorded(world)


def test_no_claim_skips_while_a_push_is_in_flight(world):
    refresh(world)
    pulled: list[bool] = []
    _push(world, during=lambda: pulled.append(refresh(world)))
    assert pulled == [True]


def test_a_push_that_never_returned_stops_skips_until_one_completes(world):
    refresh(world)
    path = state_push.pull_record_path(world.main)
    path.with_suffix(".pushing").touch()  # what a killed pusher leaves
    assert refresh(world) is True
    assert refresh(world) is True
    _push(world)
    assert refresh(world) is False


def test_a_successful_bh_bd_dolt_push_removes_the_record(world, monkeypatch):
    refresh(world)
    _passthrough(world, monkeypatch, 0)
    assert not _recorded(world)


def test_a_failed_bh_bd_dolt_push_removes_the_record(world, monkeypatch):
    refresh(world)
    _passthrough(world, monkeypatch, 1)
    assert not _recorded(world)


def _passthrough(world, monkeypatch, rc: int) -> None:
    home = state_push.pull_record_path(world.main).parents[2]
    (home / "config.yaml").write_text("{}\n")
    monkeypatch.setattr(
        bd, "run", lambda args, cwd, **kw: subprocess.CompletedProcess(args, rc, "", "")
    )
    assert bd._run_one(["dolt", "push"], world.main) == rc


def test_a_fence_movers_push_removes_the_record(world):
    refresh(world)
    with fence_data._store_push_lock(state_push.store_identity(world.main)):
        pass
    assert not _recorded(world)


def test_a_restore_through_the_engine_removes_the_record(world, monkeypatch):
    refresh(world)
    backend = engine.BdEngine()
    seen: list[bool] = []

    def restore(args, cwd, **kwargs):
        seen.append(state_push.pull_record_path(world.main).exists())
        refresh(world)  # a claim whose pull finishes while the restore runs
        return subprocess.CompletedProcess(["bd"], 0, "", "")

    monkeypatch.setattr(backend, "_state_call", restore)
    backend.backup_restore(world.main, "/backup")
    assert seen == [False]
    assert not _recorded(world)


# ---- what voids a record from outside the claim ---------------------------------------------


def test_a_failed_state_push_removes_the_record(world):
    refresh(world)
    failed = subprocess.CompletedProcess(["bd"], 1, "", "non-fast-forward")
    state_push.record(world.main, "msg", failed, elapsed=0.0, waited=0.0)
    assert refresh(world) is True


@pytest.mark.parametrize("rc", [1, 124])
def test_a_failed_or_timed_out_pull_from_anywhere_removes_the_record(world, monkeypatch, rc):
    refresh(world)
    backend = engine.BdEngine()
    monkeypatch.setattr(
        backend, "_state_call", lambda *a, **k: subprocess.CompletedProcess(["bd"], rc, "", "x")
    )
    backend.pull_state(world.main)
    assert refresh(world) is True


# ---- claim, resume and next -----------------------------------------------------------------


def _fakes(monkeypatch, **kwargs) -> Fakes:
    fakes = Fakes(**kwargs)
    reads = fakes.reads()
    monkeypatch.setattr(state_pull, "live_reads", lambda seconds=0: reads)
    return fakes


def test_claim_skips_with_one_line(hive, fakebd, monkeypatch, capsys):
    _fakes(monkeypatch)
    for bead in ("mr-1", "mr-2"):
        fakebd.seed(bead, title="t")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    assert fakebd.did("dolt", "pull")
    capsys.readouterr()
    fakebd.calls.clear()

    work.claim(bead="mr-2", as_="", hive="myrepo")
    assert not fakebd.did("dolt", "pull")
    assert fakebd.beads["mr-2"]["status"] == "in_progress"
    assert capsys.readouterr().err.count("state pull skipped") == 1


def test_claim_pulls_after_a_failed_pull(hive, fakebd, monkeypatch):
    _fakes(monkeypatch)
    for bead in ("mr-1", "mr-2"):
        fakebd.seed(bead, title="t")
    fakebd.dolt_pull_rc, fakebd.dolt_pull_err = 1, "connection refused"
    work.claim(bead="mr-1", as_="", hive="myrepo")
    fakebd.dolt_pull_rc = 0
    fakebd.calls.clear()
    work.claim(bead="mr-2", as_="", hive="myrepo")
    assert fakebd.did("dolt", "pull")


def test_a_skipped_pull_still_refuses_another_actors_bead(hive, fakebd, monkeypatch):
    _fakes(monkeypatch)
    fakebd.seed("mr-1", title="t")
    fakebd.seed("mr-2", title="t", assignee="dev/other", status="in_progress")
    work.claim(bead="mr-1", as_="", hive="myrepo")
    fakebd.calls.clear()
    with pytest.raises(work.typer.Exit):
        work.claim(bead="mr-2", as_="", hive="myrepo")
    assert not fakebd.did("dolt", "pull")
    assert not fakebd.did("update", "mr-2", "--claim")


def test_two_local_actors_racing_without_a_pull_exactly_one_wins(hive, fakebd, monkeypatch):
    """Both read the bead open; the second lands its lease inside the first's claim. The fake
    refuses a claim on a held bead as ``bd update --claim`` does (proven on a real store by
    ``test_two_concurrent_claimers_exactly_one_wins_and_the_loser_declines_cleanly``)."""
    _fakes(monkeypatch)
    fakebd.seed("mr-0", title="t")
    fakebd.seed("mr-1", title="t")
    work.claim(bead="mr-0", as_="", hive="myrepo")
    fakebd.calls.clear()
    real = fakebd._dispatch
    won: list[str] = []

    def atomic(actor, args):
        if args[:2] == ["update", "mr-1"] and "--claim" in args:
            if not won:
                won.append("dev/b")
                real("dev/b", args)
            if fakebd.beads["mr-1"]["assignee"] != actor:
                return subprocess.CompletedProcess(args, 1, "", "already claimed")
        return real(actor, args)

    monkeypatch.setattr(fakebd, "_dispatch", atomic)
    with pytest.raises(work.typer.Exit):
        work.claim(bead="mr-1", as_="dev/a", hive="myrepo")

    assert fakebd.beads["mr-1"]["assignee"] == "dev/b"
    assert not fakebd.did("dolt", "pull")
    assert not _wt(hive, "mr-1").exists()


def test_resume_follows_the_same_rule(hive, fakebd, monkeypatch, capsys):
    fakes = _fakes(monkeypatch)
    fakebd.seed("mr-6", title="t")
    work.claim(bead="mr-6", as_="", hive="myrepo")
    fakebd.states["mr-6"] = {"review": "changes-requested"}
    fakebd.calls.clear()
    work.resume(bead="mr-6", as_="", hive="myrepo")
    assert not fakebd.did("dolt", "pull")

    fakes.adopt(OTHER, 8, pulled=False)
    work.resume(bead="mr-6", as_="", hive="myrepo")
    assert fakebd.did("dolt", "pull")


def test_next_follows_the_same_rule(nexthive, monkeypatch, capsys):
    monkeypatch.setattr(work, "_pull_state", REAL_PULL_STATE)
    _fakes(monkeypatch)
    fake = _fake_bd(monkeypatch, NextBd(ready=[_open("b1"), _open("b2")]))
    pulls: list[str] = []

    def pull_state(self, cwd, **kwargs):
        pulls.append(str(cwd))
        return subprocess.CompletedProcess(["bd"], 0, "", "")

    monkeypatch.setattr(engine.BdEngine, "pull_state", pull_state)
    assert _run_next(capsys)[0] == 0
    assert len(pulls) == 1
    assert _run_next(capsys)[0] == 0
    assert len(pulls) == 1
    assert fake.claims == ["b1", "b2"]


# ---- claim --refresh ------------------------------------------------------------------------


def _claim(bead: str, *, refresh_: bool = False, **kwargs) -> None:
    work.claim(bead=bead, as_="", hive="myrepo", refresh=refresh_, **kwargs)


@pytest.mark.parametrize("setting", ["auto", "always"])
def test_refresh_pulls_whatever_the_record_and_the_setting_say(hive, fakebd, monkeypatch, setting):
    _fakes(monkeypatch)
    monkeypatch.setattr(state_pull, "mode", lambda cfg, entry=None: setting)
    for bead in ("mr-1", "mr-2", "mr-3"):
        fakebd.seed(bead, title="t")
    _claim("mr-1")
    fakebd.calls.clear()

    _claim("mr-2", refresh_=True)
    assert fakebd.did("dolt", "pull")
    fakebd.calls.clear()

    _claim("mr-3")  # without the flag, as before: auto skips on the fresh record
    assert bool(fakebd.did("dolt", "pull")) is (setting == "always")


def test_a_failed_forced_pull_removes_the_record_and_the_claim_goes_on(
    hive, fakebd, monkeypatch, capsys
):
    _fakes(monkeypatch)
    for bead in ("mr-1", "mr-2", "mr-3"):
        fakebd.seed(bead, title="t")
    _claim("mr-1")
    fakebd.dolt_pull_rc, fakebd.dolt_pull_err = 1, "connection refused"
    capsys.readouterr()

    _claim("mr-2", refresh_=True)
    assert "state pull failed" in capsys.readouterr().err
    assert fakebd.beads["mr-2"]["status"] == "in_progress"

    fakebd.dolt_pull_rc = 0
    fakebd.calls.clear()
    _claim("mr-3")
    assert fakebd.did("dolt", "pull")


def test_refresh_is_refused_with_preview(hive, fakebd, monkeypatch, capsys):
    _fakes(monkeypatch)
    fakebd.seed("mr-1", title="t")
    with pytest.raises(work.typer.Exit):
        _claim("mr-1", refresh_=True, preview=True)
    assert "--refresh" in capsys.readouterr().err
    assert not fakebd.did("dolt", "pull")


@pytest.mark.parametrize("kind", ["group", "collapse"])
def test_refresh_pulls_once_for_a_batch_claim(monkeypatch, kind):
    seen: list[tuple[str, object]] = []
    monkeypatch.setattr(work.guard, "guard_capability", lambda *a, **k: None)
    monkeypatch.setattr(work_lifecycle, "admit_memory", lambda cfg: None)
    monkeypatch.setattr(
        work.worktree, "locate", lambda cfg, hive, bead: (None, f"/main-of-{bead}", None, None)
    )
    monkeypatch.setattr(
        work, "_pull_state", lambda cfg, main, **kw: seen.append((main, kw.get("refresh")))
    )
    monkeypatch.setattr(work.work_group, "claim_group", lambda *a: seen.append(("claimed", None)))
    monkeypatch.setattr(
        work.work_group, "claim_collapsed", lambda *a: seen.append(("claimed", None))
    )
    args = ("mr-1, mr-2", "") if kind == "group" else ("", "mr-9")
    work_lifecycle.claim("", "dev/a", *args, "myrepo", False, False, True)
    member = "mr-1" if kind == "group" else "mr-9"
    assert seen == [(f"/main-of-{member}", True), ("claimed", None)]


@pytest.mark.parametrize(
    ("bead", "group", "collapse"),
    [("mr-1", "mr-2", ""), ("mr-1", "", "mr-9"), ("", "mr-2", "mr-9"), ("", " , ", "")],
)
def test_a_refused_batch_claim_does_not_pull(monkeypatch, bead, group, collapse):
    pulls: list[str] = []
    monkeypatch.setattr(work.guard, "guard_capability", lambda *a, **k: None)
    monkeypatch.setattr(work_lifecycle, "admit_memory", lambda cfg: None)
    monkeypatch.setattr(work, "_pull_state", lambda cfg, main, **kw: pulls.append(main))
    with pytest.raises(work.typer.Exit):
        work_lifecycle.claim(bead, "dev/a", group, collapse, "myrepo", False, False, True)
    assert pulls == []


@pytest.mark.parametrize(
    ("rc", "out", "err"),
    [(0, "Pulling...\nNo remote is configured \u2014 skipping.\n", ""), (1, "", "no remote")],
)
@pytest.mark.parametrize("refresh_", [True, False])
def test_only_refresh_says_there_is_no_remote_to_pull(
    world, monkeypatch, capsys, rc, out, err, refresh_
):
    _fakes(monkeypatch)
    monkeypatch.setattr(
        engine.BdEngine,
        "pull_state",
        lambda self, cwd, **kw: subprocess.CompletedProcess(["bd"], rc, out, err),
    )
    assert work._pull_state({}, world.main, refresh=refresh_) == ""
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.count("nothing to pull") == (1 if refresh_ else 0)
