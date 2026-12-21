"""Step 2 of trust ADR Amendment RX (bh-qe5hk5.4; RX.6, RX.7, RX.9 step 2 and RX.10): the release
push of the bump commit B may stand, for accepted keys, on B's own re-verified ``release-exact``
attestation, behind its own switch (``release_push``, default off).

On ``test_release_flow``'s real registered hive with a real bump commit B and its tag.  The
remote half is a planted read filter (``_Hit``) and every local key run is recorded instead of run
(``worktree.clean_checkout``); nothing is dispatched to a real service.  The shell hook runs with
stubbed ``uv``, ``bh`` and ``just``.

| Check | Expected | Tests |
|---|---|---|
| step 2 on, every release key accepted remotely for B | ``just release`` pushes with no local key
  run | ``test_every_key_accepted_*``, ``test_the_hook_*_skips_the_local_gate`` |
| one key unaccepted, red or expired | that key runs locally before the push | ``test_a_key_*``,
  ``test_a_local_red_*``, ``test_an_attestation_that_expires_*`` |
| step 2 off | push gate byte for byte step 1's (local) | ``test_step_2_off_*`` |
| rollback | disabling the switch restores the local push gate | ``test_rollback_*`` |
| remote results | never in the local ledger or a marker | ``_assert_nothing_local`` callers |
| prepare with a pending remote run (bh-nikdq5) | local-only keys start before the remote result
  arrives; the wait stays bounded | ``test_local_only_keys_start_*``, ``test_the_wait_is_bounded_*``
  |
| a routed key comes back unproven | it still runs locally afterwards | ``test_a_routed_key_*`` |
| local red with remote green (overlap) | refused | ``test_a_local_red_still_beats_*``,
  ``test_a_red_local_only_key_*`` |
| a bump whose changelog only gained its own section (bh-5ctrpz) | docs carries from R like every
  other key: no key and no precheck runs; any other changelog edit still runs the precheck and
  docs | ``test_a_bump_that_only_adds_*``, ``test_a_bump_that_also_edits_*`` |
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

import pytest
from tests.test_release_exact_flow import (
    _Hit,
    _intercept,
    _keys,
    _record,
    _reuse,
    _script,
)
from tests.test_release_flow import (
    GATE_CMD,
    _commit_files,
    _git,
    _marker,
    _minted_host_identity,
    _run,
    _seed_then_bump,
    _tree_files,
    hive,
)

from beadhive import release, selective_validation, validation_bypass, validation_ledger, worktree

_FIXTURES = (hive, _minted_host_identity)

TAG = "v0.1.1"
ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "main-push-gate.sh"
ZERO = "0" * 40


def _step(monkeypatch, *, step2: bool, step1: bool = True) -> None:
    monkeypatch.setattr(selective_validation, "release_exact_configured", lambda *a: step1)
    monkeypatch.setattr(selective_validation, "release_exact_accepted", lambda *a: step1)
    monkeypatch.setattr(selective_validation, "release_push_accepted", lambda *a: step2)


def _bumped(hive) -> str:
    _keys(hive)
    return _seed_then_bump(hive)  # B, tagged v0.1.1, on main's tip


def _runs(monkeypatch, *, red: tuple[str, ...] = ()) -> list[str]:
    """``clean_checkout`` records a verdict for each key it is asked to run, instead of running."""
    ran: list[str] = []

    def fake(entry, rev, cmd, cfg=None, reuse=False, **_kw):
        ran.append(cmd)
        code = 1 if any(cmd.endswith(name) for name in red) else 0
        validation_ledger.record(entry, rev, cmd, code)
        return code

    monkeypatch.setattr(worktree, "clean_checkout", fake)
    return ran


def _record_path(hive) -> Path:
    path = release._release_push_record(hive["repo"])
    assert path is not None
    return path


def _state(hive, sha: str, name: str):
    tree = validation_ledger.tree_of(hive["entry"], sha)
    keys = selective_validation.required_keys(hive["entry"], {}, "release")
    return validation_ledger.key_verdicts(hive["entry"], tree, keys)[name].state


def _assert_nothing_local(hive, sha: str, *names: str) -> None:
    """No remote result reached the local ledger or a marker."""
    for name in names:
        assert _state(hive, sha, name) == validation_ledger.KeyVerdictState.ABSENT
    assert validation_ledger.verdict(hive["entry"], sha, GATE_CMD) is None
    assert not _marker(hive).exists()


def _prepare(**kw) -> int:
    return release.release_push_prepare(TAG, "mr", GATE_CMD, timeout=0, poll=0, **kw)


def _hook(sha: str, tag: str = TAG) -> int:
    return release.release_push_hook(sha, tag, "mr", GATE_CMD)


# ---- step 2 on: every key accepted remotely for B ------------------------------------------


def test_every_key_accepted_remotely_arms_the_push_with_no_local_key_run(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    ran = _runs(monkeypatch)

    assert _prepare() == 0
    out = capsys.readouterr().out

    assert ran == []  # no local key run
    assert "✓ unit: release-exact attestation" in out and "✓ docs: release-exact attestation" in out
    assert f"release push armed for B {bumped[:12]} with {TAG}" in out
    assert calls == [("release", bumped)]
    record = _record_path(hive).read_text()
    assert bumped in record and TAG in record and '"verdict"' not in record
    _assert_nothing_local(hive, bumped, "unit", "docs")


def test_the_hook_reads_the_same_proof_and_skips_the_local_gate(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    ran = _runs(monkeypatch)
    assert _prepare() == 0
    capsys.readouterr()

    assert _hook(bumped) == 0
    err = capsys.readouterr().err
    assert "skipping the local push gate" in err and "release-exact read, RX.6" in err
    assert ran == []
    _assert_nothing_local(hive, bumped, "unit", "docs")


def test_await_reads_release_exact_for_b_under_step_2_only(hive, monkeypatch):
    bumped = _bumped(hive)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    args = ("await", bumped, "--gate", GATE_CMD, "--timeout", "0", "--poll", "0")

    _step(monkeypatch, step2=False)
    off = _run(hive, *args)
    _step(monkeypatch, step2=True)
    on = _run(hive, *args)

    assert off.exit_code == 1 and "release-exact" not in off.output
    assert on.exit_code == 0 and "(release-exact read, RX.6)" in on.output


# ---- one key unaccepted, red, advisory or expired: it runs locally before the push --------


def test_a_key_not_accepted_remotely_runs_locally_before_the_push(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit()})  # docs: unaccepted, advisory, red or expired remotely
    ran = _runs(monkeypatch)

    assert _prepare() == 0
    out = capsys.readouterr().out

    assert ran == ["just attest-docs"]  # only the unproven key, and only locally
    assert "no proof yet for docs" in out
    assert "✓ docs: local current verdict" in out and "✓ unit: release-exact attestation" in out
    _assert_nothing_local(hive, bumped, "unit")
    assert _hook(bumped) == 0


def test_a_key_that_carries_from_r_does_not_run_on_b(hive, monkeypatch):
    bumped = _bumped(hive)
    parent = _git("rev-parse", f"{bumped}^", cwd=hive["repo"])
    _record(hive, "unit", rev=parent)  # R's local verdict: the release receipt carries it to B
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})  # nothing accepted remotely at all
    ran = _runs(monkeypatch)

    assert _prepare() == 0
    assert ran == ["just attest-docs"]  # the changelog invalidates docs; unit carries


_CHANGELOG_BEFORE = "# Changelog\n\n## v0.1.0 (2026-01-01)\n\n- **a**: old entry\n"
_SECTION = "## v0.1.1 (2026-01-02)\n\n### Fix\n\n- **b**: new entry\n\n"
_PRECHECK = "just generated-evidence-check"


def _changelog_bumped(hive, monkeypatch, after: str) -> list[str]:
    """B on R where R holds a local green for every release key, the precheck configured, nothing
    accepted remotely; returns the recorded local runs."""
    _keys(hive)
    seed = _tree_files("0.1.0", **{"CHANGELOG.md": _CHANGELOG_BEFORE})
    _commit_files(hive, seed, "chore: seed release files")
    files = _tree_files("0.1.1", **{"CHANGELOG.md": after})
    bumped = _commit_files(hive, files, "bump: version 0.1.1", tag=TAG)
    parent = _git("rev-parse", f"{bumped}^", cwd=hive["repo"])
    for name in ("unit", "docs"):
        _record(hive, name, rev=parent)
    monkeypatch.setattr(selective_validation, "precheck_cmd", lambda *_a: _PRECHECK)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {})
    return _runs(monkeypatch)


def test_a_bump_that_only_adds_its_changelog_section_runs_no_key_and_no_precheck(
    hive, monkeypatch, capsys
):
    head, tail = _CHANGELOG_BEFORE.split("## v0.1.0", 1)
    ran = _changelog_bumped(hive, monkeypatch, head + _SECTION + "## v0.1.0" + tail)

    assert _prepare() == 0
    out = capsys.readouterr().out

    assert ran == []  # docs carries from R with unit; with nothing pending no precheck runs
    assert "✓ docs: carried from" in out and "✓ unit: carried from" in out
    assert "precheck" not in out


def test_a_bump_that_also_edits_an_older_changelog_entry_still_runs_docs(hive, monkeypatch, capsys):
    head, tail = _CHANGELOG_BEFORE.split("## v0.1.0", 1)
    edited = head + _SECTION + "## v0.1.0" + tail.replace("old entry", "old entry, reworded")
    ran = _changelog_bumped(hive, monkeypatch, edited)

    assert _prepare() == 0
    out = capsys.readouterr().out

    assert ran == [_PRECHECK, "just attest-docs"]  # the receipt does not justify docs
    assert "✓ unit: carried from" in out and "✓ docs: carried from" not in out


def test_a_local_red_refuses_the_release_before_anything_is_pushed(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit()})
    ran = _runs(monkeypatch, red=("docs",))

    assert _prepare() == release.RELEASE_PUSH_REFUSED
    err = capsys.readouterr().err

    assert ran == ["just attest-docs"]
    assert "without proof: docs" in err and "NOTHING WAS PUSHED" in err
    assert not _record_path(hive).exists()
    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN


def test_a_refused_release_push_ends_the_release_lane(hive, monkeypatch, capsys):
    """bh-7yqvzp: a refused release push is the release failing before the push -- the lane
    it held since the bump ends, so the frame's waiting dispatches go."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit()})
    _runs(monkeypatch, red=("docs",))
    ended: list = []
    monkeypatch.setattr(release, "lane_end", lambda sha, why: ended.append((sha, why)))

    assert _prepare() == release.RELEASE_PUSH_REFUSED
    assert ended == [(bumped, "the release push was refused (nothing was pushed)")]


def test_an_armed_release_push_keeps_the_release_lane_until_the_push(hive, monkeypatch):
    _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    monkeypatch.setattr(release, "lane_end", lambda sha, why: pytest.fail("ended before the push"))
    assert _prepare() == 0


def test_a_local_red_beats_a_remote_green(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _record(hive, "unit", rc=1, rev=bumped)  # a real local red at B
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    ran = _runs(monkeypatch, red=("unit",))

    assert _prepare() == release.RELEASE_PUSH_REFUSED
    assert ran == ["just attest-unit"]  # re-run locally, never taken from the remote green
    assert "without proof: unit" in capsys.readouterr().err


def test_an_attestation_that_expires_before_the_push_sends_the_hook_to_its_local_gate(
    hive, monkeypatch, capsys
):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    reuse_calls = _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    assert _prepare() == 0
    # The TTL runs out (or a pin leaves an allow-list) between `prepare` and the push: the
    # re-verification at use finds nothing for unit.
    _reuse(monkeypatch, {"docs": _Hit()})
    capsys.readouterr()

    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN
    err = capsys.readouterr().err
    assert "✗ unit: no local verdict, and no release-exact attestation" in err
    assert "the push gate runs locally" in err
    assert reuse_calls  # the first read did go through the release-exact source


# ---- the hook arms only for its own push ---------------------------------------------------


@pytest.mark.parametrize("which", ["other-tag", "other-sha", "no-record"])
def test_the_hook_needs_the_record_for_exactly_this_b_and_tag(hive, monkeypatch, capsys, which):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    assert _prepare() == 0
    if which == "no-record":
        _record_path(hive).unlink()
    sha, tag = (bumped, "v9.9.9") if which == "other-tag" else (bumped, TAG)
    if which == "other-sha":
        sha = _git("rev-parse", f"{bumped}^", cwd=hive["repo"])
    capsys.readouterr()

    assert _hook(sha, tag) == release.RELEASE_PUSH_NOT_TAKEN
    assert "the push gate runs locally" in capsys.readouterr().err


def test_a_tag_that_is_not_on_the_tip_is_not_step_2s_push(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    repo = hive["repo"]
    (repo / "later.txt").write_text("later\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-qm", "feat: later", cwd=repo)  # main moved past B

    assert _prepare() == release.RELEASE_PUSH_NOT_TAKEN
    assert "does not name the tip of main" in capsys.readouterr().out
    assert not _record_path(hive).exists()
    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN


def test_a_push_main_profile_wider_than_the_release_profile_keeps_the_local_gate(
    hive, monkeypatch, capsys
):
    _bumped(hive)
    hive["entry"]["work"]["gate"]["profiles"] = {"release": ["docs"], "push-main": "all"}
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    ran = _runs(monkeypatch)

    assert _prepare() == release.RELEASE_PUSH_NOT_TAKEN
    assert "selects keys the release profile does not (unit)" in capsys.readouterr().out
    assert ran == []


def test_the_validation_bypass_leaves_the_push_to_todays_hook(hive, monkeypatch):
    _bumped(hive)
    _step(monkeypatch, step2=True)
    monkeypatch.setattr(validation_bypass, "enabled", lambda *a: True)
    assert _prepare() == release.RELEASE_PUSH_NOT_TAKEN
    assert not _record_path(hive).exists()


class _FakeClock:
    """The injected time provider: ``monotonic`` advances only through ``sleep``."""

    def __init__(self, tick: float = 0.0):
        self.now = 1000.0
        self.tick = tick  # extra time each monotonic read costs: 0 fast, large slow
        self.slept: list = []

    def monotonic(self) -> float:
        self.now += self.tick
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class _RealClockUsed(BaseException):
    """Raised when the guarded (waiting) thread reaches the real clock."""


def _call_stack() -> str:
    """The guarded call's stack (minus the guard's own and pytest's frames), so a failure names
    the caller that reached the real clock -- repo code and the stdlib under it alike.  File,
    line and function only: no source text, so it reads no file (the data-read guard)."""
    frames = [
        f'  File "{frame.f_code.co_filename}", line {lineno}, in {frame.f_code.co_name}\n'
        for frame, lineno in traceback.walk_stack(sys._getframe(2))
        if not any(part in frame.f_code.co_filename for part in ("/_pytest/", "/pluggy/"))
    ]
    return "; reached through:\n" + "".join(reversed(frames))


def _guard_real_clock(monkeypatch, *, monotonic: bool = False) -> None:
    """Fail only when the CALLING thread (the waiter) reaches the real ``time.sleep`` (and
    optionally ``time.monotonic``). Other threads in the process delegate to the real
    functions captured before patching, so a neighbour in the same xdist worker (lock
    backoff etc.) cannot trip the guard."""
    owner = threading.get_ident()
    real_sleep, real_monotonic = time.sleep, time.monotonic

    def guarded_sleep(seconds):
        if threading.get_ident() == owner:
            raise _RealClockUsed(
                f"a real time.sleep({seconds}) is reachable from the wait{_call_stack()}"
            )
        return real_sleep(seconds)

    monkeypatch.setattr(release.time, "sleep", guarded_sleep)
    if monotonic:

        def guarded_monotonic():
            if threading.get_ident() == owner:
                raise _RealClockUsed(
                    f"a real time.monotonic() is reachable from the wait{_call_stack()}"
                )
            return real_monotonic()

        monkeypatch.setattr(release.time, "monotonic", guarded_monotonic)


@pytest.mark.parametrize("tick", [0.0, 0.5], ids=["fast-clock", "slow-clock"])
def test_prepare_waits_for_bs_running_remote_run(hive, monkeypatch, capsys, tick):
    """The wait reads B's run record and polls its liveness on the injected clock alone: the
    sleep sequence is deterministic, and no real ``time.sleep`` is reachable."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'{{"sha": "{bumped}", "pid": {os.getpid()}, "log": "b.log"}}\n')
    alive = iter([True, True, False])
    monkeypatch.setattr(release, "_still_running", lambda _marker: next(alive))

    _guard_real_clock(monkeypatch)
    clock = _FakeClock(tick)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0
    assert clock.slept == [7, 7]
    assert "waiting for B's release-exact run" in capsys.readouterr().out


def _late_reap(monkeypatch) -> None:
    """The GitHub runner's condition (bh-qe5hk5.8): each child's first non-blocking reap finds it
    not yet reaped, so a timed ``subprocess.run`` falls into the stdlib's real
    ``time.sleep(0.001)`` backoff."""
    real_try_wait = subprocess.Popen._try_wait

    def try_wait(self, wait_flags):
        if wait_flags == os.WNOHANG and not getattr(self, "_reaped_late", False):
            self._reaped_late = True
            return (0, 0)
        return real_try_wait(self, wait_flags)

    monkeypatch.setattr(subprocess.Popen, "_try_wait", try_wait)


def test_prepare_wait_path_reads_no_real_clock_when_children_reap_late(hive, monkeypatch, capsys):
    """Pin for bh-qe5hk5.8: with every child reaped late, the whole prepare path -- B's wait,
    the release-exact read and its catalog drift check (a real child) -- still never reaches a
    real ``time.sleep`` on the waiting thread."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'{{"sha": "{bumped}", "pid": {os.getpid()}, "log": "b.log"}}\n')
    alive = iter([True, False])
    monkeypatch.setattr(release, "_still_running", lambda _marker: next(alive))
    drift = []
    real_bounded = selective_validation._run_bounded
    monkeypatch.setattr(
        selective_validation,
        "_run_bounded",
        lambda argv, **kw: drift.append(argv) or real_bounded(argv, **kw),
    )
    _late_reap(monkeypatch)
    _guard_real_clock(monkeypatch)
    clock = _FakeClock()

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0, capsys.readouterr()
    assert drift, "the catalog drift check (a real child) ran on the waiting thread"
    assert clock.slept == [7]


def test_await_remote_run_deadline_is_on_the_injected_clock(hive, monkeypatch):
    """A run that never ends stops at the deadline on the fake clock: timeout/poll polls."""
    bumped = _bumped(hive)
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'{{"sha": "{bumped}", "pid": {os.getpid()}, "log": "b.log"}}\n')
    monkeypatch.setattr(release, "_still_running", lambda _marker: True)
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()

    release._await_remote_run(
        hive["repo"], bumped, 30, 10, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert clock.slept == [10, 10, 10]


def _remote_run_record(hive) -> str:
    bumped = _bumped(hive)
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f'{{"sha": "{bumped}", "pid": {os.getpid()}, "log": "b.log"}}\n')
    return bumped


def test_a_neighbour_thread_sleeping_for_real_does_not_trip_the_guard(hive, monkeypatch):
    """Another thread in the process may call the real ``time.sleep`` while the wait runs."""
    bumped = _remote_run_record(hive)
    monkeypatch.setattr(release, "_still_running", lambda _marker: True)
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()
    started, done, outcome = threading.Event(), threading.Event(), []

    def neighbour():
        started.set()
        try:
            time.sleep(0)  # the real sleep, through the guarded process-wide name
            outcome.append("ok")
        except BaseException as exc:  # noqa: BLE001 - the test reports what it saw
            outcome.append(repr(exc))
        finally:
            done.set()

    def injected_sleep(seconds):
        # Hold the waiter until the neighbour has made its real sleep call: no timing.
        clock.sleep(seconds)
        if not done.is_set():
            started.wait()
            done.wait()

    thread = threading.Thread(target=neighbour)
    thread.start()
    release._await_remote_run(
        hive["repo"], bumped, 30, 10, monotonic=clock.monotonic, sleep=injected_sleep
    )
    thread.join()

    assert outcome == ["ok"]
    assert clock.slept == [10, 10, 10]


@pytest.mark.parametrize("which", ["sleep", "monotonic"])
def test_the_guard_detects_the_wait_reaching_the_real_clock(hive, monkeypatch, which):
    """Mutation: a wait path that calls the real clock from the waiting thread is caught."""
    bumped = _remote_run_record(hive)
    monkeypatch.setattr(release, "_still_running", lambda _marker: True)
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()
    leak = {
        "sleep": lambda s: getattr(time, "sleep")(s),  # noqa: B009 - the guarded name, at call time
        "monotonic": lambda: getattr(time, "monotonic")(),  # noqa: B009
    }[which]
    kw = {"monotonic": clock.monotonic, "sleep": clock.sleep}
    kw["sleep" if which == "sleep" else "monotonic"] = leak

    with pytest.raises(_RealClockUsed, match=r"(?s)reached through:.*in _await_remote_run"):
        release._await_remote_run(hive["repo"], bumped, 30, 10, **kw)


# ---- the overlap (bh-nikdq5): local-only keys run while B's remote run is still going -------


def _remote_keys(monkeypatch, keys) -> None:
    """The routing backend's ``accepts`` (with ``accept_keys``), planted: B's ``release-exact``
    run may prove ``keys`` and nothing else; ``None`` is a step 2 config that reads no entry."""
    from beadhive.bootstrap import attested_validation

    monkeypatch.setattr(
        attested_validation,
        "release_push_keys",
        lambda _cfg, _entry, _names: None if keys is None else frozenset(keys),
    )


def _timeline(monkeypatch, *, polls: int, red: tuple[str, ...] = (), clock=None) -> list:
    """One ordered event list: every local key run, every liveness poll of B's remote run (a
    fake run, planted by :func:`_remote_run_record`, still going for ``polls`` polls) and every
    read of B's release profile.  A local
    key run costs 100 s on ``clock`` when given."""
    events: list = []

    def fake(entry, rev, cmd, cfg=None, reuse=False, **_kw):
        events.append(("run", cmd))
        if clock is not None:
            clock.now += 100
        code = 1 if any(cmd.endswith(name) for name in red) else 0
        validation_ledger.record(entry, rev, cmd, code)
        return code

    alive = iter([True] * polls + [False])

    def still_running(_marker):
        running = next(alive, False)
        events.append(("poll", running))
        return running

    real_read = release._release_push_read

    def read(*args):
        events.append(("read",))
        return real_read(*args)

    monkeypatch.setattr(worktree, "clean_checkout", fake)
    monkeypatch.setattr(release, "_still_running", still_running)
    monkeypatch.setattr(release, "_release_push_read", read)
    return events


def _ran(events) -> list[str]:
    return [event[1] for event in events if event[0] == "run"]


def test_local_only_keys_start_before_bs_remote_result_arrives(hive, monkeypatch, capsys):
    """docs is no release-push entry's: it runs first, while B's run is still going (the fake
    run answers ``running`` twice), and the remote read of unit comes only after the wait."""
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=2)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0, capsys.readouterr()
    assert events == [
        ("run", "just attest-docs"),  # before any poll, any wait and any read
        ("poll", True),
        ("poll", True),
        ("poll", False),
        ("read",),
    ]
    assert clock.slept == [7, 7]
    out = capsys.readouterr().out
    assert "running B's local-only release keys (docs) while B's release-exact run goes on" in out
    assert "no proof yet" not in out  # nothing ran after the wait
    assert "✓ docs: local current verdict" in out and "✓ unit: release-exact attestation" in out


def test_a_routed_key_without_remote_proof_still_runs_locally_after_the_wait(
    hive, monkeypatch, capsys
):
    """unit is routed but comes back unaccepted, red, advisory or expired (no re-verified hit):
    today's fallback runs it locally, after the read; docs, already run, is not run twice."""
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {})  # unit: unaccepted, red, advisory or expired remotely
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=1)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0, capsys.readouterr()
    assert events == [
        ("run", "just attest-docs"),
        ("poll", True),
        ("poll", False),
        ("read",),
        ("run", "just attest-unit"),
        ("read",),
    ]
    out = capsys.readouterr().out
    assert "no proof yet for unit: running B's release profile locally" in out
    assert "✓ unit: local current verdict" in out


def test_a_local_red_still_beats_a_remote_green_with_the_overlap(hive, monkeypatch, capsys):
    bumped = _remote_run_record(hive)
    _record(hive, "unit", rc=1, rev=bumped)  # a real local red at B
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})  # B's run proved unit green
    clock = _FakeClock()
    events = _timeline(monkeypatch, polls=1, red=("unit",))

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == release.RELEASE_PUSH_REFUSED
    assert _ran(events) == ["just attest-docs", "just attest-unit"]  # never the remote green
    assert "without proof: unit" in capsys.readouterr().err
    assert not _record_path(hive).exists()


def test_a_red_local_only_key_refuses_and_is_not_run_twice(hive, monkeypatch, capsys):
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=1, red=("docs",))

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == release.RELEASE_PUSH_REFUSED
    assert _ran(events) == ["just attest-docs"]
    err = capsys.readouterr().err
    assert "without proof: docs" in err and "NOTHING WAS PUSHED" in err
    assert not _record_path(hive).exists()


def test_the_wait_is_bounded_from_the_start_of_prepare(hive, monkeypatch, capsys):
    """The local-only run takes 100 s of the 150 s budget: B's never-ending run is waited on for
    the 50 s left, on the injected clock."""
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()
    _remote_run_record(hive)
    _timeline(monkeypatch, polls=10**6, clock=clock)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=150, poll=10, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0, capsys.readouterr()
    assert clock.slept == [10] * 5


def test_the_overlap_reads_no_real_clock_when_children_reap_late(hive, monkeypatch, capsys):
    """Pin for bh-48qlu1: with every child reaped late (the GitHub runner's Python 3.12 run),
    the local-only run before B's wait -- its git reads, real children -- still never reaches a
    real ``time.sleep`` or ``time.monotonic`` on the waiting thread."""
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})
    children = []
    real_bounded = selective_validation._run_bounded
    monkeypatch.setattr(
        selective_validation,
        "_run_bounded",
        lambda argv, **kw: children.append(argv[0]) or real_bounded(argv, **kw),
    )
    _late_reap(monkeypatch)
    _guard_real_clock(monkeypatch, monotonic=True)
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=2)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0, capsys.readouterr()
    assert "git" in children, "the local-only run's git reads (real children) ran"
    assert _ran(events) == ["just attest-docs"]
    assert clock.slept == [7, 7]


@pytest.mark.parametrize("keys", [None, {"unit", "docs"}], ids=["unreadable", "all-routed"])
def test_with_no_local_only_key_nothing_runs_before_the_wait(hive, monkeypatch, keys):
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, keys)
    _reuse(monkeypatch, {"unit": _Hit()})
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=1)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == 0
    assert events == [
        ("poll", True),
        ("poll", False),
        ("read",),
        ("run", "just attest-docs"),  # today's order: docs runs after the wait
        ("read",),
    ]


def test_a_drifted_catalog_runs_nothing_early(hive, monkeypatch, capsys):
    """Catalog drift: the local-only run would be the whole legacy command, so it waits and runs
    once, today's way, after the read."""
    _step(monkeypatch, step2=True)
    _remote_keys(monkeypatch, {"unit"})
    _reuse(monkeypatch, {"unit": _Hit()})
    monkeypatch.setattr(selective_validation, "catalog_drift", lambda *a, **k: "planted drift")
    clock = _FakeClock()
    _remote_run_record(hive)
    events = _timeline(monkeypatch, polls=0)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=1e9, poll=7, monotonic=clock.monotonic, sleep=clock.sleep
    )

    assert rc == release.RELEASE_PUSH_REFUSED
    assert _ran(events) == [GATE_CMD]  # once, after the read
    assert events.index(("read",)) < events.index(("run", GATE_CMD))
    assert "running B's local-only release keys" not in capsys.readouterr().out


# ---- step 2 off: today's (step 1's) push gate, byte for byte -------------------------------


def test_step_2_off_prepare_and_hook_are_silent_and_read_nothing(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=False)  # step 1 accepted, step 2's switch off

    def boom(*_a, **_k):
        pytest.fail("read past the config while step 2 is off")

    monkeypatch.setattr(selective_validation, "_attested_reuse", boom)
    monkeypatch.setattr(selective_validation, "attested_green", boom)
    monkeypatch.setattr(worktree, "clean_checkout", boom)

    assert _prepare() == release.RELEASE_PUSH_NOT_TAKEN
    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert not _record_path(hive).exists()


def test_step_2_off_with_the_real_config_is_off(hive, monkeypatch, capsys):
    """No planted predicate: the fixture's config names no trust entry at all."""
    bumped = _bumped(hive)
    assert _prepare() == release.RELEASE_PUSH_NOT_TAKEN
    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_step_2_off_the_bump_tree_gate_is_step_1s(hive, monkeypatch, capsys):
    """Step 1 accepted, step 2 off: B's local gate moves to the background as step 1 says."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=False)
    started: list = []
    _intercept(monkeypatch, started)

    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"]) == 0
    local, remote = started
    assert local[:6] == [sys.executable, "-m", "beadhive", "release", "attest", bumped]
    assert remote[:3] == ["python3", "remote.py", bumped]
    assert _marker(hive).exists()
    out = capsys.readouterr().out
    assert "paired with B's local gate (RX.7)" in out and "step 2" not in out


# ---- step 2 on at the bump: B's local gate does not run now ---------------------------------


def test_step_2_the_bump_tree_gate_fires_only_bs_remote_run(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    started: list = []
    _intercept(monkeypatch, started)

    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"]) == 0
    assert started == [["python3", "remote.py", bumped, "--no-local", "--hive", "mr"]]
    assert not _marker(hive).exists()  # no local gate, no marker
    record = release._read_json(release._remote_run_path(hive["repo"], bumped, ".json"))
    assert record["sha"] == bumped and record["pid"] == 999_999  # the planted child's pid
    out = capsys.readouterr().out
    assert "the proof the release push reads (RX.6)" in out
    assert "B's local gate does not run now" in out


def test_step_2_a_remote_run_that_cannot_start_falls_back_to_step_1(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    started: list = []
    real = subprocess.Popen

    def popen(argv, *args, **kwargs):
        if kwargs.get("start_new_session") and argv[0] == "python3":
            raise OSError("no such interpreter")
        if kwargs.get("start_new_session"):
            started.append(list(argv))
            return type("P", (), {"pid": 999_998, "terminate": lambda self: None})()
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)

    assert release.bump_tree_gate("mr", GATE_CMD, remote_argv=["python3", "remote.py"]) == 0
    assert [argv[:6] for argv in started] == [
        [sys.executable, "-m", "beadhive", "release", "attest", bumped]
    ]
    assert _marker(hive).exists()
    assert "B's gate is step 1's" in capsys.readouterr().out


def test_a_bump_whose_remote_run_does_not_start_ends_the_release_lane(hive, monkeypatch, capsys):
    """bh-7yqvzp: the lane is taken before B's run is fired; no run of B started, so it ends."""
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    real = subprocess.Popen
    taken: list = []
    ended: list = []

    def popen(argv, *args, **kwargs):
        if kwargs.get("start_new_session") and argv[0] == "python3":
            raise OSError("no such interpreter")
        if kwargs.get("start_new_session"):
            return type("P", (), {"pid": 999_998, "terminate": lambda self: None})()
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(release, "_lane_take", lambda main, sha, argv: taken.append(sha) or True)
    monkeypatch.setattr(release, "lane_end", lambda sha, why: ended.append((sha, why)))

    rc = release.bump_tree_gate(
        "mr", GATE_CMD, remote_argv=["python3", "remote.py"], lane_argv=["python3", "lane.py"]
    )

    assert rc == 0  # step 1's background gate took B's gate
    assert taken == [bumped]
    assert ended == [(bumped, "B's release-exact run did not start")]


def test_a_bump_that_fires_bs_run_keeps_the_release_lane(hive, monkeypatch):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    started: list = []
    _intercept(monkeypatch, started)
    taken: list = []
    monkeypatch.setattr(release, "_lane_take", lambda main, sha, argv: taken.append(argv) or True)
    monkeypatch.setattr(release, "lane_end", lambda sha, why: pytest.fail("the lane must stay"))

    rc = release.bump_tree_gate(
        "mr", GATE_CMD, remote_argv=["python3", "remote.py"], lane_argv=["python3", "lane.py"]
    )

    assert rc == 0 and taken == [["python3", "lane.py"]]
    assert started == [["python3", "remote.py", bumped, "--no-local", "--hive", "mr"]]


# ---- rollback (RX.10) -----------------------------------------------------------------------


def test_rollback_disabling_the_switch_restores_the_local_push_gate(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    assert _prepare() == 0 and _hook(bumped) == 0

    _step(monkeypatch, step2=False)  # the operator removes `release_push`, mid-release
    capsys.readouterr()

    assert _hook(bumped) == release.RELEASE_PUSH_NOT_TAKEN  # the hook runs its local gate
    aw = _run(hive, "await", bumped, "--gate", GATE_CMD, "--timeout", "0", "--poll", "0")
    assert aw.exit_code == 1  # await reads the local ledger only again


# ---- the script and the recipe --------------------------------------------------------------


@pytest.mark.reads_repo(paths=["scripts/release_push_gate.py"])
def test_the_script_hands_its_arguments_to_the_release_functions(monkeypatch):
    seen: list = []
    monkeypatch.setattr(release, "release_push_prepare", lambda *a, **k: seen.append((a, k)) or 4)
    monkeypatch.setattr(release, "release_push_hook", lambda *a, **k: seen.append((a, k)) or 0)
    script = _script("release_push_gate")
    assert script.main(["prepare", TAG, "--hive", "mr", "--timeout", "5", "--poll", "1"]) == 4
    assert seen[-1] == ((TAG, "mr", ""), {"timeout": 5.0, "poll": 1.0})
    assert script.main(["hook", "abc", TAG, "--gate", GATE_CMD]) == 0
    assert seen[-1] == (("abc", TAG, "", GATE_CMD), {})


def _release_recipe() -> str:
    text = (ROOT / "justfile").read_text(encoding="utf-8")
    return text.split('\nrelease tag="" remote="origin":\n', 1)[1].split("\n\n", 1)[0]


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_release_recipe_prepares_step_2_just_before_the_push():
    lines = [line.strip() for line in _release_recipe().splitlines()]
    prepare = next(i for i, line in enumerate(lines) if "release_push_gate.py prepare" in line)
    assert "./scripts/push-main.sh" in lines[prepare + 1]  # behind the release lane's trap
    assert lines[prepare - 1] == "@just _release-origin {{ remote }}"
    assert lines[prepare].endswith("|| [ $? -ne 5 ]")


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize(("code", "goes_on"), [(0, True), (4, True), (2, True), (5, False)])
def test_only_exit_5_stops_the_release(tmp_path, code, goes_on):
    """Exit 4 (step 2 off) and any failure of the tooling push through today's local hook; only a
    real refusal stops the release before the push."""
    line = next(
        line.strip().lstrip("@")
        for line in _release_recipe().splitlines()
        if "release_push_gate.py prepare" in line
    )
    line = re.sub(r"\{\{.*?\}\}", TAG, line)
    stub = tmp_path / "uv"
    stub.write_text(f"#!/bin/sh\nexit {code}\n")
    stub.chmod(0o755)
    res = subprocess.run(
        ["sh", "-c", line], cwd=tmp_path, env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, check=False
    )
    assert (res.returncode == 0) is goes_on


# ---- the pre-push hook script ---------------------------------------------------------------


def _stubs(tmp_path: Path, *, uv: int, bh: int = 1) -> Path:
    stubs = tmp_path / "stubs"
    stubs.mkdir(parents=True)
    for name, body in {
        "uv": f'echo "UV-ARGS $*" >&2\nexit {uv}',
        "bh": f'echo "BH-ARGS $*" >&2\nexit {bh}',
        "just": 'echo JUST-RAN "$@"\nexit 0',
    }.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    return stubs


def _repo(tmp_path: Path, *, armed: bool) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    if armed:
        record = repo / ".git" / "bh" / "release" / "release-push.json"
        record.parent.mkdir(parents=True)
        record.write_text("{}\n")
    return repo


def _push(tmp_path: Path, lines: str, *, armed: bool, uv: int = 0, bh: int = 1):
    stubs = _stubs(tmp_path, uv=uv, bh=bh)
    git = os.path.dirname(
        subprocess.run(
            ["sh", "-c", "command -v git"], capture_output=True, text=True, check=True
        ).stdout.strip()
    )
    return subprocess.run(
        [str(HOOK)],
        input=lines,
        text=True,
        capture_output=True,
        cwd=_repo(tmp_path, armed=armed),
        env={"PATH": f"{stubs}:{git}:/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1"},
        check=False,
    )


B = "b" * 40
MAIN = f"refs/heads/main {B} refs/heads/main {ZERO}\n"
TAGGED = MAIN + f"refs/tags/{TAG} {'c' * 40} refs/tags/{TAG} {ZERO}\n"


@pytest.mark.reads_repo(paths=["**"])  # it runs the checkout's hook script
def test_the_hook_asks_step_2_for_the_armed_release_push_and_skips_the_local_gate(tmp_path):
    res = _push(tmp_path, TAGGED, armed=True, uv=0)
    assert res.returncode == 0
    assert (
        f"UV-ARGS run --locked python scripts/release_push_gate.py hook {B} {TAG} "
        "--gate just check-all-native"
    ) in res.stderr
    assert "BH-ARGS" not in res.stderr and "JUST-RAN" not in res.stdout


@pytest.mark.reads_repo(paths=["**"])  # it runs the checkout's hook script
@pytest.mark.parametrize("uv", [1, 4, 127])
def test_the_hook_falls_through_to_todays_gate_when_step_2_does_not_take_it(tmp_path, uv):
    res = _push(tmp_path, TAGGED, armed=True, uv=uv)
    assert "release_push_gate.py hook" in res.stderr
    assert f"BH-ARGS hive hook push-main {B}" in res.stderr
    assert "JUST-RAN check-all-native" in res.stdout


@pytest.mark.reads_repo(paths=["**"])  # it runs the checkout's hook script
@pytest.mark.parametrize(
    ("lines", "armed"),
    [
        (MAIN, True),  # an ordinary `just push`: no tag
        (TAGGED, False),  # a tagged push `just release` did not arm (step 2 off)
        (TAGGED + f"refs/tags/v0.1.2 {'d' * 40} refs/tags/v0.1.2 {ZERO}\n", True),  # two tags
        (MAIN + f"refs/tags/{TAG} {ZERO} refs/tags/{TAG} {'c' * 40}\n", True),  # a tag deletion
    ],
    ids=["no-tag", "not-armed", "two-tags", "tag-deletion"],
)
def test_step_2_off_the_hook_is_byte_for_byte_todays(tmp_path, lines, armed):
    """Step 2 is never asked; the output equals the same push with no tag and no record."""
    res = _push(tmp_path / "a", lines, armed=armed, uv=0)
    today = _push(tmp_path / "b", MAIN, armed=False, uv=0)
    assert "release_push_gate.py" not in res.stderr
    assert (res.returncode, res.stdout, res.stderr) == (
        today.returncode,
        today.stdout,
        today.stderr,
    )
