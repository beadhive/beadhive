"""The host-local merge lock a non-writer takes instead of the bd merge-slot row (bh-vx6qni.5).

Under an effective ``open`` write policy with ``work.integration.mode: shared``, a frame that is
not the hive's writer may run ``work merge`` / ``work finish`` (bh-ktyvw6), but the bd merge slot
is a bd row on the frame's replica and ``open`` does not allow that write off the writer. The git
compare-and-swap push of the integration branch (bh-4nozqp, :mod:`beadhive.work_shared_land`)
already serializes frames across hosts; the slot only has to keep two merges on ONE host out of
the land at once, so a host-local lock is enough.

The lock is one ``flock(2)`` file per hive under ``<bh home>/state/``, taken non-blocking and
released by the kernel when the process exits however it dies, so there is no stale-lock wedge
and nothing to reclaim. The writer frame, and every other policy and mode, keep the bd slot
(:func:`applies` is the one decision). The holder is written into the lock file only to name it
in a refusal; the lock itself is the ``flock``.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path

from . import host, registry
from .config_consumer_ports import work_settings as config


def off_writer(cfg, entry) -> bool:
    """Whether this host is not the hive's writer under an ``open`` write policy
    (:func:`beadhive.write_policy.open_write`)."""
    write_policy = importlib.import_module("beadhive.write_policy")
    return write_policy.open_write(registry.hive_dir(entry), cfg) is not None


def applies(cfg, entry) -> bool:
    """Whether a merge/finish on this host takes the local lock: shared integration is active for
    the hive AND this host is not the hive's writer. Fails closed to ``False`` (the bd slot, as
    today) when anything cannot be resolved."""
    if not entry:
        return False
    worktree = importlib.import_module("beadhive.worktree")
    try:
        return bool(worktree.shared_integration_active(cfg, entry)) and off_writer(cfg, entry)
    except Exception:  # noqa: BLE001 - unresolvable means the bd slot, as before
        return False


def lock_path(entry) -> Path:
    """``<bh home>/state/merge-lock-<prefix>.lock``: one lock per hive on this host."""
    name = str(entry.get("prefix") or registry.hive_dir(entry).name)
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in name)
    return config.home() / "state" / f"merge-lock-{safe}.lock"


@dataclass
class LocalMergeLock:
    """A held host-local merge lock; :meth:`release` is idempotent."""

    path: Path
    _fd: int | None

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(fd)


class LockHeld(RuntimeError):
    """Another merge on this host holds the lock; ``holder`` says who (best effort)."""

    def __init__(self, path: Path, holder: str):
        super().__init__(
            f"another merge on this host holds the host-local merge lock {path}"
            + (f" (holder: {holder})" if holder else "")
        )
        self.path = path
        self.holder = holder


def _holder_text(actor: str) -> str:
    return json.dumps(
        {
            "actor": actor or "unknown",
            "pid": os.getpid(),
            "host": host.host_id(),
            "ts": int(time.time()),
        }
    )


def _describe(raw: str) -> str:
    try:
        data = json.loads(raw)
        return f"{data['actor']} pid {data['pid']} since {data['ts']}"
    except (ValueError, KeyError, TypeError):
        return ""


def acquire(entry, actor: str) -> LocalMergeLock:
    """Take the hive's local merge lock without waiting; :class:`LockHeld` when it is taken."""
    path = lock_path(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        try:
            holder = _describe(os.pread(fd, 4096, 0).decode("utf-8", "replace"))
        finally:
            os.close(fd)
        raise LockHeld(path, holder) from None
    os.ftruncate(fd, 0)
    os.pwrite(fd, _holder_text(actor).encode(), 0)
    return LocalMergeLock(path, fd)
