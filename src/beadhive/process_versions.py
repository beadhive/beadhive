"""Which release each long-running bh process on this host actually runs (bh-3n5p1h).

``bh --version`` names the CLI only. A timer-driven heartbeat job, the session renewal, the
conformance job, the host daemon and the Frame Bridge each run whatever payload their unit
started, which may be an older release than the CLI (xeno-mac 2026-12: launchd agents on
0.42.5 under a 0.44.3 CLI rejected a new fleet key and failed conformance). Two local sources
name them:

* **process records** — each long-running process writes its own package version to
  ``$BH_HOME/processes/<role>.json`` when it starts (:func:`record`). A timer job's record says
  how long it stays current (``live_for_seconds``); a resident process's record is live while
  its pid is.
* **installed units** — the systemd user units and LaunchAgents bh generated, read for the
  release their program path runs (:func:`unit_versions`). This also names units that predate
  process records, which write none.

Both are compared with the installed CLI (:func:`stale`). A record or unit whose version cannot
be read is *unknown*, never stale: older processes publish no record, and that is not a
failure. The HQ-side evidence (signed beats, session evidence rows) already carries the release
the publishing process measured from its own install, which ``release-policy`` reads as the
frame's reader version (bh-lc2rv).
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import os
import plistlib
import re
import shlex
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

FORMAT = "beadhive-process-version/v1"
DIRECTORY = "processes"

_ROLE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_DIST_INFO = re.compile(r"^beadhive-(?P<version>[^-]+)\.dist-info$")


@dataclass(frozen=True)
class ProcessRecord:
    role: str
    version: str
    pid: int
    recorded_at: float
    live_for_seconds: float | None  # None: resident, live while its pid is
    executable: str
    entry: str
    started: str | None = None  # the pid's start identity, so a reused pid is not this process


@dataclass(frozen=True)
class UnitVersion:
    unit: str
    program: str
    version: str | None  # None: unknown (not a bh install bh can read)
    scope: str = "user"  # "system": a system unit outside bh's own config readers (report only)


@dataclass(frozen=True)
class Finding:
    kind: str  # "process" | "unit"
    name: str
    version: str | None
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


def installed_version() -> str | None:
    """The CLI's own package version (the reference every process is compared with)."""
    try:
        return importlib.metadata.version("beadhive")
    except importlib.metadata.PackageNotFoundError:
        return None


def _default_home() -> Path:
    from .config_consumer_ports import daemon_settings

    return Path(daemon_settings.home())


def _home(home: Path | None) -> Path:
    return home if home is not None else _default_home()


def record(
    role: str,
    *,
    live_for_seconds: float | None = None,
    home: Path | None = None,
    clock: Callable[[], float] = time.time,
    version: str | None = None,
    pid: int | None = None,
    started: str | None = None,
) -> Path | None:
    """Write this process's own version record; never raises (a record must never take a
    service down). Returns the path written, or ``None``."""
    if not _ROLE.match(role):
        return None
    try:
        directory = _home(home) / DIRECTORY
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        document = {
            "format": FORMAT,
            "role": role,
            "version": version or installed_version() or "",
            "pid": os.getpid() if pid is None else pid,
            "started": process_start(os.getpid()) if pid is None else started,
            "recorded_at": datetime.fromtimestamp(clock(), UTC).isoformat(),
            "live_for_seconds": live_for_seconds,
            "executable": sys.executable,
            "entry": sys.argv[0] if sys.argv else "",
        }
        path = directory / f"{role}.json"
        fd, tmp = tempfile.mkstemp(prefix=f".{role}-", dir=directory)
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(document, handle, sort_keys=True)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        return path
    except Exception:  # noqa: BLE001 — best effort by design
        return None


def _parse(document: object) -> ProcessRecord | None:
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        return None
    try:
        recorded = datetime.fromisoformat(str(document["recorded_at"]))
        if recorded.tzinfo is None:
            return None
        live_for = document.get("live_for_seconds")
        return ProcessRecord(
            role=str(document["role"]),
            version=str(document.get("version") or ""),
            pid=int(document["pid"]),
            recorded_at=recorded.timestamp(),
            live_for_seconds=None if live_for is None else float(live_for),
            started=str(document["started"]) if document.get("started") else None,
            executable=str(document.get("executable") or ""),
            entry=str(document.get("entry") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def read_records(home: Path | None = None) -> list[ProcessRecord]:
    """Every readable record; a malformed one is skipped."""
    try:
        directory = _home(home) / DIRECTORY
        paths = sorted(directory.glob("*.json"))
    except Exception:  # noqa: BLE001 — an unreadable BH_HOME has no records
        return []
    records = []
    for path in paths:
        try:
            parsed = _parse(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
        if parsed is not None:
            records.append(parsed)
    return records


def forget(role: str, *, home: Path | None = None, pid: int | None = None) -> None:
    """Remove this process's record on a clean exit (a later process reusing the pid must not
    look like it); never raises, and leaves a record another process has since written."""
    pid = os.getpid() if pid is None else pid
    with contextlib.suppress(Exception):
        path = _home(home) / DIRECTORY / f"{role}.json"
        parsed = _parse(json.loads(path.read_text()))
        if parsed is not None and parsed.pid == pid:
            path.unlink()


def process_start(pid: int) -> str | None:
    """The kernel's start time of ``pid`` (Linux ``/proc/<pid>/stat`` field 22), or ``None``
    where it cannot be read (macOS): a record then relies on :func:`forget` and the pid."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        return data.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def live(
    records: Iterable[ProcessRecord],
    *,
    now: float,
    alive: Callable[[int], bool] = pid_alive,
    start_of: Callable[[int], str | None] = process_start,
) -> list[ProcessRecord]:
    """The records still describing a running (or recently run, for a timer job) process. A
    resident record whose pid now belongs to a process with another start time is not."""
    current = []
    for item in records:
        if item.live_for_seconds is None:
            if not alive(item.pid):
                continue
            if item.started is not None and start_of(item.pid) not in (None, item.started):
                continue  # the pid was reused
            current.append(item)
        elif 0 <= now - item.recorded_at <= item.live_for_seconds:
            current.append(item)
    return current


# ---- installed units ---------------------------------------------------------------------


def _systemd_dir() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "systemd" / "user"


def _launchd_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


#: The factory Frame Bridge's system unit (``deploy/systemd/beadhive-frame-bridge@factory.
#: service``): its own env and account, so it writes no record bh can read; its unit is read
#: (never written) for the release its interpreter's env holds, report only.
SYSTEM_UNIT_GLOB = "beadhive-frame-bridge@*.service"


def _system_dir() -> Path:
    return Path("/etc/systemd/system")


def _systemd_program(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("ExecStart=") and stripped != "ExecStart=":
            try:
                words = shlex.split(stripped.partition("=")[2])
            except ValueError:
                return None
            return words[0] if words else None
    return None


def _launchd_program(data: bytes) -> str | None:
    try:
        payload = plistlib.loads(data)
    except Exception:  # noqa: BLE001 — an unreadable plist names no program
        return None
    argv = payload.get("ProgramArguments") if isinstance(payload, dict) else None
    if isinstance(argv, list) and argv and isinstance(argv[0], str):
        return argv[0]
    program = payload.get("Program") if isinstance(payload, dict) else None
    return program if isinstance(program, str) else None


def _installed_units(systemd_dir: Path, launchd_dir: Path) -> list[tuple[str, str]]:
    """``(unit file name, program path)`` for every bh-generated unit installed here."""
    found = []
    patterns = (("beadhive-*.service", "bh-*.service"), ("dev.beadhive.*.plist",))
    for directory, globs in ((systemd_dir, patterns[0]), (launchd_dir, patterns[1])):
        for pattern in globs:
            try:
                paths = sorted(directory.glob(pattern))
            except OSError:
                continue
            for path in paths:
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if path.suffix == ".plist":
                    program = _launchd_program(data)
                else:
                    program = _systemd_program(data.decode(errors="replace"))
                if program:
                    found.append((path.name, program))
    return found


def release_of(program: str) -> str | None:
    """The beadhive release ``program`` runs, read from the install it belongs to.

    A Python interpreter is read where it sits (a virtualenv's ``bin/python``; resolving it
    would land in the base interpreter). A console script is followed through its symlinks to
    the install it lives in. ``None`` when that is not a readable bh install (the Rust front
    door, a missing file)."""
    path = Path(program)
    if not path.is_absolute():
        return None
    if path.name == "bh-host-launch" and path.parent.name == "launcher":
        # A launcher-fronted unit (bh host runtime adopt) runs the release `current` names.
        path = path.parent.parent / "current" / "bin" / "bh"
    if not path.name.startswith("python"):
        try:
            path = Path(os.path.realpath(path))
        except OSError:
            return None
    root = path.parent.parent
    versions = set()
    for pattern in ("lib/python*/site-packages/beadhive-*.dist-info",):
        try:
            candidates = list(root.glob(pattern))
        except OSError:
            continue
        for candidate in candidates:
            match = _DIST_INFO.match(candidate.name)
            if match:
                versions.add(match.group("version"))
    return versions.pop() if len(versions) == 1 else None


def _system_units(directory: Path) -> list[tuple[str, str]]:
    found = []
    try:
        paths = sorted(directory.glob(SYSTEM_UNIT_GLOB))
    except OSError:
        return []
    for path in paths:
        try:
            program = _systemd_program(path.read_text(errors="replace"))
        except OSError:
            continue
        if program:
            found.append((path.name, program))
    return found


def unit_versions(
    *,
    systemd_dir: Path | None = None,
    launchd_dir: Path | None = None,
    system_dir: Path | None = None,
    release: Callable[[str], str | None] = release_of,
) -> list[UnitVersion]:
    units = _installed_units(systemd_dir or _systemd_dir(), launchd_dir or _launchd_dir())
    versions = [UnitVersion(name, program, release(program)) for name, program in units]
    versions += [
        UnitVersion(name, program, release(program), "system")
        for name, program in _system_units(system_dir or _system_dir())
    ]
    return versions


# ---- comparison --------------------------------------------------------------------------


def older(version: str | None, reference: str | None) -> bool | None:
    """``True`` when ``version`` is below ``reference``; ``None`` when either is unknown."""
    from packaging.version import InvalidVersion, Version

    if not version or not reference:
        return None
    try:
        return Version(version) < Version(reference)
    except InvalidVersion:
        return None


def stale(
    *,
    reference: str | None = None,
    records: Iterable[ProcessRecord] | None = None,
    units: Iterable[UnitVersion] | None = None,
    now: float | None = None,
    alive: Callable[[int], bool] = pid_alive,
) -> list[Finding]:
    """Every live process and installed unit running a release older than ``reference``
    (default: the installed CLI). Unknown versions are not findings."""
    reference = reference or installed_version()
    now = time.time() if now is None else now
    records = read_records() if records is None else records
    units = unit_versions() if units is None else units
    findings = []
    for item in live(records, now=now, alive=alive):
        if older(item.version, reference):
            findings.append(
                Finding(
                    "process",
                    item.role,
                    item.version,
                    f"pid {item.pid} runs {item.version} via {item.executable}",
                )
            )
    for unit in units:
        if older(unit.version, reference):
            findings.append(
                Finding("unit", unit.unit, unit.version, f"runs {unit.version} via {unit.program}")
            )
    return findings


def describe(findings: Iterable[Finding], reference: str | None) -> list[str]:
    """One line per finding, naming the process or unit and both versions."""
    return [
        f"{item.kind} {item.name} runs {item.version}, older than the installed CLI "
        f"{reference} ({item.detail}); regenerate or restart it"
        for item in findings
    ]


def stale_warnings(**kwargs) -> list[str]:
    """``bh doctor`` / ``bh host eligible`` lines; never raises."""
    try:
        reference = kwargs.pop("reference", None) or installed_version()
        return describe(stale(reference=reference, **kwargs), reference)
    except Exception:  # noqa: BLE001 — a report source must never take its caller down
        return []


def live_reader_versions(
    *,
    records: Iterable[ProcessRecord] | None = None,
    units: Iterable[UnitVersion] | None = None,
    now: float | None = None,
    alive: Callable[[int], bool] = pid_alive,
) -> list[tuple[str, str | None]]:
    """``(name, version)`` for every local reader of config: live processes and installed
    units. ``version`` is ``None`` when unknown."""
    now = time.time() if now is None else now
    records = read_records() if records is None else records
    units = unit_versions() if units is None else units
    readers: list[tuple[str, str | None]] = [
        (f"process {item.role}", item.version or None)
        for item in live(records, now=now, alive=alive)
    ]
    readers += [(f"unit {unit.unit}", unit.version) for unit in units if unit.scope == "user"]
    return readers
