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
blocking, then keeps retrying them (a short poll) until one frees or the wait limit passes. A
holder's spawn is bounded by its own hang guard, so a wait past :data:`DEFAULT_WAIT_SECONDS`
(``BH_ORACLE_SPAWN_WAIT_SECONDS``, well under the 600 s pytest-timeout backstop) is pathological
and raises :class:`SpawnPermitWaitError`, naming the held permits and, where readable, each
holder's pid and test (each holder records them in its permit file). The limit covers only the
queue: the spawn's own hang guard still starts after the permit is held. Nested acquisition in
one thread is a no-op, so a spawn inside a spawn cannot deadlock on a single permit.

FAILS CLOSED. ``BH_ORACLE_SPAWN_SLOTS`` must be a non-negative integer; anything else raises
:class:`SpawnSlotError`, and so does a permit directory that cannot be made or opened. Neither
case runs the spawn unbounded. ``BH_ORACLE_SPAWN_SLOTS=0`` is the explicit unbounded arm, for
measuring the cap against no cap.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO

from harness.oracle_errors import OracleError

#: The default number of real-``bh`` children the oracle may run at once across a whole run.
#: Equal to ``oracle_runner.DEFAULT_JOBS_CAP``: one drift check's worth of parallel replay.
DEFAULT_SPAWN_SLOTS = 4
ENV_VAR = "BH_ORACLE_SPAWN_SLOTS"
SLOT_DIR_NAME = "bh-oracle-spawn-slots"
#: How long a waiter may queue for a permit before it fails with a named error. The permit is held
#: per spawn, not per test, and a spawn is bounded by its 180 s hang guard, so 300 s is one full
#: hang-guard round plus 120 s margin (not two rounds); it stays below the 600 s pytest-timeout. The
#: figures are bounds from those guards, not a measurement; raise it via the env var if needed.
DEFAULT_WAIT_SECONDS = 300.0
WAIT_ENV_VAR = "BH_ORACLE_SPAWN_WAIT_SECONDS"
POLL_SECONDS = 0.05


class SpawnSlotError(OracleError):
    """The spawn cap is misconfigured or its permits cannot be taken; the spawn does not run."""


class SpawnPermitWaitError(SpawnSlotError):
    """A waiter queued for a spawn permit past the wait limit; the spawn does not run."""


def configured_wait(env: dict[str, str] | os._Environ[str] | None = None) -> float:
    """``BH_ORACLE_SPAWN_WAIT_SECONDS`` when set, else :data:`DEFAULT_WAIT_SECONDS`; must be > 0."""
    raw = (os.environ if env is None else env).get(WAIT_ENV_VAR)
    if raw is None or raw.strip() == "":
        return DEFAULT_WAIT_SECONDS
    try:
        value = float(raw.strip())
    except ValueError:
        value = float("nan")
    if not 0 < value < float("inf"):
        raise SpawnSlotError(f"{WAIT_ENV_VAR} must be a positive number of seconds, got {raw!r}")
    return value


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
        _record_holder(handle)
        return index, handle
    return None


def _record_holder(handle: IO[str]) -> None:
    """Note the holder's pid and test in its permit file, best effort: it only aids a diagnosis."""
    test = os.environ.get("PYTEST_CURRENT_TEST", "").replace("\n", " ")
    try:
        handle.seek(0)
        handle.truncate()
        handle.write(f"pid={os.getpid()} test={test or 'unknown'}")
        handle.flush()
    except OSError:
        pass


def _holders(directory: Path, slots: int) -> str:
    """``slot-N (pid=.. test=..)`` for each permit, as far as the permit files can be read."""
    parts = []
    for index in range(slots):
        try:
            note = (directory / f"slot-{index}").read_text().strip()
        except OSError:
            note = ""
        parts.append(f"slot-{index} ({note or 'holder unreadable'})")
    return "; ".join(parts)


def _take(
    directory: Path,
    slots: int,
    wait: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[int, IO[str]]:
    """Take a permit, retrying until one frees; past ``wait`` seconds raise the named error.

    ``clock`` and ``sleep`` are injectable so the limit is tested without real waiting. The wait is
    the larger of the clock's elapsed time and the sum of the sleeps, so a clock that stalls or
    runs backwards cannot make the limit fail open.
    """
    limit = configured_wait() if wait is None else wait
    if not 0 < limit < float("inf"):
        raise SpawnSlotError(f"the spawn permit wait limit must be positive, got {limit!r}")
    start = clock()
    slept = 0.0
    while True:
        taken = try_take(directory, slots)
        if taken is not None:
            return taken
        waited = max(clock() - start, slept)
        if waited >= limit:
            raise SpawnPermitWaitError(
                f"waited {waited:.0f}s (limit {limit:g}s, {WAIT_ENV_VAR}) for a spawn permit; "
                f"all {slots} held: {_holders(directory, slots)}"
            )
        sleep(POLL_SECONDS)
        slept += POLL_SECONDS


def release(handle: IO[str]) -> None:
    """Drop the permit; the holder note is cleared first (best effort) so it does not outlive it.

    A waiter that reads the permit file between the unlock and its own take may still see the
    previous holder; the note is only a diagnostic hint.
    """
    try:
        handle.seek(0)
        handle.truncate()
        handle.flush()
    except OSError:
        pass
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
