"""``bh host runtime adopt`` / ``unadopt``: move a host onto the release pointer (bh-2x5kma).

Host runtime ADR, "Migration from today's layout", Decisions 4 and 10; the on-disk contract is
docs/HOST-RUNTIME.md ("Adoption"). Adopt, each step idempotent, so a second run repairs a host
whose unit an older ``bh host daemon install`` overwrote:

1. **Refusals first, before any write.** An unconfirmed or unreadable switch, and a ``current``
   that is not a ``releases/<v>`` link, refuse. On a **frame**, adoption needs ``current``
   sealed ``artifact_verified: true``, which staging sets only from a matching per-artifact
   catalog row plus an active manifest row (bh-do0bcq); otherwise a frame refuses and the
   message names that prerequisite
   (:data:`CATALOG_PREREQUISITE`); ``--allow-unverified-launcher`` is refused there too.
2. **The release.** ``current``'s release when there is one; otherwise the running version,
   staged (a no-op when already sealed) and then made the first pointer by
   ``bh-host-launch switch`` (Python never writes ``current``). On a non-frame host whose seal
   is ``artifact_verified: false``, ``--allow-unverified-launcher`` is required and recorded in
   that seal as ``allow_unverified_launcher: true`` (ADR Decision 10), so later promotions of
   the same release pass the launcher rule.
3. **The launcher.** ``launcher/bh-host-launch`` is installed from the release's ``bin/bh``
   under ``switch.lock`` **only when absent** (the first pointer's bootstrap usually installed
   it already); an existing launcher is never replaced, so a repair cannot undo
   ``launcher-restore``. Adopt writes nothing else in ``launcher/``.
4. **Links.** ``<bin>/<name>`` -> ``$BH_HOME/current/bin/<name>`` for every entry point the
   release has (``<bin>`` is ``BEADHIVE_INSTALL_DIR``, else ``$BH_HOME/bin``), and every
   existing ``~/.local/bin/<name>`` re-pointed to ``<bin>/<name>``. Whatever was there is moved
   aside as ``<name>.pre-adopt``.
5. **The daemon unit**, rendered to run the launcher with ``BH_UNIT_BIN_DIR`` = ``<bin>`` and an
   unconditional restart (systemd ``Restart=always``, launchd ``KeepAlive: true``), after the
   installed unit is backed up under ``$BH_HOME/adopt/``; installing it restarts the daemon once.

Everything adopt changed outside ``releases/`` and ``launcher/`` is recorded in
``$BH_HOME/adopt/adopt.json`` **before** it is changed, so a re-run finishes an interrupted
adopt and ``unadopt`` reverses a partial one. A repair (a record already exists) always reloads
and restarts the unit. ``unadopt`` restores the unit first (the backed-up unit exactly, or no
unit when there was none), then the links (``.pre-adopt`` renamed over the link adopt made). It
restores the pre-adopt install exactly and depends on it: it refuses, naming them, when the
restored unit's program or a restored link's target is gone, unless forced. It leaves
``current``, ``releases/`` and ``launcher/`` alone (Python never writes ``current``), and
overwrites nothing a human changed since: a link or unit that is no longer adopt's is left and
reported. The restored unit is left enabled and running whatever its state before adopt.

The ADR's step 4 (retiring the legacy beat timers for in-process evidence loops) does not run:
the in-process loops are deferred (``bh-nnh6f9``), and frames, the only hosts with those timers,
cannot adopt yet. Dispatch and Frame Bridge units are not re-rendered either (follow-up).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from . import host_runtime_launcher as launcher_files
from . import host_runtime_reader as reader

EXIT_OK, EXIT_REFUSED = 0, 1

RECORD_DIR = "adopt"
RECORD_NAME = "adopt.json"
RECORD_FORMAT = 1
ASIDE_SUFFIX = ".pre-adopt"

#: The entry points a release's ``bin/`` may hold (``crates/beadhive/src/lib.rs`` ``ENTRIES``,
#: ``service_launcher.ENTRY_POINTS``).
ENTRY_NAMES = ("bh", "bh-mcp", "bh-host-daemon", "beadlog", "beadhive-frame-bridge")

#: Why a frame cannot adopt yet (ADR Decision 10; the refusal names it).
CATALOG_PREREQUISITE = (
    "a frame adopts the launcher only from a release sealed artifact_verified: true, and that "
    "needs per-artifact catalog rows (hq_release_artifact: version, target, kind, sha256; host "
    "runtime ADR Decision 10, follow-up D14) with a row matching this host's wheel and an "
    "active manifest row, checked by bh host runtime stage; "
    "--allow-unverified-launcher is for non-frame hosts only"
)


DROPIN_NAME = "90-bh-host-runtime.conf"
# Unit directories that belong to a package or the runtime, not to the host: bh does not own a
# unit living there and a drop-in cannot make it adoptable.
_VENDOR_UNIT_ROOTS = ("/usr/lib/systemd", "/lib/systemd", "/run/systemd")
_OVERRIDE_KEYS = ("ExecStart", "Restart")


def vendor_unit_problem(unit: Path) -> str | None:
    """Why *unit* is not a unit bh may adopt: it lives under ``/usr/lib/systemd``,
    ``/lib/systemd`` or ``/run/systemd`` (a package's or the runtime's, not the host's)."""
    text = str(unit)
    for root in _VENDOR_UNIT_ROOTS:
        if text == root or text.startswith(root + "/"):
            return (
                f"the daemon unit {unit} lives under {root}, which a package or the runtime "
                "owns; bh adopts units in the host's own unit directory only"
            )
    return None


def later_dropin_overrides(unit: Path) -> list[str]:
    """Drop-ins of a systemd *unit* that sort after :data:`DROPIN_NAME` and set ``ExecStart=``
    or ``Restart=`` (systemd applies drop-ins in filename order, so they win). Each entry
    names the file and the setting. Empty for a launchd plist or when none override."""
    if unit.suffix == ".plist":
        return []
    directory = unit.with_name(unit.name + ".d")
    try:
        files = sorted(p for p in directory.iterdir() if p.suffix == ".conf" and p.is_file())
    except OSError:
        return []
    found = []
    for path in files:
        if path.name <= DROPIN_NAME:
            continue
        try:
            text = path.read_text(errors="replace")
        except OSError:
            continue
        keys = {
            line.split("=", 1)[0].strip()
            for line in text.splitlines()
            if "=" in line and not line.lstrip().startswith(("#", ";"))
        }
        for key in _OVERRIDE_KEYS:
            if key in keys:
                found.append(f"{path} sets {key}=")
    return found


class AdoptRefused(Exception):
    """A precondition does not hold; nothing (more) was written."""


class UnitBackend(Protocol):
    """The slice of a ``daemon_platform`` supervisor backend adopt drives."""

    name: str

    def path(self, key: Any) -> Path: ...

    def install(self, key: Any, *, force: bool = False) -> Any: ...

    def apply_unit(self, key: Any, content: bytes, *, force: bool = False) -> Any: ...

    def remove(self, key: Any) -> Any: ...

    def restart(self, key: Any) -> None: ...

    def installed_fronted(self, key: Any) -> bool: ...


@dataclass
class Seams:
    """Everything adopt reaches outside ``$BH_HOME``; :func:`default_seams` builds the real one.

    ``backend(launcher, bin_dir)`` returns the daemon's supervisor backend, launcher-fronted
    when *launcher* is set. ``launch(subcommand, args, target)`` runs ``bh-host-launch`` and
    returns its exit code and output.
    """

    key: Any
    backend: Callable[[str | None, str | None], UnitBackend]
    frame: bool
    running_version: str | None
    stage: Callable[[str], None]
    launch: Callable[[str, Sequence[str], str | None], tuple[int, str]]
    bin_dir: Path
    local_bin: Path
    clock: Callable[[], float] = time.time


@dataclass
class Result:
    action: str  # "adopted", "unadopted", "not-adopted"
    release: str | None = None
    unit: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "action": self.action,
            "release": self.release,
            "unit": self.unit,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------- the adoption record


def record_path(home: Path) -> Path:
    return home / RECORD_DIR / RECORD_NAME


def read_record(home: Path) -> dict[str, Any] | None:
    """The adoption record, ``None`` when this host has not adopted.

    Raises :class:`AdoptRefused` for a record that exists but does not read (fail closed:
    without it, unadopt cannot know what to restore)."""
    path = record_path(home)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise AdoptRefused(f"{path} cannot be read: {exc}") from None
    try:
        record = json.loads(text)
    except ValueError:
        record = None
    if (
        not isinstance(record, dict)
        or record.get("format") != RECORD_FORMAT
        or not isinstance(record.get("links"), list)
        or not isinstance(record.get("unit"), dict | None)
    ):
        raise AdoptRefused(f"{path} is not a format-{RECORD_FORMAT} adoption record")
    return record


def _write_record(home: Path, record: dict[str, Any]) -> None:
    directory = home / RECORD_DIR
    directory.mkdir(mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f"{RECORD_NAME}.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            launcher_files._fsync(handle.fileno())
        os.replace(tmp, directory / RECORD_NAME)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    launcher_files._fsync_dir(directory)


def _timestamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(seconds)))


# ---------------------------------------------------------------- the seal and the launcher


def admits_launcher(seal: dict[str, Any], *, frame: bool) -> bool:
    """The launcher rule (``record.rs`` ``admits_launcher``)."""
    if seal.get("artifact_verified") is True:
        return True
    return seal.get("allow_unverified_launcher") is True and not frame


def _allow_in_seal(home: Path, version: str, seal: dict[str, Any]) -> None:
    """Record ``allow_unverified_launcher: true`` in ``releases/<version>``'s seal, under its
    install lock, atomically. Every other field is kept as staged."""
    from . import host_runtime_stage as stage

    releases = home / "releases"
    try:
        with stage.install_lock(releases, version):
            current = reader.read_seal(home, version)
            if current is None:
                raise AdoptRefused(f"releases/{version} is no longer sealed")
            stage.write_seal(releases / version, {**current, "allow_unverified_launcher": True})
    except stage.StageRefused as exc:
        raise AdoptRefused(str(exc)) from None


def install_launcher(home: Path, version: str) -> str:
    """Install ``launcher/bh-host-launch`` from ``releases/<version>/bin/bh`` **only when it is
    absent**, under ``switch.lock``. An existing launcher is never replaced: it is the bootstrap
    launcher, a promoted one, or one ``launcher-restore`` put back, and adopt's repair must not
    undo a restore. Under the lock it re-checks that ``current`` still names *version* and no
    switch is unconfirmed, so a switch that landed since adopt read the state is not raced."""
    source = home / "releases" / version / "bin" / "bh"
    directory = home / "launcher"
    if directory.is_symlink():
        raise AdoptRefused(f"{directory} is a symlink; refusing to write through it")
    launcher = directory / reader.LAUNCHER_NAME
    try:
        lock = launcher_files._SwitchLock(
            home, wait_s=launcher_files.LOCK_WAIT_S, clock=time.monotonic, sleep=time.sleep
        )
        with lock:
            snap = reader.snapshot(home)
            found = reader.classify_snapshot(snap)
            if snap.current.release != version or found.unconfirmed:
                raise AdoptRefused(
                    f"the release pointer moved while adopting (current is "
                    f"{snap.current.text or 'absent'}, switch {found.record_status}); re-run adopt"
                )
            if os.path.lexists(launcher):
                return "kept"
            if source.is_symlink() or not source.is_file():
                raise AdoptRefused(
                    f"{source} is not a regular file; release {version} has no launcher"
                )
            directory.mkdir(exist_ok=True)
            launcher_files._replace(
                directory / f"{reader.LAUNCHER_NAME}.new", launcher, source.read_bytes(), 0o755
            )
    except launcher_files.RestoreRefused as exc:
        raise AdoptRefused(str(exc)) from None
    return "installed"


# ---------------------------------------------------------------- links


def _aside(path: Path) -> Path:
    return path.with_name(path.name + ASIDE_SUFFIX)


def _tmp_link(path: Path) -> Path:
    return path.with_name(f".{path.name}.adopt.new")


def _symlink(path: Path, target: str) -> None:
    """Point *path* at *target* atomically (a temporary link renamed over it)."""
    tmp = _tmp_link(path)
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    os.symlink(target, tmp)
    os.replace(tmp, path)


def _is_link_to(path: Path, target: str) -> bool:
    try:
        return path.is_symlink() and os.readlink(path) == target
    except OSError:
        return False


def _adopt_link(path: Path, target: str, record: dict[str, Any], save: Callable[[], None]) -> None:
    """Make *path* a link to *target*, moving what was there aside first.

    The record entry is written **before** the move, so an adopt interrupted anywhere in this
    step is finished by the next run: an entry whose ``.pre-adopt`` does not exist yet means the
    move never happened, so what sits at *path* is still the original and is moved now."""
    entries = record["links"]
    entry = next((e for e in entries if e.get("path") == str(path)), None)
    if _is_link_to(path, target):
        return
    aside = _aside(path)
    if entry is None:
        if os.path.lexists(path):
            if os.path.lexists(aside):
                raise AdoptRefused(f"{aside} already exists; refusing to overwrite it")
            entries.append({"path": str(path), "target": target, "aside": str(aside)})
        else:
            entries.append({"path": str(path), "target": target, "aside": None})
        save()
        entry = entries[-1]
    if os.path.lexists(path):
        if entry.get("aside") and not os.path.lexists(aside):
            # The record was written but the move did not happen: finish it.
            os.rename(path, aside)
        elif not path.is_symlink():
            # The original is already aside (or nothing was there), and something replaced
            # adopt's link since with a real file: never overwrite a file silently.
            raise AdoptRefused(
                f"{path} was adopted, but is now a regular file; move it away and retry"
            )
    _symlink(path, target)


def _unadopt_link(entry: dict[str, Any], notes: list[str]) -> None:
    path = Path(str(entry.get("path")))
    target = str(entry.get("target"))
    aside = entry.get("aside")
    with contextlib.suppress(FileNotFoundError):
        _tmp_link(path).unlink()  # a temporary an interrupted adopt left behind
    if _is_link_to(path, target):
        path.unlink()
    elif os.path.lexists(path):
        if aside and os.path.lexists(aside):
            notes.append(f"{path} changed since adopt (not the link adopt made); left as it is")
        # Otherwise the original never moved (an interrupted adopt) or was put back already.
        return
    if aside and os.path.lexists(aside):
        os.rename(aside, path)


def _link_target(path: Path) -> Path | None:
    """Where the link at *path* points (resolved against its directory), or ``None``."""
    try:
        text = os.readlink(path)
    except OSError:
        return None
    return path.parent / text


def missing_for_unadopt(home: Path, record: dict[str, Any]) -> list[str]:
    """What the pre-adopt install still needs and no longer has: the restored unit's program
    and every restored link's target. ``unadopt`` restores that install exactly, so it refuses
    while anything here is missing (unless forced)."""
    from . import daemon_platform

    missing: list[str] = []
    unit = record.get("unit")
    backup = unit.get("backup") if isinstance(unit, dict) else None
    if backup:
        try:
            data = Path(str(backup)).read_bytes()
        except OSError:
            data = None
        if data is not None:
            path = Path(str(unit.get("path")))
            if path.suffix == ".plist":
                program = daemon_platform.launchd_program(data)
            else:
                program = daemon_platform.systemd_program(data.decode(errors="replace"))
            # A bare name is found on the unit's PATH, which this check cannot see: skip it. A
            # program reached through one of adopt's own links (~/.local/bin/bh-host-daemon) is
            # checked below, by its .pre-adopt target.
            if program and os.path.isabs(program) and not os.path.exists(program):
                missing.append(f"the pre-adopt unit's program {program}")
    for entry in record["links"]:
        aside = entry.get("aside")
        if not aside or not Path(aside).is_symlink():
            continue
        target = _link_target(Path(aside))
        if target is not None and not os.path.exists(target):
            missing.append(f"{entry.get('path')}'s pre-adopt target {os.readlink(aside)}")
    return missing


# ---------------------------------------------------------------- adopt


def _same_dir(a: Path, b: Path) -> bool:
    try:
        return os.path.realpath(a) == os.path.realpath(b)
    except OSError:
        return False


def adopt(home: Path, seams: Seams, *, allow_unverified_launcher: bool = False) -> Result:
    """Move this host onto the release pointer (see the module doc)."""
    if not home.is_dir():
        raise AdoptRefused(f"{home} is not a directory (set BH_HOME)")
    record = read_record(home)
    snap = reader.snapshot(home)
    if seams.frame:
        version = snap.current.release
        seal = reader.read_seal(home, version) if version else None
        if allow_unverified_launcher or seal is None or seal.get("artifact_verified") is not True:
            raise AdoptRefused(f"this host is a frame: {CATALOG_PREREQUISITE}")
    found = reader.classify_snapshot(snap)
    if found.row == reader.UNREADABLE:
        raise AdoptRefused(f"the switch record is unreadable ({found.detail}); see status")
    if found.unconfirmed:
        raise AdoptRefused(
            "a switch is unconfirmed (pending or held); confirm or roll it back first"
        )
    if found.inconsistent or snap.current.kind == "other":
        raise AdoptRefused(
            f"current is not a releases/<v> link ({snap.current.text}); see bh host runtime status"
        )

    notes: list[str] = []
    version = snap.current.release
    first_pointer = version is None
    if first_pointer:
        version = seams.running_version
        if not version or not reader.is_version(version):
            raise AdoptRefused(
                f"no current and the running version ({version}) is not a release version; "
                "stage and switch to a release first"
            )
        seams.stage(version)
    seal = reader.read_seal(home, version)
    if seal is None:
        raise AdoptRefused(f"releases/{version} is not sealed")
    if not admits_launcher(seal, frame=seams.frame):
        if not allow_unverified_launcher:
            raise AdoptRefused(
                f"the seal of {version} is artifact_verified: false (staging found no matching "
                "per-artifact catalog "
                "row), so its launcher is trusted on build provenance alone; pass "
                "--allow-unverified-launcher to adopt it on this non-frame host"
            )
        _allow_in_seal(home, version, seal)
        notes.append(f"recorded allow_unverified_launcher: true in the seal of {version}")
    if first_pointer:
        code, output = seams.launch("switch", [version], version)
        if code != 0:
            raise AdoptRefused(f"bh-host-launch switch {version} exited {code}: {output}")
        notes.append(f"current -> releases/{version} (first pointer)")
    if install_launcher(home, version) == "installed":
        notes.append(f"launcher/{reader.LAUNCHER_NAME} installed from {version}'s bin/bh")
    else:
        notes.append(f"launcher/{reader.LAUNCHER_NAME} already present: kept as it is")

    launcher_path = str(home / "launcher" / reader.LAUNCHER_NAME)
    repairing = record is not None
    if record is None:
        record = {
            "format": RECORD_FORMAT,
            "adopted_at": _timestamp(seams.clock()),
            "release": version,
            "bin_dir": str(seams.bin_dir),
            "local_bin": str(seams.local_bin),
            "launcher": launcher_path,
            "unit": None,
            "links": [],
            "created_bin_dir": not os.path.lexists(seams.bin_dir),
        }
    else:
        record["release"] = version
        notes.append("already adopted: repairing")
    bin_dir = Path(record["bin_dir"])
    local_bin = Path(record["local_bin"])

    def save() -> None:
        _write_record(home, record)

    save()
    bin_dir.mkdir(parents=True, exist_ok=True)
    linked = []
    for name in ENTRY_NAMES:
        if not (home / "releases" / version / "bin" / name).exists():
            continue
        _adopt_link(bin_dir / name, str(home / "current" / "bin" / name), record, save)
        linked.append(name)
    if not _same_dir(local_bin, bin_dir):
        recorded = {str(e.get("path")) for e in record["links"]}
        for name in linked:
            path = local_bin / name
            # An existing link, or one an interrupted adopt already moved aside.
            if os.path.lexists(path) or str(path) in recorded:
                _adopt_link(path, str(bin_dir / name), record, save)

    backend = seams.backend(launcher_path, str(bin_dir))
    unit = backend.path(seams.key)
    problem = vendor_unit_problem(unit)
    if problem:
        raise AdoptRefused(problem)
    overrides = later_dropin_overrides(unit)
    if overrides:
        raise AdoptRefused(
            f"a later-sorting systemd drop-in overrides the launcher unit (it sorts after "
            f"{DROPIN_NAME}): {'; '.join(overrides)}; remove or rename it, then adopt again"
        )
    if record["unit"] is None:
        backup = None
        if unit.is_file():
            backups = home / RECORD_DIR / "units"
            backups.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup = backups / unit.name
            shutil.copy2(unit, backup)
        record["unit"] = {
            "backend": backend.name,
            "path": str(unit),
            "backup": str(backup) if backup else None,
        }
        save()
    # A repair always reloads and restarts the unit: an earlier adopt may have written the
    # unit file and then failed to reload, leaving the supervisor on the old definition.
    backend.install(seams.key, force=repairing or not record.get("applied"))
    if not record.get("applied"):
        record["applied"] = True
        save()
    return Result("adopted", version, str(unit), notes)


# ---------------------------------------------------------------- unadopt


# ``tempfile.mkstemp`` names: the prefix, then eight characters from [a-z0-9_].
_RECORD_TEMPORARY = re.compile(rf"{re.escape(RECORD_NAME)}\.[a-z0-9_]{{8}}")


def _is_record_shaped(path: Path) -> bool:
    """Whether *path* reads as a complete adoption record (a copy someone made by hand)."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(record, dict)
        and record.get("format") == RECORD_FORMAT
        and isinstance(record.get("links"), list)
        and isinstance(record.get("unit"), dict | None)
    )


def _is_record_temporary(entry: Path) -> bool:
    """A regular file shaped exactly like the record's own ``mkstemp`` temporaries and not a
    complete record, so a hand-made ``adopt.json.bak`` or ``adopt.json.20261206`` (possibly the
    only copy of a lost record) never matches."""
    return (
        _RECORD_TEMPORARY.fullmatch(entry.name) is not None
        and entry.is_file()
        and not entry.is_symlink()
        and not _is_record_shaped(entry)
    )


def not_adopted(home: Path) -> Result:
    """``unadopt`` on a host with no adoption record: nothing to restore.

    An ``adopt/`` left by an adopt interrupted before its first record landed holds at most
    ``adopt.json.<mkstemp suffix>`` temporaries (the record is written before anything else), so
    only such an ``adopt/`` is removed. Anything else in it (``units/``, the only copy of the
    pre-adopt unit when the record itself was lost) is kept, and unadopt refuses naming it."""
    leftover = home / RECORD_DIR
    if leftover.is_symlink() or not leftover.is_dir():
        return Result("not-adopted", notes=["this host has not adopted the release pointer"])
    kept = sorted(entry.name for entry in leftover.iterdir() if not _is_record_temporary(entry))
    if kept:
        raise AdoptRefused(
            f"{record_path(home)} is missing but {leftover} still holds "
            + ", ".join(kept)
            + "; it may be the only copy of the pre-adopt unit, so nothing was removed. "
            "Restore the record, or recover the unit from it by hand"
        )
    shutil.rmtree(leftover)
    return Result("not-adopted", notes=["this host has not adopted the release pointer"])


def unadopt(home: Path, seams: Seams, *, force: bool = False) -> Result:
    """Reverse :func:`adopt`: the unit, then the links (see the module doc).

    It restores the pre-adopt install exactly and depends on it still being there: when the
    restored unit's program or a restored link's target is gone, it refuses naming them
    (nothing written) unless *force*. A recorded unit backup that is missing always refuses."""
    record = read_record(home)
    if record is None:
        return not_adopted(home)
    notes: list[str] = []
    unit = record.get("unit")
    backup = unit.get("backup") if isinstance(unit, dict) else None
    if backup and not Path(str(backup)).is_file():
        raise AdoptRefused(
            f"the pre-adopt unit backup {backup} is missing; unadopt cannot restore the unit"
        )
    missing = missing_for_unadopt(home, record)
    if missing and not force:
        raise AdoptRefused(
            "the pre-adopt install is no longer complete, so restoring it would leave the host "
            "without a working daemon or bh: missing " + "; ".join(missing) + ". Reinstall it, "
            "or pass --force to restore anyway"
        )
    notes.extend(f"restored although missing: {item}" for item in missing)
    unit_path = None
    if isinstance(unit, dict):
        unit_path = str(unit.get("path"))
        backend = seams.backend(None, None)
        if Path(unit_path) != backend.path(seams.key):
            raise AdoptRefused(
                f"the adopted unit {unit_path} is not this host's daemon unit "
                f"({backend.path(seams.key)}); refusing to guess"
            )
        if backup:
            backend.apply_unit(seams.key, Path(str(backup)).read_bytes(), force=True)
            notes.append(f"restored {unit_path} from its pre-adopt backup")
        elif backend.installed_fronted(seams.key):
            backend.remove(seams.key)
            notes.append(f"removed {unit_path} (there was no daemon unit before adopt)")
        elif Path(unit_path).exists():
            notes.append(f"{unit_path} no longer runs the launcher; left as it is")
    for entry in reversed(record["links"]):
        _unadopt_link(entry, notes)
    if record.get("created_bin_dir") and record.get("bin_dir"):
        with contextlib.suppress(OSError):  # only when empty: nothing but adopt's links
            Path(str(record["bin_dir"])).rmdir()
    if backup and isinstance(unit, dict):
        # The unit was restored (and restarted) before the links: restart it once more now, so
        # a program it reaches through a restored link (~/.local/bin/bh-host-daemon) runs the
        # pre-adopt install, not current through adopt's link.
        backend.restart(seams.key)
        notes.append(f"restarted {unit_path} with the pre-adopt links in place")
    shutil.rmtree(home / RECORD_DIR)
    notes.append("current, releases/ and launcher/ are kept; bh host runtime adopt re-adopts")
    return Result("unadopted", record.get("release"), unit_path, notes)


# ---------------------------------------------------------------- doctor


def _current_allows_unverified_launcher(home: Path) -> bool:
    """Whether the release ``current`` names has ``allow_unverified_launcher: true`` in its
    seal, so a repair adopt needs the flag again."""
    try:
        named = reader.read_pointer(home / "current").release
        seal = reader.read_seal(home, named) if named else None
    except OSError:
        return False
    return (seal or {}).get("allow_unverified_launcher") is True


def unit_warnings(home: Path) -> list[str]:
    """``bh doctor``: an adopted host whose daemon unit no longer runs the launcher (an older
    bh's ``bh host daemon install`` cannot know about adoption and overwrites it), or no longer
    restarts it unconditionally. Empty on a host that has not adopted."""
    from . import daemon_platform

    try:
        record = read_record(home)
    except AdoptRefused as exc:
        return [f"host runtime adoption record: {exc}"]
    unit = (record or {}).get("unit")
    if not isinstance(unit, dict) or not unit.get("path"):
        return []
    path = Path(str(unit["path"]))
    problem = vendor_unit_problem(path)
    if problem:
        return [f"adopted host runtime: {problem}"]
    overrides = later_dropin_overrides(path)
    if overrides:
        return [
            f"adopted host runtime: a later-sorting systemd drop-in overrides the daemon unit "
            f"(it sorts after {DROPIN_NAME}): {'; '.join(overrides)}; remove or rename it"
        ]
    fix = "run `bh host runtime adopt` to repair it"
    # adopt refuses the flag on a frame, so advise it only on a non-frame host.
    if _current_allows_unverified_launcher(home) and not _frame():
        fix = "run `bh host runtime adopt --allow-unverified-launcher` to repair it"
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return [f"adopted host runtime: the daemon unit {path} is missing; {fix}"]
    except OSError as exc:
        return [f"adopted host runtime: the daemon unit {path} cannot be read ({exc})"]
    if not daemon_platform.unit_launcher_fronted(path, data):
        return [
            f"adopted host runtime: the daemon unit {path} no longer runs the launcher "
            f"({daemon_platform.LAUNCHER_NAME}); an older bh's `bh host daemon install` "
            f"overwrote it; {fix}"
        ]
    if not daemon_platform.unit_restarts_unconditionally(path, data):
        return [
            f"adopted host runtime: the daemon unit {path} does not restart unconditionally "
            f"(systemd Restart=always, launchd KeepAlive true); {fix}"
        ]
    return []


# ---------------------------------------------------------------- the real seams


def _frame() -> bool:
    from . import host

    try:
        return host.frame_enrolled()
    except Exception:  # noqa: BLE001 - a host config that cannot be read counts as a frame
        return True


def _launch(home: Path) -> Callable[[str, Sequence[str], str | None], tuple[int, str]]:
    import subprocess

    def run(subcommand: str, args: Sequence[str], target: str | None) -> tuple[int, str]:
        found = reader.launcher_command(home, target=target)
        if found is None:
            return 1, "no launcher and no sealed release to run it from"
        program, argv0 = found
        try:
            done = subprocess.run(
                [argv0, subcommand, *args],
                executable=program,
                env={**os.environ, "BH_HOME": str(home)},
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, f"cannot run {program}: {exc}"
        out = "\n".join(p.strip() for p in (done.stderr, done.stdout) if p and p.strip())
        return int(done.returncode), out

    return run


def _backend_factory() -> Callable[[str | None, str | None], UnitBackend]:
    from . import daemon_platform, daemon_supervisor

    name = daemon_supervisor._platform_backend_name()
    classes = {
        "systemd-user": daemon_platform.SystemdUserSupervisorBackend,
        "launchagent": daemon_platform.LaunchAgentSupervisorBackend,
    }
    if name not in classes:
        raise AdoptRefused(
            f"the {name} supervisor is not managed by bh; adopt renders systemd --user and "
            "LaunchAgent daemon units only"
        )
    cls = classes[name]

    def build(launcher: str | None, bin_dir: str | None) -> UnitBackend:
        return cls(launcher=launcher, unit_bin_dir=bin_dir)

    return build


def bin_dir_for(home: Path, environ: dict[str, str] | None = None) -> Path:
    """``<bin>``: ``BEADHIVE_INSTALL_DIR`` when the standalone installer used one, else
    ``$BH_HOME/bin``."""
    env = os.environ if environ is None else environ
    configured = (env.get("BEADHIVE_INSTALL_DIR") or "").strip()
    return Path(configured).expanduser() if configured else home / "bin"


def default_seams(home: Path, *, wheel: Path | None = None) -> Seams:
    from . import host_runtime_stage, process_versions
    from .daemon_local_state import current_daemon_key

    def stage(version: str) -> None:
        try:
            host_runtime_stage.stage(
                home, version, host_runtime_stage.default_seams(wheel=wheel), warn=_warn
            )
        except host_runtime_stage.StageRefused as exc:
            raise AdoptRefused(f"staging {version} refused: {exc}") from None

    return Seams(
        key=current_daemon_key(),
        backend=_backend_factory(),
        frame=_frame(),
        running_version=process_versions.installed_version(),
        stage=stage,
        launch=_launch(home),
        bin_dir=bin_dir_for(home),
        local_bin=Path(os.path.expanduser("~/.local/bin")),
    )


def _warn(line: str) -> None:
    print(line, file=sys.stderr)
