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

Every bead-state push that goes through ``Engine.push_state`` is serialized per store on this
host (bh-8jvrue). ``Engine.push_state`` holds ``running`` (:func:`store_lock`) around the whole
push, so the inline callers (``finish``, ``close``, ``report``, ``bh sync``, the hq paths,
onboard, public and fence publish), the ``hive.sync`` loop and this child never run two
``bd dolt push`` runs of one store at once. The lock is keyed by the STORE, not the hive clone:
the shared-server data directory plus the database name (:func:`store_identity`), so two clones
or worktrees of one hive share it and two hives on one server do not. Concurrent pushes of one
store race on the remote's manifest (an S3 remote without conditional writes keeps the last
writer) and each runs its own whole-store ``dolt fsck``. The lock is unconditional: no config
turns it off.

Two limits, both known and not yet closed:

* Pushes that do not go through ``Engine.push_state`` take no lock: the ``fence_data`` data
  mover's own ``dolt push`` / ``DOLT_PUSH`` (cut-over step C5, rollback step R4, writer adopt
  step 2 via ``writer_adopt``) and the operator passthrough ``bh bd dolt push``. A follow-up
  puts the fence_data pushes under the same lock before the coalescing pusher lands.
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

Every push, inline or not, appends one outcome line to the same log (:func:`record`), so the
log counts pushes rather than only the background ones.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import hashlib
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import bd, engine, fence_orphan, store_locator
from .config_consumer_ports import work_settings as config

MODES = ("sync", "background")
DEFAULT_MODE = "sync"
LOG_NAME = "state-push.log"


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
    path = store_locator.database_dir(hive)
    try:
        return str(path.resolve())
    except (OSError, RuntimeError):
        return str(path.absolute())


def store_key(cwd) -> str:
    """A stable per-store lock name, from :func:`store_identity` (not the clone path)."""
    return hashlib.sha256(store_identity(cwd).encode()).hexdigest()[:16]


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


#: ``running`` lock files this thread already holds, each with the seconds the outer hold
#: waited. ``flock`` locks belong to an open file description, so a second ``open`` + ``flock``
#: of a held file from the same thread would wait on itself; the holder re-enters instead
#: (``run_coalesced`` -> ``Engine.push_state``) and reports the outer wait, so the child's log
#: line carries the time it really queued. Per thread, because another thread of the process
#: must still wait its turn.
_HELD = threading.local()


def _held() -> dict[str, float]:
    held = getattr(_HELD, "paths", None)
    if held is None:
        held = _HELD.paths = {}
    return held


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
def _hold_running(path: Path, on_wait: Callable[[Path], None] | None = None) -> Iterator[float]:
    """Hold the ``running`` lock at ``path``, blocking until it is free; yield the seconds
    waited. A re-entry by the holding thread yields the outer hold's wait. ``on_wait`` runs
    once, before blocking, only when the lock is taken."""
    name = str(path)
    held = _held()
    if name in held:
        yield held[name]
        return
    fd = _open_lock(path)
    try:
        started = time.monotonic()
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if on_wait is not None:
                on_wait(path)
            fcntl.flock(fd, fcntl.LOCK_EX)
        waited = time.monotonic() - started
        held[name] = waited
        try:
            yield waited
        finally:
            held.pop(name, None)
    finally:
        os.close(fd)


def store_lock(cwd, *, locks: Path | None = None) -> contextlib.AbstractContextManager[float]:
    """Serialize a push of ``cwd``'s store against every other push of it on this host.

    ``Engine.push_state`` holds this around its whole push. Blocks until the store is free,
    printing one ``waiting for this store's push lock`` line to stderr when it has to wait, and
    yields the seconds it waited. Re-entrant per thread. The lock is a ``flock``, so it dies
    with its descriptor and a killed pusher never wedges the next one. Raises ``OSError`` when
    the lock file cannot be opened."""
    return _hold_running(_running_path(locks or lock_dir(), store_key(cwd)), _say_waiting)


def run_coalesced(locks: Path, key: str, push: Callable[[], int]) -> str:
    """Run ``push`` unless an already-queued push will carry this caller's writes.

    Returns ``"coalesced"`` when it stood down, else ``"pushed"`` / ``"failed"`` from
    ``push``'s return code. Both locks are ``flock``s, so they die with their descriptors and a
    killed child never wedges the queue. ``running`` is the same lock :func:`store_lock` takes,
    so ``push`` (``Engine.push_state``) re-enters it rather than waiting on itself."""
    pending = _open_lock(locks / f"{key}.pending.lock")
    try:
        try:
            fcntl.flock(pending, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "coalesced"
        with _hold_running(_running_path(locks, key)):
            # Hand the queue slot to the next writer before pushing: anyone who now finds
            # `pending` taken is behind a holder whose push has not started yet.
            os.close(pending)
            pending = -1
            return "pushed" if push() == 0 else "failed"
    finally:
        if pending >= 0:
            os.close(pending)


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
    raise SystemExit(main())
