"""The host daemon's runtime alerts (bh-7r6859.4; host runtime ADR Decision 5).

An alert names a condition the operator must act on. It **changes nothing**: no switch state, no
pointer, no file under ``$BH_HOME`` except the daemon's own control record. The daemon shows
its alerts in ``/health`` (the additive ``runtime`` member) and in its control record (the
``runtime`` member beside the authenticated fields), and logs each one once when it is raised
(the daemon's log is its operator notification path) and once when it clears.

The alerts:

* ``held-max``: the switch has been ``held`` (``gate-timeout`` or ``rollback-refused``) for more
  than ``held_max`` seconds (``runtime.json``, default 3600), measured from ``held_since``.
  Raised once per held episode (one ``nonce`` and ``held_since``), so a ``gate-timeout`` that
  becomes ``rollback-refused`` (``held_since`` carried) is the same episode. It clears when the
  switch is confirmed, rolled back or replaced. The health gate raises it
  (:mod:`beadhive.host_runtime_gate`).
* ``crash-looping``: the launcher's start history says the daemon of ``current``'s release is
  in a crash loop outside a switch (docs/HOST-RUNTIME.md, "Crash-loop backoff outside a
  switch"). The history is **read only**: ``bh-host-launch``'s start mode is its only writer.
  An unreadable history is reported as unknown, never as a failure of the daemon's health.
* ``sync-loop-unavailable`` and ``tenure-loop-unavailable``: the ``hive.sync`` loop or the
  elected-tenure cache refresher was configured but could not be built, so the daemon runs
  without it.

Nothing here reads a clock: every caller passes the wall time.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import host_runtime_reader as reader

log = logging.getLogger(__name__)

HELD_MAX = "held-max"
CRASH_LOOPING = "crash-looping"
SYNC_LOOP_UNAVAILABLE = "sync-loop-unavailable"
TENURE_LOOP_UNAVAILABLE = "tenure-loop-unavailable"

WARNING = "warning"
ERROR = "error"

#: The launcher's start history under ``$BH_HOME``; read only, here and nowhere else in Python.
START_HISTORY = "start-history.json"

#: ``crash_loop.history`` values, as ``bh-host-launch status`` reports them.
HISTORY_ABSENT = "absent"
HISTORY_OK = "ok"
HISTORY_UNREADABLE = "unreadable"


def timestamp(unix: float) -> str:
    """Whole UTC seconds as RFC 3339 (``2026-12-04T19:30:00Z``)."""
    return datetime.fromtimestamp(int(unix), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_timestamp(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()


@dataclass(frozen=True)
class Alert:
    """One active runtime alert.

    *episode* identifies one occurrence of the condition: an alert whose code is already active
    with the same episode is the same alert (its text may be updated, but it is not raised
    again).
    """

    code: str
    severity: str
    message: str
    since: str | None = None
    episode: str = ""

    def payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "since": self.since,
        }


# ---------------------------------------------------------------- held past held_max


def held_for(record: reader.SwitchRecord, now: float) -> int | None:
    """Whole seconds the switch has been ``held`` (``None`` when it is not held). A wall
    clock that stepped back counts as no time."""
    if record.state != "held" or record.held_since is None:
        return None
    return max(0, int(now - _parse_timestamp(record.held_since)))


def held_max_alert(record: reader.SwitchRecord, *, now: float, held_max: int) -> Alert | None:
    """The ``held-max`` alert when *record* has been ``held`` for more than *held_max*
    seconds, else ``None``. Pure."""
    seconds = held_for(record, now)
    if seconds is None or seconds <= held_max:
        return None
    return Alert(
        code=HELD_MAX,
        severity=ERROR,
        message=(
            f"the switch {record.from_version} -> {record.to_version} has been held "
            f"({record.reason}) for more than held_max ({held_max}s); nothing changes until the "
            "operator acts: `bh host runtime confirm`, or `bh host runtime rollback`"
        ),
        since=record.held_since,
        episode=f"{record.nonce}@{record.held_since}",
    )


# ---------------------------------------------------------------- the crash loop


@dataclass(frozen=True)
class StartHistory:
    """``start-history.json``, format 1 (``start-history-v1.schema.json``)."""

    release: str | None
    nonce: str | None
    last_exec_unix: int
    quick_exits: int
    backoff_until_unix: int | None


def _nullable_int(obj: Mapping[str, Any], key: str) -> int | None:
    if key not in obj:
        raise ValueError(f"`{key}` is missing")
    if obj[key] is None:
        return None
    number = reader._whole(obj[key])
    if number is None:
        raise ValueError(f"`{key}` is not null or a non-negative integer")
    return number


def _nullable_text(
    obj: Mapping[str, Any], key: str, ok: Callable[[str], bool], what: str
) -> str | None:
    if key not in obj:
        raise ValueError(f"`{key}` is missing")
    value = obj[key]
    if value is None:
        return None
    if not isinstance(value, str) or not ok(value):
        raise ValueError(f"`{key}` is not null or {what}")
    return value


def _is_nonce(text: str) -> bool:
    return len(text) == 32 and all(c in "0123456789abcdef" for c in text)


def parse_start_history(text: str) -> StartHistory:
    """Parse and check one start history against its schema (unknown keys ignored), the way
    the Rust launcher does; ``ValueError`` says why it is unusable."""
    obj = reader._loads(text)
    if not isinstance(obj, dict):
        raise ValueError("is not a JSON object")
    if "format" not in obj:
        raise ValueError("`format` is missing")
    if reader._whole(obj["format"]) != 1:
        raise ValueError("`format` is not 1")
    release = _nullable_text(obj, "release", reader.is_version, "a release version")
    nonce = _nullable_text(obj, "nonce", _is_nonce, "32 lowercase hex digits")
    last_exec = _nullable_int(obj, "last_exec_unix")
    quick_exits = _nullable_int(obj, "quick_exits")
    if last_exec is None:
        raise ValueError("`last_exec_unix` is not a non-negative integer")
    if quick_exits is None:
        raise ValueError("`quick_exits` is not a non-negative integer")
    backoff_until = _nullable_int(obj, "backoff_until_unix")
    return StartHistory(release, nonce, last_exec, quick_exits, backoff_until)


@dataclass(frozen=True)
class CrashLoop:
    """What the start history says about the daemon of ``current``'s release under the
    record's nonce, as ``bh-host-launch status``'s ``crash_loop`` reports it. *crash_looping*
    is ``None`` (unknown) when the history or the pointers cannot be read."""

    history: str
    crash_looping: bool | None
    quick_exits: int = 0
    last_exec: str | None = None
    backoff_until: str | None = None
    unreadable_because: str = ""

    def payload(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "history": self.history,
            "crash_looping": self.crash_looping,
            "quick_exits": self.quick_exits,
            "last_exec": self.last_exec,
            "backoff_until": self.backoff_until,
        }
        if self.unreadable_because:
            out["unreadable_because"] = self.unreadable_because
        return out


def crash_loop(
    history: StartHistory | None,
    *,
    release: str | None,
    nonce: str | None,
    now: float,
    settings: reader.RuntimeSettings,
) -> CrashLoop:
    """The ``crash_loop`` status for a readable (or absent: ``None``) history. Pure; the rule
    is the Rust ``record::crash_looping`` and ``status``'s ``crash_loop``."""
    if history is None:
        return CrashLoop(HISTORY_ABSENT, False)
    if (history.release, history.nonce) != (release, nonce):
        return CrashLoop(HISTORY_OK, False)
    wall = int(now)
    waiting = history.backoff_until_unix is not None and wall < history.backoff_until_unix
    young = max(0, wall - history.last_exec_unix) < settings.launcher_burst_window_s
    return CrashLoop(
        HISTORY_OK,
        history.quick_exits >= settings.launcher_burst_threshold and (waiting or young),
        quick_exits=history.quick_exits,
        last_exec=timestamp(history.last_exec_unix),
        backoff_until=timestamp(history.backoff_until_unix)
        if waiting and history.backoff_until_unix is not None
        else None,
    )


def read_crash_loop(
    home: Path, *, now: float, settings: reader.RuntimeSettings | None = None
) -> CrashLoop:
    """Read ``$BH_HOME/start-history.json`` (and ``current`` and the record, for whose run it
    must be) and say whether the daemon is crash-looping. Never raises and never writes: an
    unreadable history or pointer is ``crash_looping: None`` (unknown)."""
    try:
        try:
            text: str | None = (home / START_HISTORY).read_bytes().decode("utf-8", "replace")
        except FileNotFoundError:
            text = None
        if text is None:
            return CrashLoop(HISTORY_ABSENT, False)
        try:
            history = parse_start_history(text)
        except ValueError as exc:
            return CrashLoop(HISTORY_UNREADABLE, None, unreadable_because=str(exc))
        snap = reader.snapshot(home)
        if snap.pointer_unreadable:
            return CrashLoop(HISTORY_OK, None, unreadable_because=snap.record.why)
        nonce = snap.record.record.nonce if snap.record.record is not None else None
        return crash_loop(
            history,
            release=snap.current.release,
            nonce=nonce,
            now=now,
            settings=settings if settings is not None else reader.read_runtime(home),
        )
    except Exception as exc:  # noqa: BLE001 - an alert source never fails the daemon's health
        return CrashLoop(
            HISTORY_UNREADABLE, None, unreadable_because=f"{type(exc).__name__}: {exc}"
        )


def crash_loop_alert(status: CrashLoop) -> Alert | None:
    if status.crash_looping is not True:
        return None
    waiting = f", backing off until {status.backoff_until}" if status.backoff_until else ""
    return Alert(
        code=CRASH_LOOPING,
        severity=ERROR,
        message=(
            f"the daemon is crash-looping: {status.quick_exits} quick exits in a row (last "
            f"start {status.last_exec}){waiting}; see `bh host runtime status`"
        ),
        since=status.last_exec,
        episode=status.last_exec or "",
    )


# ---------------------------------------------------------------- the registry


Listener = Callable[[], None]


class RuntimeAlerts:
    """The daemon's active alerts and its last crash-loop reading. Thread-safe.

    :meth:`raise_alert` logs a new alert (a new code, or a new episode of an active one) once,
    at its severity; :meth:`clear` logs that it cleared. Every change of what :meth:`payload`
    returns calls the listeners (the control-record writer), outside the lock.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._alerts: dict[str, Alert] = {}
        self._crash_loop: CrashLoop | None = None
        self._listeners: list[Listener] = []
        #: Every alert raised (not every look): what an operator was told, in order.
        self.raised: list[Alert] = []

    def add_listener(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def _changed(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001 - a listener never stops an alert
                log.exception("runtime alert listener failed")

    def raise_alert(self, alert: Alert) -> bool:
        """Make *alert* active; ``True`` when it is newly raised (and logged)."""
        with self._lock:
            active = self._alerts.get(alert.code)
            if active == alert:
                return False
            new = active is None or active.episode != alert.episode
            self._alerts[alert.code] = alert
            if new:
                self.raised.append(alert)
        if new:
            level = logging.ERROR if alert.severity == ERROR else logging.WARNING
            log.log(level, "runtime alert %s: %s", alert.code, alert.message)
        self._changed()
        return new

    def clear(self, code: str) -> bool:
        """Clear the alert *code*; ``True`` when one was active."""
        with self._lock:
            gone = self._alerts.pop(code, None)
        if gone is None:
            return False
        log.info("runtime alert %s cleared", code)
        self._changed()
        return True

    def observe_crash_loop(self, status: CrashLoop) -> None:
        """Record a crash-loop reading, and raise or clear ``crash-looping`` from it."""
        with self._lock:
            changed = status != self._crash_loop
            self._crash_loop = status
        alert = crash_loop_alert(status)
        if alert is not None:
            self.raise_alert(alert)
            return
        if not self.clear(CRASH_LOOPING) and changed:
            self._changed()

    def active(self) -> tuple[Alert, ...]:
        with self._lock:
            return tuple(self._alerts[code] for code in sorted(self._alerts))

    def get(self, code: str) -> Alert | None:
        with self._lock:
            return self._alerts.get(code)

    def payload(self) -> dict[str, Any]:
        """``{"alerts": [...], "crash_loop": {...} | None}``: what ``/health`` and the control
        record show."""
        with self._lock:
            alerts = [self._alerts[code].payload() for code in sorted(self._alerts)]
            loop = self._crash_loop.payload() if self._crash_loop is not None else None
        return {"alerts": alerts, "crash_loop": loop}
