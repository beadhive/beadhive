"""Where a `bh work` verb's best-effort bead-state push runs: inline or in a detached child.

`assign` and `submit` end by publishing the local bead state to the hive's Dolt remote
(`work._push_state`, bh-dw3e.6). `bd dolt push` runs `dolt fsck` over the WHOLE local store
before it transfers anything, so the push costs CPU in proportion to the store, not to the
change. On the factory's ~4 GB `bh` store that is about 5 minutes of one core per push
(bh-ez4hp4: `dolt fsck --quiet` measured at 293 s wall, 303 s user), which was almost all of a
5-minute `bh work assign`.

``work.state_push`` (per hive > global) picks where that push runs:

* ``sync`` (default) — inline, exactly as before: the verb waits for the push and prints
  ``⚠ state push failed`` when it fails.
* ``background`` — the verb runs ``bd dolt commit`` inline (about a second, so the lifecycle
  history keeps the verb's own commit and timestamp) and then starts a detached
  ``python -m beadhive.state_push`` child for ``bd dolt push`` alone. The child takes the same
  push path (fences, fsck, transfer) and appends its outcome to
  ``<bh home>/logs/state-push.log``. Children for the same store coalesce: at most one pushes
  while at most one more waits, so a burst of verbs costs at most two pushes rather than one
  per verb. When the child cannot start, the verb says so and pushes inline instead.

Every push of a bead store that bh issues is serialized per store on this host (bh-8jvrue,
bh-x1g80e.3), through one ``running`` lock per store. ``Engine.push_state`` holds it
(:func:`store_lock`) around the whole push, so the inline callers (``finish``, ``close``,
``report``, ``bh sync``, the hq paths, onboard, public and fence publish), the ``hive.sync`` loop
and this child never run two ``bd dolt push`` runs of one store at once. The ``fence_data``
engines take the same lock (:func:`identity_lock`) around each of their own pushes, whatever
branch or ref they target, because the remote manifest is per database: cut-over step C5,
rollback step R4, writer adopt step 2, the orphan divert and the open-policy frame publish (which
runs inside ``Engine.push_state``'s hold and re-enters it). The operator passthroughs that can
push the store (``bh bd dolt push``, ``bh bd federation sync``, ``bh bd sql`` running
``DOLT_PUSH``) take it too. The lock is keyed by the STORE, not the hive clone: the
shared-server data directory plus the database name (:func:`store_identity`; for the embedded
CLI engine, which holds the database directory itself, :func:`database_identity` of it), so two
clones or worktrees of one hive share it and two hives on one server do not. Concurrent pushes
of one store race on the remote's manifest (an S3 remote without conditional writes keeps the
last writer) and each runs its own whole-store ``dolt fsck``. The lock is unconditional: no
config turns it off.

Limits, both known:

* Pushes bh does not issue take no lock: a ``bd dolt push`` run outside bh, and bd's own
  ``dolt.auto-push`` (which bh hives must not enable). Only ``Engine.push_state`` pushes are
  logged (:func:`record`); the fence_data and passthrough pushes hold the lock but write no
  push-log line.
* The lock files live under ``<bh home>/run/state-push`` (:func:`lock_dir`), so the exclusion
  holds only among processes that share one bh home (``BH_HOME``). Every bh process of one
  host user does by default; two pushers of one store with different ``BH_HOME`` values do not
  exclude each other.

Coalescing adds a second ``flock`` file, ``pending``, used by this child only. A child first
takes ``pending`` without blocking; failing that, another child is already queued and has not
started pushing, so its push will carry this verb's (already committed) writes, and this child
exits. Holding ``pending``, it blocks on ``running``, then releases ``pending`` BEFORE it
pushes, so any later writer that finds ``pending`` taken knows the holder's push is still ahead
of it. An inline caller never stands down: it returns only once its own push has run.

Every ``Engine.push_state`` push, inline or not, appends one outcome line to the same log
(:func:`record`), so the log counts those pushes rather than only the background ones.

With ``hive.sync.single_pusher`` on (bh-kptl2v, :mod:`beadhive.state_pusher`) a verb that only
commits leaves an *unpushed* marker for its store next to the lock files,
``<bh home>/run/state-push/<store key>.flush.json`` (:func:`note_unpushed`): the time of the
oldest commit no push has carried yet and of the newest. A successful push of the store clears
it (:func:`record` → :func:`settle_unpushed`) when it started after the newest; otherwise it keeps
the marker from the push's start. The markers are what
:mod:`beadhive.state_unpublished` reports as ``flush pending``. With the key off no marker is ever
written, so :func:`record` finds none and does nothing more.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import bd, engine, fence_orphan, store_locator
from .config_consumer_ports import work_settings as config
from .modules.work.application import state_pull as pull_rule

MODES = ("sync", "background")
DEFAULT_MODE = "sync"
LOG_NAME = "state-push.log"
# Process-table names that mean a push may still be running under a lock holder.
_PUSH_PROCESS_NAMES = frozenset({"bd", "dolt"})


def mode(cfg, entry=None) -> str:
    """The configured ``work.state_push`` for ``entry`` (per hive > global > ``sync``).

    An unknown value reads as ``sync``: a typo keeps today's inline push instead of silently
    moving it out of the verb."""
    raw = config.work_value(cfg, entry or {}, "state_push", DEFAULT_MODE)
    value = str(raw or DEFAULT_MODE).strip().lower()
    return value if value in MODES else DEFAULT_MODE


def log_path() -> Path:
    return config.home() / "logs" / LOG_NAME


def lock_dir() -> Path:
    """Where the per-store ``flock`` files live: ``<bh home>/run/state-push``.

    Keyed by the store (:func:`store_key`) but placed under the bh home, not next to the store:
    pushers exclude each other only when they share one ``BH_HOME``."""
    return config.home() / "run" / "state-push"


def store_identity(cwd) -> str:
    """The Dolt store ``cwd``'s bead state lives in: its data directory plus database name.

    For a server-mode hive that is ``<shared-server dir>/dolt/<database>``, the same for every
    clone and worktree of the hive (``.beads/metadata.json`` is tracked) and different for two
    hives on one server. ``cwd=None`` means the process cwd, as for the bd child. A pure path
    derivation: it never starts a server or opens the store."""
    hive = Path.cwd() if cwd is None else Path(cwd)
    return database_identity(store_locator.database_dir(hive))


def database_identity(database_dir) -> str:
    """The store identity of a Dolt database directory already known by path (the fence_data
    CLI engine holds ``<store dir>/<database>`` itself, not the hive): the same normalisation
    :func:`store_identity` applies, so both name one store the same way."""
    path = Path(database_dir)
    try:
        return str(path.resolve())
    except (OSError, RuntimeError):
        return str(path.absolute())


def identity_key(identity: str) -> str:
    """A stable lock name for a store identity (see :func:`store_identity`)."""
    return hashlib.sha256(identity.encode()).hexdigest()[:16]


def store_key(cwd) -> str:
    """A stable per-store lock name, from :func:`store_identity` (not the clone path)."""
    return identity_key(store_identity(cwd))


def pull_record_path(cwd) -> Path:
    """The store's record of its last successful pull (bh-izfwlg): while one stands, claim may
    skip the next (:mod:`beadhive.modules.work.application.state_pull`)."""
    return _pull_record(store_key(cwd))


def _pull_record(key: str) -> Path:
    return config.home() / "run" / "state-pull" / f"{key}.json"


def forget_pull_record(cwd) -> None:
    """Drop it, so the next claim pulls. Best effort, like the push log."""
    try:
        pull_rule.forget(pull_record_path(cwd))
    except (OSError, RuntimeError, ValueError):
        pass


@contextlib.contextmanager
def unrecorded_push(key: str) -> Iterator[None]:
    """Around a push of the store ``key`` whose sent head nobody reads back (the fence's own
    movers, ``bh bd dolt push``), under its push lock: the record does not survive it."""
    record = _pull_record(key)
    with pull_rule.push_window(record):
        try:
            yield
        finally:
            pull_rule.forget(record)


def worker_argv(main, actor: str, message: str) -> list[str]:
    """`-P` keeps the working directory off ``sys.path``, so no file in a hive can shadow a
    module the child imports."""
    return [
        sys.executable,
        "-P",
        "-m",
        "beadhive.state_push",
        "--cwd",
        str(main),
        "--actor",
        actor,
        "--message",
        message,
    ]


def spawn(main, actor: str, message: str, *, popen=subprocess.Popen) -> Path:
    """Start the detached push child for ``main`` and return the log it appends to.

    The child gets its own session, no stdin, the log as stdout/stderr and the log directory as
    its working directory, so it outlives the verb, never writes to the verb's terminal and
    never runs from inside a hive. Raises ``OSError`` when it cannot start."""
    log = log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as sink:
        popen(  # noqa: S603 - our own module, fixed argv
            worker_argv(main, actor, message),
            cwd=str(log.parent),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    return log


def start(cfg, main, actor: str, message: str, *, popen=subprocess.Popen) -> Path | None:
    """Commit inline, then hand the push to the detached child; return the child's log.

    ``None`` means the inline path must handle it: a forwarded checkout (whose push is the
    primary's job, a no-op inline) or a commit that failed (the inline push re-runs it and
    refuses through the fence preflight exactly as a ``sync`` hive would). ``OSError`` means
    the child could not start; the caller warns and pushes inline."""
    if engine.forwarded(main):
        return None
    committed = engine.get_engine(cfg).commit_state(main, actor=actor, message=message)
    if fence_orphan.failed_commit(committed):
        return None
    return spawn(main, actor, message, popen=popen)


def _open_lock(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_RDWR | os.O_CREAT, 0o600)


@dataclasses.dataclass(frozen=True)
class _Hold:
    """One ``running`` lock this process holds: the seconds the hold waited for it, and who may
    re-enter it (``owner``: a thread ident, or ``None`` for every thread of the process)."""

    waited: float
    owner: int | None


#: ``running`` lock files this process holds, keyed by FILE IDENTITY (``st_dev``, ``st_ino``),
#: never by the path spelling: one store's lock reached as ``~/.beadhive/run/...`` and as the
#: symlink's target is one file (bh-hm1jnw). ``flock`` locks belong to an open file description,
#: so a second ``open`` + ``flock`` of a held file by its own holder would wait on itself; the
#: holder re-enters instead (``run_coalesced`` -> ``Engine.push_state`` -> an open-policy publish)
#: and reports the outer wait, so the child's log line carries the time it really queued. A hold
#: taken by :func:`store_lock` / :func:`identity_lock` is re-entered by its own thread only: another
#: thread of the process must still wait its turn. A :func:`run_coalesced` hold is the whole
#: process's push, so any thread of the process re-enters it (its push may run on another thread).
#:
#: ``python -m beadhive.state_push`` runs this file as ``__main__``, a second copy of the module
#: with a registry of its own; the ``__main__`` block hands over to the canonical module so the
#: child's holds and the engine's re-entries meet in this one registry.
_HOLDS: dict[tuple[int, int], _Hold] = {}
_HOLDS_GUARD = threading.Lock()


def _file_identity(fd: int) -> tuple[int, int]:
    info = os.fstat(fd)
    return (info.st_dev, info.st_ino)


def _reentry(identity: tuple[int, int]) -> _Hold | None:
    """The hold this caller may re-enter, or ``None`` when it must take the lock itself."""
    with _HOLDS_GUARD:
        hold = _HOLDS.get(identity)
    if hold is None or hold.owner not in (None, threading.get_ident()):
        return None
    return hold


def _say_waiting(path: Path) -> None:
    """The one line an inline pusher prints when another push of its store is running."""
    print(
        "… waiting for this store's push lock: another push of it is running on this host",
        file=sys.stderr,
        flush=True,
    )


def _running_path(locks: Path, key: str) -> Path:
    return locks / f"{key}.running.lock"


@contextlib.contextmanager
def _hold_running(
    path: Path,
    on_wait: Callable[[Path], None] | None = None,
    *,
    whole_process: bool = False,
) -> Iterator[float]:
    """Hold the ``running`` lock at ``path``, blocking until it is free; yield the seconds
    waited. A re-entry (see :data:`_HOLDS`) yields the outer hold's wait. ``on_wait`` runs
    once, before blocking, only when the lock is taken. ``whole_process`` lets every thread of
    this process re-enter the hold, not only the holding thread."""
    fd = _open_lock(path)
    try:
        identity = _file_identity(fd)
        outer = _reentry(identity)
        if outer is not None:
            os.close(fd)  # this descriptor holds no lock: closing it leaves the outer hold intact
            fd = -1
            yield outer.waited
            return
        started = time.monotonic()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if on_wait is not None:
                on_wait(path)
            fcntl.flock(fd, fcntl.LOCK_EX)
        waited = time.monotonic() - started
        with _HOLDS_GUARD:
            _HOLDS[identity] = _Hold(waited, None if whole_process else threading.get_ident())
        _note_holder(fd)
        try:
            yield waited
        finally:
            _clear_holder(fd)
            with _HOLDS_GUARD:
                _HOLDS.pop(identity, None)
    finally:
        if fd >= 0:
            os.close(fd)


def store_lock(cwd, *, locks: Path | None = None) -> contextlib.AbstractContextManager[float]:
    """Serialize a push of ``cwd``'s store against every other push of it on this host.

    ``Engine.push_state`` holds this around its whole push. Blocks until the store is free,
    printing one ``waiting for this store's push lock`` line to stderr when it has to wait, and
    yields the seconds it waited. Re-entrant per thread. The lock is a ``flock``, so it dies
    with its descriptor and a killed pusher never wedges the next one. Raises ``OSError`` when
    the lock file cannot be opened."""
    return identity_lock(store_identity(cwd), locks=locks)


def identity_lock(
    identity: str, *, locks: Path | None = None
) -> contextlib.AbstractContextManager[float]:
    """:func:`store_lock` for a store named by its identity rather than by a hive directory.

    The fence_data engines push through this (their CLI engine knows the database directory,
    not the hive): the same ``running`` file :func:`store_lock` takes for that store, so it is
    one lock, and re-entrant with it (an open-policy publish pushes from inside
    ``Engine.push_state``'s hold)."""
    return _hold_running(_running_path(locks or lock_dir(), identity_key(identity)), _say_waiting)


def run_coalesced(locks: Path, key: str, push: Callable[[], int]) -> str:
    """Run ``push`` unless an already-queued push will carry this caller's writes.

    Returns ``"coalesced"`` when it stood down, else ``"pushed"`` / ``"failed"`` from
    ``push``'s return code. Both locks are ``flock``s, so they die with their descriptors and a
    killed child never wedges the queue. ``running`` is the same lock :func:`store_lock` takes,
    so ``push`` (``Engine.push_state``) re-enters it rather than waiting on itself, from any
    thread of this process."""
    pending = _open_lock(locks / f"{key}.pending.lock")
    try:
        try:
            fcntl.flock(pending, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "coalesced"
        with _hold_running(_running_path(locks, key), whole_process=True):
            # Hand the queue slot to the next writer before pushing: anyone who now finds
            # `pending` taken is behind a holder whose push has not started yet.
            os.close(pending)
            pending = -1
            return "pushed" if push() == 0 else "failed"
    finally:
        if pending >= 0:
            os.close(pending)


# --- a wedged push lock (bh-hm1jnw) --------------------------------------------------------------
#
# The outer holder of a ``running`` lock writes ``{"pid", "since"}`` into the lock file once it
# holds it and empties the file before it lets go, so a diagnostic can name the holder and how long
# it has held the store without touching the lock. A record left by a killed holder names a pid
# that no longer holds the lock, and is ignored.


def _note_holder(fd: int) -> None:
    record = json.dumps({"pid": os.getpid(), "since": _wall()}, sort_keys=True) + "\n"
    try:
        os.ftruncate(fd, 0)
        os.pwrite(fd, record.encode(), 0)
    except OSError:
        pass  # best effort: the record only feeds the wedged-lock diagnostic


def _clear_holder(fd: int) -> None:
    try:
        os.ftruncate(fd, 0)
    except OSError:
        pass


def _holder_record(path: Path) -> tuple[int, float] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "null")
        return int(data["pid"]), float(data["since"])
    except (OSError, ValueError, TypeError, KeyError):
        return None


def push_timeout(environ=None) -> float:
    """The longest a push of any store may run before its own bounded wait ends it: the
    transfer allowance :func:`engine.transfer_timeout` gives the largest store (an explicit
    ``BEADS_FSCK_TIMEOUT``, else the fsck cap), plus the transfer margin."""
    env = os.environ if environ is None else environ
    fsck = engine.parse_duration(env.get(engine.FSCK_ENV))
    if fsck is None:
        cap = engine.parse_duration(env.get(engine.CAP_ENV))
        fsck = max(float(engine.FSCK_TIMEOUT), engine.MAX_FSCK_TIMEOUT if cap is None else cap)
    return max(engine.STATE_TIMEOUT, fsck + engine.TRANSFER_MARGIN)


def _flock_holders(path: Path) -> set[int] | None:
    """The pids holding a ``flock`` on ``path`` per ``/proc/locks`` (Linux), else ``None``
    when this host has no such table. Waiters (``->`` lines) are not holders."""
    try:
        info = path.stat()
        table = Path("/proc/locks").read_text(encoding="utf-8")
    except OSError:
        return None
    device = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    holders = set()
    for row in table.splitlines():
        fields = row.split()
        if len(fields) < 6 or fields[1] != "FLOCK":
            continue  # a waiter (`->`) or another lock kind
        if fields[5] == device:
            holders.add(int(fields[4]))
    return holders


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)  # signal 0: an existence probe, nothing is delivered
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _holds(path: Path, pid: int) -> bool:
    holders = _flock_holders(path)
    return pid in holders if holders is not None else _alive(pid)


def _process_table() -> list[tuple[int, int, str]] | None:
    """``(pid, ppid, command name)`` for every process, from ``/proc`` or else ``ps``; ``None``
    when neither answers."""
    rows = []
    try:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            try:
                stat = Path(entry.path, "stat").read_text(encoding="utf-8")
            except OSError:
                continue  # exited while we looked
            name = stat[stat.index("(") + 1 : stat.rindex(")")]
            ppid = int(stat[stat.rindex(")") + 2 :].split()[1])
            rows.append((int(entry.name), ppid, name))
        return rows
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(  # noqa: S603 - fixed argv
            ["ps", "-A", "-o", "pid=,ppid=,comm="],
            capture_output=True,
            text=True,
            check=True,
            timeout=engine.STATE_TIMEOUT,
        ).stdout
        for line in out.splitlines():
            pid, ppid, name = line.split(None, 2)
            rows.append((int(pid), int(ppid), Path(name.strip()).name))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return rows


def _has_push_child(pid: int) -> bool:
    """Whether ``pid`` has a ``bd`` or ``dolt`` process below it, i.e. a push is running. An
    unreadable process table answers ``True``: a lock whose push cannot be ruled out is never
    reported as wedged."""
    table = _process_table()
    if table is None:
        return True
    children: dict[int, list[tuple[int, str]]] = {}
    for child, parent, name in table:
        children.setdefault(parent, []).append((child, name))
    todo, seen = [pid], {pid}
    while todo:
        for child, name in children.get(todo.pop(), []):
            if name in _PUSH_PROCESS_NAMES:
                return True
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return False


@dataclasses.dataclass(frozen=True)
class WedgedLock:
    """A ``running`` lock held past the push timeout by a process running no ``bd``/``dolt``."""

    store: str
    pid: int
    held_for: float
    path: Path

    def line(self) -> str:
        return (
            f"wedged push lock: pid {self.pid} has held the push lock of store {self.store} "
            f"for {self.held_for:.0f}s with no bd/dolt child, so no push of that store can run "
            f"({self.path}); bh does not kill it"
        )


def wedged_locks(
    locks: Path | None = None,
    *,
    now: float | None = None,
    timeout: float | None = None,
    holds: Callable[[Path, int], bool] = _holds,
    has_push_child: Callable[[int], bool] = _has_push_child,
) -> list[WedgedLock]:
    """Every ``running`` lock under ``locks`` (default :func:`lock_dir`) whose holder has held it
    longer than :func:`push_timeout` and runs no ``bd``/``dolt``: a push that will never finish
    and that every later push of the store queues behind. Report only: it reads the lock files'
    holder records, the lock table and the process table, and never takes, breaks or kills
    anything."""
    directory = locks or lock_dir()
    at = _wall() if now is None else now
    limit = push_timeout() if timeout is None else timeout
    try:
        paths = sorted(directory.glob("*.running.lock"))
    except OSError:
        return []
    found = []
    for path in paths:
        record = _holder_record(path)
        if record is None:
            continue
        pid, since = record
        if at - since <= limit or not holds(path, pid) or has_push_child(pid):
            continue
        store = path.name.removesuffix(".running.lock")
        found.append(WedgedLock(store, pid, at - since, path))
    return found


FLUSH_SUFFIX = ".flush.json"


def _wall() -> float:
    """Epoch seconds, as ``hive_sync_state`` stamps flush requests."""
    return datetime.datetime.now(datetime.UTC).timestamp()


def flush_marker(key: str, *, locks: Path | None = None) -> Path:
    """The unpushed marker of the store named by lock key ``key`` (see :func:`note_unpushed`)."""
    return (locks or lock_dir()) / f"{key}{FLUSH_SUFFIX}"


@contextlib.contextmanager
def _marker_held(path: Path) -> Iterator[None]:
    fd = _open_lock(path.with_name(path.name.removesuffix(FLUSH_SUFFIX) + ".flush.lock"))
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _read_marker(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_marker(path: Path, data: dict) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def note_unpushed(cwd, *, hive: str = "", now: float | None = None, locks: Path | None = None):
    """Record that ``cwd``'s store holds a commit no push has carried yet; return its time.

    Keeps the OLDEST such time (``since``, what ``flush pending`` reports) and the NEWEST
    (``last``, which decides whether a push carried them all). Raises ``OSError`` when the
    marker cannot be written."""
    at = _wall() if now is None else now
    path = flush_marker(store_key(cwd), locks=locks)
    with _marker_held(path):
        data = _read_marker(path)
        since = data.get("since")
        merged = {
            "since": at if since is None else min(float(since), at),
            "last": max(float(data.get("last") or 0.0), at),
            "hive": hive or str(data.get("hive") or ""),
        }
        _write_marker(path, merged)
    return at


def settle_unpushed(key: str, started: float, *, locks: Path | None = None) -> None:
    """A push of the store ``key`` that STARTED at ``started`` succeeded (or found nothing to
    push): drop the marker when every commit it records was made before that, else keep it from
    ``started`` (later commits may have missed the push). A no-op without a marker."""
    path = flush_marker(key, locks=locks)
    if not path.exists():
        return
    with _marker_held(path):
        data = _read_marker(path)
        if not data or float(data.get("last") or 0.0) <= started:
            path.unlink(missing_ok=True)
            return
        data["since"] = max(float(data.get("since") or started), started)
        _write_marker(path, data)


def _stamp() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _load_config():
    return config.load()


def record(cwd, message: str, result, *, elapsed: float, waited: float) -> None:
    """Append one push's outcome to the push log. Best effort: a log that cannot be written
    never changes the push's result."""
    where = Path.cwd() if cwd is None else cwd
    tail = f"for {where} ({message}) waited={waited:.1f}s store={store_key(cwd)}"
    if getattr(result, "returncode", 1) != 0:
        line = (
            f"{_stamp()} pid={os.getpid()} ⚠ state push failed after {elapsed:.1f}s {tail}: "
            f"{bd.err_line(result)}"
        )
    else:
        line = f"{_stamp()} pid={os.getpid()} ✓ state pushed in {elapsed:.1f}s {tail}"
    try:
        log = log_path()
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as sink:
            sink.write(line + "\n")
    except (OSError, RuntimeError, ValueError):
        pass
    if getattr(result, "returncode", 1) == 0:
        try:
            settle_unpushed(store_key(cwd), _wall() - elapsed)
        except (OSError, RuntimeError, ValueError):
            pass
    else:
        # the remote may hold something this store lacks: the next claim pulls
        forget_pull_record(where)


def _push_once(main: str, actor: str, message: str) -> int:
    """The child's push. ``Engine.push_state`` records the outcome in the log itself."""
    cfg = _load_config()
    res = engine.get_engine(cfg).push_state(main, actor=actor, message=message, commit=False)
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m beadhive.state_push")
    parser.add_argument("--cwd", required=True)
    parser.add_argument("--actor", default="")
    parser.add_argument("--message", default="")
    args = parser.parse_args(argv)
    outcome = run_coalesced(
        lock_dir(),
        store_key(args.cwd),
        lambda: _push_once(args.cwd, args.actor, args.message),
    )
    if outcome == "coalesced":
        print(
            f"{_stamp()} pid={os.getpid()} ↷ state push for {args.cwd} ({args.message}) "
            "coalesced into an already-queued push",
            flush=True,
        )
    return 0 if outcome != "failed" else 1


if __name__ == "__main__":
    # `python -m` runs this file as `__main__`: a second copy of the module whose `_HOLDS` the
    # engine (which imports `beadhive.state_push`) never sees, so its push would wait on this
    # child's own hold (bh-hm1jnw). Run the canonical module's `main` instead.
    import importlib

    raise SystemExit(importlib.import_module("beadhive.state_push").main())
