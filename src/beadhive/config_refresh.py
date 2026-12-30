"""Keep the cross-process effective-config entry young from the host daemon (bh-73lptm).

The entry (:mod:`beadhive.config_store`) is valid for ``hq.sql.cache_ttl`` (30 s), so the first
command after a pause read HQ again and the native front end could not answer it. With
``host.daemon.config_refresh.enabled`` the daemon starts a short ``bh _config-refresh`` child
shortly before the entry runs out. No command uses an older configuration than before: the
entry's validity and every reader rule are unchanged.

The child is a command, not a daemon read, for two reasons. Only a command in startup may write
the entry a native reader opens (it alone counts its startup diagnostics), and the entry must be
derived from the login user's HOST file and environment, not the daemon unit's ``BH_HOME`` /
``BH_CONFIG``: :func:`child_environment` passes an explicit list and no ``BH_*`` variable of the
daemon's.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

#: The hidden root token (:mod:`beadhive.cli_entrypoint`).
VERB = "_config-refresh"
#: The command whose startup the refresh runs: it reads the effective config and writes nothing.
COMMAND = ("config", "get", "schema_version")

#: Exit codes of the verb. An older ``bh`` that has no such verb answers 2.
WRITTEN, FAILED, NOT_APPLICABLE, NOT_WRITTEN = 0, 1, 3, 4
_UNKNOWN_VERB = 2

#: Start a refresh this long before the entry runs out, or :data:`LEAD_DURATIONS` times what the
#: last child took if that is longer: room for a slow start and read.
LEAD_S = 5.0
LEAD_DURATIONS = 2
#: Never refresh more often than this, whatever a short ``cache_ttl`` says.
MIN_DELAY_S = 5.0
#: The longest wait between two tries, after failures or on a host with nothing to refresh.
MAX_DELAY_S = 300.0
#: The wait after a first failure, doubled for each further one.
FAILURE_DELAY_S = 20.0
#: A read that found a newer revision writes nothing; the next one, on the new floor, does.
RETRY_UNWRITTEN_S = 2.0
#: One child's time limit; past it the child's whole process group is killed.
CHILD_TIMEOUT_S = 30.0
#: The wait for a killed child's output; something that left its group may hold the pipe.
KILL_WAIT_S = 5.0

#: Every variable the child gets, when the daemon has it: what a login shell gives ``bh``.
CHILD_ENV = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR")


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    env = {name: environ[name] for name in CHILD_ENV if name in environ}
    env["BH_NATIVE_COUNTER"] = "0"  # not a command a user ran: the native front end counts none
    return env


# ---- the verb ------------------------------------------------------------------------------


def run_refresh(command: Callable[[], None]) -> int:
    """``bh _config-refresh``: run :data:`COMMAND`'s own startup with a live read, its output
    discarded, and print one status line. *command* is the CLI entry point."""
    from . import config_store
    from .config_consumer_ports import daemon_settings as config

    try:
        applicable = config_store.refresh_applicable(config.load_host())
    except Exception:  # noqa: BLE001 - no HOST file or any doubt: nothing to refresh
        applicable = False
    if not applicable:
        print("config-refresh: not applicable")
        return NOT_APPLICABLE

    refresh = config_store.request_refresh()
    sys.argv[1:] = list(COMMAND)
    sys.stdout.flush()
    saved, null = os.dup(1), os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(null, 1)
        try:
            command()
        except (Exception, SystemExit):  # noqa: BLE001 - the outcome is in `refresh`
            pass
        finally:
            sys.stdout.flush()
    finally:
        os.dup2(saved, 1)
        os.close(saved)
        os.close(null)
    if refresh.valid_until is not None:
        print(f"config-refresh: written {refresh.valid_until:.3f}")
        return WRITTEN
    if refresh.read:
        print("config-refresh: read, not written")
        return NOT_WRITTEN
    print("config-refresh: failed")
    return FAILED


# ---- the daemon's loop ----------------------------------------------------------------------


@dataclass(frozen=True)
class Result:
    code: int
    valid_until: float | None = None
    #: Why it failed, one fixed word for the log: never the child's output.
    reason: str | None = None


def refresh_argv() -> list[str]:
    """The stable ``bh`` a login shell runs, so the child's code identity is the commands' own,
    across release switches too."""
    from . import service_launcher

    found = service_launcher.entry("bh") or service_launcher.install_entry("bh")
    if found is None:
        return [sys.executable, "-m", "beadhive", VERB]
    return [found.path, VERB]


class Child:
    """One refresh child at a time, in its own process group, under a time limit."""

    def __init__(
        self,
        argv: Callable[[], Sequence[str]] = refresh_argv,
        *,
        timeout_s: float = CHILD_TIMEOUT_S,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._argv = argv
        self._timeout_s = timeout_s
        self._environ = environ
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._stopped = False

    def __call__(self) -> Result:
        env = child_environment(os.environ if self._environ is None else self._environ)
        with self._lock:
            if self._stopped:
                return Result(FAILED)
            try:
                process = subprocess.Popen(
                    list(self._argv()),
                    env=env,
                    cwd=env.get("HOME") or "/",
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            except OSError:
                return Result(FAILED, reason="start")
            self._process = process
        try:
            output, _ = process.communicate(timeout=self._timeout_s)
        except subprocess.TimeoutExpired:
            _kill(process)
            try:
                process.communicate(timeout=KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                process.stdout.close()
            return Result(FAILED, reason="timeout")
        finally:
            with self._lock:
                self._process = None
        valid_until = None
        words = output.decode("utf-8", "replace").split()
        if process.returncode == WRITTEN:
            try:
                valid_until = float(words[-1])
            except (IndexError, ValueError):
                return Result(FAILED, reason="output")
        return Result(process.returncode, valid_until)

    def stop(self) -> None:
        """Kill a running child and start no other."""
        with self._lock:
            self._stopped = True
            if self._process is not None:
                _kill(self._process)


def _kill(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)  # fnox and the like go with it
    except (OSError, AttributeError):
        process.kill()


class ConfigRefresher:
    """Refresh, then wait until shortly before the entry runs out. Failures back off, and only
    a change of state is logged."""

    def __init__(
        self, refresh: Callable[[], Result], *, clock: Callable[[], float] = time.time
    ) -> None:
        self.refresh = refresh
        self.clock = clock
        self._failures = 0
        self._unwritten = False
        self._idle = False

    def step(self, stopping: Callable[[], bool] = lambda: False) -> float:
        """One refresh; the seconds to wait before the next."""
        started = self.clock()
        result = self.refresh()
        if stopping():  # the daemon killed the child: not a failure, nothing to log
            return 0.0
        now = self.clock()
        unwritten, self._unwritten = self._unwritten, result.code == NOT_WRITTEN
        if result.code == WRITTEN and result.valid_until is not None:
            if self._failures:
                logger.info("config refresh works again")
            self._failures, self._idle = 0, False
            lead = max(LEAD_S, LEAD_DURATIONS * (now - started))
            return min(max(result.valid_until - now - lead, MIN_DELAY_S), MAX_DELAY_S)
        if result.code in (NOT_APPLICABLE, _UNKNOWN_VERB):
            if not self._idle:
                logger.info("config refresh: nothing to refresh on this host")
            self._failures, self._idle = 0, True
            return MAX_DELAY_S
        if result.code == NOT_WRITTEN and not unwritten:
            return RETRY_UNWRITTEN_S
        if not self._failures:
            logger.warning(
                "config refresh failed (%s); commands read HQ themselves until it works again",
                result.reason or ("unwritten" if result.code == NOT_WRITTEN else "child"),
            )
        self._failures += 1
        return min(FAILURE_DELAY_S * 2 ** min(self._failures - 1, 10), MAX_DELAY_S)

    def run(self, wait: Callable[[float], bool]) -> None:
        """Step until *wait* says stop."""
        while not wait(0):
            try:
                delay = self.step(lambda: wait(0))
            except Exception as exc:  # noqa: BLE001 - an optimisation never takes the daemon down
                logger.warning("config refresh stopped (%s)", type(exc).__name__)
                return
            if wait(delay):
                return


@dataclass
class ConfigRefreshLoop:
    """The host-daemon lifespan component: one thread until shutdown, which kills the child."""

    child: Child
    refresher: ConfigRefresher

    def component(self):
        import asyncio
        from contextlib import asynccontextmanager

        from .kernel.lifecycle import HostDaemonLifespanComponent, HostDaemonShutdownPhase

        @asynccontextmanager
        async def lifespan(_app: Any):
            stop = threading.Event()
            task = asyncio.create_task(
                asyncio.to_thread(self.refresher.run, stop.wait), name="hq-config-refresh"
            )
            try:
                yield
            finally:
                stop.set()
                self.child.stop()
                await task

        return HostDaemonLifespanComponent(
            name="hq-config-refresh",
            lifespan=lifespan,
            shutdown_phase=HostDaemonShutdownPhase.CANCEL_PROCESSES,
        )


def build_loop() -> ConfigRefreshLoop:
    child = Child()
    return ConfigRefreshLoop(child, ConfigRefresher(child))
