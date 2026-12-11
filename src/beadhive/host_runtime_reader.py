"""Read-only reader of the host runtime's on-disk state (bh-3tjjct; docs/HOST-RUNTIME.md).

``$BH_HOME/switch.json``, the ``current`` and ``previous`` pointers and ``runtime.json`` are
written by one implementation, the Rust pointer primitive (``bh-host-launch``, ADR A13). This
module only reads them, and **never writes** any of them. A reader that finds a record that
needs repair asks ``$BH_HOME/launcher/bh-host-launch reconcile`` to repair it (:func:`repair`)
and re-reads; the one-time fallback when the launcher is absent is the ``bin/bh`` of the release
``current`` names (or of the switch target when there is no ``current``), invoked under the name
``bh-host-launch``.

:func:`classify_snapshot` mirrors ``crates/beadhive/src/runtime/store.rs::plan`` and
``record.rs`` row for row; ``tests/test_host_runtime_reader.py`` holds both languages to the
same checked-in cases (``docs/schemas/host-runtime/reconcile-cases.json``).

Fail closed: a ``switch.json`` that does not parse, is not an object, has an unknown ``format``,
breaks the schema, or cannot be read is :data:`UNREADABLE` and counts as an unconfirmed switch
(:attr:`Classification.frozen`), exactly like ``pending``. A **missing** record is not
unreadable. ``runtime.json`` never blocks: a bad key falls back to its default, a bad file to
every default, each logged and reported in :attr:`RuntimeSettings.warnings`.
"""

from __future__ import annotations

import errno
import fcntl
import json
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

FORMAT = 1
LAUNCHER_NAME = "bh-host-launch"

# Row names, as `bh-host-launch status --json` spells `reconcile.row`.
NO_RECORD = "no-record"
UNREADABLE = "unreadable"
IN_PROGRESS = "in-progress"
SETTLED = "settled"
SET_CURRENT = "set-current"
SET_PREVIOUS = "set-previous"
ABORTED = "aborted"
UNRECORDED_ROLLBACK = "unrecorded-rollback"
INCONSISTENT = "inconsistent"
_NEEDS_REPAIR = frozenset({SET_CURRENT, SET_PREVIOUS, ABORTED, UNRECORDED_ROLLBACK})

_STATES = ("pending", "held", "confirmed", "rolled-back")
_UNCONFIRMED = ("pending", "held")
_U64 = 2**64

_VERSION = re.compile(
    r"[0-9]+(\.[0-9]+)*((a|b|rc)[0-9]+)?(\.post[0-9]+)?(\.dev[0-9]+)?(\+[a-z0-9]+(\.[a-z0-9]+)*)?"
)
_NONCE = re.compile(r"[0-9a-f]{32}")
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_REASON = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
_DIGITS = re.compile(r"[0-9]+")


def is_version(text: object) -> bool:
    """The contract's canonical release version (``releases/<v>``), digits fitting u64."""
    return (
        isinstance(text, str)
        and _VERSION.fullmatch(text) is not None
        and all(int(d) < _U64 for d in _DIGITS.findall(text.split("+", 1)[0]))
    )


def _whole(value: object) -> int | None:
    """A whole non-negative JSON number below 2**64 (``3.0`` counts, ``True`` does not)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 0 <= value < _U64 else None
    if isinstance(value, float) and value.is_integer() and 0 <= value < float(_U64):
        return int(value)
    return None


_MAX_DEPTH = 128  # serde_json's recursion limit: nesting of 128 levels or more is refused
# `str::trim` strips Unicode White_Space; Python's `str.strip` also strips \x1c-\x1f.
_RUST_WHITESPACE = (
    "\t\n\x0b\x0c\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def _nesting(text: str) -> int:
    """Deepest ``[``/``{`` nesting outside strings (a cheap scan, so parsing never recurses)."""
    depth = deepest = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif ch in "]}":
            depth -= 1
    return deepest


def _has_lone_surrogate(value: object) -> bool:
    """A ``\\ud800``-style escape that is not half of a pair: serde_json refuses it."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if any("\ud800" <= ch <= "\udfff" for ch in item):
                return True
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _loads(text: str) -> object:
    """``json.loads`` held to what serde_json accepts; ``ValueError`` for anything it refuses."""

    def refuse(token: str) -> object:
        raise ValueError(f"{token} is not JSON")

    def finite(token: str) -> float:
        number = float(token)
        if number in (float("inf"), float("-inf")):
            raise ValueError("number out of range")
        return number

    def integer(token: str) -> int:
        number = int(token)
        try:
            float(number)  # serde_json holds a big integer as f64 and refuses infinity
        except OverflowError as exc:
            raise ValueError("number out of range") from exc
        return number

    if _nesting(text) >= _MAX_DEPTH:
        raise ValueError("recursion limit exceeded")
    try:
        value = json.loads(text, parse_constant=refuse, parse_float=finite, parse_int=integer)
    except RecursionError as exc:
        raise ValueError("recursion limit exceeded") from exc
    if _has_lone_surrogate(value):
        raise ValueError("lone surrogate")
    return value


# ---------------------------------------------------------------- the switch record


@dataclass(frozen=True)
class SwitchRecord:
    nonce: str
    from_version: str
    to_version: str
    started_at: str
    gate_s: int
    attempt_n: int
    attempt_ready: str | None
    failures: int
    state: str
    reason: str | None
    held_since: str | None

    @property
    def unconfirmed(self) -> bool:
        return self.state in _UNCONFIRMED


@dataclass(frozen=True)
class RecordRead:
    """What reading ``switch.json`` found: ``absent``, ``unreadable`` or ``record``."""

    kind: str
    record: SwitchRecord | None = None
    why: str = ""


def _need_string(obj: dict[str, Any], key: str) -> str:
    if key not in obj:
        raise ValueError(f"`{key}` is missing")
    value = obj[key]
    if not isinstance(value, str):
        raise ValueError(f"`{key}` is not a string")
    return value


def _need_int(obj: dict[str, Any], key: str, minimum: int) -> int:
    if key not in obj:
        raise ValueError(f"`{key}` is missing")
    number = _whole(obj[key])
    if number is None:
        raise ValueError(f"`{key}` is not a non-negative integer")
    if number < minimum:
        raise ValueError(f"`{key}` is below {minimum}")
    return number


def _check_pairings(rec: SwitchRecord) -> None:
    reason = rec.reason
    if rec.state in ("pending", "confirmed") and reason is not None:
        raise ValueError(f"`{rec.state}` carries a reason")
    if rec.state == "rolled-back" and reason is None:
        raise ValueError("`rolled-back` has no reason")
    if rec.state == "held" and reason not in ("gate-timeout", "rollback-refused"):
        raise ValueError("`held` needs reason gate-timeout or rollback-refused")
    if rec.state == "held" and rec.held_since is None:
        raise ValueError("`held` has no `held_since`")
    if rec.state != "held" and rec.held_since is not None:
        raise ValueError("`held_since` outside `held`")
    if reason in ("gate-timeout", "rollback-refused") and rec.state != "held":
        raise ValueError("a held reason outside `held`")
    rollback_reasons = ("aborted", "unrecorded-rollback", "crash-loop", "startup-hang")
    if reason in (*rollback_reasons, "operator-rollback") and rec.state != "rolled-back":
        raise ValueError("a rollback reason outside `rolled-back`")
    if reason == "aborted" and rec.attempt_n != 0:
        raise ValueError("`aborted` with an attempt opened")
    if reason == "unrecorded-rollback" and rec.attempt_n == 0:
        raise ValueError("`unrecorded-rollback` with no attempt opened")


def parse_record(text: str) -> SwitchRecord:
    """Parse and check one record against ``switch-v1.schema.json``; ``ValueError`` if bad."""
    try:
        obj = _loads(text)
    except ValueError as exc:
        raise ValueError(f"does not parse as JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError("is not a JSON object")
    if "format" not in obj:
        raise ValueError("`format` is missing")
    if _whole(obj["format"]) != FORMAT:
        raise ValueError("`format` is not 1, a format this reader does not know")
    nonce = _need_string(obj, "nonce")
    if _NONCE.fullmatch(nonce) is None:
        raise ValueError("`nonce` is not 32 lowercase hex digits")
    versions = (_need_string(obj, "from"), _need_string(obj, "to"))
    for key, value in zip(("from", "to"), versions, strict=True):
        if not is_version(value):
            raise ValueError(f"`{key}` is not a release version")
    started_at = _need_string(obj, "started_at")
    if _TIMESTAMP.fullmatch(started_at) is None:
        raise ValueError("`started_at` is not an RFC 3339 UTC timestamp")
    gate_s = _need_int(obj, "gate_s", 1)
    failures = _need_int(obj, "failures", 0)
    attempt = obj.get("attempt")
    if not isinstance(attempt, dict):
        raise ValueError("`attempt` is missing or not an object")
    try:
        attempt_n = _need_int(attempt, "n", 0)
    except ValueError as exc:
        raise ValueError(f"attempt: {exc}") from exc
    if "ready" not in attempt:
        raise ValueError("`attempt.ready` is missing")
    ready = attempt["ready"]
    if ready is not None and ready not in ("ready", "load-inconclusive"):
        raise ValueError("`attempt.ready` is not null, ready or load-inconclusive")
    state = _need_string(obj, "state")
    if state not in _STATES:
        raise ValueError("`state` is not a known state")
    if "reason" not in obj:
        raise ValueError("`reason` is missing")
    reason = obj["reason"]
    if reason is not None and not (isinstance(reason, str) and _REASON.fullmatch(reason)):
        raise ValueError("`reason` is not null or a kebab-case reason")
    held_since = obj.get("held_since")
    if "held_since" in obj and not (
        isinstance(held_since, str) and _TIMESTAMP.fullmatch(held_since)
    ):
        raise ValueError("`held_since` is not an RFC 3339 UTC timestamp")
    record = SwitchRecord(
        nonce=nonce,
        from_version=versions[0],
        to_version=versions[1],
        started_at=started_at,
        gate_s=gate_s,
        attempt_n=attempt_n,
        attempt_ready=ready,
        failures=failures,
        state=state,
        reason=reason,
        held_since=held_since,
    )
    _check_pairings(record)
    return record


def read_record(home: Path) -> RecordRead:
    """Read ``switch.json``. Any read failure but "absent" is unreadable (fail closed)."""
    path = home / "switch.json"
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return RecordRead("absent")
    except OSError as exc:
        return RecordRead("unreadable", why=f"cannot be read: {exc}")
    try:
        # Lossy, like the Rust reader: a bad byte never changes how the rest classifies.
        return RecordRead("record", parse_record(data.decode("utf-8", errors="replace")))
    except ValueError as exc:
        return RecordRead("unreadable", why=str(exc))


# ---------------------------------------------------------------- the seal

SEAL_NAME = ".bh-release"


def read_seal(home: Path, version: str) -> dict[str, Any] | None:
    """The seal of ``releases/<version>`` when it is sealed, else ``None``.

    Sealed (docs/HOST-RUNTIME.md, "Releases"): ``releases/<version>`` is a real directory, not
    a symlink, and its ``.bh-release`` parses as a format-1 seal whose ``version`` is
    *version*. A directory without one is never run, switched to or pruned.
    """
    if not is_version(version):
        return None
    directory = home / "releases" / version
    try:
        if directory.is_symlink() or not directory.is_dir():
            return None
        seal = json.loads((directory / SEAL_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(seal, dict) or _whole(seal.get("format")) != FORMAT:
        return None
    return seal if seal.get("version") == version else None


# ---------------------------------------------------------------- the pointers


@dataclass(frozen=True)
class Pointer:
    """What a pointer symlink names: ``absent``, ``release`` (``releases/<v>``) or ``other``."""

    kind: str
    text: str = ""

    @property
    def release(self) -> str | None:
        return self.text if self.kind == "release" else None


def read_pointer(path: Path) -> Pointer:
    """What the link at *path* names. A link that exists but cannot be read raises ``OSError``,
    as the Rust reader errors (callers treat that as unknown, never as settled)."""
    try:
        text = os.readlink(path)
    except FileNotFoundError:
        return Pointer("absent")
    except OSError as exc:
        if exc.errno == errno.EINVAL:  # exists, but is not a symlink
            return Pointer("other", "not a symlink")
        raise
    prefix = "releases/"
    if text.startswith(prefix) and is_version(text[len(prefix) :]):
        return Pointer("release", text[len(prefix) :])
    return Pointer("other", text)


@dataclass(frozen=True)
class Snapshot:
    record: RecordRead
    current: Pointer
    previous: Pointer
    locked: bool = False  # read under the shared ``switch.lock``
    #: A pointer exists but could not be read; the record then reads as unreadable.
    pointer_unreadable: bool = False


def snapshot(home: Path, *, locked: bool = False) -> Snapshot:
    """Read the pointers, then the record (so a write between them is seen as a newer record).

    A pointer that exists but cannot be read makes the record unreadable: fail closed, the
    same answer the Rust reader gives, and never an exception.
    """
    try:
        current, previous = read_pointer(home / "current"), read_pointer(home / "previous")
    except OSError as exc:
        why = f"a pointer cannot be read: {exc}"
        return Snapshot(
            RecordRead("unreadable", why=why),
            Pointer("absent"),
            Pointer("absent"),
            locked,
            pointer_unreadable=True,
        )
    return Snapshot(read_record(home), current, previous, locked)


# ---------------------------------------------------------------- the reconcile table


@dataclass(frozen=True)
class Classification:
    """The reconcile row for one snapshot, as ``bh-host-launch status --json`` reports it."""

    row: str
    detail: str
    record_status: str
    record: SwitchRecord | None
    unconfirmed: bool
    locked: bool = False  # the snapshot was read under ``switch.lock``

    @property
    def needs_repair(self) -> bool:
        return self.row in _NEEDS_REPAIR

    @property
    def inconsistent(self) -> bool:
        return self.row == INCONSISTENT

    @property
    def frozen(self) -> bool:
        """An unconfirmed (``pending``/``held``) or unreadable switch: callers must refuse.

        This is the fail-closed answer the config freeze and the fleet guard act on; the
        "neither from nor to" row is reported, never repaired, and a ``pending`` or ``held``
        record there is still unconfirmed.
        """
        return self.unconfirmed


def classify_snapshot(snap: Snapshot) -> Classification:
    """Apply the reconcile table (``store.rs::plan``) to one snapshot. Pure."""
    return replace(_classify(snap), locked=snap.locked)


def _classify(snap: Snapshot) -> Classification:
    read = snap.record
    if read.kind == "absent":
        return Classification(NO_RECORD, "", "absent", None, False)
    if read.record is None:
        return Classification(UNREADABLE, read.why, "unreadable", None, True)
    rec = read.record
    current = snap.current.release
    on_from, on_to = current == rec.from_version, current == rec.to_version
    if not on_from and not on_to:
        detail = (
            f"`current` is {snap.current.text or 'absent'}, neither `from` ({rec.from_version}) "
            f"nor `to` ({rec.to_version}); someone moved it by hand"
        )
        return Classification(INCONSISTENT, detail, "ok", rec, rec.unconfirmed)
    if rec.state == "rolled-back":
        row = SETTLED if on_from else SET_CURRENT
    elif rec.state == "confirmed":
        row = SETTLED if snap.previous.release == rec.from_version else SET_PREVIOUS
    elif on_to:
        row = IN_PROGRESS
    else:
        # `current` = `from`: no attempt opened means the switch never ran (a `held` record
        # included, operator decision 2026-12-05); an attempt means an unrecorded rollback.
        row = ABORTED if rec.attempt_n == 0 else UNRECORDED_ROLLBACK
    return Classification(row, "", "ok", rec, rec.unconfirmed)


def classify(
    home: Path,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wait_s: float = 5.0,
) -> Classification:
    """Read the state under a shared ``switch.lock`` and classify it. Repairs nothing."""
    return classify_snapshot(_locked_snapshot(home, clock=clock, sleep=sleep, wait_s=wait_s))


_LOCK_POLL_S = 0.01


def _locked_snapshot(
    home: Path,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wait_s: float = 5.0,
) -> Snapshot:
    """One consistent read: every writer holds ``switch.lock`` exclusively while it writes.

    The shared lock is tried without blocking and retried until *wait_s* has passed on *clock*;
    then the read goes ahead unlocked (a writer stuck holding the lock must not hang a reader,
    and the fail-closed rows still hold). A missing or unopenable lock file (no writer has ever
    run, or a read-only home) also reads unlocked; this never creates the file.
    """
    try:
        fd = os.open(home / "switch.lock", os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
    except OSError:
        return snapshot(home)
    locked = False
    try:
        deadline = clock() + wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                locked = True
                break
            except BlockingIOError:
                if clock() >= deadline:
                    break
                sleep(_LOCK_POLL_S)
            except OSError:
                break
        return snapshot(home, locked=locked)
    finally:
        os.close(fd)  # closing releases the flock


# ---------------------------------------------------------------- repair by reconcile


@dataclass(frozen=True)
class RepairResult:
    ran: bool
    returncode: int | None
    command: tuple[str, ...]
    output: str = ""


Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def launcher_command(
    home: Path, snap: Snapshot | None = None, *, target: str | None = None
) -> tuple[str, str] | None:
    """``(program, argv0)`` that runs ``bh-host-launch``, or ``None`` when nothing can.

    ``$BH_HOME/launcher/bh-host-launch`` when present; else, once, the ``bin/bh`` of the
    release ``current`` names (the switch target when there is no ``current``: *target* for a
    ``switch`` the caller is about to run, else the record's ``to``) under the name
    ``bh-host-launch``, and only when that release is sealed (:func:`read_seal`).
    """
    launcher = home / "launcher" / LAUNCHER_NAME
    if os.path.lexists(launcher):
        return str(launcher), LAUNCHER_NAME
    snap = snap or snapshot(home)
    version = snap.current.release
    if version is None and target is not None and is_version(target):
        version = target
    if version is None and snap.record.record is not None:
        version = snap.record.record.to_version
    if version is None:
        return None
    fallback = home / "releases" / version / "bin" / "bh"
    try:
        found = fallback.is_file() and read_seal(home, version) is not None
    except OSError:  # e.g. PermissionError when releases/ cannot be searched
        return None
    return (str(fallback), LAUNCHER_NAME) if found else None


def repair(
    home: Path, snap: Snapshot | None = None, *, runner: Runner = subprocess.run, timeout: int = 300
) -> RepairResult:
    """Run ``bh-host-launch reconcile`` for ``home``. The only write path; it is Rust's.

    Never raises: a launcher that is missing, fails to start or exits non-zero is reported in
    the result, and the caller re-reads whatever is on disk.
    """
    found = launcher_command(home, snap)
    if found is None:
        return RepairResult(False, None, (), "no launcher and no release to run it from")
    program, argv0 = found
    command = (argv0, "reconcile")
    env = {**os.environ, "BH_HOME": str(home)}
    try:
        done = runner(
            # argv[0] is what the multicall shim dispatches on; the program is what runs.
            [argv0, "reconcile"],
            executable=program,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return RepairResult(True, None, command, f"{type(exc).__name__}: {exc}")
    return RepairResult(True, done.returncode, command, (done.stderr or done.stdout or "").strip())


@dataclass(frozen=True)
class Reading:
    """A classification, and the repair that preceded it when the first read needed one."""

    classification: Classification
    repair: RepairResult | None = None


def read(
    home: Path,
    *,
    runner: Runner = subprocess.run,
    repair_stale: bool = True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    wait_s: float = 5.0,
) -> Reading:
    """Classify ``home``; a row that needs repair is repaired by ``reconcile`` and re-read."""
    lock = {"clock": clock, "sleep": sleep, "wait_s": wait_s}
    snap = _locked_snapshot(home, **lock)
    first = classify_snapshot(snap)
    if not (repair_stale and first.needs_repair):
        return Reading(first)
    result = repair(home, snap, runner=runner)
    return Reading(classify(home, **lock), result)


# ---------------------------------------------------------------- runtime.json


@dataclass(frozen=True)
class RuntimeSettings:
    keep: int = 3
    gate_s: int = 600
    ready_timeout_s: int = 120
    max_failures: int = 3
    held_max: int = 3600
    frame_evidence_in_process: bool = False
    rollout_pull: bool = False
    rollout_max_unavailable: int = 1
    launcher_poll_s: int = 1
    launcher_stop_grace_s: int = 10
    launcher_backoff_s: int = 2
    launcher_backoff_max_s: int = 300
    launcher_burst_window_s: int = 60
    launcher_burst_threshold: int = 3
    launcher_burst_backoff_s: int = 2
    launcher_burst_backoff_max_s: int = 300
    warnings: tuple[str, ...] = field(default=(), compare=False)


_INT_KNOBS = (
    ("keep", "keep", 0),
    ("gate_s", "gate_s", 1),
    ("ready_timeout_s", "ready_timeout_s", 1),
    ("max_failures", "max_failures", 1),
    ("held_max", "held_max", 1),
)

# The ``launcher`` section, each an integer of at least 1; the backoff and burst seconds are
# at most ``MAX_BACKOFF_S`` (one day), and the Rust launcher saturates every use besides.
# The ``burst_*`` keys drive the crash-loop backoff outside a switch;
# the launcher's start history file is its own: Python never writes it (the daemon's runtime
# alerts only read it, :mod:`beadhive.host_runtime_alerts`).
_LAUNCHER_KNOBS = (
    "poll_s",
    "stop_grace_s",
    "backoff_s",
    "backoff_max_s",
    "burst_window_s",
    "burst_threshold",
    "burst_backoff_s",
    "burst_backoff_max_s",
)
MAX_BACKOFF_S = 86_400
_BOUNDED_LAUNCHER_KNOBS = frozenset(
    ("backoff_s", "backoff_max_s", "burst_window_s", "burst_backoff_s", "burst_backoff_max_s")
)


def parse_runtime(text: str | None) -> RuntimeSettings:
    """Parse ``runtime.json`` text (``None``: absent). Never raises; bad values are defaults."""
    defaults = RuntimeSettings()
    if text is None or not text.strip(_RUST_WHITESPACE):
        return defaults

    def ignored(why: str) -> RuntimeSettings:
        return replace(defaults, warnings=(f"runtime.json {why}; every setting is its default",))

    try:
        obj = _loads(text)
    except ValueError as exc:
        return ignored(f"does not parse as JSON: {exc}")
    if not isinstance(obj, dict):
        return ignored("is not a JSON object")
    if "format" in obj and _whole(obj["format"]) != FORMAT:
        return ignored("has a `format` other than 1")
    warnings: list[str] = []
    values: dict[str, Any] = {}

    def integer(
        src: dict[str, Any],
        key: str,
        path: str,
        attr: str,
        minimum: int,
        maximum: int | None = None,
    ) -> None:
        if key in src:
            number = _whole(src[key])
            if number is not None and number >= minimum and (maximum is None or number <= maximum):
                values[attr] = number
            else:
                bound = (
                    f"of at least {minimum}" if maximum is None else f"from {minimum} to {maximum}"
                )
                warnings.append(
                    f"runtime.json: `{path}` must be an integer {bound}; "
                    f"using the default {getattr(defaults, attr)}"
                )

    def boolean(src: dict[str, Any], key: str, path: str, attr: str) -> None:
        if key in src:
            if isinstance(src[key], bool):
                values[attr] = src[key]
            else:
                warnings.append(
                    f"runtime.json: `{path}` must be a boolean; "
                    f"using the default {str(getattr(defaults, attr)).lower()}"
                )

    def section(name: str) -> dict[str, Any]:
        found = obj.get(name)
        if found is None and name not in obj:
            return {}
        if isinstance(found, dict):
            return found
        warnings.append(f"runtime.json: `{name}` must be an object; using its defaults")
        return {}

    evidence, rollout = section("frame_evidence"), section("rollout")
    launcher = section("launcher")
    for key, attr, minimum in _INT_KNOBS:
        integer(obj, key, key, attr, minimum)
    boolean(evidence, "in_process", "frame_evidence.in_process", "frame_evidence_in_process")
    boolean(rollout, "pull", "rollout.pull", "rollout_pull")
    integer(rollout, "max_unavailable", "rollout.max_unavailable", "rollout_max_unavailable", 1)
    for key in _LAUNCHER_KNOBS:
        top = MAX_BACKOFF_S if key in _BOUNDED_LAUNCHER_KNOBS else None
        integer(launcher, key, f"launcher.{key}", f"launcher_{key}", 1, top)
    return replace(defaults, **values, warnings=tuple(warnings))


def read_runtime(home: Path) -> RuntimeSettings:
    """Read ``$BH_HOME/runtime.json``; every warning is logged on every read."""
    try:
        text = (home / "runtime.json").read_bytes().decode("utf-8", errors="replace")
    except FileNotFoundError:
        text = None
    except OSError as exc:
        settings = replace(
            RuntimeSettings(),
            warnings=(f"runtime.json cannot be read ({exc}); every setting is its default",),
        )
        log.warning("%s", settings.warnings[0])
        return settings
    settings = parse_runtime(text)
    for warning in settings.warnings:
        log.warning("%s", warning)
    return settings


def default_home(environ: Mapping[str, str] | None = None) -> Path:
    """``$BH_HOME``, else ``$WS_HOME`` (empty values skipped), else ``~/.beadhive``."""
    env = os.environ if environ is None else environ
    for name in ("BH_HOME", "WS_HOME"):
        if env.get(name):
            return Path(env[name]).expanduser()
    return Path("~/.beadhive").expanduser()
