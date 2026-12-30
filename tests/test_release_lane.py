"""The release lane (bh-7yqvzp): while a release is in flight, this frame's other remote
dispatches wait for it; the release's own runs never do.

Against a lane under a temporary directory, an injected wall clock and sleep (each sleep is a
scripted step, never a real wait), an injected pid probe, the in-memory
``FakeRemoteBackend`` for the routing executor and planted processes for the release flow.  No
network, no real GitHub run, no sleeps, no retries.

| Check | Expected | Tests |
|---|---|---|
| hold | with a release lane held, a finish's remote dispatch waits at admission; it is not run
  locally and not dropped | ``test_a_held_lane_holds_a_finishs_remote_dispatch_until_it_clears``,
  ``test_a_held_lane_holds_an_advisory_shadow_too``, ``test_admit_waits_while_the_lane_is_held`` |
| release | the release's own runs dispatch immediately while the lane is held: its
  release-exact run and its own local release gate (no release commit) routing a gate job or
  an advisory shadow; another commit's gate still waits |
  ``test_the_releases_own_run_dispatches_at_once_while_the_lane_is_held``,
  ``test_the_releases_own_run_is_never_held``,
  ``test_bs_own_local_release_gate_routing_a_gate_job_goes_at_once``,
  ``test_bs_own_local_release_gate_sends_its_advisory_shadow_at_once``,
  ``test_a_finishs_gate_of_another_commit_still_waits`` |
| clear | the lane clears on push success, push failure and abandon; held dispatches then
  proceed in order | ``test_the_push_line_ends_the_lane_however_the_push_ends``,
  ``test_a_refused_release_push_ends_the_release_lane``,
  ``test_a_bump_whose_remote_run_does_not_start_ends_the_release_lane`` (test_release_push_step2),
  ``test_recover_apply_ends_the_lane``, ``test_the_script_ends_the_lane_by_hand``,
  ``test_waiters_are_released_in_arrival_order`` |
| stale | a lane whose owner pid is gone, or held past its bound, is cleared with a message,
  not honoured | ``test_a_lane_whose_owner_is_gone_is_cleared_with_a_message``,
  ``test_a_lane_held_past_its_bound_is_stale_even_if_its_owner_pid_is_alive``,
  ``test_a_waiter_whose_owner_is_gone_loses_its_turn`` |
| keeper | the keeper never writes the lane: it adopts only the marker naming it, so a lane
  ended before it starts is not re-taken and the bump's host label stays |
  ``test_a_lane_ended_before_the_keeper_starts_is_not_re_taken``,
  ``test_a_keeper_never_adopts_a_lane_naming_another_owner``,
  ``test_the_keeper_never_writes_the_lane_and_keeps_the_bumps_host_label`` |
| visible | a held dispatch says it waits for the release lane, naming the release sha |
  ``test_admit_waits_while_the_lane_is_held``,
  ``test_a_wait_is_stamped_on_the_run_manifests_the_gate_begins`` |
| config | configurable, default on; off restores today's behaviour |
  ``test_the_lane_is_on_by_default_and_off_only_when_set_false``,
  ``test_lane_off_admits_every_dispatch_and_takes_no_lane``,
  ``test_lane_off_the_bump_takes_no_lane`` (and the key tests in test_release_preflight_defers) |
| clocks | injected clocks and a fake backend; no sleeps or retries | every test here |
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from tests.test_validation_routed_gate import (
    CANDIDATE,
    COMMIT,
    TREE,
    DispatchFake,
    Trust,
    gh,
    key,
    local,
    router,
    table,
)

from beadhive import config_release, release, selective_validation, validation_records
from beadhive.modules.work.application import release_lane as lane_module
from beadhive.modules.work.application.release_lane import LaneHold, LaneWait, ReleaseLane
from beadhive.modules.work.application.validation_router import Candidate

ROOT = Path(__file__).resolve().parents[1]
#: The lane's release commit -- not the routed-gate fixtures' ``COMMIT``, so ``CANDIDATE`` is
#: another commit's gate (a finish, a check) unless a test says otherwise.
B = "d" * 40
OTHER = "c" * 40
KEEPER = 4242


class Steps:
    """The injected wall clock and sleep.  Each ``sleep`` advances the clock and then runs the
    next scripted step (a callable), so a test says exactly what happens between two polls."""

    def __init__(self, *steps) -> None:
        self.now = 1_000.0
        self.steps = list(steps)
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.steps:
            self.steps.pop(0)()
        elif len(self.slept) > 50:
            raise AssertionError("the wait never ended")


def lane(tmp_path, steps: Steps, *, pid: int = 7, live=None, lines=None) -> ReleaseLane:
    live = {KEEPER, pid} if live is None else live
    return ReleaseLane(
        root=tmp_path / "state",
        clock=steps.clock,
        sleep=steps.sleep,
        echo=(lines if lines is not None else []).append,
        alive=lambda candidate: candidate in live,
        pid=pid,
        poll_s=5.0,
    )


# ---- the lane itself ---------------------------------------------------------------------------


def test_admit_goes_at_once_when_no_lane_is_held(tmp_path):
    steps = Steps()
    assert lane(tmp_path, steps).admit(None) is None
    assert steps.slept == []


def test_admit_waits_while_the_lane_is_held(tmp_path):
    steps = Steps()
    lines: list[str] = []
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: None, lambda: owner.release(B, why="the release push ended")]
    waiter = lane(tmp_path, steps, lines=lines)

    wait = waiter.admit(None)

    assert wait == LaneWait(release=B, waited_s=10.0)
    assert steps.slept == [5.0, 5.0]  # two polls on the injected sleep, nothing real
    waiting = [line for line in lines if "waiting for the release lane" in line]
    assert len(waiting) == 1 and f"release {B[:12]}" in waiting[0]
    assert "not run locally, not dropped" in waiting[0]
    assert any(f"waited for release {B[:12]}" in line for line in lines)
    assert not list(waiter.queue.iterdir())  # its ticket is gone
    assert wait.to_json() == {"release": B, "waited_seconds": 10.0}


def test_a_gate_of_unknown_commit_waits(tmp_path):
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: owner.release(B)]
    assert lane(tmp_path, steps).admit("") == LaneWait(release=B, waited_s=5.0)


def test_the_releases_own_run_is_never_held(tmp_path):
    steps = Steps()
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    assert lane(tmp_path, steps).admit(B) is None
    assert steps.slept == []


def test_a_release_run_of_another_commit_still_waits(tmp_path):
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: owner.release(B)]
    assert lane(tmp_path, steps).admit(OTHER) == LaneWait(release=B, waited_s=5.0)


def test_waiters_are_released_in_arrival_order(tmp_path):
    """A waiter that took its ticket first goes first, even once the lane has cleared."""
    steps = Steps()
    order: list[str] = []
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    first = lane(tmp_path, steps, pid=101, live={KEEPER, 101, 102})
    ticket = first._take_ticket(owner.read())  # the first waiter, still waiting
    second = lane(tmp_path, steps, pid=102, live={KEEPER, 101, 102})

    def clear():
        owner.release(B, why="the release push ended")
        order.append("lane cleared")

    def first_goes():
        assert first._first(ticket)  # the oldest ticket is the first waiter's
        first._unlink(ticket)
        order.append("first admitted")

    steps.steps = [clear, lambda: order.append("second still waits"), first_goes]
    wait = second.admit(None)
    order.append("second admitted")

    assert order == ["lane cleared", "second still waits", "first admitted", "second admitted"]
    assert wait is not None and wait.release == B


def test_a_new_dispatch_queues_behind_earlier_waiters_after_the_lane_clears(tmp_path):
    steps = Steps()
    earlier = lane(tmp_path, steps, pid=101, live={101, 102})
    ticket = earlier._take_ticket(None)
    steps.steps = [lambda: earlier._unlink(ticket)]
    later = lane(tmp_path, steps, pid=102, live={101, 102})
    assert later.admit(None) == LaneWait(release="", waited_s=5.0)


def test_a_lane_whose_owner_is_gone_is_cleared_with_a_message(tmp_path):
    steps = Steps()
    lines: list[str] = []
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    gone = lane(tmp_path, steps, live={7}, lines=lines)  # the keeper is not alive

    assert gone.admit(None) is None  # not honoured: the dispatch goes at once
    assert steps.slept == []
    assert not gone.path.exists()
    assert any(
        f"release {B[:12]}'s lane owner (pid {KEEPER}) is gone" in line and "stale" in line
        for line in lines
    )


def test_a_lane_whose_owner_dies_while_a_dispatch_waits_is_cleared(tmp_path):
    steps = Steps()
    live = {KEEPER, 7}
    lines: list[str] = []
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    steps.steps = [lambda: live.discard(KEEPER)]
    waiter = lane(tmp_path, steps, live=live, lines=lines)

    assert waiter.admit(None) == LaneWait(release=B, waited_s=5.0)
    assert any("stale lane was cleared" in line for line in lines)


def test_a_waiter_whose_owner_is_gone_loses_its_turn(tmp_path):
    steps = Steps()
    lines: list[str] = []
    dead = lane(tmp_path, steps, pid=101, live={101})
    dead._take_ticket(None)
    waiter = lane(tmp_path, steps, pid=102, live={102}, lines=lines)

    assert waiter.admit(None) is None
    assert any("a waiter (pid 101) is gone" in line for line in lines)


def test_an_unreadable_lane_marker_holds_nothing(tmp_path):
    steps = Steps()
    lines: list[str] = []
    waiter = lane(tmp_path, steps, lines=lines)
    waiter.path.parent.mkdir(parents=True)
    waiter.path.write_text("{not json")

    assert waiter.held() is None and not waiter.path.exists()
    assert any("unreadable lane marker" in line for line in lines)


def test_release_ends_only_the_named_release(tmp_path):
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    assert owner.release(OTHER) is None and owner.read() is not None
    assert owner.release(B, why="done") == LaneHold(sha=B, pid=KEEPER, since=1_000.0)
    assert owner.release(B) is None  # idempotent


def test_a_newer_release_takes_the_lane_over(tmp_path):
    steps = Steps()
    lines: list[str] = []
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    newer = lane(tmp_path, steps, pid=7, lines=lines)
    newer.acquire(OTHER)
    assert newer.read().sha == OTHER  # type: ignore[union-attr]
    assert any(f"taken over from release {B[:12]}" in line for line in lines)


def test_the_while_waiting_context_wraps_only_a_wait(tmp_path):
    steps = Steps()
    entered: list[str] = []

    class Around:
        def __enter__(self):
            entered.append("in")

        def __exit__(self, *exc):
            entered.append("out")

    waiter = lane(tmp_path, steps)
    waiter.admit(None, while_waiting=Around)
    assert entered == []  # no wait, nothing given back
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: owner.release(B)]
    waiter.admit(None, while_waiting=Around)
    assert entered == ["in", "out"]


def _bump(tmp_path, steps: Steps) -> ReleaseLane:
    """``just bump``'s side: the lane it writes, naming the keeper as owner, with its host."""
    bump = lane(tmp_path, steps, pid=8)
    bump.host = "frame-host"
    bump.acquire(B, owner=KEEPER)
    return bump


def test_the_keeper_holds_until_the_lane_is_ended(tmp_path):
    steps = Steps()
    _bump(tmp_path, steps)
    keeper = lane(tmp_path, steps, pid=KEEPER)
    steps.steps = [lambda: None, lambda: keeper.release(B, why="the release push ended")]
    assert keeper.keep(B, max_hold_s=0) == "ended"
    assert steps.slept == [5.0, 5.0]


def test_the_keeper_ends_the_lane_at_its_bound(tmp_path):
    steps = Steps()
    lines: list[str] = []
    _bump(tmp_path, steps)
    keeper = lane(tmp_path, steps, pid=KEEPER, lines=lines)
    assert keeper.keep(B, max_hold_s=12) == "bound"
    assert not keeper.path.exists()
    assert steps.slept == [5.0, 5.0, 5.0]
    assert any("the lane's bound" in line for line in lines)


def test_the_keeper_bound_defaults_to_the_lanes_and_counts_from_when_the_lane_was_taken(
    tmp_path,
):
    steps = Steps()
    _bump(tmp_path, steps)  # taken at 1000.0
    steps.now += 8.0  # the keeper's interpreter took 8s to start
    keeper = lane(tmp_path, steps, pid=KEEPER)
    keeper.max_hold_s = 12
    assert keeper.keep(B) == "bound"
    assert steps.slept == [5.0]  # 8 + 5 >= 12: one poll, not three


def test_the_keeper_stops_when_another_release_takes_the_lane(tmp_path):
    steps = Steps()
    _bump(tmp_path, steps)
    keeper = lane(tmp_path, steps, pid=KEEPER)
    steps.steps = [lambda: lane(tmp_path, steps, pid=9, live={9, KEEPER}).acquire(OTHER)]
    assert keeper.keep(B) == "ended"


def test_the_keeper_never_writes_the_lane_and_keeps_the_bumps_host_label(tmp_path):
    steps = Steps()
    _bump(tmp_path, steps)
    keeper = lane(tmp_path, steps, pid=KEEPER)  # its own host label is unset
    seen: list = []
    steps.steps = [lambda: seen.append(keeper.read()), lambda: keeper.release(B)]
    assert keeper.keep(B) == "ended"
    assert seen == [LaneHold(sha=B, pid=KEEPER, host="frame-host", since=1_000.0)]


def test_a_lane_ended_before_the_keeper_starts_is_not_re_taken(tmp_path):
    """The bump took the lane, then ended it (B's run did not start) before the keeper's
    interpreter got going: the keeper finds no marker naming it and exits, re-taking nothing."""
    steps = Steps()
    bump = _bump(tmp_path, steps)
    bump.release(B, why="B's release-exact run did not start")
    keeper = lane(tmp_path, steps, pid=KEEPER)
    keeper.adopt_within_s = 12

    assert keeper.keep(B) == "not adopted"
    assert not keeper.path.exists()  # never re-created
    assert steps.slept == [5.0, 5.0, 5.0]  # the startup window, on the injected clock
    assert lane(tmp_path, steps).admit(None) is None  # nothing is held


def test_a_keeper_never_adopts_a_lane_naming_another_owner(tmp_path):
    steps = Steps()
    lane(tmp_path, steps, pid=8).acquire(B, owner=9)  # another keeper's lane
    keeper = lane(tmp_path, steps, pid=KEEPER, live={KEEPER, 9})
    keeper.adopt_within_s = 5
    assert keeper.keep(B) == "not adopted"
    assert keeper.read() == LaneHold(sha=B, pid=9, since=1_000.0)  # left as it was


def test_a_keeper_adopts_the_lane_written_just_after_it_started(tmp_path):
    steps = Steps()
    keeper = lane(tmp_path, steps, pid=KEEPER)
    steps.steps = [lambda: _bump(tmp_path, steps), lambda: keeper.release(B)]
    assert keeper.keep(B) == "ended"
    assert steps.slept == [5.0, 5.0]


def test_a_lane_held_past_its_bound_is_stale_even_if_its_owner_pid_is_alive(tmp_path):
    """The keeper died and its pid was reused: the live pid alone never holds the lane past
    ``release.lane_max_hold_seconds`` since it was taken."""
    steps = Steps()
    lines: list[str] = []
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    reader = lane(tmp_path, steps, lines=lines)  # KEEPER reads alive
    reader.max_hold_s = 60
    steps.now += 59
    assert reader.held() is not None  # within the bound: honoured
    steps.now += 1
    assert reader.held() is None and not reader.path.exists()
    assert any(
        f"release {B[:12]}'s lane was taken more than 60s ago" in line and "stale" in line
        for line in lines
    )


def test_no_bound_keeps_a_live_owners_lane(tmp_path):
    steps = Steps()
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    steps.now += 10**6
    assert lane(tmp_path, steps).held() is not None  # max_hold_s 0: no bound


def test_pid_alive_reads_this_process_and_refuses_a_non_pid():
    assert lane_module.pid_alive(__import__("os").getpid()) is True
    assert lane_module.pid_alive(0) is False


# ---- the routing executor: admission before any remote dispatch ------------------------------


@dataclass
class Recording(DispatchFake):
    """A ``main-with-input`` fake that writes each push into a shared event list."""

    events: list = field(default_factory=list)

    def submit(self, request):
        self.events.append(f"submit {request.bead}")
        return super().submit(request)

    def submit_shadow(self, request):
        self.events.append(f"shadow {request.bead}")
        return super().submit_shadow(request)


def _held_router(tmp_path, tbl, trust, fake, steps: Steps, lines: list[str]):
    r, _clock, out = router(tmp_path, tbl, trust, fake, boundary="finish")
    lanes = lane(tmp_path, steps, lines=lines)
    r.io.admit_release = lanes.admit
    return r, out


def test_a_held_lane_holds_a_finishs_remote_dispatch_until_it_clears(tmp_path):
    events: list[str] = []
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-m")
    fake.events = events
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)

    def clear():
        events.append("lane cleared")
        owner.release(B, why="the release push ended")

    steps.steps = [lambda: events.append("still held"), clear]
    lines: list[str] = []
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())
    r, _out = _held_router(tmp_path, tbl, Trust("gh-m"), fake, steps, lines)

    gate = r.start([key("unit")], CANDIDATE)

    assert events == ["still held", "lane cleared", f"submit {CANDIDATE.bead}"]
    assert gate.local == [] and len(gate.remote) == 1  # still remote: not run locally
    assert gate.remote[0].backend.name == "gh-m" and fake.dispatched  # not dropped
    assert any(f"waiting for the release lane: release {B[:12]}" in line for line in lines)
    gate.close()


def test_a_held_lane_holds_an_advisory_shadow_too(tmp_path):
    events: list[str] = []
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-s")
    fake.events = events
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: (events.append("lane cleared"), owner.release(B))]
    lines: list[str] = []
    tbl = table(gh("gh-s"), local())  # trust counts no remote: local, shadow on gh-s
    r, _clock, _out = router(tmp_path, tbl, Trust(), fake)
    r.io.admit_release = lane(tmp_path, steps, lines=lines).admit

    gate = r.start([key("unit")], CANDIDATE)

    assert gate.local == ["unit"] and len(gate.shadows) == 1
    assert events == ["lane cleared", f"shadow {CANDIDATE.bead}"]
    gate.close()


def test_the_releases_own_run_dispatches_at_once_while_the_lane_is_held(tmp_path):
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-m")
    steps = Steps()
    lane(tmp_path, steps, pid=KEEPER).acquire(COMMIT)
    lines: list[str] = []
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())
    r, _out = _held_router(tmp_path, tbl, Trust("gh-m"), fake, steps, lines)
    release_run = Candidate(tree=TREE, commit=COMMIT, bead="release-bbbbbbbbbbbb", release=COMMIT)

    gate = r.start([key("unit")], release_run)

    assert steps.slept == [] and fake.events == ["submit release-bbbbbbbbbbbb"]
    assert not any("waiting for the release lane" in line for line in lines)
    gate.close()


#: B's own local release gate (``bh release attest`` of B): its commit is B, it carries no
#: release commit (Candidate.release is ``None``).
OWN_LOCAL_GATE = Candidate(tree=TREE, commit=B, bead="release-dddddddddddd")


def test_bs_own_local_release_gate_routing_a_gate_job_goes_at_once(tmp_path):
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-m")
    steps = Steps()
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    lines: list[str] = []
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())
    r, _clock, _out = router(tmp_path, tbl, Trust("gh-m"), fake, boundary="release")
    r.io.admit_release = lane(tmp_path, steps, lines=lines).admit

    gate = r.start([key("unit")], OWN_LOCAL_GATE)

    assert steps.slept == [] and fake.events == ["submit release-dddddddddddd"]
    assert not any("waiting for the release lane" in line for line in lines)
    gate.close()


def test_bs_own_local_release_gate_sends_its_advisory_shadow_at_once(tmp_path):
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-s")
    steps = Steps()
    lane(tmp_path, steps, pid=KEEPER).acquire(B)
    lines: list[str] = []
    r, _clock, _out = router(tmp_path, table(gh("gh-s"), local()), Trust(), fake, boundary="finish")
    r.io.admit_release = lane(tmp_path, steps, lines=lines).admit

    gate = r.start([key("unit")], OWN_LOCAL_GATE)

    assert gate.local == ["unit"] and len(gate.shadows) == 1
    assert steps.slept == [] and fake.events == ["shadow release-dddddddddddd"]
    assert not any("waiting for the release lane" in line for line in lines)
    gate.close()


def test_a_finishs_gate_of_another_commit_still_waits(tmp_path):
    events: list[str] = []
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-m")
    fake.events = events
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: (events.append("lane cleared"), owner.release(B))]
    lines: list[str] = []
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())
    r, _out = _held_router(tmp_path, tbl, Trust("gh-m"), fake, steps, lines)
    finish = Candidate(tree=TREE, commit=OTHER, bead="bh-epic")

    gate = r.start([key("unit")], finish)

    assert events == ["lane cleared", "submit bh-epic"]
    assert any(f"waiting for the release lane: release {B[:12]}" in line for line in lines)
    gate.close()


def test_a_gate_that_places_nothing_remote_never_asks_the_lane(tmp_path):
    asked: list = []
    r, _clock, _out = router(tmp_path, table(local()), Trust())
    r.io.admit_release = asked.append
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and asked == []
    gate.close()


def test_the_router_asks_the_lane_once_per_gate(tmp_path):
    asked: list = []
    fake = Recording(workdir=tmp_path / "gh", repository="example/example", name="gh-m")
    r, _clock, _out = router(
        tmp_path, table(gh("gh-m", dispatch="main-with-input"), local()), Trust("gh-m"), fake
    )
    r.io.admit_release = asked.append
    gate = r.start([key("unit"), key("docs")], CANDIDATE)
    assert asked == [COMMIT]  # the gate's own commit
    gate.close()


# ---- the composition: config, the host permit and the run manifest ----------------------------


def test_the_lane_is_on_by_default_and_off_only_when_set_false():
    assert config_release.release_lane_enabled({}) is True
    assert config_release.release_lane_enabled({"release": {}}) is True
    assert config_release.release_lane_enabled({"release": {"lane": True}}) is True
    assert config_release.release_lane_enabled({"release": {"lane": False}}) is False
    assert config_release.release_lane_max_hold_seconds({}) == 14400
    assert (
        config_release.release_lane_max_hold_seconds({"release": {"lane_max_hold_seconds": 60}})
        == 60
    )
    assert (
        config_release.release_lane_max_hold_seconds({"release": {"lane_max_hold_seconds": -1}})
        == 14400
    )


def test_lane_off_admits_every_dispatch_and_takes_no_lane(monkeypatch):
    monkeypatch.setattr(selective_validation, "release_lane_for", lambda: None)
    assert selective_validation._release_lane_admission() is None  # RouterIO's default: no wait
    monkeypatch.setattr(config_release, "release_lane_enabled", lambda host=None: False)
    assert selective_validation.release_lane() is None
    assert selective_validation.release_lane(enabled_only=False) is not None  # ending still works


def test_a_wait_is_stamped_on_the_run_manifests_the_gate_begins(tmp_path, monkeypatch):
    from beadhive import host

    monkeypatch.setattr(host, "host_id", lambda: "host")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: owner.release(B)]
    lines: list[str] = []
    monkeypatch.setattr(
        selective_validation, "release_lane_for", lambda: lane(tmp_path, steps, lines=lines)
    )
    admit = selective_validation._release_lane_admission()
    assert admit is not None

    def begin():
        return validation_records.begin_run(
            repo,
            bead="bh-x",
            phase="molecule",
            branch="wt/bead/epic/bh-x",
            worktree=repo,
            sha="s" * 40,
            tree="t" * 40,
            command_hash="h",
        )

    with validation_records.release_lane_scope():
        admit(None)
        stamped = begin()
    after = begin()

    assert stamped["release_lane"] == {"release": B, "waited_seconds": 5.0}
    assert "release_lane" not in after  # the next gate's runs carry nothing
    on_disk = json.loads(
        (
            Path(validation_records._validation_root(repo))
            / "runs"
            / stamped["run_id"]
            / "manifest.json"
        ).read_text()
    )
    assert on_disk["release_lane"]["release"] == B


def test_a_wait_gives_the_host_permit_back(tmp_path, monkeypatch):
    events: list[str] = []

    class Permit:
        holding = True
        owner = __import__("threading").get_ident()

        def released(self):
            events.append("permit given back")
            from contextlib import nullcontext

            return nullcontext()

    from beadhive import validation_admission_port

    monkeypatch.setattr(validation_admission_port, "held_host_permit", lambda: Permit())
    steps = Steps()
    owner = lane(tmp_path, steps, pid=KEEPER)
    owner.acquire(B)
    steps.steps = [lambda: owner.release(B)]
    monkeypatch.setattr(selective_validation, "release_lane_for", lambda: lane(tmp_path, steps))
    admit = selective_validation._release_lane_admission()
    assert admit is not None
    admit(None)
    assert events == ["permit given back"]


# ---- the release flow: taken at the bump, ended by the push, a refusal or an abandon ----------


def _planted_lane(tmp_path, monkeypatch, lines: list[str]) -> ReleaseLane:
    steps = Steps()
    planted = lane(tmp_path, steps, pid=99, lines=lines)
    monkeypatch.setattr(
        selective_validation, "release_lane", lambda echo=None, enabled_only=True: planted
    )
    return planted


def test_the_bump_takes_the_lane_with_its_keeper_as_owner(tmp_path, monkeypatch, capsys):
    lines: list[str] = []
    planted = _planted_lane(tmp_path, monkeypatch, lines)
    started: list = []

    def popen(argv, *args, **kwargs):
        started.append(list(argv))
        return type("P", (), {"pid": KEEPER})()

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(
        release, "_remote_run_path", lambda main, sha, suffix: tmp_path / "rx" / f"{sha}{suffix}"
    )
    monkeypatch.setattr(release.private_paths, "ensure_repo_private_root", lambda main: main)

    assert release._lane_take(tmp_path, B, ["python3", "release_lane.py"]) is True
    assert started == [["python3", "release_lane.py", "keep", B]]
    hold = planted.read()
    assert hold is not None and (hold.sha, hold.pid) == (B, KEEPER)
    out = capsys.readouterr().out
    assert f"release lane held for B {B[:12]} (keeper pid {KEEPER})" in out


def test_lane_off_the_bump_takes_no_lane(tmp_path, monkeypatch):
    monkeypatch.setattr(
        selective_validation, "release_lane", lambda echo=None, enabled_only=True: None
    )
    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **k: pytest.fail("no keeper may start with the lane off")
    )
    assert release._lane_take(tmp_path, B, ["python3", "release_lane.py"]) is False


def test_lane_end_ends_only_bs_lane_and_never_raises(tmp_path, monkeypatch):
    lines: list[str] = []
    planted = _planted_lane(tmp_path, monkeypatch, lines)
    planted.acquire(B, owner=KEEPER)
    assert release.lane_end(OTHER, why="x") is False and planted.read() is not None
    assert release.lane_end(B, why="the release push ended") is True
    assert planted.read() is None
    assert any(f"release lane of {B[:12]} ended: the release push ended" in ln for ln in lines)

    def broken(echo=None, enabled_only=True):
        raise OSError("planted")

    monkeypatch.setattr(selective_validation, "release_lane", broken)
    assert release.lane_end(B, why="x") is False


@pytest.mark.reads_repo(paths=["src/beadhive/release.py"])
def test_recover_apply_ends_the_lane():
    """``bh release recover --apply`` (abandon) ends the lane once its undo succeeded."""
    text = (ROOT / "src" / "beadhive" / "release.py").read_text(encoding="utf-8")
    tail = text.split("apply_code, apply_detail = _apply_recovery(", 1)[1].split("\n\n", 1)[0]
    assert "if apply_code == 0:" in tail
    assert 'lane_end(bump_sha, why="the release was abandoned' in tail


def _release_recipe() -> str:
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    return text.split('\nrelease tag="" remote="origin":\n', 1)[1].split("\n\n", 1)[0]


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize("code", [0, 1])
def test_the_push_line_ends_the_lane_however_the_push_ends(tmp_path, code):
    import re

    line = next(x for x in _release_recipe().splitlines() if "push-main.sh" in x).strip()
    assert "scripts/push-main.sh" in line and "release_lane.py end" in line
    line = re.sub(r"\{\{ remote \}\}", "origin", re.sub(r"\{\{ if .*? \}\}", "v0.1.1", line))
    log = tmp_path / "calls"
    (tmp_path / "scripts").mkdir()
    push = tmp_path / "scripts" / "push-main.sh"
    push.write_text(f'#!/bin/sh\necho push "$@" >> {log}\nexit {code}\n')
    push.chmod(0o755)
    uv = tmp_path / "uv"
    uv.write_text(f'#!/bin/sh\necho uv "$@" >> {log}\n')
    uv.chmod(0o755)

    res = subprocess.run(
        ["sh", "-c", line], cwd=tmp_path, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, check=False
    )

    assert res.returncode == code  # the push's own exit, unchanged
    calls = log.read_text().splitlines()
    # the local confirm's read-only recheck runs first, on the push line (bh-wzlj6i)
    assert calls[0] == "uv run --locked python scripts/release_local_confirm.py v0.1.1 --recheck"
    assert calls[1] == "push origin main v0.1.1"
    assert calls[2].startswith("uv run --locked python scripts/release_lane.py end --rev v0.1.1")


@pytest.mark.reads_repo(paths=["scripts/release_lane.py"])
def test_the_script_ends_the_lane_by_hand(monkeypatch, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "release_lane_script", ROOT / "scripts" / "release_lane.py"
    )
    assert spec is not None and spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    seen: list = []
    monkeypatch.setattr(release, "lane_end", lambda sha, why: seen.append((sha, why)) or True)
    monkeypatch.setattr(script, "_commit", lambda rev: B if rev == "v0.1.1" else None)
    monkeypatch.setattr(release, "lane_keep", lambda sha: "ended")

    assert script.main(["end"]) == 0
    assert script.main(["end", "--rev", "v0.1.1", "--why", "the release push ended"]) == 0
    assert script.main(["end", "--rev", "nope"]) == 0
    assert seen == [(None, "ended by hand (abandon)"), (B, "the release push ended")]
    assert script.main(["keep", B]) == 0
    assert "keeper for dddddddddddd: ended" in capsys.readouterr().out


@pytest.mark.reads_repo(paths=["scripts/release_bump_gate.py"])
def test_the_bump_script_hands_the_keeper_to_the_bump_tree_gate(monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "bump_gate", ROOT / "scripts" / "release_bump_gate.py"
    )
    assert spec is not None and spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    seen: list = []
    monkeypatch.setattr(release, "bump_tree_gate", lambda *a, **k: seen.append(k) or 4)
    assert script.main([]) == 4
    assert seen[0]["lane_argv"] == [sys.executable, str(ROOT / "scripts" / "release_lane.py")]
