"""Process-tree termination shared by the test watchdog and the validation recipe runner.

Lifted from ``scripts/test-watchdog.py`` (bh-k02fo2) so the key runner's own SIGTERM path
(bh-s0j7va) reuses the one tree-kill instead of growing a second: a ``/proc`` (or ``ps``)
snapshot, a parent-pid subtree walk, pid-recycle-safe signalling, and :func:`terminate`, which
``SIGTERM``s a selection, waits a bounded grace on an injected :class:`Clock`, then ``SIGKILL``s
what is left.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

#: How often a terminate loop re-selects the tree while waiting.
POLL_SECONDS = 0.05


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass(frozen=True)
class Proc:
    """One process as the tree walk sees it. ``start`` is ``/proc``'s start time (clock ticks
    since boot): with the pid it names exactly one process. ``None`` where it cannot be read."""

    pid: int
    parent: int
    state: str
    start: str | None
    pgrp: int | None = None


def has_proc() -> bool:
    return Path("/proc/self/stat").exists()


def proc_stat(pid: int) -> Proc | None:
    """``pid`` from ``/proc/<pid>/stat``; ``None`` when it is gone or unreadable."""
    try:
        data = Path(f"/proc/{pid}/stat").read_bytes()
        # The command name may hold spaces and parentheses: the fields start after the last ")".
        fields = data[data.rindex(b")") + 2 :].split()
        return Proc(pid, int(fields[1]), fields[0].decode(), fields[19].decode(), int(fields[2]))
    except (OSError, ValueError, IndexError):
        return None


def snapshot() -> list[Proc]:
    """Every process on the host: ``/proc`` where there is one, else ``ps`` (no start time)."""
    if has_proc():
        rows = []
        for name in os.listdir("/proc"):
            if name.isdigit():
                row = proc_stat(int(name))
                if row is not None:
                    rows.append(row)
        return rows
    try:
        ps = subprocess.Popen(
            ["ps", "-axo", "pid=,ppid=,state="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        stdout, _ = ps.communicate(timeout=5)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in stdout.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[0].isdigit() and fields[1].isdigit():
            if int(fields[0]) != ps.pid:
                rows.append(Proc(int(fields[0]), int(fields[1]), fields[2][:1], None))
    return rows


def subtree(roots: Iterable[int], rows: Sequence[Proc]) -> list[Proc]:
    """Every row descended from one of ``roots`` (a root's own row included), by parent pid."""
    children: dict[int, list[Proc]] = {}
    by_pid = {row.pid: row for row in rows}
    for row in rows:
        children.setdefault(row.parent, []).append(row)
    selected: dict[int, Proc] = {}
    pending = [by_pid[pid] for pid in roots if pid in by_pid]
    while pending:
        row = pending.pop()
        if row.pid in selected:
            continue
        selected[row.pid] = row
        pending.extend(children.get(row.pid, []))
    return list(selected.values())


def alive(row: Proc) -> bool:
    return not row.state.startswith(("Z", "X"))


def signal_process(row: Proc, sig: signal.Signals) -> bool:
    """Send ``sig`` to exactly ``row``: by pid, and on Linux through a pidfd once the pid's start
    time still matches, so a recycled pid is never hit. True when it was delivered."""
    if row.start is not None and hasattr(os, "pidfd_open"):
        try:
            pidfd = os.pidfd_open(row.pid)
        except OSError:
            return False
        try:
            now = proc_stat(row.pid)
            if now is None or now.start != row.start:
                return False
            signal.pidfd_send_signal(pidfd, sig)
            return True
        except OSError:
            return False
        finally:
            os.close(pidfd)
    try:
        os.kill(row.pid, sig)
        return True
    except OSError:
        return False


def signal_process_group(process_group: int | None, sig: signal.Signals) -> None:
    if process_group is None:
        return
    try:
        os.killpg(process_group, sig)
    except OSError:
        pass


def terminate(
    select: Callable[[], list[Proc]],
    *,
    grace: float,
    clock: Clock,
    also: Callable[[signal.Signals], None] = lambda sig: None,
    reap: Callable[[], None] = lambda: None,
) -> tuple[set[int], list[Proc]]:
    """``SIGTERM`` what ``select`` returns, wait up to ``grace``, then ``SIGKILL`` whatever it still
    returns until it returns nothing or another ``max(grace, 1)`` has passed. ``also`` is called
    with each signal sent (the process group). Returns the pids signalled and the survivors."""
    signalled: set[int] = set()
    targets = select()
    also(signal.SIGTERM)
    for row in targets:
        if signal_process(row, signal.SIGTERM):
            signalled.add(row.pid)
    deadline = clock.monotonic() + grace
    while targets and clock.monotonic() < deadline:
        clock.sleep(POLL_SECONDS)
        reap()
        targets = select()
    deadline = clock.monotonic() + max(grace, 1.0)
    while True:
        reap()
        targets = select()
        if not targets:
            return signalled, []
        also(signal.SIGKILL)
        for row in targets:
            if signal_process(row, signal.SIGKILL):
                signalled.add(row.pid)
        if clock.monotonic() >= deadline:
            return signalled, targets
        clock.sleep(POLL_SECONDS)
