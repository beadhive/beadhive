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

Coalescing uses two ``flock`` files per store. A child first takes ``pending`` without
blocking; failing that, another child is already queued and has not started pushing, so its
push will carry this verb's (already committed) writes, and this child exits. Holding
``pending``, it blocks on ``running``, then releases ``pending`` BEFORE it pushes, so any later
writer that finds ``pending`` taken knows the holder's push is still ahead of it.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import hashlib
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from . import bd, engine, fence_orphan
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
    return config.home() / "run" / "state-push"


def store_key(main) -> str:
    """A stable per-store lock name: one hive clone maps to one Dolt store."""
    resolved = str(Path(main).resolve())
    return hashlib.sha256(resolved.encode()).hexdigest()[:16]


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


def run_coalesced(locks: Path, key: str, push: Callable[[], int]) -> str:
    """Run ``push`` unless an already-queued push will carry this caller's writes.

    Returns ``"coalesced"`` when it stood down, else ``"pushed"`` / ``"failed"`` from
    ``push``'s return code. Both locks are ``flock``s, so they die with their descriptors and a
    killed child never wedges the queue."""
    pending = _open_lock(locks / f"{key}.pending.lock")
    try:
        try:
            fcntl.flock(pending, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "coalesced"
        running = _open_lock(locks / f"{key}.running.lock")
        try:
            fcntl.flock(running, fcntl.LOCK_EX)
            # Hand the queue slot to the next writer before committing: anyone who now finds
            # `pending` taken is behind a holder whose commit has not happened yet.
            os.close(pending)
            pending = -1
            return "pushed" if push() == 0 else "failed"
        finally:
            os.close(running)
    finally:
        if pending >= 0:
            os.close(pending)


def _stamp() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


def _load_config():
    return config.load()


def _push_once(main: str, actor: str, message: str) -> int:
    cfg = _load_config()
    started = time.monotonic()
    res = engine.get_engine(cfg).push_state(main, actor=actor, message=message, commit=False)
    elapsed = time.monotonic() - started
    if res.returncode != 0:
        print(
            f"{_stamp()} pid={os.getpid()} ⚠ state push failed after {elapsed:.1f}s for {main} "
            f"({message}): {bd.err_line(res)}",
            flush=True,
        )
    else:
        print(
            f"{_stamp()} pid={os.getpid()} ✓ state pushed in {elapsed:.1f}s for {main} ({message})",
            flush=True,
        )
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
