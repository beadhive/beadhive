"""A run-wide cap on concurrent real-``bh`` spawns from the replay oracle (bh-19uiwt).

WHY. The oracle family (``tests/test_oracle_*.py``) replays recorded cases against a REAL ``bh``
through :func:`harness.oracle_cases.subprocess_runner`, and a drift check replays with up to
``oracle_runner.DEFAULT_JOBS_CAP`` threads per test. Nothing bounded how many of those children
ran at once across xdist workers. In the full stateful lane the family has no recorded durations
(``tests/harness/test_durations.json``), so it sorts to the tail where the workers reach it
together, each real ``bh`` with its own ``bd`` and ``git`` children, on a host the rest of the lane
already fills. Under that load the runner's hang guard fired on ``bh config get``, ``set`` and
``path``, and an xdist worker crashed in the family (epic bh-l0iwi8).

WHAT. ``subprocess_runner`` holds one of :func:`configured_slots` permits for the life of each
spawn. The runner's ``timeout`` starts only once the permit is held, so time spent queueing is
never charged to it: a ``TimeoutExpired`` still means the child itself ran that long. The cap is
not a retry, not a rerun and not a longer timeout; a real hang fails exactly as before.

HOW. One ``flock``-ed file per permit under ``<TMPDIR>/bh-oracle-spawn-slots``, as
``harness.world.dolt_server_slot`` does for Dolt servers: a file lock bounds every invocation
(``-n 0``, any ``--dist``, a single file run by hand), every xdist worker of one run shares TMPDIR
(inside the bubblewrap fence it is the run's own scratch bind), and the kernel releases a permit
when its holder dies, so a crashed worker cannot wedge one. Acquisition tries every permit without
blocking, then BLOCKS on one permit (no sleep-and-poll); that wait ends when its holder's spawn
ends, which the holder's own hang guard bounds. Nested acquisition in one thread is a no-op, so a
spawn inside a spawn cannot deadlock on a single permit.

FAILS CLOSED. ``BH_ORACLE_SPAWN_SLOTS`` must be a non-negative integer; anything else raises
:class:`SpawnSlotError`, and so does a permit directory that cannot be made or opened. Neither
case runs the spawn unbounded. ``BH_ORACLE_SPAWN_SLOTS=0`` is the explicit unbounded arm, for
measuring the cap against no cap.
"""

from __future__ import annotations

import contextlib
import fcntl
import itertools
import os
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from harness.oracle_errors import OracleError

#: The default number of real-``bh`` children the oracle may run at once across a whole run.
#: Equal to ``oracle_runner.DEFAULT_JOBS_CAP``: one drift check's worth of parallel replay.
DEFAULT_SPAWN_SLOTS = 4
ENV_VAR = "BH_ORACLE_SPAWN_SLOTS"
SLOT_DIR_NAME = "bh-oracle-spawn-slots"


class SpawnSlotError(OracleError):
    """The spawn cap is misconfigured or its permits cannot be taken; the spawn does not run."""


def configured_slots(env: dict[str, str] | os._Environ[str] | None = None) -> int:
    """``BH_ORACLE_SPAWN_SLOTS`` when set (``0`` = unbounded), else :data:`DEFAULT_SPAWN_SLOTS`."""
    raw = (os.environ if env is None else env).get(ENV_VAR)
    if raw is None or raw.strip() == "":
        return DEFAULT_SPAWN_SLOTS
    value = raw.strip()
    if not value.isdecimal():
        raise SpawnSlotError(f"{ENV_VAR} must be a non-negative integer, got {raw!r}")
    return int(value)


#: The run's TMPDIR, read once at import so a test that later repoints ``TMPDIR`` or
#: ``tempfile.tempdir`` for its own children cannot move this worker's permits out of the run's set.
_RUN_TMP = Path(tempfile.gettempdir())


def slot_dir() -> Path:
    """Where the permit files live: the run's TMPDIR, shared by every xdist worker of the run."""
    return _RUN_TMP / SLOT_DIR_NAME


def _open(directory: Path, index: int) -> IO[str]:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        return (directory / f"slot-{index}").open("a+")
    except OSError as exc:
        raise SpawnSlotError(f"cannot open spawn permit {index} under {directory}: {exc}") from exc


def try_take(directory: Path, slots: int) -> tuple[int, IO[str]] | None:
    """Take any free permit without blocking: ``(index, handle)``, or ``None`` when all are held."""
    for index in range(slots):
        handle = _open(directory, index)
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        except OSError as exc:
            handle.close()
            raise SpawnSlotError(f"cannot lock spawn permit {index}: {exc}") from exc
        return index, handle
    return None


_turn = itertools.count(os.getpid())
_turn_lock = threading.Lock()


def _take(directory: Path, slots: int) -> tuple[int, IO[str]]:
    taken = try_take(directory, slots)
    if taken is not None:
        return taken
    with _turn_lock:  # spread the blocked waiters over the permits
        index = next(_turn) % slots
    handle = _open(directory, index)
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError as exc:
        handle.close()
        raise SpawnSlotError(f"cannot lock spawn permit {index}: {exc}") from exc
    return index, handle


def release(handle: IO[str]) -> None:
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


_held = threading.local()


@contextlib.contextmanager
def permit(slots: int | None = None, directory: Path | None = None) -> Iterator[int]:
    """Hold one run-wide spawn permit; yields its index (``-1`` when unbounded or nested)."""
    if getattr(_held, "depth", 0) > 0:
        _held.depth += 1
        try:
            yield -1
        finally:
            _held.depth -= 1
        return
    count = configured_slots() if slots is None else slots
    if count < 0:
        raise SpawnSlotError(f"spawn slots must be non-negative, got {count}")
    if count == 0:
        yield -1
        return
    index, handle = _take(slot_dir() if directory is None else directory, count)
    _held.depth = 1
    try:
        yield index
    finally:
        _held.depth = 0
        release(handle)
