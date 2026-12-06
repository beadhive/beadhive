"""Session inputs handed from the runtime to the gc session program, one file per session.

`gc session new` takes no program arguments, so `schedule()` writes the seat manager's argv
and environment to `<spool>/<alias>.json` and then asks gc for a session under that alias. The
session program (:mod:`beadhive_gascity.session`) reads the file named by `$GC_ALIAS`.

The alias is derived from the loop's session id alone, so a restarted loop finds the same gc
session and the same files from its persisted handle. Once a turn is settled the file is
replaced by a tombstone (no argv, no environment): a session gc starts again under that alias
then has nothing to run and closes itself.

Each session also has at most one gate, `<spool>/<alias>.gate`: the one decision of whether
its seat manager may start. The session program takes it (``started``) before it execs the
manager; the runtime takes it (``ended``) before it reports a turn that never started as over.
The gate is created with a hard link, which either creates the name or fails because it exists,
so exactly one side wins and the other side sees the winner's state. A session program that
loses runs nothing; a runtime that loses leaves the turn in flight.

Files are owner-only (0600 in a 0700 directory) because the environment may hold what a seat
needs to run, and are written atomically.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import socket
import stat
from pathlib import Path

__all__ = [
    "ALIAS_PREFIX",
    "GATE_ENDED",
    "GATE_EXEC_FAILED",
    "GATE_STARTED",
    "InsecureSpool",
    "alias_for",
    "check_dir",
    "default_dir",
    "ensure_dir",
    "check_links",
    "fail_start",
    "host_id",
    "process_gone",
    "read",
    "read_gate",
    "retire",
    "take_gate",
    "write",
]

#: Gate states. ``started``: a session program won and execs the manager. ``exec-failed``: that
#: program could not exec it (only the winner writes this). ``ended``: the runtime won, so no
#: seat manager for the session ever starts.
GATE_STARTED = "started"
GATE_EXEC_FAILED = "exec-failed"
GATE_ENDED = "ended"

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


def check_dir(spool_dir: Path) -> None:
    """Refuse (:class:`InsecureSpool`) an existing spool directory that :func:`ensure_dir` would
    refuse. A directory that does not exist yet is fine: it is created 0700 on first use."""
    spool_dir = Path(spool_dir)
    try:
        st = os.lstat(spool_dir)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(st.st_mode):
        raise InsecureSpool(f"spool directory {spool_dir} is not a directory")
    _check_private(st, "spool directory", spool_dir, allowed=0o700)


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


# ---- the start gate -----------------------------------------------------------------------


def gate_path(spool_dir: Path, alias: str) -> Path:
    if not is_alias(alias):
        raise ValueError("not a beadhive-gascity session alias")
    return Path(spool_dir) / f"{alias}.gate"


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def read_gate(spool_dir: Path, alias: str) -> dict | None:
    """The session's gate, or ``None`` when nobody took it yet. Raises :class:`InsecureSpool`
    for a gate that is not a regular file owned by this user, or one in a loose directory."""
    path = gate_path(spool_dir, alias)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise InsecureSpool(f"gate file {path} is not a regular file") from exc
    with os.fdopen(fd, "r", encoding="utf-8") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise InsecureSpool(f"gate file {path} is not a regular file")
        _check_private(st, "gate file", path, allowed=0o600)
        check_dir(path.parent)
        text = fh.read()
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        doc = None
    # A gate that exists is taken, whatever it holds: an unreadable one is never "free".
    return doc if isinstance(doc, dict) and doc.get("state") else {"state": "unknown"}


def host_id() -> str | None:
    """Where a pid in a gate means something: host name, boot and pid namespace. ``None`` where
    that cannot be established (not Linux, no /proc): a pid from such a gate is never trusted."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        pidns = os.readlink("/proc/self/ns/pid")
    except OSError:
        return None
    if not boot or not pidns:
        return None
    return f"{socket.gethostname()}|{boot}|{pidns}"


def _zombie(pid: int) -> bool:
    """Has *pid* exited and only waits to be reaped? ``False`` when that cannot be read."""
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="ascii", errors="replace")
    except OSError:
        return False
    fields = text[text.rfind(")") + 1 :].split()
    return bool(fields) and fields[0] == "Z"


def process_gone(gate: dict) -> bool:
    """Is the process that took *gate* certainly gone? ``True`` only when the gate was taken on
    this host (same boot, same pid namespace) and its pid no longer exists or is a zombie.

    Everything unsure answers ``False``: another or unknown host, a missing or odd pid, a pid we
    may not signal (someone else's, or reused by them). A pid reused by a live process of ours
    also answers ``False``, so reuse can only keep a turn in flight, never end one."""
    host = gate.get("host")
    pid = gate.get("pid")
    if not host or host != host_id():
        return False
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return _zombie(pid)


def check_links(spool_dir: Path) -> None:
    """Raise ``OSError`` when the spool directory's filesystem cannot make hard links: the start
    gate needs them, and without one neither side could ever take it."""
    spool_dir = ensure_dir(spool_dir)
    probe = spool_dir / f".link-probe.{secrets.token_hex(8)}"
    fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    linked = probe.with_name(probe.name + ".link")
    try:
        os.link(probe, linked)
    finally:
        probe.unlink(missing_ok=True)
        linked.unlink(missing_ok=True)


def take_gate(spool_dir: Path, alias: str, *, state: str, reason: str = "") -> tuple[bool, dict]:
    """Try to take the session's gate as *state*. ``(True, ours)`` when this call created it,
    ``(False, theirs)`` when it already existed (theirs is what the winner wrote).

    The gate document is written whole to a fresh temporary file and then hard-linked to the
    gate's name; ``link`` fails with ``EEXIST`` when the name exists (even as a symlink), so
    there is no moment at which a reader sees a half-written gate or two callers both win."""
    path = gate_path(ensure_dir(spool_dir), alias)
    doc = {"alias": alias, "state": state, "reason": reason, "pid": os.getpid(), "host": host_id()}
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            try:
                theirs = read_gate(spool_dir, alias)
            except OSError:  # planted or unreadable: taken all the same, by nobody we trust
                theirs = None
            return False, theirs or {"state": "unknown"}
    finally:
        tmp.unlink(missing_ok=True)
    _fsync_dir(path.parent)
    return True, doc


def fail_start(spool_dir: Path, alias: str, reason: str) -> None:
    """Mark a gate this process holds as ``started`` as ``exec-failed``: the manager never ran
    and, the gate being taken, never will. Only the gate's winner may call this."""
    _write_private(
        gate_path(spool_dir, alias),
        {
            "alias": alias,
            "state": GATE_EXEC_FAILED,
            "reason": reason,
            "pid": os.getpid(),
            "host": host_id(),
        },
    )
