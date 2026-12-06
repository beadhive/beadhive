"""``bh host runtime adopt`` / ``unadopt``: move a host onto the release pointer (bh-2x5kma).

Host runtime ADR, "Migration from today's layout", Decisions 4 and 10; the on-disk contract is
docs/HOST-RUNTIME.md ("Adoption"). Adopt, each step idempotent, so a second run repairs a host
whose unit an older ``bh host daemon install`` overwrote:

1. **Refusals first, before any write.** An unconfirmed or unreadable switch, and a ``current``
   that is not a ``releases/<v>`` link, refuse. On a **frame**, adoption needs ``current``
   sealed ``artifact_verified: true``, which needs per-artifact catalog rows that do not exist
   yet, so a frame refuses and the message names that prerequisite
   (:data:`CATALOG_PREREQUISITE`); ``--allow-unverified-launcher`` is refused there too.
2. **The release.** ``current``'s release when there is one; otherwise the running version,
   staged (a no-op when already sealed) and then made the first pointer by
   ``bh-host-launch switch`` (Python never writes ``current``). On a non-frame host whose seal
   is ``artifact_verified: false``, ``--allow-unverified-launcher`` is required and recorded in
   that seal as ``allow_unverified_launcher: true`` (ADR Decision 10), so later promotions of
   the same release pass the launcher rule.
3. **The launcher.** ``launcher/bh-host-launch`` is made equal to the release's ``bin/bh``
   under ``switch.lock`` (the bootstrap launcher usually already is), keeping a replaced one as
   ``bh-host-launch.previous``. Adopt writes nothing else in ``launcher/``.
4. **Links.** ``<bin>/<name>`` -> ``$BH_HOME/current/bin/<name>`` for every entry point the
   release has (``<bin>`` is ``BEADHIVE_INSTALL_DIR``, else ``$BH_HOME/bin``), and every
   existing ``~/.local/bin/<name>`` re-pointed to ``<bin>/<name>``. Whatever was there is moved
   aside as ``<name>.pre-adopt``.
5. **The daemon unit**, rendered to run the launcher with ``BH_UNIT_BIN_DIR`` = ``<bin>`` and an
   unconditional restart (systemd ``Restart=always``, launchd ``KeepAlive: true``), after the
   installed unit is backed up under ``$BH_HOME/adopt/``; installing it restarts the daemon once.

Everything adopt changed outside ``releases/`` and ``launcher/`` is recorded in
``$BH_HOME/adopt/adopt.json`` **before** it is changed, so ``unadopt`` reverses a partial adopt
too. ``unadopt`` puts the links back (``.pre-adopt`` renamed over the link adopt made), then the
unit: the backed-up unit exactly, or no unit when there was none. It leaves ``current``,
``releases/`` and ``launcher/`` alone (Python never writes ``current``), and refuses nothing a
human changed since: a link or unit that is no longer adopt's is left and reported.

The ADR's step 4 (retiring the legacy beat timers for in-process evidence loops) does not run:
the in-process loops are deferred (``bh-nnh6f9``), and frames, the only hosts with those timers,
cannot adopt yet. Dispatch and Frame Bridge units are not re-rendered either (follow-up).
"""

from __future__ import annotations

import contextlib
import json
import os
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
    "runtime ADR Decision 10, follow-up D14), which the catalog does not hold yet; "
    "--allow-unverified-launcher is for non-frame hosts only"
)


class AdoptRefused(Exception):
    """A precondition does not hold; nothing (more) was written."""


class UnitBackend(Protocol):
    """The slice of a ``daemon_platform`` supervisor backend adopt drives."""

    name: str

    def path(self, key: Any) -> Path: ...

    def install(self, key: Any) -> Any: ...

    def apply_unit(self, key: Any, content: bytes) -> Any: ...

    def remove(self, key: Any) -> Any: ...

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
    """Make ``launcher/bh-host-launch`` equal ``releases/<version>/bin/bh`` under
    ``switch.lock``; a replaced launcher is kept as ``bh-host-launch.previous``."""
    source = home / "releases" / version / "bin" / "bh"
    if source.is_symlink() or not source.is_file():
        raise AdoptRefused(f"{source} is not a regular file; release {version} has no launcher")
    directory = home / "launcher"
    if directory.is_symlink():
        raise AdoptRefused(f"{directory} is a symlink; refusing to write through it")
    directory.mkdir(exist_ok=True)
    name = reader.LAUNCHER_NAME
    launcher = directory / name
    data = source.read_bytes()
    try:
        lock = launcher_files._SwitchLock(
            home, wait_s=launcher_files.LOCK_WAIT_S, clock=time.monotonic, sleep=time.sleep
        )
        with lock:
            if launcher.is_file() and not launcher.is_symlink():
                if launcher.read_bytes() == data:
                    return "unchanged"
                launcher_files._replace(
                    directory / f"{name}.previous.new",
                    directory / f"{name}.previous",
                    launcher.read_bytes(),
                    0o755,
                )
            launcher_files._replace(directory / f"{name}.new", launcher, data, 0o755)
    except launcher_files.RestoreRefused as exc:
        raise AdoptRefused(str(exc)) from None
    return "installed"


# ---------------------------------------------------------------- links


def _aside(path: Path) -> Path:
    return path.with_name(path.name + ASIDE_SUFFIX)


def _symlink(path: Path, target: str) -> None:
    """Point *path* at *target* atomically (a temporary link renamed over it)."""
    tmp = path.with_name(f".{path.name}.adopt.new")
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
    entries = record["links"]
    entry = next((e for e in entries if e.get("path") == str(path)), None)
    if _is_link_to(path, target):
        return
    aside = _aside(path)
    if os.path.lexists(path):
        if entry is not None:
            # Adopt made this link before and something replaced it since (an older bh, an
            # installer). The original is already aside; only a link is replaced again.
            if not path.is_symlink():
                raise AdoptRefused(
                    f"{path} was adopted, but is now a regular file; move it away and retry"
                )
        else:
            if os.path.lexists(aside):
                raise AdoptRefused(f"{aside} already exists; refusing to overwrite it")
            entries.append({"path": str(path), "target": target, "aside": str(aside)})
            save()
            os.rename(path, aside)
    elif entry is None:
        entries.append({"path": str(path), "target": target, "aside": None})
        save()
    _symlink(path, target)


def _unadopt_link(entry: dict[str, Any], notes: list[str]) -> None:
    path = Path(str(entry.get("path")))
    target = str(entry.get("target"))
    aside = entry.get("aside")
    if _is_link_to(path, target):
        path.unlink()
    elif os.path.lexists(path):
        notes.append(f"{path} changed since adopt (not the link adopt made); left as it is")
        return
    if aside and os.path.lexists(aside):
        os.rename(aside, path)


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
                f"the seal of {version} is artifact_verified: false (per-artifact catalog rows "
                "do not exist yet), so its launcher is trusted on build provenance alone; pass "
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

    launcher_path = str(home / "launcher" / reader.LAUNCHER_NAME)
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
        for name in linked:
            path = local_bin / name
            if os.path.lexists(path):
                _adopt_link(path, str(bin_dir / name), record, save)

    backend = seams.backend(launcher_path, str(bin_dir))
    unit = backend.path(seams.key)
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
    backend.install(seams.key)
    return Result("adopted", version, str(unit), notes)


# ---------------------------------------------------------------- unadopt


def unadopt(home: Path, seams: Seams) -> Result:
    """Reverse :func:`adopt`: the links, then the unit (see the module doc)."""
    record = read_record(home)
    if record is None:
        return Result("not-adopted", notes=["this host has not adopted the release pointer"])
    notes: list[str] = []
    for entry in reversed(record["links"]):
        _unadopt_link(entry, notes)
    if record.get("created_bin_dir") and record.get("bin_dir"):
        with contextlib.suppress(OSError):  # only when empty: nothing but adopt's links
            Path(str(record["bin_dir"])).rmdir()
    unit = record.get("unit")
    unit_path = None
    if isinstance(unit, dict):
        unit_path = str(unit.get("path"))
        backend = seams.backend(None, None)
        if Path(unit_path) != backend.path(seams.key):
            raise AdoptRefused(
                f"the adopted unit {unit_path} is not this host's daemon unit "
                f"({backend.path(seams.key)}); refusing to guess"
            )
        backup = unit.get("backup")
        if backup:
            backend.apply_unit(seams.key, Path(backup).read_bytes())
            notes.append(f"restored {unit_path} from its pre-adopt backup")
        elif backend.installed_fronted(seams.key):
            backend.remove(seams.key)
            notes.append(f"removed {unit_path} (there was no daemon unit before adopt)")
        elif Path(unit_path).exists():
            notes.append(f"{unit_path} no longer runs the launcher; left as it is")
    shutil.rmtree(home / RECORD_DIR)
    notes.append("current, releases/ and launcher/ are kept; bh host runtime adopt re-adopts")
    return Result("unadopted", record.get("release"), unit_path, notes)


# ---------------------------------------------------------------- doctor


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
    fix = "run `bh host runtime adopt` to repair it"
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
