#!/usr/bin/env python3
"""Run a test command with a fail-closed hang timeout and process diagnostics.

**The run owns its whole process tree (bh-k02fo2).** Killing only the command's process group
left daemons that tests start in their own session (``bd serve``, ``bd db-proxy-child``, ``dolt
sql-server``, ``bh-git-broker.py``, ``scripts/isolate`` and its ``bwrap`` children) running for
hours with ``ppid`` 1 after a timed-out run. So, on a timeout and on ``SIGTERM``, ``SIGINT`` or
``SIGHUP`` of the watchdog itself:

1. *Tree.* On Linux the watchdog is a child subreaper (``PR_SET_CHILD_SUBREAPER``): a descendant
   whose parent exits is re-parented to the watchdog, not to init, so a ``setsid`` daemon stays in
   the tree. Every live descendant and the command's process group get ``SIGTERM``, then
   ``SIGKILL`` after ``--grace``. Elsewhere the tree is the command's descendants and its group.
2. *Sweep.* Then every process of this user rooted in one of the run's scratch roots is stopped
   the same way: its working directory, executable, a path argument or its ``TMPDIR`` lies under
   a root. The roots are the watchdog's own run directory, each ``--scratch-root``, and every
   isolation-fence scratch (``bh-hermetic-*``, ``scripts/isolation.py``) a tree member had as
   ``TMPDIR`` before the kill. Linux only (it reads ``/proc``).

**Safety.** Only pids are signalled, never a name pattern; on Linux through a pidfd opened after
the pid's start time is re-checked, so a recycled pid is never hit. The watchdog itself and its
ancestors are never candidates, and a process is only a sweep candidate through a path under a
root, never its name.

The clock is injectable (``run(clock=...)``) so the deadline can be passed in a test without
waiting for it.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import IO, Any, Protocol

TIMEOUT_EXIT = 124
#: How often the watchdog checks the command, the deadline and orphaned zombies.
POLL_SECONDS = 0.05
#: The isolation fence's scratch prefix (``scripts/isolation.py`` ``SCRATCH_PREFIX``).
FENCE_SCRATCH_PREFIX = "bh-hermetic-"
#: Signals that abort the run: the tree is stopped before the watchdog exits.
ABORT_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name)
)
#: ``prctl`` option (linux/prctl.h).
PR_SET_CHILD_SUBREAPER = 36


class Clock(Protocol):
    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    parent: int
    state: str
    elapsed: str
    command: str


@dataclass(frozen=True)
class ActiveTest:
    pid: int
    worker: str
    nodeid: str | None
    signal_ready: bool


@dataclass(frozen=True)
class Proc:
    """One process as the tree walk sees it. ``start`` is ``/proc``'s start time (clock ticks
    since boot): with the pid it names exactly one process. ``None`` where it cannot be read."""

    pid: int
    parent: int
    state: str
    start: str | None


def _process_table() -> list[ProcessInfo]:
    try:
        ps = subprocess.Popen(
            ["ps", "-axo", "pid=,ppid=,state=,etime=,comm="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        stdout, _ = ps.communicate(timeout=5)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"child process diagnostics unavailable: {type(exc).__name__}", file=sys.stderr)
        return []
    rows = []
    for line in stdout.splitlines():
        fields = line.strip().split(maxsplit=4)
        if len(fields) != 5:
            continue
        try:
            row = ProcessInfo(int(fields[0]), int(fields[1]), *fields[2:])
        except ValueError:
            continue
        if row.pid != ps.pid:  # ps lists itself; it is not part of the run
            rows.append(row)
    return rows


def _descendants(root: int, rows: list[ProcessInfo]) -> list[ProcessInfo]:
    selected: list[ProcessInfo] = []
    parents = {root}
    remaining = list(rows)
    while parents:
        children = [row for row in remaining if row.parent in parents]
        selected.extend(children)
        remaining = [row for row in remaining if row not in children]
        parents = {row.pid for row in children}
    root_row = next((row for row in rows if row.pid == root), None)
    return ([root_row] if root_row is not None else []) + selected


def _active_tests(active_dir: Path, descendant_pids: set[int]) -> list[ActiveTest]:
    active: list[ActiveTest] = []
    for path in active_dir.glob("*.json"):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            pid = int(value["pid"])
            worker = str(value["worker"])
            nodeid = value.get("nodeid")
            signal_ready = value.get("signal_ready") is True
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if pid not in descendant_pids or path.name != f"{pid}.json":
            continue
        if nodeid is not None and not isinstance(nodeid, str):
            continue
        active.append(
            ActiveTest(
                pid=pid,
                worker="".join(char for char in worker if char.isalnum() or char in "-_")[:32],
                nodeid=nodeid[:512] if nodeid else None,
                signal_ready=signal_ready,
            )
        )
    return sorted(active, key=lambda item: (item.worker, item.pid))


def _diagnose(
    process: subprocess.Popen[bytes], active_dir: Path, tree_root: int
) -> list[ActiveTest]:
    print(
        f"\n=== TEST WATCHDOG TIMEOUT: pid {process.pid} did not finish ===",
        file=sys.stderr,
        flush=True,
    )
    rows = _descendants(tree_root, _process_table())
    rows = [row for row in rows if row.pid != os.getpid()]
    print("child process diagnostics (pid ppid state elapsed executable):", file=sys.stderr)
    if rows:
        for row in rows:
            print(
                f"  {row.pid} {row.parent} {row.state} {row.elapsed} {row.command}",
                file=sys.stderr,
            )
    else:
        print("  no live descendants found", file=sys.stderr)
    active = _active_tests(active_dir, {row.pid for row in rows})
    print("active pytest tests (parameter values omitted):", file=sys.stderr)
    if active:
        for item in active:
            print(
                f"  pid {item.pid} worker {item.worker or '?'}: {item.nodeid or 'idle'}",
                file=sys.stderr,
            )
    else:
        print("  no registered pytest processes", file=sys.stderr)
    if hasattr(signal, "SIGUSR1"):
        registered = [item for item in active if item.signal_ready]
        print(
            f"requesting registered pytest stacks from {len(registered)} process(es)",
            file=sys.stderr,
            flush=True,
        )
        for item in registered:
            try:
                os.kill(item.pid, signal.SIGUSR1)
            except OSError:
                pass
    return active


def _print_pytest_stacks(active_dir: Path, active: list[ActiveTest]) -> None:
    print("pytest stack diagnostics (arguments and locals omitted):", file=sys.stderr)
    printed = False
    for item in active:
        path = active_dir / f"{item.pid}.stack"
        try:
            stack = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not stack:
            continue
        printed = True
        print(f"--- pid {item.pid} worker {item.worker or '?'} ---", file=sys.stderr)
        print(stack[-65536:], file=sys.stderr, end="" if stack.endswith("\n") else "\n")
    if not printed:
        print("  no registered pytest stacks were captured", file=sys.stderr)


# ---- the process tree -----------------------------------------------------------------------


def _has_proc() -> bool:
    return Path("/proc/self/stat").exists()


def _proc_stat(pid: int) -> Proc | None:
    """``pid`` from ``/proc/<pid>/stat``; ``None`` when it is gone or unreadable."""
    try:
        data = Path(f"/proc/{pid}/stat").read_bytes()
        # The command name may hold spaces and parentheses: the fields start after the last ")".
        fields = data[data.rindex(b")") + 2 :].split()
        return Proc(pid, int(fields[1]), fields[0].decode(), fields[19].decode())
    except (OSError, ValueError, IndexError):
        return None


def _snapshot() -> list[Proc]:
    """Every process on the host: ``/proc`` where there is one, else ``ps`` (no start time)."""
    if _has_proc():
        rows = []
        for name in os.listdir("/proc"):
            if name.isdigit():
                row = _proc_stat(int(name))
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


def _subtree(roots: Iterable[int], rows: Sequence[Proc]) -> list[Proc]:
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


def _alive(row: Proc) -> bool:
    return not row.state.startswith(("Z", "X"))


def _ancestors() -> set[int]:
    """This process and every ancestor: never signalled, whatever a root says."""
    mine = {os.getpid()}
    if not _has_proc():
        return mine | {os.getppid()}
    pid = os.getpid()
    while pid > 1:
        row = _proc_stat(pid)
        if row is None:
            break
        pid = row.parent
        mine.add(pid)
    return mine


def _become_subreaper() -> bool:
    """Make orphaned descendants re-parent to this process instead of init (Linux)."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        return bool(libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0)
    except (OSError, AttributeError):
        return False


def _stop_being_subreaper() -> None:
    try:
        import ctypes

        ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 0, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def _reap_orphans(process: subprocess.Popen[bytes]) -> None:
    """Collect every exited re-parented orphan, so none lingers as a zombie of the watchdog.

    Peeks first (``WNOWAIT``): the command's own exit status belongs to ``process``."""
    if not hasattr(os, "waitid"):
        return
    while True:
        process.poll()
        try:
            found = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            return
        if found is None or found.si_pid == process.pid:
            return
        try:
            os.waitpid(found.si_pid, 0)
        except ChildProcessError:
            return


def _signal(row: Proc, sig: signal.Signals) -> bool:
    """Send ``sig`` to exactly ``row``: by pid, and on Linux through a pidfd once the pid's start
    time still matches, so a recycled pid is never hit. True when it was delivered."""
    if row.start is not None and hasattr(os, "pidfd_open"):
        try:
            pidfd = os.pidfd_open(row.pid)
        except OSError:
            return False
        try:
            now = _proc_stat(row.pid)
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


def _signal_process_group(process_group: int | None, sig: signal.Signals) -> None:
    if process_group is None:
        return
    try:
        os.killpg(process_group, sig)
    except OSError:
        pass


def _terminate(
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
        if _signal(row, signal.SIGTERM):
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
            if _signal(row, signal.SIGKILL):
                signalled.add(row.pid)
        if clock.monotonic() >= deadline:
            return signalled, targets
        clock.sleep(POLL_SECONDS)


# ---- scratch roots and the sweep ------------------------------------------------------------


def _normal(path: str) -> str | None:
    if not path.startswith("/"):
        return None
    path = path.removesuffix(" (deleted)")
    return os.path.normpath(path)


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def valid_roots(candidates: Iterable[str], protected: Iterable[str]) -> list[str]:
    """The absolute, normalised ``candidates`` that may root a sweep: never ``/``, never a
    top-level directory, and never ``protected`` (the watchdog's own working directory,
    ``TMPDIR`` and ``HOME``) or any directory holding one of them."""
    kept: list[str] = []
    guarded = [p for p in (_normal(item) for item in protected if item) if p]
    for candidate in candidates:
        root = _normal(candidate)
        if root is None or root.count("/") < 2:
            continue
        if any(_under(item, root) for item in guarded):
            continue
        if root not in kept:
            kept.append(root)
    return kept


def _environ(pid: int) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    pairs = (item.partition(b"=") for item in raw.split(b"\0") if b"=" in item)
    return {key.decode(errors="replace"): value.decode(errors="replace") for key, _, value in pairs}


def fence_scratch_roots(rows: Iterable[Proc]) -> list[str]:
    """The isolation-fence scratch directories (``bh-hermetic-*``) the processes in ``rows`` have
    as ``TMPDIR``: the run's own fences, read before the tree is stopped."""
    roots: list[str] = []
    for row in rows:
        tmpdir = _normal(_environ(row.pid).get("TMPDIR", ""))
        if tmpdir and os.path.basename(tmpdir).startswith(FENCE_SCRATCH_PREFIX):
            if tmpdir not in roots:
                roots.append(tmpdir)
    return roots


def _paths_of(pid: int) -> list[str]:
    """The paths that place ``pid``: working directory, executable, every absolute argument
    (``--flag=/path`` too) and its ``TMPDIR``."""
    paths: list[str] = []
    for link in ("cwd", "exe"):
        try:
            paths.append(os.readlink(f"/proc/{pid}/{link}"))
        except OSError:
            pass
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        argv = []
    for raw in argv:
        arg = raw.decode(errors="replace")
        paths.extend(piece for piece in (arg, arg.partition("=")[2]) if piece.startswith("/"))
    tmpdir = _environ(pid).get("TMPDIR")
    if tmpdir:
        paths.append(tmpdir)
    return [path for path in (_normal(item) for item in paths) if path]


def rooted_in(paths: Iterable[str], roots: Sequence[str]) -> bool:
    return any(_under(path, root) for path in paths for root in roots)


def _scratch_rooted(roots: Sequence[str], exclude: set[int]) -> list[Proc]:
    """Live processes of this user, outside ``exclude``, with a path under one of ``roots``."""
    if not roots or not _has_proc():
        return []
    uid = os.getuid()
    found = []
    for row in _snapshot():
        if row.pid in exclude or not _alive(row):
            continue
        try:
            if os.stat(f"/proc/{row.pid}").st_uid != uid:
                continue
        except OSError:
            continue
        if rooted_in(_paths_of(row.pid), roots):
            found.append(row)
    return found


# ---- the run ---------------------------------------------------------------------------------


class _Aborted(Exception):
    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


class _AbortState:
    """Turns an abort signal into :class:`_Aborted` while the run is armed; a signal that arrives
    before the command started is held until it has, and later ones while stopping are ignored."""

    def __init__(self) -> None:
        self.signum: int | None = None
        self.armed = False

    def handler(self, signum: int, frame: FrameType | None) -> None:
        if self.signum is None:
            self.signum = signum
            if self.armed:
                raise _Aborted(signum)

    def arm(self) -> None:
        self.armed = True
        if self.signum is not None:
            raise _Aborted(self.signum)

    def disarm(self) -> None:
        self.armed = False
        if self.signum is None:
            self.signum = 0  # a signal from here on is ignored: the tree is being stopped


def _install(handler: Callable[[int, FrameType | None], None]) -> dict[int, Any]:
    previous: dict[int, Any] = {}
    for sig in ABORT_SIGNALS:
        try:
            previous[sig] = signal.signal(sig, handler)
        except (OSError, ValueError):  # not the main thread, or not settable here
            pass
    return previous


def _restore(previous: dict[int, Any]) -> None:
    for sig, handler in previous.items():
        try:
            signal.signal(sig, handler)
        except (OSError, ValueError, TypeError):
            pass


@dataclass
class _Run:
    process: subprocess.Popen[bytes]
    process_group: int | None
    subreaper: bool
    roots: list[str]
    protected: list[str]
    grace: float
    clock: Clock

    @property
    def tree_root(self) -> int:
        return os.getpid() if self.subreaper else self.process.pid

    def tree(self) -> list[Proc]:
        # The command's process group is signalled as a whole (``also``); this is its tree.
        selected = _subtree({self.tree_root, self.process.pid}, _snapshot())
        return [row for row in selected if row.pid != os.getpid() and _alive(row)]

    def reap(self) -> None:
        if self.subreaper:
            _reap_orphans(self.process)

    def stop(self) -> None:
        """Stop the tree, then sweep the run's scratch roots; report what happened."""
        tree = self.tree()
        roots = valid_roots([*self.roots, *fence_scratch_roots(tree)], self.protected)
        signalled, survivors = _terminate(
            self.tree,
            grace=self.grace,
            clock=self.clock,
            also=lambda sig: _signal_process_group(self.process_group, sig),
            reap=self.reap,
        )
        print(
            f"test watchdog: stopped {len(signalled)} process(es) in the run's tree",
            file=sys.stderr,
        )
        exclude = _ancestors()
        swept, swept_survivors = _terminate(
            lambda: _scratch_rooted(roots, exclude),
            grace=self.grace,
            clock=self.clock,
            reap=self.reap,
        )
        if swept:
            pids = " ".join(str(pid) for pid in sorted(swept))
            print(
                f"test watchdog: swept {len(swept)} process(es) rooted in the run's scratch: "
                f"{pids}",
                file=sys.stderr,
            )
        for row in [*survivors, *swept_survivors]:
            print(f"test watchdog: pid {row.pid} had not exited yet", file=sys.stderr)
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=max(self.grace, 1.0))
            except subprocess.TimeoutExpired:
                pass
        self.reap()


def run(
    command: list[str],
    *,
    timeout: float,
    grace: float,
    clock: Clock | None = None,
    scratch_roots: Sequence[str] = (),
    on_start: Callable[[subprocess.Popen[bytes]], None] | None = None,
    stdout: int | IO[Any] | None = None,
) -> int:
    """Run ``command`` under the deadline; see the module docstring. ``on_start`` is called once
    the command has started (a test uses it to wait for a readiness line on ``stdout``)."""
    if not command:
        raise ValueError("a command is required after --")
    clock = clock or SystemClock()
    abort = _AbortState()
    previous = _install(abort.handler)
    subreaper = _become_subreaper()
    try:
        with tempfile.TemporaryDirectory(prefix="bh-test-watchdog-") as active_root:
            active_dir = Path(active_root)
            child_env = os.environ.copy()
            child_env["BH_TEST_ACTIVE_DIR"] = str(active_dir)
            process = subprocess.Popen(
                command, start_new_session=os.name == "posix", env=child_env, stdout=stdout
            )
            state = _Run(
                process=process,
                process_group=process.pid if os.name == "posix" else None,
                subreaper=subreaper,
                roots=[str(active_dir), *scratch_roots],
                protected=[
                    os.getcwd(),
                    os.environ.get("TMPDIR", "") or tempfile.gettempdir(),
                    os.environ.get("HOME", ""),
                ],
                grace=grace,
                clock=clock,
            )
            try:
                abort.arm()
                if on_start is not None:
                    on_start(process)
                deadline = clock.monotonic() + timeout
                while True:
                    code = process.poll()
                    if code is not None:
                        state.reap()
                        return code
                    state.reap()
                    remaining = deadline - clock.monotonic()
                    if remaining <= 0:
                        break
                    clock.sleep(min(POLL_SECONDS, remaining))
                active = _diagnose(process, active_dir, state.tree_root)
                clock.sleep(grace)
                _print_pytest_stacks(active_dir, active)
                abort.disarm()
                state.stop()
                print(
                    f"test watchdog exiting nonzero ({TIMEOUT_EXIT}) after timeout",
                    file=sys.stderr,
                )
                return TIMEOUT_EXIT
            except _Aborted as aborted:
                abort.disarm()
                name = signal.Signals(aborted.signum).name
                print(
                    f"test watchdog received {name}; terminating the run's process tree",
                    file=sys.stderr,
                )
                state.stop()
                return 128 + aborted.signum
    finally:
        if subreaper:
            _stop_being_subreaper()
        _restore(previous)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--grace", type=float, default=2.0)
    parser.add_argument(
        "--scratch-root",
        action="append",
        default=[],
        help="a directory the run owns: on a timeout or abort, processes rooted in it are swept",
    )
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if args.timeout <= 0 or args.grace < 0:
        parser.error("--timeout must be positive and --grace must be non-negative")
    return run(command, timeout=args.timeout, grace=args.grace, scratch_roots=args.scratch_root)


if __name__ == "__main__":
    raise SystemExit(main())
