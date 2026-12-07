"""The daemon's health gate, ready report and control-record refresh (bh-gb9kb7).

Host runtime ADR Decisions 5 and 13; docs/HOST-RUNTIME.md, "The health gate". The gate writes
nothing itself: every write is a ``bh-host-launch`` subprocess, stood in for here by an injected
runner that answers like the native subcommand and rewrites ``switch.json`` the way it would.
HQ is a mock (callables that return or raise the port's errors); there is no network. The wall
clock is injected and nothing sleeps for real. With ``BH_HOST_LAUNCH_BIN`` naming a freshly built
``bh``, the report and confirm also run through the real ``bh-host-launch``.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from beadhive import heartbeat_conformance as hc
from beadhive import host_runtime_alerts as alerts_mod
from beadhive import host_runtime_gate as gate
from beadhive import host_runtime_reader as reader
from beadhive.heartbeat_report import AdmissionRefused
from beadhive.hq_control_plane import HqPlaneUnavailable
from beadhive.hq_port import HqDeadline, HqNoCurrentBeat, HqRefused, HqUnavailable

NONCE = "0123456789abcdef0123456789abcdef"
STARTED = "2026-12-04T19:40:00Z"
T0 = gate.parse_timestamp(STARTED)
SEAL = {
    "format": 1,
    "version": "VERSION",
    "wire_release": "2.43.0",
    "measured_digest": "1" * 64,
    "artifact_sha256": "2" * 64,
    "target": "x86_64-unknown-linux-gnu",
    "artifact_verified": False,
    "extras": [],
    "catalog_row": None,
    "sealed_at": "2026-12-04T19:30:00Z",
}


def _record(**over: Any) -> dict[str, Any]:
    rec: dict[str, Any] = {
        "format": 1,
        "nonce": NONCE,
        "from": "1.0.0",
        "to": "2.0.0",
        "started_at": STARTED,
        "gate_s": 600,
        "attempt": {"n": 1, "ready": None},
        "failures": 0,
        "state": "pending",
        "reason": None,
    }
    rec.update(over)
    if rec["state"] == "held" and "held_since" not in rec:
        rec["held_since"] = "2026-12-04T19:50:00Z"
    return rec


def _home(tmp_path: Path, **over: Any) -> Path:
    """A release-pointer home: 1.0.0 and 2.0.0 sealed, a pending switch, `current` on 2.0.0."""
    home = tmp_path / "home"
    for version in ("1.0.0", "2.0.0"):
        release = home / "releases" / version
        (release / "bin").mkdir(parents=True)
        (release / "bin" / "bh").write_text(f"bh {version}")
        (release / ".bh-release").write_text(json.dumps({**SEAL, "version": version}))
    (home / "current").symlink_to("releases/2.0.0")
    (home / "launcher").mkdir()
    (home / "launcher" / "bh-host-launch").write_text("stand-in")
    (home / "switch.lock").write_text("")
    _write(home, _record(**over))
    return home


def _write(home: Path, rec: dict[str, Any]) -> None:
    (home / "switch.json").write_text(json.dumps(rec))


def _read(home: Path) -> dict[str, Any]:
    return json.loads((home / "switch.json").read_text())


class FakeLaunch:
    """``bh-host-launch`` as a subprocess runner: answers like the native subcommands
    (compare-and-set on --nonce/--state/--attempt) and rewrites switch.json as they would."""

    def __init__(self, home: Path, *, rollback_code: int = 0) -> None:
        self.home = home
        self.rollback_code = rollback_code
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["env"]["BH_HOME"] == str(self.home)
        assert kwargs["executable"] == str(self.home / "launcher" / "bh-host-launch")
        args = argv[1:]
        self.calls.append(args)
        code = self._answer(args)
        return subprocess.CompletedProcess(argv, code, "", "")

    @staticmethod
    def _opt(args: list[str], name: str) -> str | None:
        return args[args.index(name) + 1] if name in args else None

    def _answer(self, args: list[str]) -> int:
        rec = _read(self.home)
        sub = args[0]
        if self._opt(args, "--nonce") not in (None, rec["nonce"]):
            return 3
        if self._opt(args, "--state") not in (None, rec["state"]):
            return 3
        if sub == "ready":
            if rec["state"] not in ("pending", "held"):
                return 3
            if int(self._opt(args, "--attempt") or -1) != rec["attempt"]["n"]:
                return 3
            rec["attempt"]["ready"] = args[1]
        elif sub == "confirm":
            rec.update(state="confirmed", reason=None)
            rec.pop("held_since", None)
        elif sub == "hold":
            rec.update(state="held", reason="gate-timeout", held_since="2026-12-04T19:50:00Z")
        elif sub == "rollback":
            if self.rollback_code == 4:
                rec.update(
                    state="held", reason="rollback-refused", held_since="2026-12-04T19:50:00Z"
                )
                _write(self.home, rec)
                return 4
            rec.update(state="rolled-back", reason=self._opt(args, "--reason"))
            rec.pop("held_since", None)
            (self.home / "current").unlink()
            (self.home / "current").symlink_to("releases/1.0.0")
        _write(self.home, rec)
        return 0

    def subcommands(self) -> list[str]:
        return [c[0] for c in self.calls]


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def _conformance(home: Path, release: str, measured_at: float, **checks: str) -> None:
    statuses = {name: "pass" for name in hc.CACHED_CHECK_IDS}
    statuses.update({k.replace("_", "-"): v for k, v in checks.items()})
    hc.write(
        hc.CachedConformance(
            measured_at=measured_at,
            duration_seconds=1.0,
            checks=tuple((name, statuses[name]) for name in hc.CACHED_CHECK_IDS),
            release=release,
        ),
        home / hc.CACHE_RELATIVE_PATH,
    )


def _runner(
    home: Path,
    launch: FakeLaunch,
    *,
    ready: bool = True,
    load_inconclusive: bool = False,
    beat: Any = None,
    clock: Clock | None = None,
    attempt: tuple[str, int] | None = (NONCE, 1),
) -> tuple[gate.GateRunner, list[str]]:
    exits: list[str] = []
    context = gate.SwitchContext(home, reader.classify(home).record)
    runner = gate.GateRunner(
        context,
        launch=gate.Launch(home, runner=launch),
        is_ready=lambda: ready,
        load_inconclusive=lambda: load_inconclusive,
        beat=beat,
        request_exit=lambda: exits.append("exit"),
        wall=clock or Clock(T0 + 60),
        attempt=attempt,
    )
    return runner, exits


# ---------------------------------------------------------------- the decision, pure


def _rec(**over: Any) -> reader.SwitchRecord:
    return reader.parse_record(json.dumps(_record(**over)))


P = gate.Finding(gate.PASS, "ok")
N = gate.Finding(gate.INCONCLUSIVE, "waiting")
F = gate.Finding(gate.FAIL, "refused")


@pytest.mark.parametrize(
    ("state", "ready", "conformance", "beat", "elapsed", "action", "reason"),
    [
        ("pending", P, P, None, 10, "confirm", None),
        ("pending", P, P, P, 10, "confirm", None),
        ("pending", P, P, F, 10, "rollback", gate.REASON_HQ_REFUSED),
        ("pending", N, P, F, 10, "rollback", gate.REASON_HQ_REFUSED),
        ("pending", P, F, P, 10, "rollback", gate.REASON_CONFORMANCE_REGRESSION),
        ("pending", P, P, N, 10, "wait", None),
        ("pending", N, P, None, 10, "wait", None),
        ("pending", P, N, None, 599, "wait", None),
        ("pending", P, N, None, 600, "hold", "gate-timeout"),
        ("pending", N, N, N, 10_000, "hold", "gate-timeout"),
        # Held at gate_s: the gate completes either way, and never re-holds.
        ("held", P, P, None, 10_000, "confirm", None),
        ("held", P, F, None, 10_000, "rollback", gate.REASON_CONFORMANCE_REGRESSION),
        ("held", N, N, None, 10_000, "wait", None),
    ],
)
def test_decide(state, ready, conformance, beat, elapsed, action, reason) -> None:
    rec = _rec(state=state, reason="gate-timeout" if state == "held" else None)
    got = gate.decide(rec, now=T0 + elapsed, ready=ready, conformance=conformance, beat=beat)
    assert (got.action, got.reason) == (action, reason)


def test_rollback_refused_is_terminal_for_the_gate() -> None:
    rec = _rec(state="held", reason="rollback-refused")
    for evidence in (P, F, N):
        got = gate.decide(rec, now=T0 + 10_000, ready=P, conformance=evidence, beat=evidence)
        assert got.action == "none"


def _cached(release: str, at: float, **checks: str) -> hc.CachedConformance:
    statuses = {name: "pass" for name in hc.CACHED_CHECK_IDS}
    statuses.update({k.replace("_", "-"): v for k, v in checks.items()})
    return hc.CachedConformance(
        at, 1.0, tuple((n, statuses[n]) for n in hc.CACHED_CHECK_IDS), release
    )


def test_conformance_is_judged_against_froms_last_run() -> None:
    rec = _rec()
    after = T0 + 30
    finding = gate.conformance_finding
    # No run of `to` yet (none at all, from's, or one from before the switch).
    assert finding(rec, baseline=None, latest=None).status == gate.INCONCLUSIVE
    assert finding(rec, baseline=None, latest=_cached("1.0.0", after)).status == gate.INCONCLUSIVE
    assert finding(rec, baseline=None, latest=_cached("2.0.0", T0 - 1)).status == gate.INCONCLUSIVE
    # A clean run of `to` passes, with or without a baseline.
    assert finding(rec, baseline=None, latest=_cached("2.0.0", after)).status == gate.PASS
    clean_from = _cached("1.0.0", T0 - 100)
    failing_from = _cached("1.0.0", T0 - 100, hives_ready="fail")
    regressed = _cached("2.0.0", after, hives_ready="fail")
    # A check that passed on `from` and fails on `to` is a regression.
    assert finding(rec, baseline=clean_from, latest=regressed).status == gate.FAIL
    # One that already failed on `from` does not count against `to`.
    assert finding(rec, baseline=failing_from, latest=regressed).status == gate.PASS
    # A failing check and nothing to compare it with: never blamed.
    assert finding(rec, baseline=None, latest=regressed).status == gate.INCONCLUSIVE
    # PEP 440 equality: `2.0` is the release `2.0.0`.
    assert finding(rec, baseline=None, latest=_cached("2.0", after)).status == gate.PASS


@pytest.mark.parametrize(
    ("outcome", "status"),
    [
        (None, gate.PASS),
        (AdmissionRefused("outside_release_policy", "outside"), gate.FAIL),
        (HqRefused("release_refused"), gate.FAIL),
        (HqNoCurrentBeat(), gate.INCONCLUSIVE),
        (HqUnavailable("down"), gate.INCONCLUSIVE),
        (HqPlaneUnavailable("503 from hq-service"), gate.INCONCLUSIVE),
        (HqDeadline("deadline"), gate.INCONCLUSIVE),
        (OSError("connection refused"), gate.INCONCLUSIVE),
        (TimeoutError(), gate.INCONCLUSIVE),
    ],
)
def test_only_an_explicit_refusal_of_the_beat_fails(outcome, status) -> None:
    assert gate.beat_finding(outcome).status == status


def test_one_accepted_beat_is_enough() -> None:
    answers: list[BaseException | None] = [HqUnavailable("down"), None, HqRefused("late")]

    def send() -> None:
        answer = answers.pop(0)
        if answer is not None:
            raise answer

    beat = gate.BeatEvidence(send)
    assert beat().status == gate.INCONCLUSIVE
    assert beat().status == gate.PASS
    assert beat().status == gate.PASS  # not asked again once accepted
    assert answers  # the late refusal was never sent


def test_a_frame_has_no_in_daemon_beat_yet_so_it_holds() -> None:
    assert gate.no_in_daemon_beat().status == gate.INCONCLUSIVE


def test_refresh_period_is_always_shorter_than_ready_timeout() -> None:
    for ready_timeout in (1, 2, 4, 10, 60, 120, 600, 3600):
        period = gate.refresh_period(ready_timeout)
        assert 0 < period < ready_timeout
        assert period <= gate.REFRESH_MAX_S


def test_load_failures_are_not_schema_refusals() -> None:
    from beadhive.config import ConfigError
    from beadhive.hq_sql_config import SqlConfigDocumentInvalid, SqlConfigError

    assert gate.is_load_failure(HqPlaneUnavailable("down"))
    assert gate.is_load_failure(HqUnavailable("down"))
    assert gate.is_load_failure(SqlConfigError("unreachable"))
    assert gate.is_load_failure(OSError("io"))
    assert not gate.is_load_failure(ConfigError("unknown key"))
    assert not gate.is_load_failure(SqlConfigDocumentInvalid("bad document"))
    assert not gate.is_load_failure(RuntimeError("bug"))


# ---------------------------------------------------------------- the gate in the daemon


def test_pass_reports_ready_and_confirms_with_compare_and_set(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "2.0.0", T0 + 30)
    launch = FakeLaunch(home)
    runner, exits = _runner(home, launch)

    decision = runner.tick()

    assert decision.action == "confirm"
    assert launch.calls[0] == ["ready", "ready", "--nonce", NONCE, "--attempt", "1"]
    assert launch.calls[1] == ["confirm", "--nonce", NONCE, "--state", "pending"]
    assert _read(home)["state"] == "confirmed"
    assert runner.done and not exits
    # The switch is settled: the next look stops without writing anything.
    runner.tick()
    assert launch.subcommands() == ["ready", "confirm"]


def test_an_explicit_hq_refusal_rolls_back_and_the_daemon_exits(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "2.0.0", T0 + 30)

    def refused() -> None:  # mock HQ: the beat carrying 2.0.0 is refused
        raise AdmissionRefused("outside_release_policy", "2.0.0 is not admitted")

    launch = FakeLaunch(home)
    runner, exits = _runner(home, launch, beat=gate.BeatEvidence(refused))

    decision = runner.tick()

    assert (decision.action, decision.reason) == ("rollback", "hq-refused")
    assert launch.calls[-1] == [
        "rollback",
        "--reason",
        "hq-refused",
        "--nonce",
        NONCE,
        "--state",
        "pending",
    ]
    assert _read(home)["state"] == "rolled-back"
    assert os.readlink(home / "current") == "releases/1.0.0"
    assert exits == ["exit"] and runner.done


def test_a_conformance_regression_rolls_back(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "1.0.0", T0 - 100)  # from's last run, seen at daemon start
    launch = FakeLaunch(home)
    runner, exits = _runner(home, launch)
    _conformance(home, "2.0.0", T0 + 30, hives_ready="fail")

    assert runner.tick().reason == gate.REASON_CONFORMANCE_REGRESSION
    assert _read(home)["reason"] == "conformance-regression"
    assert exits == ["exit"]


def test_inconclusive_holds_at_gate_s_and_a_later_pass_confirms(tmp_path: Path) -> None:
    home = _home(tmp_path)
    launch = FakeLaunch(home)
    clock = Clock(T0 + 60)
    runner, exits = _runner(home, launch, clock=clock)

    # No conformance run of 2.0.0 yet: inconclusive, nothing written but the ready report.
    assert runner.tick().action == "wait"
    clock.now = T0 + 599
    assert runner.tick().action == "wait"
    assert launch.subcommands() == ["ready"]
    clock.now = T0 + 600
    assert runner.tick().action == "hold"
    assert launch.calls[-1] == [
        "hold",
        "--reason",
        "gate-timeout",
        "--nonce",
        NONCE,
        "--state",
        "pending",
    ]
    assert _read(home)["state"] == "held"
    # Still inconclusive while held: nothing more is written.
    clock.now = T0 + 5_000
    assert runner.tick().action == "wait"
    assert launch.subcommands() == ["ready", "hold"]
    # The evidence arrives: the gate completes from `held`.
    _conformance(home, "2.0.0", T0 + 4_000)
    assert runner.tick().action == "confirm"
    assert launch.calls[-1] == ["confirm", "--nonce", NONCE, "--state", "held"]
    assert _read(home)["state"] == "confirmed"
    assert not exits
    assert "rollback" not in launch.subcommands()


def test_an_hq_outage_longer_than_30s_holds_and_never_rolls_back(tmp_path: Path) -> None:
    """Mock HQ goes down mid-gate for longer than the 30 s config snapshot, past gate_s."""
    home = _home(tmp_path)
    _conformance(home, "2.0.0", T0 + 30)
    clock = Clock(T0 + 10)
    hq = {"up": False}

    def send() -> None:  # one beat through the mock HQ
        if not hq["up"]:
            raise HqPlaneUnavailable("hq-service unreachable (503)")

    launch = FakeLaunch(home)
    runner, exits = _runner(home, launch, beat=gate.BeatEvidence(send), clock=clock)
    down_since = clock.now
    for step in range(0, 600, 5):  # every look of the gate across the outage
        clock.now = down_since + step
        decision = runner.tick()
        assert decision.action in ("wait", "hold")
    assert clock.now - down_since > 30
    assert _read(home)["state"] == "held"
    assert _read(home)["reason"] == "gate-timeout"
    assert "rollback" not in launch.subcommands() and not exits
    # HQ is back; one accepted beat completes the gate.
    hq["up"] = True
    clock.now += 5
    assert runner.tick().action == "confirm"
    assert _read(home)["state"] == "confirmed"


def test_load_inconclusive_is_reported_held_at_gate_s_and_never_rolled_back(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    _conformance(home, "2.0.0", T0 + 30)
    launch = FakeLaunch(home)
    clock = Clock(T0 + 10)
    runner, exits = _runner(home, launch, ready=False, load_inconclusive=True, clock=clock)

    assert runner.tick().action == "wait"
    assert launch.calls[0] == ["ready", "load-inconclusive", "--nonce", NONCE, "--attempt", "1"]
    assert _read(home)["attempt"]["ready"] == "load-inconclusive"
    runner.tick()
    assert launch.subcommands().count("ready") == 1  # once per value
    clock.now = T0 + 600
    assert runner.tick().action == "hold"
    assert "rollback" not in launch.subcommands() and not exits


def test_a_refused_rollback_leaves_it_to_the_operator(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "1.0.0", T0 - 100)
    launch = FakeLaunch(home, rollback_code=4)
    runner, exits = _runner(home, launch)
    _conformance(home, "2.0.0", T0 + 30, hives_ready="fail")

    assert runner.tick().action == "rollback"
    assert _read(home)["reason"] == "rollback-refused"
    assert not exits and not runner.done
    calls = len(launch.calls)
    assert runner.tick().action == "none"  # terminal: nothing decided, nothing written
    assert len(launch.calls) == calls


def test_a_transient_rollback_failure_is_retried_at_the_next_look(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "1.0.0", T0 - 100)
    launch = FakeLaunch(home)
    runner, exits = _runner(home, launch)
    _conformance(home, "2.0.0", T0 + 30, hives_ready="fail")
    real = launch._answer
    answers = [74]  # a file error once, then the real subcommand
    launch._answer = lambda args: (  # type: ignore[method-assign]
        answers.pop(0) if args[0] == "rollback" and answers else real(args)
    )
    assert runner.tick().action == "rollback"
    assert not runner.rollback_blocked and not exits
    assert runner.tick().action == "rollback"
    assert _read(home)["state"] == "rolled-back"
    assert exits == ["exit"]


def test_a_rollback_refused_outright_is_not_retried_and_holds_at_gate_s(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "1.0.0", T0 - 100)
    launch = FakeLaunch(home)
    clock = Clock(T0 + 60)
    runner, exits = _runner(home, launch, clock=clock)
    _conformance(home, "2.0.0", T0 + 30, hives_ready="fail")
    real = launch._answer
    launch._answer = lambda args: 1 if args[0] == "rollback" else real(args)  # type: ignore[method-assign]

    assert runner.tick().action == "rollback"
    assert runner.tick().action == "wait"  # not retried every look
    clock.now = T0 + 600
    assert runner.tick().action == "hold"
    assert launch.subcommands() == ["ready", "rollback", "hold"]
    assert not exits


def test_an_orphan_of_an_earlier_attempt_never_reports_for_the_new_one(tmp_path: Path) -> None:
    home = _home(tmp_path)
    launch = FakeLaunch(home)
    # This daemon was started for attempt 1; its launcher was killed and a new launcher
    # opened attempt 2 with a new child. The orphan must not report for attempt 2, or it
    # would hide the new child's ready timeout.
    runner, _exits = _runner(home, launch, attempt=(NONCE, 1))
    rec = _read(home)
    rec["attempt"]["n"] = 2
    _write(home, rec)
    runner.tick()
    runner.report_now()
    assert "ready" not in launch.subcommands()
    assert _read(home)["attempt"]["ready"] is None
    # The new child (attempt 2) reports for itself.
    child, _ = _runner(home, launch, attempt=(NONCE, 2))
    child.report_now()
    assert launch.calls[-1] == ["ready", "ready", "--nonce", NONCE, "--attempt", "2"]
    # A daemon of another switch, or one the launcher did not start, reports nothing.
    _write(home, _record())
    for other in ((("f" * 32), 1), None):
        before = len(launch.calls)
        stranger, _ = _runner(home, launch, attempt=other)
        stranger.report_now()
        assert len(launch.calls) == before


def test_launched_attempt_comes_from_the_launchers_environment() -> None:
    env = {gate.ATTEMPT_NONCE_ENV: NONCE, gate.ATTEMPT_ENV: "3"}
    assert gate.launched_attempt(env) == (NONCE, 3)
    assert gate.launched_attempt({}) is None
    assert gate.launched_attempt({gate.ATTEMPT_NONCE_ENV: NONCE}) is None
    assert gate.launched_attempt({gate.ATTEMPT_NONCE_ENV: NONCE, gate.ATTEMPT_ENV: "x"}) is None


def test_ready_is_reported_the_moment_it_is_published(tmp_path: Path) -> None:
    from beadhive import host_daemon

    home = _home(tmp_path)
    launch = FakeLaunch(home)
    runtime = host_daemon.DaemonRuntime()
    context = gate.SwitchContext(home, reader.classify(home).record)
    runner = gate.GateRunner(
        context,
        launch=gate.Launch(home, runner=launch),
        is_ready=lambda: runtime.ready,
        attempt=(NONCE, 1),
    )
    runtime.add_ready_listener(runner.on_ready)  # no event loop here: it reports inline
    assert launch.calls == []
    runtime.mark_ready()
    assert launch.calls == [["ready", "ready", "--nonce", NONCE, "--attempt", "1"]]
    # The gate's next look does not report it again.
    runner.tick()
    assert launch.subcommands().count("ready") == 1


def test_a_failing_call_is_warned_about_once_not_every_look(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    home = _home(tmp_path)
    clock = Clock(1000.0)

    def failing(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 74, "", "switch.json.new: No space left")

    launch = gate.Launch(home, runner=failing, monotonic=clock)
    rec = reader.classify(home).record
    caplog.set_level("DEBUG", logger=gate.log.name)

    def warnings() -> int:
        return sum(1 for r in caplog.records if r.levelname == "WARNING")

    for _ in range(10):
        launch.confirm(rec)
    assert warnings() == 1
    clock.now += gate.WARN_EVERY_S
    launch.confirm(rec)
    assert warnings() == 2


def test_a_stale_report_or_a_moved_switch_writes_nothing(tmp_path: Path) -> None:
    home = _home(tmp_path)
    launch = FakeLaunch(home)
    runner, _exits = _runner(home, launch)
    runner.tick()
    assert launch.calls[0][-1] == "1"
    # Another switch replaced this one: the gate stops and writes nothing.
    _write(home, _record(nonce="f" * 32))
    calls = len(launch.calls)
    assert runner.tick().action == "none"
    assert runner.done and len(launch.calls) == calls


def test_a_manual_switch_without_an_attempt_reports_nothing(tmp_path: Path) -> None:
    home = _home(tmp_path, attempt={"n": 0, "ready": None})
    _conformance(home, "2.0.0", T0 + 30)
    launch = FakeLaunch(home)
    runner, _exits = _runner(home, launch)
    assert runner.tick().action == "confirm"
    assert launch.subcommands() == ["confirm"]


def test_a_conflicting_confirm_is_re_read_not_retried_blind(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _conformance(home, "2.0.0", T0 + 30)
    launch = FakeLaunch(home)
    runner, _exits = _runner(home, launch)

    real = launch._answer

    def rolled_back_first(args: list[str]) -> int:
        if args[0] == "confirm":
            # The launcher's rollback won the race: the record is rolled-back now.
            rec = _read(home)
            rec.update(state="rolled-back", reason="crash-loop")
            _write(home, rec)
            (home / "current").unlink()
            (home / "current").symlink_to("releases/1.0.0")
            return 3
        return real(args)

    launch._answer = rolled_back_first  # type: ignore[method-assign]
    assert runner.tick().action == "confirm"
    assert not runner.done
    assert runner.tick().action == "none"
    assert runner.done
    assert launch.subcommands() == ["ready", "confirm"]


def test_detect_only_judges_the_switch_this_release_runs(tmp_path: Path) -> None:
    home = _home(tmp_path)
    to_env = home / "releases" / "2.0.0"
    from_env = home / "releases" / "1.0.0"
    found = gate.detect(home, prefix=to_env)
    assert found is not None and found.record.nonce == NONCE
    assert gate.detect(home, prefix=from_env) is None
    _write(home, _record(state="confirmed"))
    (home / "previous").symlink_to("releases/1.0.0")
    assert gate.detect(home, prefix=to_env) is None
    assert gate.detect(tmp_path / "no-home", prefix=to_env) is None


def test_the_gate_loop_runs_until_done_without_real_sleeps(tmp_path: Path) -> None:
    home = _home(tmp_path)
    launch = FakeLaunch(home)
    slept: list[float] = []
    context = gate.SwitchContext(home, reader.classify(home).record)

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            _conformance(home, "2.0.0", T0 + 30)  # evidence arrives on the third look

    runner = gate.GateRunner(
        context,
        launch=gate.Launch(home, runner=launch),
        is_ready=lambda: True,
        wall=Clock(T0 + 60),
        sleep=sleep,
    )
    asyncio.run(runner.run())
    assert slept == [gate.GATE_POLL_S, gate.GATE_POLL_S]
    assert _read(home)["state"] == "confirmed"


def test_periodic_component_steps_on_its_period() -> None:
    steps: list[int] = []
    periods: list[float] = []
    release = asyncio.Event()

    async def sleep(seconds: float) -> None:
        periods.append(seconds)
        if len(periods) >= 3:
            release.set()
            await asyncio.Event().wait()  # parked until the component is cancelled

    component = gate.periodic_component(
        "refresh", lambda: steps.append(1), lambda: gate.refresh_period(120), sleep
    )

    async def main() -> None:
        async with component.lifespan(None):
            await release.wait()

    asyncio.run(main())
    assert len(steps) == 3
    assert periods == [30.0, 30.0, 30.0]


# ---------------------------------------------------------------- the real bh-host-launch


def _live_binary() -> Path | None:
    candidate = os.environ.get("BH_HOST_LAUNCH_BIN")
    return Path(candidate) if candidate and os.access(candidate, os.X_OK) else None


def test_the_gate_writes_through_the_real_bh_host_launch(tmp_path: Path) -> None:
    binary = _live_binary()
    if binary is None:
        pytest.skip("no built bh (set BH_HOST_LAUNCH_BIN to a freshly built bh)")
    home = _home(tmp_path)
    (home / "launcher" / "bh-host-launch").unlink()
    (home / "launcher" / "bh-host-launch").symlink_to(binary)
    _conformance(home, "2.0.0", T0 + 30)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        env = {**kwargs.pop("env"), "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path)}
        return subprocess.run(argv, env=env, **kwargs)  # noqa: PLW1510 - check passed in kwargs

    runner, exits = _runner(home, run)  # type: ignore[arg-type]
    # The launcher's attempt 1 (the fixture record), passed in the environment.
    assert runner.tick().action == "confirm"
    rec = _read(home)
    assert rec["state"] == "confirmed"
    assert rec["attempt"]["ready"] == "ready"
    assert os.readlink(home / "previous") == "releases/1.0.0"
    assert not exits


# ---------------------------------------------------------------- held past held_max (bh-7r6859.4)

HELD_SINCE = "2026-12-04T19:50:00Z"
H0 = gate.parse_timestamp(HELD_SINCE)


def _alerting(
    home: Path, launch: FakeLaunch, clock: Clock, *, held_max: int = 3600, ready: bool = False
) -> tuple[gate.GateRunner, alerts_mod.RuntimeAlerts]:
    alerts = alerts_mod.RuntimeAlerts()
    runner = gate.GateRunner(
        gate.SwitchContext(home, reader.classify(home).record),
        launch=gate.Launch(home, runner=launch),
        is_ready=lambda: ready,
        wall=clock,
        attempt=(NONCE, 1),
        alerts=alerts,
        held_max=lambda: held_max,
    )
    return runner, alerts


@pytest.mark.parametrize("reason", ["gate-timeout", "rollback-refused"])
def test_held_past_held_max_raises_one_alert_per_episode_and_changes_nothing(
    tmp_path: Path, reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    home = _home(tmp_path, state="held", reason=reason, held_since=HELD_SINCE)
    launch = FakeLaunch(home)
    clock = Clock(H0 + 3600)
    runner, alerts = _alerting(home, launch, clock)
    before = (home / "switch.json").read_bytes()
    runner.tick()  # held exactly held_max: not more than it yet
    assert alerts.active() == () and alerts.raised == []
    with caplog.at_level("ERROR", logger="beadhive.host_runtime_alerts"):
        for step in range(5):  # every further look sees the same episode
            clock.now = H0 + 3601 + step * gate.GATE_POLL_S
            runner.tick()
    (alert,) = alerts.active()
    assert alert.code == alerts_mod.HELD_MAX and alert.severity == "error"
    assert alert.since == HELD_SINCE and reason in alert.message
    assert len(alerts.raised) == 1
    assert [r.message for r in caplog.records].count(
        f"runtime alert held-max: {alert.message}"
    ) == 1
    # The alert never changes the switch: no write, no bh-host-launch call but the ready report.
    assert (home / "switch.json").read_bytes() == before
    assert set(launch.subcommands()) <= {"ready"}


def test_under_held_max_there_is_no_alert(tmp_path: Path) -> None:
    home = _home(tmp_path, state="held", reason="gate-timeout", held_since=HELD_SINCE)
    runner, alerts = _alerting(home, FakeLaunch(home), Clock(H0 + 99), held_max=100)
    runner.tick()
    assert alerts.active() == () and alerts.raised == []


def test_held_since_carried_into_rollback_refused_is_the_same_episode(tmp_path: Path) -> None:
    home = _home(tmp_path, state="held", reason="gate-timeout", held_since=HELD_SINCE)
    clock = Clock(H0 + 200)
    runner, alerts = _alerting(home, FakeLaunch(home), clock, held_max=100)
    runner.tick()
    assert len(alerts.raised) == 1
    # The launcher's rollback was refused: rollback-refused keeps the original held_since.
    _write(home, _record(state="held", reason="rollback-refused", held_since=HELD_SINCE))
    clock.now = H0 + 300
    runner.tick()
    (alert,) = alerts.active()
    assert alert.since == HELD_SINCE and "rollback-refused" in alert.message
    assert len(alerts.raised) == 1  # updated, not raised again


@pytest.mark.parametrize("ending", ["confirm", "rollback", "new switch"])
def test_confirm_rollback_or_a_new_switch_clears_it(tmp_path: Path, ending: str) -> None:
    home = _home(tmp_path, state="held", reason="gate-timeout", held_since=HELD_SINCE)
    clock = Clock(H0 + 200)
    runner, alerts = _alerting(home, FakeLaunch(home), clock, held_max=100)
    runner.tick()
    assert [a.code for a in alerts.active()] == [alerts_mod.HELD_MAX]
    if ending == "confirm":
        _write(home, _record(state="confirmed"))
    elif ending == "rollback":
        _write(home, _record(state="rolled-back", reason="operator-rollback"))
    else:
        _write(home, _record(nonce="f" * 32, attempt={"n": 0, "ready": None}))
    runner.tick()
    assert alerts.active() == () and runner.done


def test_the_gates_own_confirm_clears_it(tmp_path: Path) -> None:
    home = _home(tmp_path, state="held", reason="gate-timeout", held_since=HELD_SINCE)
    clock = Clock(H0 + 200)
    runner, alerts = _alerting(home, FakeLaunch(home), clock, held_max=100, ready=True)
    runner.tick()  # no conformance run of `to` yet: still held, alerted
    assert [a.code for a in alerts.active()] == [alerts_mod.HELD_MAX]
    _conformance(home, "2.0.0", T0 + 30)
    runner.tick()  # evidence passes: confirmed through bh-host-launch
    assert _read(home)["state"] == "confirmed"
    assert alerts.active() == () and len(alerts.raised) == 1


def test_a_new_held_episode_raises_again(tmp_path: Path) -> None:
    alerts = alerts_mod.RuntimeAlerts()
    first = _rec(state="held", reason="gate-timeout", held_since=HELD_SINCE)
    second = _rec(nonce="f" * 32, state="held", reason="gate-timeout", held_since=HELD_SINCE)
    for rec in (first, first, second):
        alert = alerts_mod.held_max_alert(rec, now=H0 + 200, held_max=100)
        assert alert is not None
        alerts.raise_alert(alert)
    assert len(alerts.raised) == 2


def test_take_launched_attempt_reads_once_and_removes_both_variables() -> None:
    env = {gate.ATTEMPT_NONCE_ENV: NONCE, gate.ATTEMPT_ENV: "3", "OTHER": "x"}
    assert gate.take_launched_attempt(env) == (NONCE, 3)
    assert env == {"OTHER": "x"}  # no subprocess inherits the attempt
    assert gate.take_launched_attempt(env) is None


def test_on_ready_keeps_a_reference_to_its_report_task(tmp_path: Path) -> None:
    home = _home(tmp_path)
    launch = FakeLaunch(home)
    runner, _ = _runner(home, launch)

    async def main() -> None:
        runner.on_ready()
        (task,) = runner._report_tasks
        await task
        assert runner._report_tasks == set()

    asyncio.run(main())
    assert launch.subcommands() == ["ready"]
