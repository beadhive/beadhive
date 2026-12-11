"""``bh host runtime launcher-restore``: put the previous launcher back (bh-luz16s).

Host runtime ADR Decision 5 ("A bad launcher") and docs/HOST-RUNTIME.md ("Write order"). When
``$BH_HOME/launcher/bh-host-launch`` itself cannot start, the daemon is down and nothing native
can repair it, so this verb is Python: it copies ``launcher/bh-host-launch.previous`` (the
launcher the last promotion replaced) back over ``launcher/bh-host-launch`` and writes the
switch record's nonce into ``launcher/promoted`` **when that switch is ``confirmed``**, so neither
the next launcher start nor a ``reconcile`` promotes the bad launcher again; the next ``confirm``
promotes afresh. For a ``pending``, ``held`` or ``rolled-back`` switch, or with no record or an
unreadable one, the marker is left as it is: a pending switch's own ``confirm`` must still
promote its launcher.

It is one of the two Python writers of ``launcher/`` (with ``adopt``). It writes nothing else:
never ``switch.json``, ``current`` or ``previous`` (it only creates the empty ``switch.lock``
when no writer has created it yet, as every writer does). It holds ``switch.lock`` exclusively
for the whole read-and-write, like every native writer, and only for that. Every write is a fresh
temporary in ``launcher/`` (a leftover, a planted symlink included, is unlinked first and the
new one is created exclusive and not following a symlink), flushed, renamed over its target,
then the directory flushed (``F_FULLFSYNC`` on macOS), so a launcher is in place at every step.
``.previous`` is kept, so a restore can be repeated.
"""

from __future__ import annotations

import errno
import fcntl
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import host_runtime_reader as reader

#: Refused: nothing was written.
EXIT_OK, EXIT_REFUSED = 0, 1

#: How long to wait for ``switch.lock`` before refusing (a writer holds it only to decide and
#: write, never while waiting on a daemon or the network).
LOCK_WAIT_S = 30.0
_LOCK_POLL_S = 0.05


class RestoreRefused(Exception):
    """A precondition does not hold; nothing was written."""


@dataclass
class RestoreResult:
    launcher: Path
    restored_from: Path
    promoted: str | None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": True,
            "action": "restored",
            "launcher": str(self.launcher),
            "restored_from": str(self.restored_from),
            "promoted": self.promoted,
            "notes": list(self.notes),
        }


def _fsync(fd: int) -> None:
    """``fsync(2)``; ``F_FULLFSYNC`` on macOS, falling back only where it is unsupported."""
    full = getattr(fcntl, "F_FULLFSYNC", None)
    if full is not None:
        try:
            fcntl.fcntl(fd, full)
            return
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EINVAL, errno.ENOTTY):
                raise
    os.fsync(fd)


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        _fsync(fd)
    finally:
        os.close(fd)


def _unlink_if_present(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _replace(tmp: Path, target: Path, data: bytes, mode: int) -> None:
    """Write *data* to a fresh *tmp*, flush it, rename it over *target*, flush the directory."""
    _unlink_if_present(tmp)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(tmp, flags, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fchmod(fd, mode)
        _fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, target)
    _fsync_dir(target.parent)


class _SwitchLock:
    """The exclusive ``switch.lock``, tried without blocking until *wait_s* passes."""

    def __init__(
        self,
        home: Path,
        *,
        wait_s: float,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self.path = home / "switch.lock"
        self.wait_s, self.clock, self.sleep = wait_s, clock, sleep
        self.fd: int | None = None

    def __enter__(self) -> _SwitchLock:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o644)
        deadline = self.clock() + self.wait_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if self.clock() >= deadline:
                    os.close(fd)
                    raise RestoreRefused(
                        f"{self.path} stayed locked for {self.wait_s:.0f}s (a switch writer is "
                        "running); try again"
                    ) from None
                self.sleep(_LOCK_POLL_S)
        self.fd = fd
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.fd is not None:
            os.close(self.fd)  # closing releases the flock
            self.fd = None


def restore(
    home: Path,
    *,
    wait_s: float = LOCK_WAIT_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> RestoreResult:
    """Copy ``launcher/bh-host-launch.previous`` over ``launcher/bh-host-launch``.

    Raises :class:`RestoreRefused` (nothing written) when ``$BH_HOME`` or ``launcher/`` is not a
    real directory or there is no ``.previous`` regular file to restore.
    """
    if not home.is_dir():
        raise RestoreRefused(f"{home} is not a directory (set BH_HOME)")
    directory = home / "launcher"
    if directory.is_symlink() or not directory.is_dir():
        raise RestoreRefused(
            f"{directory} is not a real directory; nothing to restore (or refusing to write "
            "through a symlink)"
        )
    name = reader.LAUNCHER_NAME
    previous = directory / f"{name}.previous"
    launcher = directory / name
    with _SwitchLock(home, wait_s=wait_s, clock=clock, sleep=sleep):
        try:
            st = os.lstat(previous)
        except FileNotFoundError:
            raise RestoreRefused(
                f"no {previous}: no launcher has been replaced by a promotion, so there is "
                "nothing to restore"
            ) from None
        if not os.path.isfile(previous) or os.path.islink(previous) or st.st_size == 0:
            raise RestoreRefused(f"{previous} is not a regular, non-empty file; not restoring it")
        data = previous.read_bytes()
        _replace(directory / f"{name}.new", launcher, data, 0o755)
        result = RestoreResult(launcher=launcher, restored_from=previous, promoted=None)
        found = reader.read_record(home)
        if (
            found.kind == "record"
            and found.record is not None
            and found.record.state == "confirmed"
        ):
            # The installed launcher now matches this confirmed switch: record its nonce, so
            # neither the next start nor reconcile promotes the bad one again.
            nonce = found.record.nonce
            _replace(directory / "promoted.new", directory / "promoted", nonce.encode(), 0o644)
            result.promoted = nonce
        elif found.kind == "record" and found.record is not None:
            # A pending, held or rolled-back switch: its own confirm must still promote, so
            # the marker is left as it is (writing this nonce would block that promotion).
            result.notes.append(
                f"the switch is {found.record.state}, not confirmed: launcher/promoted is "
                "unchanged, so its confirm still promotes"
            )
        else:
            why = (
                "no switch record" if found.kind == "absent" else "the switch record is unreadable"
            )
            result.notes.append(f"{why}: no nonce to record, so launcher/promoted is unchanged")
        return result
