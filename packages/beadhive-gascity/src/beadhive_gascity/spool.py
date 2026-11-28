"""Session inputs handed from the runtime to the gc session program, one file per session.

`gc session new` takes no program arguments, so `schedule()` writes the seat manager's argv
and environment to `<spool>/<alias>.json` and then asks gc for a session under that alias. The
session program (:mod:`beadhive_gascity.session`) reads the file named by `$GC_ALIAS`.

The alias is derived from the loop's session id alone, so a restarted loop finds the same gc
session and the same files from its persisted handle. Once a turn is settled the file is
replaced by a tombstone (no argv, no environment): a session gc starts again under that alias
then has nothing to run and closes itself.

Files are owner-only (0600 in a 0700 directory) because the environment may hold what a seat
needs to run, and are written atomically.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path

__all__ = [
    "ALIAS_PREFIX",
    "InsecureSpool",
    "ensure_dir",
    "alias_for",
    "default_dir",
    "read",
    "retire",
    "write",
]

ALIAS_PREFIX = "bh-"
_ALIAS_RE = re.compile(r"^bh-[0-9a-f]{20}$")


def default_dir() -> Path:
    """``$BH_HOME/gascity/spool`` (``~/.beadhive/gascity/spool`` without ``BH_HOME``)."""
    home = os.environ.get("BH_HOME") or str(Path.home() / ".beadhive")
    return Path(home) / "gascity" / "spool"


def alias_for(session_id: str) -> str:
    """The gc session alias for the loop's *session_id*: stable, short and shell-safe."""
    return ALIAS_PREFIX + hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:20]


def is_alias(alias: str) -> bool:
    return bool(_ALIAS_RE.fullmatch(alias))


def path_for(spool_dir: Path, alias: str) -> Path:
    if not is_alias(alias):
        raise ValueError("not a beadhive-gascity session alias")
    return Path(spool_dir) / f"{alias}.json"


class InsecureSpool(PermissionError):
    """The spool directory or a spool file could be written by someone other than this user, so
    its argv and environment cannot be trusted (bh-1kvun). Names the path, never the contents."""


def _check_private(st: os.stat_result, what: str, path: Path, *, allowed: int) -> None:
    if st.st_uid != os.getuid():
        raise InsecureSpool(f"{what} {path} is not owned by this user")
    if stat.S_IMODE(st.st_mode) & ~allowed:
        raise InsecureSpool(f"{what} {path} is group- or world-accessible")


def ensure_dir(spool_dir: Path) -> Path:
    """Create the spool directory 0700, or check an existing one: a real directory (not a
    symlink) owned by this user that nobody else can write or read."""
    spool_dir = Path(spool_dir)
    spool_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    st = os.lstat(spool_dir)
    if not stat.S_ISDIR(st.st_mode):
        raise InsecureSpool(f"spool directory {spool_dir} is not a directory")
    _check_private(st, "spool directory", spool_dir, allowed=0o700)
    return spool_dir


def _write_private(path: Path, doc: dict) -> None:
    ensure_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    # O_EXCL + O_NOFOLLOW: never write through a name someone planted.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def write(
    spool_dir: Path,
    *,
    session_id: str,
    bead_id: str,
    argv: list[str],
    env: dict[str, str],
    workspace: str,
) -> Path:
    """Write the inputs of a new session; refuses to overwrite one (a session id is used once)."""
    alias = alias_for(session_id)
    path = path_for(ensure_dir(spool_dir), alias)
    if os.path.lexists(path):
        raise FileExistsError(f"session inputs for {alias} already exist")
    _write_private(
        path,
        {
            "alias": alias,
            "session_id": session_id,
            "bead_id": bead_id,
            "workspace": workspace,
            "argv": argv,
            "env": env,
            "retired": False,
        },
    )
    return path


def read(spool_dir: Path, alias: str) -> dict | None:
    """The session's inputs, a tombstone (``retired`` true), or ``None`` when there is no file.

    Raises :class:`InsecureSpool` when the directory or the file could have been written by
    anyone but this user: the file names a program to exec."""
    path = path_for(spool_dir, alias)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:  # ELOOP: a symlink was planted under the alias
        raise InsecureSpool(f"spool file {path} is not a regular file") from exc
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise InsecureSpool(f"spool file {path} is not a regular file")
        _check_private(st, "spool file", path, allowed=0o600)
        dir_st = os.lstat(path.parent)
        if not stat.S_ISDIR(dir_st.st_mode):
            raise InsecureSpool(f"spool directory {path.parent} is not a directory")
        _check_private(dir_st, "spool directory", path.parent, allowed=0o700)
        doc = json.loads(fh.read())
    return doc if isinstance(doc, dict) else None


def retire(spool_dir: Path, alias: str) -> None:
    """Replace the session's inputs with a tombstone that keeps only who it was for."""
    current = read(spool_dir, alias) or {}
    _write_private(
        path_for(spool_dir, alias),
        {
            "alias": alias,
            "session_id": current.get("session_id"),
            "bead_id": current.get("bead_id"),
            "workspace": current.get("workspace"),
            "retired": True,
        },
    )
