"""The stable path a generated service unit runs bh through (bh-3n5p1h, bh-nopyf).

A unit must outlive the release that wrote it. Baking the installing interpreter
(``sys.executable``) into ``ExecStart`` / ``ProgramArguments``, or resolving the entry point
through its symlinks, pins the unit to one versioned install (``~/.beadhive/releases/
beadhive-0.42.5/bin/python``): after the CLI moves on, the unit keeps running the old payload,
which rejects newer fleet config and fails conformance while ``bh --version`` reports the new
CLI. So a unit names an **entry point** (``bh``, ``bh-host-daemon``) by the unresolved path the
operator reaches it through, and the entry point picks its payload each time the unit starts:

1. ``BH_UNIT_BIN_DIR`` — an explicit directory holding the entry points (for example a future
   ``~/.beadhive/current/bin``, where ``current`` points at the active release). Used as is.
2. The path this process was started through (``sys.argv[0]`` — the console script, or the
   Rust front door's link, which passes its start path in ``BH_SHIM_ARGV0``), when it names an
   entry point.
3. The ``bh`` found on ``PATH``, when it belongs to the running install or is the native Rust
   front door (which picks its payload at run time).
4. Only then the running install's own ``bin`` directory (stable for a ``uv tool`` install;
   versioned for a per-release virtualenv), with a warning on stderr.

An entry point other than ``bh`` is taken from the same stable directory; when that directory
links only ``bh`` (a per-release env on macOS), the host-daemon unit runs
``bh _service host-daemon`` rather than the versioned ``bh-host-daemon`` (:func:`daemon_argv`).

Nothing here calls :meth:`pathlib.Path.resolve` on the chosen path: resolving is exactly what
turns ``~/.local/bin/bh`` into the versioned file behind it.

The unit ``PATH`` is generated too, never copied from the installing shell (bh-nopyf): the
entry point's own directory, then ``BH_UNIT_PATH_EXTRA`` (``os.pathsep``-separated, explicit
operator extras), then the platform's system directories.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

#: An explicit directory of entry points units run through (wins over every derivation).
BIN_DIR_ENV = "BH_UNIT_BIN_DIR"
#: Extra ``PATH`` directories a generated unit carries, between the entry dir and system dirs.
PATH_EXTRA_ENV = "BH_UNIT_PATH_EXTRA"

#: The console-script names an install provides (``pyproject.toml`` ``[project.scripts]``).
ENTRY_POINTS = frozenset({"bh", "bh-mcp", "bh-host-daemon", "beadlog", "beadhive-frame-bridge"})

#: The hidden root token that runs an in-tree service module through the ``bh`` entry point:
#: ``bh _service <name> <args...>``. It is selected from raw argv before the command tree is
#: imported (:mod:`beadhive.cli_entrypoint`), so it is not a ``bh`` leaf and the operation
#: catalog is unchanged.
SERVICE_VERB = "_service"

#: Service name -> module whose ``main(argv)`` it runs (``host-daemon``: the module the
#: ``bh-host-daemon`` console script runs, whose ``main()`` takes no arguments).
SERVICES = {
    "heartbeat-sender": "beadhive.heartbeat_sender",
    "host-daemon": "beadhive.host_daemon_entrypoint",
}
_NO_ARGUMENTS = frozenset({"host-daemon"})

_SYSTEM_DIRS = {
    "darwin": ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"),
    "linux": ("/usr/local/bin", "/usr/bin", "/bin"),
}


@dataclass(frozen=True)
class Entry:
    """One entry point a unit runs: its unresolved path and how it was chosen."""

    path: str
    source: str  # "env" | "argv0" | "path" | "install"


def _entry_name(argv0: str) -> str:
    name = Path(argv0).name
    for suffix in ("-script.pyw", ".exe"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def _absolute(path: str) -> str:
    """``path`` made absolute WITHOUT following symlinks."""
    return os.path.abspath(os.path.expanduser(path))


def _belongs_to_install(candidate: str, prefix: str) -> bool:
    """Whether ``candidate`` (following its symlinks) is a file of the install at ``prefix``."""
    try:
        target = Path(os.path.realpath(candidate))
        root = Path(os.path.realpath(prefix))
    except OSError:
        return False
    return target == root or root in target.parents


#: Executable magic numbers of a native binary: ELF, and Mach-O (thin 32/64-bit, either byte
#: order, and universal).
_NATIVE_MAGIC = (
    b"\x7fELF",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


def _is_native_front_door(candidate: str) -> bool:
    """Whether ``candidate`` is a native executable (the Rust ``bh`` front door), not a console
    script. The front door picks its payload each time it runs, so it is stable wherever it is
    installed."""
    try:
        with open(os.path.realpath(candidate), "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    return head in _NATIVE_MAGIC


def _stable_dirs(
    argv0: str, which: Callable[[str], str | None], prefix: str
) -> list[tuple[Path, str]]:
    """Directories of stable entry points, best first, with how each was found."""
    dirs: list[tuple[Path, str]] = []
    if argv0 and _entry_name(argv0) in ENTRY_POINTS and os.sep in argv0:
        dirs.append((Path(_absolute(argv0)).parent, "argv0"))
    found = which("bh")
    if found and (_belongs_to_install(found, prefix) or _is_native_front_door(found)):
        dirs.append((Path(_absolute(found)).parent, "path"))
    return dirs


def entry(
    name: str = "bh",
    *,
    environ: Mapping[str, str] | None = None,
    argv0: str | None = None,
    which: Callable[[str], str | None] = shutil.which,
    prefix: str | None = None,
) -> Entry | None:
    """The stable entry point ``name`` a unit should run, or ``None`` when no stable directory
    holds it (see the module doc). Never the running install's own, possibly versioned,
    ``bin`` directory: that is :func:`install_entry`, a last resort callers warn about."""
    environ = os.environ if environ is None else environ
    argv0 = (sys.argv[0] if sys.argv else "") if argv0 is None else argv0
    prefix = sys.prefix if prefix is None else prefix

    configured = (environ.get(BIN_DIR_ENV) or "").strip()
    if configured:
        return Entry(str(Path(_absolute(configured)) / name), "env")
    for directory, source in _stable_dirs(argv0, which, prefix):
        candidate = directory / name
        if candidate.is_file():
            return Entry(str(candidate), source)
    return None


def install_entry(name: str, *, executable: str | None = None) -> Entry | None:
    """``name`` in the running install's own ``bin`` directory: stable for a ``uv tool``
    install, versioned for a per-release virtualenv. A last resort; see :func:`warn_install`."""
    executable = sys.executable if executable is None else executable
    if not executable:
        return None
    own = Path(_absolute(executable)).with_name(name)
    return Entry(str(own), "install") if own.is_file() else None


_WARNED: set[str] = set()


def warn_install(found: Entry) -> None:
    """Say once per process, on stderr, that a unit names the install's own ``bin`` path."""
    if found.source != "install" or found.path in _WARNED:
        return
    _WARNED.add(found.path)
    print(
        f"warning: no stable entry point found; the unit names {found.path}, which may pin "
        f"this release. Put a stable bh on PATH or set {BIN_DIR_ENV}, then regenerate.",
        file=sys.stderr,
    )


def service_argv(service: str, *, python: str | None = None, **kwargs) -> list[str]:
    """The argv prefix that runs in-tree ``service`` (a :data:`SERVICES` name).

    Through the stable ``bh`` entry point: ``[<bh>, "_service", <service>]``; else the
    install's own ``bh`` (with a warning). Only when there is no ``bh`` at all (a source
    checkout) does it fall back to ``[<python>, "-m", <module>]``; an explicit ``python`` keeps
    that legacy interpreter form."""
    if python is None:
        found = entry("bh", **kwargs) or install_entry("bh")
        if found is not None:
            warn_install(found)
            return [found.path, SERVICE_VERB, service]
        python = sys.executable
    return [python, "-m", SERVICES[service]]


def daemon_argv(**kwargs) -> list[str]:
    """What the host-daemon unit runs: a stable ``bh-host-daemon``; else the stable ``bh``
    as ``bh _service host-daemon`` (a release env that links only ``bh`` onto ``PATH``); only
    then the install's own ``bh-host-daemon``, with a warning."""
    found = entry("bh-host-daemon", **kwargs)
    if found is not None:
        return [found.path]
    stable_bh = entry("bh", **kwargs)
    if stable_bh is not None:
        return [stable_bh.path, SERVICE_VERB, "host-daemon"]
    own = install_entry("bh-host-daemon")
    if own is not None:
        warn_install(own)
        return [own.path]
    return [str(Path(_absolute(sys.executable)).with_name("bh-host-daemon"))]


def unit_path(
    entry_dir: str | None,
    *,
    environ: Mapping[str, str] | None = None,
    platform: str | None = None,
) -> str:
    """The deterministic ``PATH`` a generated unit carries (bh-nopyf): never the installing
    shell's, so no session-only directory (``fnm_multishells``, a mise shim dir) leaks in."""
    environ = os.environ if environ is None else environ
    platform = "darwin" if (platform or sys.platform) == "darwin" else "linux"
    parts: list[str] = []
    if entry_dir:
        parts.append(entry_dir)
    extra = environ.get(PATH_EXTRA_ENV) or ""
    parts.extend(item for item in extra.split(os.pathsep) if item.strip())
    parts.extend(_SYSTEM_DIRS[platform])
    seen: set[str] = set()
    ordered = [item for item in parts if not (item in seen or seen.add(item))]
    return os.pathsep.join(ordered)


def run_service(argv: list[str]) -> int:
    """``bh _service <name> <args...>``: run one in-tree service module's ``main``."""
    import importlib

    if not argv or argv[0] not in SERVICES:
        known = ", ".join(sorted(SERVICES))
        print(f"bh {SERVICE_VERB}: expected one of: {known}", file=sys.stderr)
        return 2
    module = importlib.import_module(SERVICES[argv[0]])
    if argv[0] in _NO_ARGUMENTS:
        if argv[1:]:
            print(f"bh {SERVICE_VERB} {argv[0]}: takes no arguments", file=sys.stderr)
            return 2
        return int(module.main() or 0)
    record = getattr(module, "record_process", None)
    if record is not None:
        record(argv[1:])
    try:
        return int(module.main(argv[1:]) or 0)
    finally:
        forget = getattr(module, "forget_process", None)
        if forget is not None:
            forget(argv[1:])
