"""One definition of a git that never runs background maintenance in a test fixture repo.

Every ``git commit`` / ``fetch`` / ``merge`` otherwise may spawn a detached ``git gc --auto`` or
``git maintenance run --auto`` that rewrites ``.git/objects`` and holds ``maintenance.lock`` for a
few hundred ms. A fixture that then copies or removes the repo races it (``shutil.copytree`` of
``.git/objects`` failing mid-copy, ``rmtree`` hitting ``maintenance.lock``; bh-55z75u, bh-at497f).
Turn it off at the source: fixtures put these settings in their isolated global git config.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from pathlib import Path

#: The settings, as git config keys and values.
QUIET_GIT_SETTINGS: Mapping[str, str] = {
    "gc.auto": "0",
    "maintenance.auto": "false",
    "gc.autoDetach": "false",
}

#: The same settings as a global-config fragment, to append to a fixture's ``GIT_CONFIG_GLOBAL``.
QUIET_GIT_CONFIG = "[gc]\n\tauto = 0\n\tautoDetach = false\n[maintenance]\n\tauto = false\n"


def quiet_git_env() -> dict[str, str]:
    """The settings as ``GIT_CONFIG_COUNT`` environment entries, for a fixture whose global config
    is ``/dev/null``."""
    env = {"GIT_CONFIG_COUNT": str(len(QUIET_GIT_SETTINGS))}
    for index, (key, value) in enumerate(QUIET_GIT_SETTINGS.items()):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _gc_pid_is_live(path: Path) -> bool:
    """``gc.pid`` holds ``<pid> <host>``; it only means maintenance while that process lives."""
    try:
        fields = path.read_text().split()
        pid = int(fields[0])
    except (OSError, ValueError, IndexError):
        return True  # unreadable: cannot prove it stale, so refuse
    if len(fields) > 1 and fields[1] != socket.gethostname():
        return True
    return _pid_alive(pid)


def git_maintenance_running() -> bool:
    """Whether any ``git ... maintenance|gc`` process is alive (``/proc`` scan; with no ``/proc``
    it cannot tell, so it answers yes)."""
    proc = Path("/proc")
    if not proc.is_dir():
        return True
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if argv and Path(argv[0].decode(errors="replace")).name.startswith("git"):
            if {b"maintenance", b"gc"} & set(argv[1:]):
                return True
    return False


def in_flight_maintenance(root: Path, *, running=git_maintenance_running) -> list[Path]:
    """Lock files under ``root`` that show git maintenance genuinely running.

    A lock file alone is not proof: a killed run leaves ``gc.pid`` / ``maintenance.lock`` behind.
    ``gc.pid`` counts only while its pid is alive; ``maintenance.lock`` only while some git
    maintenance/gc process is (bh-rlgnua.5)."""
    busy: list[Path] = []
    for p in Path(root).rglob("gc.pid"):
        if p.is_file() and _gc_pid_is_live(p):
            busy.append(p)
    locks = [p for p in Path(root).rglob("maintenance.lock") if p.is_file()]
    if locks and running():
        busy.extend(locks)
    return sorted(busy)
