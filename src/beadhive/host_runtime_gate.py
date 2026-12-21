"""The host daemon's side of the health gate (bh-gb9kb7; host runtime ADR Decisions 5 and 13).

While a switch is unconfirmed (``pending`` or ``held``) and this daemon runs the switch's ``to``
release, the daemon judges the new release and acts on the verdict. It **writes nothing itself**
under ``$BH_HOME``: every change goes through a ``bh-host-launch`` subcommand (Rust ADR A13), run
as a subprocess by :class:`Launch`:

* ``ready <ready|load-inconclusive> --nonce N --attempt n``: what this attempt reached, so the
  launcher does not count a ready timeout (``load-inconclusive`` is exempt from it);
* ``confirm --nonce N --state S``: the gate passed (``confirmed``, ``previous`` moved, the launcher
  promoted under the seal's rule);
* ``rollback --reason R --nonce N --state S``: the gate failed; ``from``'s ``bh config validate``
  runs first inside the subcommand, and a refusal leaves the switch ``held``,
  ``rollback-refused`` (exit 4);
* ``hold --nonce N --state pending``: ``gate_s`` elapsed with the gate still inconclusive.

Every call carries the nonce and state the gate decided on (compare-and-set): a launcher that
rolled back or opened a new attempt meanwhile wins, and the gate re-reads (exit 3).

**The gate** (:func:`decide`). Pass needs all of: the daemon reached ready; one conformance run
of ``to`` no worse than ``from``'s last cached run (:func:`conformance_finding`); and, on a frame,
one beat accepted by HQ (:func:`beat_finding`). Only an explicit failure rolls back: an HQ refusal
of the beat (reason :data:`REASON_HQ_REFUSED`) or a conformance regression (reason
:data:`REASON_CONFORMANCE_REGRESSION`). Everything else is inconclusive and only holds: HQ
unreachable, a transport error, a timeout, any 5xx, a config load failure, missing evidence. A
release is never blamed for something HQ did, so an HQ outage of any length (longer than the
30 s config snapshot included) ends ``held`` at ``gate_s``, never ``rolled-back``.

A release whose **own HQ client is broken** looks exactly like an HQ outage from here: it is held
(and the operator alerted by the hold), never rolled back automatically. That is the accepted
blind spot of not blaming a release for HQ.

**``held_max``** (bh-7r6859.4). At each look at a ``held`` switch (either reason) the gate
raises the ``held-max`` runtime alert once the switch has been held for more than ``held_max``
seconds from ``held_since`` (:mod:`beadhive.host_runtime_alerts`), once per held episode, and
clears it when the switch is confirmed, rolled back or replaced. The alert changes nothing.

Nothing here sleeps for real in tests: the wall clock, the sleeper and the subprocess runner are
injected.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import heartbeat_conformance as hc
from . import host_runtime_alerts as alerts_mod
from . import host_runtime_reader as reader
from . import host_runtime_verbs as verbs

log = logging.getLogger(__name__)

PASS = "pass"
FAIL = "fail"
INCONCLUSIVE = "inconclusive"

#: ``attempt.ready`` values (docs/HOST-RUNTIME.md, ``switch.json``).
READY = "ready"
LOAD_INCONCLUSIVE = "load-inconclusive"

#: ``rolled-back`` reasons the gate writes (docs/HOST-RUNTIME.md, "Reasons").
REASON_HQ_REFUSED = "hq-refused"
REASON_CONFORMANCE_REGRESSION = "conformance-regression"

#: Seconds between two looks of the gate. Far below ``gate_s`` (at least 1 s, 600 s by default);
#: the gate never needs to be faster than the evidence it reads.
GATE_POLL_S = 5.0
#: Seconds between two config load retries while ``load-inconclusive``.
LOAD_RETRY_S = 10.0
#: The control record refresh is at most this long apart, and always shorter than
#: ``ready_timeout_s`` (:func:`refresh_period`).
REFRESH_MAX_S = 30.0
#: How long one ``bh-host-launch`` call may take: ``rollback`` runs ``from``'s check, bounded
#: by its own 120 s, under it.
LAUNCH_TIMEOUT_S = 300

# ``bh-host-launch`` exit codes (docs/HOST-RUNTIME.md).
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_CONFLICT = 3
EXIT_ROLLBACK_REFUSED = 4
EXIT_FRAME = 5

#: The daemon's own exit status after the gate rolled the switch back (``EX_TEMPFAIL``): a
#: real non-zero exit, never a signal, so the launcher ends with it and the supervisor starts
#: the daemon again, now on ``from``. The adopted unit must restart unconditionally
#: (systemd ``Restart=always``, launchd ``KeepAlive: true``; ADR Decision 4).
EXIT_RESTART = 75

#: The launcher's attempt, passed to the daemon it starts as a child (``launch.rs``).
ATTEMPT_NONCE_ENV = "BH_HOST_LAUNCH_NONCE"
ATTEMPT_ENV = "BH_HOST_LAUNCH_ATTEMPT"

#: A failing ``bh-host-launch`` call is warned about again only after this many seconds
#: (or when its exit code or output changes), not at every look of the gate.
WARN_EVERY_S = 300.0


def launched_attempt(environ: Mapping[str, str] | None = None) -> tuple[str, int] | None:
    """The ``(nonce, attempt)`` the launcher started this daemon for, or ``None``.

    Only a daemon the launcher started as an attempt's child has one. The daemon reports
    ``attempt.ready`` only for that attempt of that switch, so a daemon left over from an
    earlier attempt (an orphan of a launcher killed with SIGKILL) never reports for a newer
    one, and a daemon started any other way (by hand, or ``exec``'d outside a switch)
    reports nothing.
    """
    env = os.environ if environ is None else environ
    nonce, attempt = env.get(ATTEMPT_NONCE_ENV, ""), env.get(ATTEMPT_ENV, "")
    if not nonce or not attempt.isdigit():
        return None
    return nonce, int(attempt)


def take_launched_attempt(
    environ: MutableMapping[str, str] | None = None,
) -> tuple[str, int] | None:
    """:func:`launched_attempt`, then remove both variables from *environ* (``os.environ``).

    The daemon calls it once, at the start of ``serve``, and keeps the answer: no subprocess
    it runs (``bh-host-launch``, a config check, a hive sync) inherits this attempt's identity.
    """
    env = os.environ if environ is None else environ
    found = launched_attempt(env)
    env.pop(ATTEMPT_NONCE_ENV, None)
    env.pop(ATTEMPT_ENV, None)
    return found


def load_failure_types() -> tuple[type[BaseException], ...]:
    """What a config **load** failure raises: HQ or SQL unreachable, transport, file I/O.

    One list for ``bh config validate``'s exit 75 (``cli.py``) and the daemon's
    ``load-inconclusive``. A schema refusal (:class:`~beadhive.config.ConfigError`, or
    :class:`~beadhive.hq_sql_config.SqlConfigDocumentInvalid`) is not one: see
    :func:`is_load_failure`.
    """
    from .hq_control_plane import ControlPlaneError
    from .hq_port import HqError
    from .hq_sql_config import SqlConfigError

    return (HqError, ControlPlaneError, SqlConfigError, OSError)


def is_load_failure(exc: BaseException) -> bool:
    """True for a load or transport failure, false for a schema refusal and anything else."""
    from .hq_sql_config import SqlConfigDocumentInvalid

    if isinstance(exc, SqlConfigDocumentInvalid):
        return False
    return isinstance(exc, load_failure_types())


def refresh_period(ready_timeout_s: int) -> float:
    """Seconds between control-record refreshes: a quarter of ``ready_timeout_s``, at most
    :data:`REFRESH_MAX_S`, so the launcher's liveness window always sees several."""
    return min(REFRESH_MAX_S, max(ready_timeout_s, 1) / 4)


def parse_timestamp(text: str) -> float:
    """An RFC 3339 UTC whole-second timestamp (``2026-12-04T19:30:00Z``) as Unix seconds."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()


def same_release(a: str | None, b: str | None) -> bool:
    """Whether two release strings name one release (PEP 440 equality, else exact text)."""
    if a is None or b is None:
        return False
    try:
        from packaging.version import InvalidVersion, Version

        try:
            return Version(a) == Version(b)
        except InvalidVersion:
            return a == b
    except ImportError:  # pragma: no cover - packaging is a dependency
        return a == b


# ---------------------------------------------------------------- evidence


@dataclass(frozen=True)
class Finding:
    """One piece of gate evidence: :data:`PASS`, :data:`FAIL` or :data:`INCONCLUSIVE`."""

    status: str
    detail: str = ""


def conformance_finding(
    record: reader.SwitchRecord,
    *,
    baseline: hc.CachedConformance | None,
    latest: hc.CachedConformance | None,
) -> Finding:
    """``to``'s conformance against ``from``'s last cached run (ADR Decision 5, "The gate").

    *latest* counts only when the conformance job of ``to`` measured it after the switch
    started. A check that fails on ``to`` and passed on ``from`` is a regression (fail); one
    that already failed on ``from`` does not count against ``to``. With no run of ``to`` yet,
    or a failing check and no run of ``from`` to compare it with, the finding is inconclusive:
    a release is never blamed without the evidence.
    """
    started = parse_timestamp(record.started_at)
    if (
        latest is None
        or not same_release(latest.release, record.to_version)
        or latest.measured_at < started
    ):
        return Finding(INCONCLUSIVE, f"no conformance run of {record.to_version} yet")
    failing = [name for name, status in latest.checks if status != PASS]
    if not failing:
        return Finding(PASS, f"conformance of {record.to_version} passes")
    if baseline is None:
        return Finding(
            INCONCLUSIVE,
            f"{', '.join(failing)} fail on {record.to_version} and no run of "
            f"{record.from_version} is cached to compare with",
        )
    before = dict(baseline.checks)
    regressed = [name for name in failing if before.get(name) == PASS]
    if regressed:
        return Finding(
            FAIL,
            f"{', '.join(regressed)} pass on {record.from_version} and fail on {record.to_version}",
        )
    return Finding(
        PASS,
        f"{', '.join(failing)} did not pass on {record.from_version} either (failed or not "
        "measured there); no regression",
    )


def beat_finding(outcome: BaseException | None) -> Finding:
    """One beat's outcome as gate evidence: accepted (``None``) passes; an explicit refusal of
    the release fails; everything else (unreachable, transport, timeout, any 5xx, outcome
    unknown) is inconclusive."""
    if outcome is None:
        return Finding(PASS, "a beat carrying the new release was accepted by HQ")
    from .heartbeat_report import AdmissionRefused
    from .hq_port import HqNoCurrentBeat, HqRefused

    if isinstance(outcome, AdmissionRefused):
        return Finding(FAIL, f"HQ refused the beat ({outcome.reason_code})")
    if isinstance(outcome, HqRefused) and not isinstance(outcome, HqNoCurrentBeat):
        return Finding(FAIL, f"HQ refused the beat ({outcome.code})")
    return Finding(INCONCLUSIVE, f"no beat verdict from HQ ({type(outcome).__name__})")


class BeatEvidence:
    """The beat leg of the gate on a frame: one accepted beat passes for good, an explicit
    refusal fails, anything else stays inconclusive. *send* sends one beat carrying this
    release and returns, or raises what HQ answered."""

    def __init__(self, send: Callable[[], Any]) -> None:
        self._send = send
        self._accepted = False

    def __call__(self) -> Finding:
        if self._accepted:
            return Finding(PASS, "a beat carrying the new release was accepted by HQ")
        try:
            self._send()
        except Exception as exc:  # noqa: BLE001 - every outcome is classified, never raised
            return beat_finding(exc)
        self._accepted = True
        return beat_finding(None)


def no_in_daemon_beat() -> Finding:
    """A frame's beat leg until the daemon sends beats itself (``bh-nnh6f9``): the beat units
    keep no record of HQ's verdict, so there is no evidence and the gate holds. A frame switches
    only by hand (``bh-host-launch switch --rollout``; without ``--rollout`` it refuses on a
    frame), so the operator confirms or rolls back the held switch."""
    return Finding(INCONCLUSIVE, "no in-daemon beat yet (bh-nnh6f9): the gate holds on a frame")


# ---------------------------------------------------------------- the decision


@dataclass(frozen=True)
class Decision:
    """What one look of the gate decided."""

    action: str  # "confirm" | "rollback" | "hold" | "wait" | "none"
    reason: str | None = None
    detail: str = ""


def decide(
    record: reader.SwitchRecord,
    *,
    now: float,
    ready: Finding,
    conformance: Finding,
    beat: Finding | None,
) -> Decision:
    """The gate for one look at an unconfirmed switch whose ``current`` is ``to``. Pure.

    *beat* is ``None`` where no beat is required (a non-frame host). ``held`` with
    ``rollback-refused`` is terminal: nothing is decided until the operator acts.
    """
    if record.state == "held" and record.reason == "rollback-refused":
        return Decision("none", detail="held, rollback-refused: the operator decides")
    if beat is not None and beat.status == FAIL:
        return Decision("rollback", REASON_HQ_REFUSED, beat.detail)
    if conformance.status == FAIL:
        return Decision("rollback", REASON_CONFORMANCE_REGRESSION, conformance.detail)
    legs = [ready, conformance, *([beat] if beat is not None else [])]
    if all(leg.status == PASS for leg in legs):
        return Decision("confirm", detail="; ".join(leg.detail for leg in legs if leg.detail))
    waiting = "; ".join(leg.detail for leg in legs if leg.status != PASS)
    if record.state == "pending" and now - parse_timestamp(record.started_at) >= record.gate_s:
        return Decision("hold", "gate-timeout", f"gate_s ({record.gate_s}s) elapsed: {waiting}")
    return Decision("wait", detail=waiting)


# ---------------------------------------------------------------- the switch this daemon runs


@dataclass(frozen=True)
class SwitchContext:
    """An unconfirmed switch whose ``to`` is the release this daemon runs."""

    home: Path
    record: reader.SwitchRecord


def runs_release(home: Path, version: str, prefix: Path | None = None) -> bool:
    """Whether this interpreter is the environment of ``releases/<version>``."""
    root = Path(sys.prefix if prefix is None else prefix)
    try:
        return root.resolve() == (home / "releases" / version).resolve()
    except OSError:
        return False


def detect(
    home: Path,
    *,
    prefix: Path | None = None,
    runner: reader.Runner = subprocess.run,
) -> SwitchContext | None:
    """The switch this daemon is the gate of, or ``None``.

    Read through the reader under ``switch.lock`` (a row that needs repair is repaired by
    ``bh-host-launch reconcile`` first). Only the ``in-progress`` row counts: an unconfirmed
    record with ``current`` = ``to``, run by ``to``'s own environment.
    """
    if not (home / "switch.json").exists():
        return None
    found = reader.read(home, runner=runner).classification
    record = found.record
    if found.row != reader.IN_PROGRESS or record is None or not record.unconfirmed:
        return None
    if not runs_release(home, record.to_version, prefix):
        return None
    return SwitchContext(home, record)


# ---------------------------------------------------------------- bh-host-launch


@dataclass
class Launch:
    """``bh-host-launch`` subcommands, run as subprocesses: the gate's only writes."""

    home: Path
    runner: reader.Runner = subprocess.run
    calls: list[tuple[str, ...]] = field(default_factory=list)
    monotonic: Callable[[], float] = time.monotonic
    _warned: dict[str, tuple[int, str, float]] = field(default_factory=dict)

    def run(self, subcommand: str, *args: str) -> int:
        self.calls.append((subcommand, *args))
        code, output = verbs.run_captured(
            self.home, subcommand, args, runner=self.runner, timeout=LAUNCH_TIMEOUT_S
        )
        if code != EXIT_OK:
            # Rate-limited: the same failure again is logged at debug level only.
            now = self.monotonic()
            last = self._warned.get(subcommand)
            if last is None or last[:2] != (code, output) or now - last[2] >= WARN_EVERY_S:
                self._warned[subcommand] = (code, output, now)
                log.warning("bh-host-launch %s exited %s: %s", subcommand, code, output)
            else:
                log.debug("bh-host-launch %s exited %s again", subcommand, code)
        else:
            self._warned.pop(subcommand, None)
            if output:
                log.info("bh-host-launch %s: %s", subcommand, output)
        return code

    def ready(self, record: reader.SwitchRecord, value: str) -> int:
        return self.run("ready", value, "--nonce", record.nonce, "--attempt", str(record.attempt_n))

    def confirm(self, record: reader.SwitchRecord) -> int:
        return self.run("confirm", "--nonce", record.nonce, "--state", record.state)

    def hold(self, record: reader.SwitchRecord) -> int:
        return self.run(
            "hold", "--reason", "gate-timeout", "--nonce", record.nonce, "--state", record.state
        )

    def rollback(self, record: reader.SwitchRecord, reason: str) -> int:
        return self.run(
            "rollback", "--reason", reason, "--nonce", record.nonce, "--state", record.state
        )


# ---------------------------------------------------------------- the runner


Sleep = Callable[[float], Awaitable[None]]


class GateRunner:
    """The gate's loop in the daemon, for one switch.

    Each look (:meth:`tick`) re-reads the record under ``switch.lock``; reports the daemon's
    state to ``attempt.ready`` once per value; and decides. It stops for good once the switch
    is no longer this one, unconfirmed and on ``to`` (confirmed, rolled back, replaced, or moved
    by hand). After its own rollback it asks the daemon to exit (*request_exit*): the
    supervisor (or the launcher) then starts ``from``.
    """

    def __init__(
        self,
        context: SwitchContext,
        *,
        launch: Launch,
        is_ready: Callable[[], bool],
        load_inconclusive: Callable[[], bool] = lambda: False,
        beat: Callable[[], Finding] | None = None,
        conformance_path: Path | None = None,
        request_exit: Callable[[], None] = lambda: None,
        wall: Callable[[], float] | None = None,
        sleep: Sleep = asyncio.sleep,
        poll_s: float = GATE_POLL_S,
        classify: Callable[[Path], reader.Classification] | None = None,
        attempt: tuple[str, int] | None = None,
        alerts: alerts_mod.RuntimeAlerts | None = None,
        held_max: Callable[[], int] | None = None,
    ) -> None:
        self.home = context.home
        self.record = context.record
        self.launch = launch
        self.is_ready = is_ready
        self.load_inconclusive = load_inconclusive
        self.beat = beat
        self.conformance_path = conformance_path or (context.home / hc.CACHE_RELATIVE_PATH)
        self.request_exit = request_exit
        self.wall = wall or time.time
        self.sleep = sleep
        self.poll_s = poll_s
        self._classify = classify or (lambda home: reader.classify(home))
        self.done = False
        #: The launcher's attempt this daemon runs (:func:`launched_attempt`); ``None``: it
        #: reports nothing.
        self.attempt = attempt
        #: Where the ``held-max`` alert is raised (``None``: nowhere), and ``runtime.json``'s
        #: ``held_max``, read at each look at a ``held`` switch.
        self.alerts = alerts
        self._held_max = held_max or (lambda: reader.read_runtime(self.home).held_max)
        self._report_tasks: set[asyncio.Task[Any]] = set()
        self._report_lock = threading.Lock()
        self.reported: str | None = context.record.attempt_ready
        self.baseline: hc.CachedConformance | None = None
        self.decisions: list[Decision] = []
        #: A rollback ``bh-host-launch`` refused outright (exit 1 or 5): it is not retried; the
        #: failure then only holds, like inconclusive evidence. A transient failure (74, a
        #: timeout, a launcher that could not run) is retried at the next look.
        self.rollback_blocked = False
        self._capture_baseline(hc.read(self.conformance_path))

    def _capture_baseline(self, cached: hc.CachedConformance | None) -> None:
        if cached is not None and same_release(cached.release, self.record.from_version):
            self.baseline = cached

    def _current(self) -> reader.SwitchRecord | None:
        found = self._classify(self.home)
        rec = found.record
        if (
            found.row != reader.IN_PROGRESS
            or rec is None
            or rec.nonce != self.record.nonce
            or not rec.unconfirmed
        ):
            return None
        return rec

    def _report(self, rec: reader.SwitchRecord) -> None:
        # Only for the attempt the launcher started this daemon for, and only while it is
        # still the open one: never for another attempt (an orphan's report would hide the
        # new child's ready timeout), never without one (attempt 0, or no launcher).
        if self.attempt is None or self.attempt != (rec.nonce, rec.attempt_n):
            return
        value = None
        if self.is_ready():
            value = READY
        elif self.load_inconclusive():
            value = LOAD_INCONCLUSIVE
        if value is None or rec.attempt_ready == value:
            return
        with self._report_lock:  # a look and report_now never write twice at once
            if self.reported == value:
                return
            if self.launch.ready(rec, value) == EXIT_OK:
                self.reported = value

    def report_now(self) -> None:
        """Report at once (the daemon just published readiness), not at the next look.
        Blocking; never raises."""
        try:
            rec = self._current()
            if rec is not None:
                self._report(rec)
        except Exception:  # noqa: BLE001 - the next look reports again
            log.exception("ready report failed; the next look of the gate retries it")

    def on_ready(self) -> None:
        """A readiness listener for the daemon runtime: runs :meth:`report_now` off the event
        loop, right away."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.report_now()
            return
        # Keep a reference until it is done: the loop holds tasks only weakly.
        task = loop.create_task(asyncio.to_thread(self.report_now))
        self._report_tasks.add(task)
        task.add_done_callback(self._report_tasks.discard)

    def _watch_held(self, rec: reader.SwitchRecord | None) -> None:
        """Raise ``held-max`` once *rec* has been ``held`` past ``held_max`` (once per held
        episode: the registry keys it on the nonce and ``held_since``); clear it otherwise.
        It changes nothing: the operator confirms or rolls back."""
        if self.alerts is None:
            return
        alert = None
        if rec is not None and rec.state == "held":
            alert = alerts_mod.held_max_alert(rec, now=self.wall(), held_max=self._held_max())
        if alert is None:
            self.alerts.clear(alerts_mod.HELD_MAX)
        else:
            self.alerts.raise_alert(alert)

    def tick(self) -> Decision:
        """One look of the gate (blocking: it reads files and runs ``bh-host-launch``)."""
        rec = self._current()
        if rec is None:
            self.done = True
            self._watch_held(None)  # confirmed, rolled back or replaced: the episode is over
            return Decision("none", detail="the switch is no longer this daemon's to judge")
        self.record = rec
        self._watch_held(rec)
        self._report(rec)
        latest = hc.read(self.conformance_path)
        if self.baseline is None:
            self._capture_baseline(latest)
        ready = (
            Finding(PASS, "the daemon is ready")
            if self.is_ready()
            else Finding(
                INCONCLUSIVE,
                "the config could not be loaded (load-inconclusive)"
                if self.load_inconclusive()
                else "the daemon is not ready yet",
            )
        )
        decision = decide(
            rec,
            now=self.wall(),
            ready=ready,
            conformance=conformance_finding(rec, baseline=self.baseline, latest=latest),
            beat=self.beat() if self.beat is not None else None,
        )
        if decision.action == "rollback" and self.rollback_blocked:
            elapsed = self.wall() - parse_timestamp(rec.started_at)
            held = rec.state == "pending" and elapsed >= rec.gate_s
            decision = Decision(
                "hold" if held else "wait",
                "gate-timeout" if held else None,
                f"{decision.detail}; the rollback was refused, so the switch is held",
            )
        self.decisions.append(decision)
        self._act(rec, decision)
        if self.done:  # this look confirmed or rolled back: the held episode is over
            self._watch_held(None)
        return decision

    def _act(self, rec: reader.SwitchRecord, decision: Decision) -> None:
        if decision.action == "confirm":
            log.info("health gate passed for %s: %s", rec.to_version, decision.detail)
            if self.launch.confirm(rec) == EXIT_OK:
                self.done = True
        elif decision.action == "hold":
            log.warning("health gate inconclusive for %s: %s", rec.to_version, decision.detail)
            self.launch.hold(rec)
        elif decision.action == "rollback":
            log.error(
                "health gate failed for %s (%s): %s",
                rec.to_version,
                decision.reason,
                decision.detail,
            )
            code = self.launch.rollback(rec, decision.reason or REASON_HQ_REFUSED)
            if code == EXIT_OK:
                self.done = True
                self.request_exit()
            elif code == EXIT_ROLLBACK_REFUSED:
                log.error(
                    "%s's bh config validate refuses the config: the switch is held "
                    "(rollback-refused) until the operator confirms or fixes the host config "
                    "and rolls back",
                    rec.from_version,
                )
            elif code in (EXIT_REFUSED, EXIT_FRAME):
                self.rollback_blocked = True

    async def run(self) -> None:
        while not self.done:
            try:
                await asyncio.to_thread(self.tick)
            except Exception:  # noqa: BLE001 - the gate never takes the daemon down
                log.exception("health gate look failed; trying again")
            if self.done:
                return
            await self.sleep(self.poll_s)

    def component(self) -> Any:
        from .kernel.lifecycle import HostDaemonLifespanComponent, HostDaemonShutdownPhase

        @asynccontextmanager
        async def lifespan(_app: Any):
            task = asyncio.create_task(self.run(), name="host-runtime-gate")
            try:
                yield
            finally:
                self.done = True
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        return HostDaemonLifespanComponent(
            name="host-runtime-gate",
            lifespan=lifespan,
            shutdown_phase=HostDaemonShutdownPhase.CANCEL_PROCESSES,
        )


def periodic_component(
    name: str,
    step: Callable[[], None],
    period: Callable[[], float],
    sleep: Sleep = asyncio.sleep,
    *,
    startup_phase: Any = None,
) -> Any:
    """A daemon lifespan component that runs *step* now and then every *period()* seconds."""
    from .kernel.lifecycle import (
        HostDaemonLifespanComponent,
        HostDaemonShutdownPhase,
        HostDaemonStartupPhase,
    )

    async def loop() -> None:
        while True:
            try:
                await asyncio.to_thread(step)
            except Exception:  # noqa: BLE001 - a periodic step never takes the daemon down
                log.exception("%s failed; trying again", name)
            await sleep(period())

    @asynccontextmanager
    async def lifespan(_app: Any):
        task = asyncio.create_task(loop(), name=name)
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    return HostDaemonLifespanComponent(
        name=name,
        lifespan=lifespan,
        startup_phase=startup_phase or HostDaemonStartupPhase.RESOURCES,
        shutdown_phase=HostDaemonShutdownPhase.CANCEL_PROCESSES,
    )
