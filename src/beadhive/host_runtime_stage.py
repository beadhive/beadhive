"""``bh host runtime stage <v>``: build and seal ``$BH_HOME/releases/<v>`` (bh-vukgy5).

Host runtime ADR Decisions 1, 10 and 13; the on-disk contract is docs/HOST-RUNTIME.md. Staging
is Python (ADR Decision 9): it reads the catalog and grant and drives uv. It never touches
``switch.json``, ``current``, ``previous`` or ``launcher/``; switching is ``bh-host-launch``'s.

The steps, in order, each refusing with nothing sealed:

1. ``<v>`` must be a canonical release version; ``releases/<v>`` already sealed is a no-op. A
   sealed directory is never removed or rebuilt: a ``<v>.installing`` marker beside a seal (a
   stage that died after sealing) is only removed.
2. Free space on the release store's file system must be at least twice the size of the
   previous release (the one ``current`` names, else the newest sealed one).
3. The install lock ``releases/<v>.lock`` (an exclusive ``flock``, never waited on: a second
   stage of the same version is refused) and the ``releases/<v>.installing`` marker, the
   ``payload.rs`` protocol. An unsealed directory left by an interrupted build is removed and
   started over, unless it is ``current``, ``previous`` or the switch record's ``from``/``to``
   (or the record is unreadable), or a process holds its ``.inuse``: then stage refuses.
4. The catalog (:class:`CatalogAnswer`). On a frame, ``release-check`` must admit ``<v>``; on an
   ``hq.route: api`` host the catalog must hold one active row for ``<v>``; elsewhere there is
   no catalog, the seal records ``catalog_row: null`` and nothing is verified against one.
5. The artifact, the platform wheel for this host (the Rust ``bh`` that runs
   ``bh-host-launch``): its sha256 must equal any digest the catalog holds for that artifact
   (the per-artifact row of its Rust target, bh-do0bcq).
6. ``uv venv --python <pinned minor>`` and ``uv pip install`` of that artifact with the carried
   extras, in place, with ``UV_COMPILE_BYTECODE=1``. ``.inuse`` is created right after the venv.
7. The staged tree's measured digest, computed by **this** (the current) release's code over
   the staged files, must equal the catalog's; the staged interpreter has not run yet.
8. The target's own ``bh config validate``: 0 passes; 1 is a schema refusal only from a release
   that has the exit-code contract (:data:`CONTRACT_SINCE`, the Rust ``check.rs`` rule);
   anything else (1 from an older release, 75, a shim refusal such as 70, a signal, a timeout)
   is inconclusive and staging proceeds with a warning (Decision 13).
9. The seal, written last and atomically; then the marker is removed. ``artifact_verified`` is
   ``true`` only when step 5 found this host's platform wheel's sha256 equal to the active
   ``beadhive-artifact-wheel-<target>`` row of ``<v>`` AND the manifest row of ``<v>`` is
   active (``revoke`` tombstones the manifest row only, so the artifact row alone is not
   enough). A sha256 that differs from its row is refused. No row (a release that predates
   attestations, a host with no catalog) or per-artifact rows that cannot be read seal
   ``false`` with a warning: staging goes on, and adoption (which needs ``true``, or a
   non-frame host's ``--allow-unverified-launcher``) is what fails closed. On a **frame** a
   sealed release is never rebuilt, so a ``false`` seal would be permanent: there staging
   refuses (retryable, no tree or marker) when the per-artifact rows cannot be read, at any
   version, or hold no row for this target at a version >= 0.44.0 (a transient HQ failure, or
   staging between the manifest row's import and the artifact rows'). Below 0.44.0 a missing
   row seals ``false`` on every host. ``seams.frame()`` is read on every staging, and a host
   config that cannot be read counts as a frame. Artifact rows count only when bound to the active
   manifest's measured digest, and only a duplicate on this host's own target refuses.

A refusal after step 3 removes the tree this stage built and its marker. Nothing here writes
``switch.json``, ``current``, ``previous`` or ``launcher/`` (a test holds the module to that).

Every outside effect (catalog, fetch, uv, the target's validate, disk space, the clock) is an
injectable seam, so the tests run without network, HQ or a real uv.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from packaging.version import InvalidVersion, Version

from . import host_runtime_reader as reader
from .release_measurement import measure_distribution

#: The Python minor every payload environment is built with (``.python-version``; the Rust
#: ``payload::PYTHON_MINOR``). A test keeps the three equal.
PYTHON_MINOR = "3.12"
SEAL_NAME = reader.SEAL_NAME
SEAL_FORMAT = 1
DISTRIBUTION = "beadhive"
CONFIG_CHECK_TIMEOUT_S = 120
#: The first release whose ``bh config validate`` has the exit-code contract (0 valid, 1 schema
#: refusal, 75 load or transport failure; ADR Decision 13). Mirrors the Rust
#: ``runtime::check::CONTRACT_SINCE`` (a test holds the two equal). 0.45.0 is the release that
#: ships sub-epic B with ``bh config validate``'s exit codes (bh-z2526a); exit 1 from an older
#: target stays inconclusive, as it is before a rollback.
CONTRACT_SINCE: str | None = "0.45.0"

EXIT_OK, EXIT_REFUSED = 0, 1

_EXTRA = re.compile(r"[a-z0-9]+(?:[-_.][a-z0-9]+)*")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_MAX_WHEEL_BYTES = 256 * 1024 * 1024

#: Wheel platform-tag arch/OS to the Rust target the release workflow builds for it.
_TARGETS = {
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("linux", "aarch64"): "aarch64-unknown-linux-gnu",
    ("macos", "arm64"): "aarch64-apple-darwin",
}


class StageRefused(Exception):
    """A precondition does not hold; nothing is sealed."""


# ---------------------------------------------------------------- the seams


@dataclass(frozen=True)
class CatalogAnswer:
    """What the catalog says about one version.

    ``row`` is recorded in the seal (``None``: this host has no catalog, so nothing below is
    checked). ``measured_digest`` is ``sha256:<hex>``. ``artifacts`` maps a wheel file name to
    the sha256 (hex) the catalog holds for that file (the pure wheel). ``wheels`` maps a Rust
    target to the sha256 of the active per-artifact ``wheel`` row for it; ``wheels_read`` says
    the per-artifact rows were read (an empty ``wheels`` then means "no row", not "unknown").
    """

    row: Mapping[str, Any] | None
    measured_digest: str | None = None
    artifacts: Mapping[str, str] = field(default_factory=dict)
    wheels: Mapping[str, str] = field(default_factory=dict)
    wheels_read: bool = False
    #: Rust targets with more than one active per-artifact wheel row bound to the manifest's
    #: digest; only the host's own target refuses (a corrupt row elsewhere is not its business).
    wheel_duplicates: frozenset[str] = frozenset()
    notes: tuple[str, ...] = ()


Catalog = Callable[[str], CatalogAnswer]


@dataclass(frozen=True)
class Artifact:
    """A downloaded wheel: its file, sha256 (hex) and the Rust target it was built for."""

    path: Path
    sha256: str
    target: str


Fetcher = Callable[[str, Path], Path]


class Installer(Protocol):
    def venv(self, env: Path, python: str) -> None: ...

    def install(self, env: Path, requirement: str) -> None: ...


ConfigCheck = Callable[[Path], int | None]


@dataclass
class Seams:
    """Everything stage reaches outside ``$BH_HOME``. Defaults are the real ones."""

    catalog: Catalog
    fetch: Fetcher
    installer: Installer
    config_check: ConfigCheck
    disk_free: Callable[[Path], int] = lambda path: shutil.disk_usage(path).free
    clock: Callable[[], float] = time.time
    contract_since: str | None = CONTRACT_SINCE
    # Whether this host is a frame. Conservative default: a frame, so nothing is carried.
    frame: Callable[[], bool] = lambda: True


def has_contract(version: str, since: str | None) -> bool:
    """Whether *version* is at or after *since* (``check.rs::has_contract``); unset: never."""
    if since is None:
        return False
    try:
        return Version(version) >= Version(since)
    except InvalidVersion:
        return False


# ---------------------------------------------------------------- small helpers


def check_version(version: str) -> str:
    """The canonical release version, or :class:`StageRefused`."""
    try:
        canonical = str(Version(version))
    except InvalidVersion:
        raise StageRefused(f"{version!r} is not a release version") from None
    if canonical != version or not reader.is_version(version):
        raise StageRefused(
            f"{version!r} is not a canonical release version (write it as {canonical})"
        )
    return version


read_seal = reader.read_seal


def tree_size(path: Path) -> int:
    """Bytes under *path*, links not followed (a link counts as itself)."""
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in [*dirs, *files]:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(root, name)).st_size
    return total


def previous_release(home: Path) -> str | None:
    """The release the size rule measures: ``current``'s, else the newest sealed one."""
    try:
        named = reader.read_pointer(home / "current").release
    except OSError:
        named = None
    if named and read_seal(home, named) is not None:
        return named
    sealed = []
    with contextlib.suppress(OSError):
        for entry in (home / "releases").iterdir():
            if reader.is_version(entry.name) and read_seal(home, entry.name) is not None:
                sealed.append(entry.name)
    return max(sealed, key=Version, default=None)


def carried_extras(home: Path) -> list[str]:
    """The extras of the release ``current`` names (its seal), else none."""
    try:
        named = reader.read_pointer(home / "current").release
    except OSError:
        return []
    seal = read_seal(home, named) if named else None
    extras = (seal or {}).get("extras") or []
    return sorted({str(e) for e in extras if isinstance(e, str)})


def carried_allow_unverified_launcher(home: Path, *, frame: Callable[[], bool]) -> bool:
    """Whether ``current``'s seal carries ``allow_unverified_launcher: true`` and this is a
    non-frame host (ADR Decision 1 amendment 2026-12-06; never on a frame, where the rule
    ignores the flag anyway). ``frame`` is called only when there is something to carry; ``stage``
    itself reads ``seams.frame()`` on every staging, and an unreadable host config counts as a
    frame."""
    try:
        named = reader.read_pointer(home / "current").release
    except OSError:
        return False
    seal = read_seal(home, named) if named else None
    return (seal or {}).get("allow_unverified_launcher") is True and not frame()


def check_extras(extras: Sequence[str]) -> list[str]:
    out = sorted({e.strip().lower() for e in extras if e.strip()})
    bad = [e for e in out if not _EXTRA.fullmatch(e)]
    if bad:
        raise StageRefused(f"not a pip extra name: {', '.join(bad)}")
    return out


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def wheel_target(filename: str) -> str:
    """The Rust target of a platform wheel, from its platform tag; refuses a pure wheel."""
    from packaging.utils import InvalidWheelFilename, parse_wheel_filename

    try:
        _, _, _, tags = parse_wheel_filename(filename)
    except InvalidWheelFilename:
        raise StageRefused(f"{filename} is not a wheel file name") from None
    for tag in tags:
        platform = tag.platform
        if platform == "any":
            continue
        family = (
            "linux"
            if platform.startswith(("manylinux", "musllinux", "linux"))
            else "macos"
            if platform.startswith("macosx")
            else ""
        )
        arch = next((a for a in ("x86_64", "aarch64", "arm64") if platform.endswith(a)), "")
        if (family, arch) in _TARGETS:
            return _TARGETS[(family, arch)]
    raise StageRefused(
        f"{filename} is not a platform wheel for a release target: the release store needs "
        "the platform wheel, whose bin/bh is the Rust shim that runs bh-host-launch"
    )


def staged_distribution(env: Path) -> importlib.metadata.Distribution:
    """The one ``beadhive`` distribution installed in *env*, found on disk (nothing runs).

    The dist-info directory is located directly, never through ``sys.meta_path`` finders, so an
    editable install of the running ``bh`` can never answer for the staged tree.
    """
    found = sorted(env.glob(f"lib/python3*/site-packages/{DISTRIBUTION}-*.dist-info"))
    if len(found) != 1:
        raise StageRefused(f"{env} holds {len(found)} beadhive distributions, not one")
    dist = importlib.metadata.PathDistribution(found[0])
    if (dist.metadata["Name"] or "").lower() != DISTRIBUTION:
        raise StageRefused(f"{found[0].name} is not a {DISTRIBUTION} distribution")
    return dist


def staged_wire_release(dist: importlib.metadata.Distribution) -> str:
    stamp = Path(str(dist.locate_file("beadhive/wire_release.json")))
    try:
        value = json.loads(stamp.read_text(encoding="utf-8")).get("wire_release")
    except (OSError, ValueError, AttributeError):
        value = None
    if not isinstance(value, str) or not value:
        raise StageRefused("the staged payload names no wire release (beadhive/wire_release.json)")
    return value


def _timestamp(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(seconds)))


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_seal(directory: Path, seal: Mapping[str, Any]) -> None:
    """Write ``.bh-release`` atomically: a temporary in the same directory, fsync, rename."""
    fd, tmp = tempfile.mkstemp(prefix=".bh-release.", dir=directory)
    try:
        os.fchmod(fd, 0o644)  # world-readable like the rest of the release, not mkstemp's 0600
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(seal, handle, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, directory / SEAL_NAME)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(directory)


@contextlib.contextmanager
def install_lock(releases: Path, version: str) -> Iterator[None]:
    """The exclusive ``<v>.lock`` flock (never deleted, never waited on)."""
    fd = os.open(releases / f"{version}.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
                raise StageRefused(f"another stage of {version} holds {version}.lock") from None
            raise
        yield
    finally:
        os.close(fd)


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def protected(home: Path, version: str) -> str | None:
    """Why *version* must not be removed or rebuilt in place: it is ``current``, ``previous`` or
    a switch's ``from``/``to``, or the record cannot be read (fail closed). ``None`` if free."""
    snap = reader.snapshot(home)
    if snap.record.kind == "unreadable":
        return f"the switch record is unreadable ({snap.record.why})"
    if version in (snap.current.release, snap.previous.release):
        return "it is current or previous"
    for pointer in (snap.current, snap.previous):
        if pointer.kind == "other":
            # Not a `releases/<v>` link, so it could name any release (an absolute link to
            # this very directory included): fail closed, as prune does (store.rs).
            return f"a release pointer is not a releases/<v> link ({pointer.text})"
    rec = snap.record.record
    if rec is not None and version in (rec.from_version, rec.to_version):
        return f"the switch record names it ({rec.from_version} -> {rec.to_version})"
    return None


@contextlib.contextmanager
def unused(directory: Path) -> Iterator[None]:
    """Hold ``.inuse`` exclusively (never waited on), or refuse: a process runs this release."""
    path = directory / ".inuse"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StageRefused(f"{directory.name} is in use (its .inuse lock is held)") from None
        yield
    finally:
        os.close(fd)


# ---------------------------------------------------------------- stage


@dataclass
class StageResult:
    version: str
    outcome: str  # "staged" or "already-staged"
    path: str
    seal: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "outcome": self.outcome,
            "path": self.path,
            "seal": self.seal,
            "warnings": list(self.warnings),
        }


def stage(
    home: Path,
    version: str,
    seams: Seams,
    *,
    extras: Sequence[str] = (),
    warn: Callable[[str], None] = lambda line: print(line, file=sys.stderr),
) -> StageResult:
    """Build and seal ``releases/<version>``; :class:`StageRefused` leaves it unsealed."""
    check_version(version)
    releases = home / "releases"
    directory = releases / version
    marker = releases / f"{version}.installing"
    warnings: list[str] = []

    def note(line: str) -> None:
        warnings.append(line)
        warn(f"warning: {line}")

    if read_seal(home, version) is not None and not marker.exists():
        return StageResult(version, "already-staged", str(directory))
    if not home.is_dir():
        raise StageRefused(f"{home} is not a directory (set BH_HOME)")
    releases.mkdir(exist_ok=True)

    previous = previous_release(home)
    if previous is not None:
        need = 2 * tree_size(releases / previous)
        free = seams.disk_free(releases)
        if free < need:
            raise StageRefused(
                f"{free} bytes free under {releases}; staging needs at least {need} "
                f"(twice the size of release {previous})"
            )
    wanted_extras = check_extras([*carried_extras(home), *extras])
    carry_allow = carried_allow_unverified_launcher(home, frame=seams.frame)

    with install_lock(releases, version):
        if read_seal(home, version) is not None:
            if marker.exists():
                # The seal is written last: a marker beside it is a stage that died after
                # sealing. Finish it; a sealed directory is never removed or rebuilt.
                marker.unlink()
                _fsync_dir(releases)
            return StageResult(version, "already-staged", str(directory))
        if directory.is_symlink() or directory.exists():
            why = protected(home, version)
            if why is None and os.path.lexists(directory / SEAL_NAME):
                # A seal this release cannot read (no permission, an I/O error, a newer
                # format) may still be a sealed release: never remove it.
                why = f"its {SEAL_NAME} exists but does not read as a seal this release knows"
            if why is not None:
                raise StageRefused(f"releases/{version} is unsealed but will not be removed: {why}")
            with unused(directory):
                marker.write_bytes(b"")
                _fsync_dir(releases)
                _remove(directory)  # an interrupted or unsealed build starts over
        else:
            marker.write_bytes(b"")
            _fsync_dir(releases)
        try:
            seal = _build(
                home,
                version,
                seams,
                wanted_extras,
                note,
                carry_allow=carry_allow,
                carry_frame=seams.frame(),
            )
        except BaseException:
            # Nothing half-built is left behind: the tree this stage made is removed, and with
            # it the marker (no interrupted build remains to start over).
            if read_seal(home, version) is None:
                with contextlib.suppress(OSError):
                    _remove(directory)
                with contextlib.suppress(OSError):
                    marker.unlink()
            raise
        marker.unlink()
        _fsync_dir(releases)
    return StageResult(version, "staged", str(directory), seal, warnings)


def _build(
    home: Path,
    version: str,
    seams: Seams,
    wanted_extras: list[str],
    note: Callable[[str], None],
    *,
    carry_allow: bool = False,
    carry_frame: bool = False,
) -> dict[str, Any]:
    """Steps 4 to 9 of the module docstring; returns the seal it wrote."""
    directory = home / "releases" / version
    releases = directory.parent
    answer = seams.catalog(version)
    for line in answer.notes:
        note(line)
    if answer.row is None and answer.measured_digest is None:
        note(
            "no release catalog on this host: the staged payload is not verified against "
            "one (catalog_row null)"
        )

    with tempfile.TemporaryDirectory(prefix=f".{version}.fetch.", dir=releases) as scratch:
        wheel = seams.fetch(version, Path(scratch))
        target = wheel_target(wheel.name)
        artifact = Artifact(wheel, sha256_file(wheel), target)
        listed = answer.artifacts.get(wheel.name)
        if listed is not None and listed != artifact.sha256:
            raise StageRefused(
                f"catalog digest mismatch: {wheel.name} has sha256 {artifact.sha256}, "
                f"the catalog holds {listed}"
            )
        verified = _verify_artifact(answer, version, wheel.name, artifact, note, frame=carry_frame)

        seams.installer.venv(directory, PYTHON_MINOR)
        (directory / ".inuse").touch()
        requirement = (
            f"{DISTRIBUTION}[{','.join(wanted_extras)}]" if wanted_extras else DISTRIBUTION
        )
        seams.installer.install(directory, f"{requirement} @ {artifact.path.as_uri()}")

    dist = staged_distribution(directory)
    if dist.version != version:
        raise StageRefused(f"the staged payload is {dist.version}, not {version}")
    measured, count = measure_distribution(dist)
    if not count:
        raise StageRefused("the staged payload has no measured beadhive/ files")
    if answer.measured_digest is not None and measured != answer.measured_digest:
        raise StageRefused(
            f"measured-digest mismatch: the staged tree measures {measured}, the catalog "
            f"holds {answer.measured_digest}"
        )
    wire = staged_wire_release(dist)

    code = seams.config_check(directory)
    contract = has_contract(version, seams.contract_since)
    if code == 1 and contract:
        raise StageRefused(
            f"release {version} refuses this host's config (its bh config validate exited 1)"
        )
    if code != 0:
        older = "" if contract else ", from a release older than the exit-code contract"
        note(
            f"release {version}'s bh config validate was inconclusive "
            f"({'did not finish' if code is None else f'exit {code}'}{older}); staging anyway"
        )

    seal = {
        "format": SEAL_FORMAT,
        "version": version,
        "wire_release": wire,
        "measured_digest": measured.removeprefix("sha256:"),
        "artifact_sha256": artifact.sha256,
        "target": artifact.target,
        "artifact_verified": verified,
        "extras": wanted_extras,
        "catalog_row": None if answer.row is None else dict(answer.row),
        "sealed_at": _timestamp(seams.clock()),
    }
    if carry_allow:
        # Carried from current's seal on a non-frame host, like extras (see stage()).
        seal["allow_unverified_launcher"] = True
    write_seal(directory, seal)
    return seal


def _verify_artifact(
    answer: CatalogAnswer,
    version: str,
    name: str,
    artifact: Artifact,
    note: Callable[[str], None],
    *,
    frame: bool,
) -> bool:
    """Whether the staged artifact is verified against its per-artifact row (bh-do0bcq).

    Refuses (:class:`StageRefused`) a sha256 that differs from its row, or a manifest row that
    is not active. Otherwise ``True`` only with an active manifest row and a matching row."""
    if answer.row is not None and answer.row.get("status") != "active":
        raise StageRefused(
            f"the manifest row of this release is {answer.row.get('status')}, not active"
        )
    if artifact.target in answer.wheel_duplicates:
        raise StageRefused(
            f"release {version} has more than one active {artifact.target} artifact row"
        )
    expected = answer.wheels.get(artifact.target)
    if expected is not None and expected != artifact.sha256:
        raise StageRefused(
            f"catalog digest mismatch: {name} has sha256 {artifact.sha256}, the "
            f"{artifact.target} artifact row holds {expected}"
        )
    if answer.row is None:
        return False  # no catalog on this host: nothing to verify against
    if expected is None:
        from .hq_release_artifact import FIRST_ATTESTED

        if frame and (not answer.wheels_read or Version(version) >= FIRST_ATTESTED):
            # A sealed release is never rebuilt, so sealing false here would leave this
            # version unadoptable on the frame for good: refuse and let a retry seal it.
            why = "holds no row" if answer.wheels_read else "could not be read"
            raise StageRefused(
                f"the catalog {why} for the {artifact.target} wheel of {version}; a frame "
                "does not seal an unverified release it could verify later: retry once the "
                "per-artifact rows are imported and readable"
            )
        why = "holds no row for" if answer.wheels_read else "could not be read for"
        note(
            f"the catalog {why} the {artifact.target} wheel: the launcher is trusted on build "
            "provenance alone (artifact_verified false); a frame cannot adopt it"
        )
        return False
    return True


# ---------------------------------------------------------------- the real seams


@dataclass(frozen=True)
class UvInstaller:
    """``uv venv`` and ``uv pip install`` into the release directory, bytecode at install."""

    uv: str = field(default_factory=lambda: os.environ.get("BH_UV") or "uv")
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run

    def _run(self, argv: list[str]) -> None:
        env = {**os.environ, "UV_COMPILE_BYTECODE": "1"}
        try:
            done = self.runner(argv, env=env, check=False)
        except OSError as exc:
            raise StageRefused(f"cannot run {argv[0]}: {exc}") from None
        if done.returncode != 0:
            raise StageRefused(f"{' '.join(argv[:3])} failed (exit {done.returncode})")

    def venv(self, env: Path, python: str) -> None:
        self._run([self.uv, "venv", "--python", python, str(env)])

    def install(self, env: Path, requirement: str) -> None:
        python = env / "bin" / "python"
        self._run([self.uv, "pip", "install", "--python", str(python), requirement])


def local_wheel(path: Path) -> Fetcher:
    """A fetcher that copies one local wheel (``--wheel``) into the scratch directory."""

    def fetch(version: str, dest: Path) -> Path:
        from packaging.utils import InvalidWheelFilename, parse_wheel_filename

        try:
            name, wheel_version, _, _ = parse_wheel_filename(path.name)
        except InvalidWheelFilename:
            raise StageRefused(f"{path.name} is not a wheel file name") from None
        if str(name) != DISTRIBUTION or str(wheel_version) != version:
            raise StageRefused(f"{path.name} is not a {DISTRIBUTION} {version} wheel")
        copy = dest / path.name
        try:
            shutil.copyfile(path, copy)
        except OSError as exc:
            raise StageRefused(f"cannot read {path}: {exc}") from None
        return copy

    return fetch


def pypi_wheel(
    *, client_factory: Callable[[], Any] | None = None, index: str = "https://pypi.org/pypi"
) -> Fetcher:
    """A fetcher for the platform wheel of *version* that this host can install, from PyPI.

    The file is checked against the sha256 PyPI lists for it (transport integrity only; trust
    comes from the catalog's measured digest).
    """

    def fetch(version: str, dest: Path) -> Path:
        import httpx
        from packaging.tags import sys_tags
        from packaging.utils import InvalidWheelFilename, parse_wheel_filename

        client = client_factory() if client_factory else httpx.Client(timeout=60.0)
        try:
            response = client.get(f"{index}/{DISTRIBUTION}/{version}/json", follow_redirects=True)
            response.raise_for_status()
            files = response.json().get("urls", [])
            rank = {tag: i for i, tag in enumerate(sys_tags())}
            best: tuple[int, dict[str, Any]] | None = None
            for item in files:
                try:
                    _, _, _, tags = parse_wheel_filename(str(item.get("filename", "")))
                except InvalidWheelFilename:
                    continue
                if all(t.platform == "any" for t in tags):
                    continue
                score = min((rank[t] for t in tags if t in rank), default=None)
                if score is not None and (best is None or score < best[0]):
                    best = (score, item)
            if best is None:
                raise StageRefused(f"PyPI lists no platform wheel of {version} for this host")
            item = best[1]
            body = client.get(str(item["url"]), follow_redirects=True)
            body.raise_for_status()
        except StageRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - never echo URLs or bodies
            raise StageRefused(
                f"fetching {version} from PyPI failed ({type(exc).__name__})"
            ) from None
        finally:
            close = getattr(client, "close", None)
            if close:
                close()
        if len(body.content) > _MAX_WHEEL_BYTES:
            raise StageRefused("the wheel is larger than the fetch limit")
        listed = str((item.get("digests") or {}).get("sha256", ""))
        if not _HEX64.fullmatch(listed) or hashlib.sha256(body.content).hexdigest() != listed:
            raise StageRefused("the downloaded wheel does not match the sha256 PyPI lists")
        path = dest / str(item["filename"])
        path.write_bytes(body.content)
        return path

    return fetch


def release_config_check(
    timeout_s: int = CONFIG_CHECK_TIMEOUT_S,
    runner: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
) -> ConfigCheck:
    """``releases/<v>/bin/bh config validate``: its exit code, ``None`` if it did not finish.

    The child's output goes to stderr, so a ``--json`` stage keeps stdout to its own document.
    """

    def check(directory: Path) -> int | None:
        try:
            done = runner(
                [str(directory / "bin" / "bh"), "config", "validate"],
                timeout=timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        for text in (done.stdout, done.stderr):
            if text:
                sys.stderr.write(text if text.endswith("\n") else text + "\n")
        return done.returncode if done.returncode >= 0 else None

    return check


def _jsonable(row: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The row's scalar fields (a Sigstore bundle's bytes are not recorded in a seal)."""
    if row is None:
        return None
    return {
        str(k): v for k, v in row.items() if v is None or isinstance(v, str | int | float | bool)
    }


def _pure_wheel_name(version: str) -> str:
    return f"{DISTRIBUTION}-{version}-py3-none-any.whl"


def _artifact_wheels(
    read: Callable[[str], Any], version: str, digest: str | None
) -> tuple[dict[str, str], bool, frozenset[str]]:
    """``(wheels, read, duplicates)``: the active per-artifact wheel rows of *version* bound to
    the active manifest's *digest* (``{target: sha256}``), whether they could be read, and the
    targets holding more than one active row.

    A read failure is ``({}, False, ())``; the caller decides (a frame refuses, a non-frame host
    seals unverified). Rows bound to another digest (an earlier import before a revoke) are
    ignored."""
    from .hq_release_artifact import active_artifact, read_artifacts
    from .hq_release_catalog import CatalogError
    from .release_artifacts import TARGETS

    try:
        rows = read_artifacts(read, version)
    except Exception:  # noqa: BLE001 - HQ unreachable or a malformed listing
        return {}, False, frozenset()
    if digest is not None:
        bound = digest.removeprefix("sha256:")
        rows = [r for r in rows if r.measured_digest.removeprefix("sha256:") == bound]
    wheels: dict[str, str] = {}
    duplicates: set[str] = set()
    for target in TARGETS:
        try:
            found = active_artifact(rows, version, "wheel", target)
        except CatalogError:
            duplicates.add(target)
            continue
        if found is not None:
            wheels[target] = found.sha256
    return wheels, True, frozenset(duplicates)


def host_catalog(version: str) -> CatalogAnswer:
    """The catalog as this host can read it (see the module docstring, step 4)."""
    from . import host

    if host.frame_enrolled():
        from . import host_release_check

        payload = host_release_check.check(host_release_check.parse_release(version))
        if not payload["admitted"]:
            raise StageRefused(
                f"release-check does not admit {version}: {payload['reason']}: {payload['detail']}"
            )
        row = payload.get("catalog_row")
        digest = (row or {}).get("measured_digest") or payload["release"].get("digest")
        artifacts = {}
        if row and _HEX64.fullmatch(str(row.get("wheel_sha256", ""))):
            artifacts[_pure_wheel_name(version)] = str(row["wheel_sha256"])
        wheels, wheels_read, dups = _artifact_wheels(
            host_release_check.artifact_listing, version, digest
        )
        return CatalogAnswer(_jsonable(row), digest, artifacts, wheels, wheels_read, dups)

    from . import hq_control_plane

    try:
        route = hq_control_plane.host_route()
    except Exception:  # noqa: BLE001 - no HQ configured: no catalog
        route = ""
    if route != "api":
        return CatalogAnswer(None)
    from .hq_release_catalog import CATALOG, effective_active
    from .hq_release_catalog_api import ApiReleaseCatalogStore

    try:
        rows = ApiReleaseCatalogStore(hq_control_plane.host_api_plane().port).rows(version)
    except Exception as exc:  # noqa: BLE001 - fail closed on any read failure (CatalogError too)
        raise StageRefused(
            f"the release catalog cannot be read ({type(exc).__name__}); not staging unverified"
        ) from None
    active = effective_active(rows, CATALOG, version)
    if len(active) != 1:
        raise StageRefused(
            f"release {version} has {len(active)} active catalog digests; staging needs one"
        )
    (digest,) = active
    row = next(r for r in rows if r.measured_digest == digest and r.status == "active")
    recorded = {
        "catalog": row.catalog,
        "version": row.version,
        "measured_digest": row.measured_digest,
        "status": row.status,
        "algorithm": row.algorithm,
        "wheel_sha256": row.wheel_sha256,
        "commit": row.commit,
        "recorded_at": row.recorded_at,
    }
    store = ApiReleaseCatalogStore(hq_control_plane.host_api_plane().port)
    wheels, wheels_read, dups = _artifact_wheels(
        lambda catalog: store.rows(version, catalog=catalog), version, digest
    )
    return CatalogAnswer(
        recorded, digest, {_pure_wheel_name(version): row.wheel_sha256}, wheels, wheels_read, dups
    )


def _host_is_frame() -> bool:
    from . import host

    try:
        return host.frame_enrolled()
    except Exception:  # noqa: BLE001 - a host config that cannot be read counts as a frame
        return True


def default_seams(*, wheel: Path | None = None) -> Seams:
    return Seams(
        catalog=host_catalog,
        fetch=local_wheel(wheel) if wheel is not None else pypi_wheel(),
        installer=UvInstaller(),
        config_check=release_config_check(),
        frame=_host_is_frame,
    )
