"""A signal to the key runner reaches its recipes' process groups (bh-s0j7va).

Real child processes (a python "recipe" with a sleeping grandchild in its group) stand in for
``just <recipe>``; signal delivery goes through ``RecipeGroups.deliver`` (what the installed
handlers call), the grace clock is injected and nothing here depends on wall-clock timing:
readiness is a fifo handshake, exits are awaited on the pid, and "no survivor" is a process-group
probe over ``/proc``. Planted dummy environment names only.
"""

from __future__ import annotations

import os
import shutil
import signal
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from beadhive import validation_recipes
from beadhive.adapters import process_tree
from beadhive.validation_recipes import RecipeGroups
from beadhive_validation_broker import Capacity, InMemoryBroker
from beadhive_validation_broker.contract import ManualClock
from harness.clock import FakeClock
from harness.gate_profile import write_gate_profile
from harness.readiness import ReadyFifo, wait_pid_gone

BIG = Capacity(64, 1 << 40, {"dolt-servers": 28})
GRACE = 1.0

CHILD = textwrap.dedent(
    """
    import os, signal, subprocess, sys
    mode, fifo, marker = sys.argv[1:4]
    if mode == "quick":
        sys.exit(int(sys.argv[4]))

    def term(signum, frame):
        open(f"{marker}.{os.getpid()}.{signum}", "w").close()
        if mode == "exits":
            raise SystemExit(0)

    ignore = "signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n"
    ignore += "signal.signal(signal.SIGINT, signal.SIG_IGN)\\n"
    grandchild = "import signal, time\\n" + (ignore if mode == "ignores" else "")
    grandchild += "time.sleep(600)\\n"
    signal.signal(signal.SIGTERM, term)
    signal.signal(signal.SIGINT, term)
    child = subprocess.Popen([sys.executable, "-c", grandchild])
    with open(fifo, "w") as out:
        out.write(f"{os.getpid()} {child.pid}\\n")
    while True:
        signal.pause()
    """
)


class GatedClock:
    """A grace clock that only moves once the watched pids are gone: a terminate loop that
    would race a real exit instead waits for it, so "exits within grace" is deterministic."""

    def __init__(self, pids=lambda: ()):
        self._pids = pids
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        for pid in self._pids():
            assert wait_pid_gone(pid)
        self.now += seconds


def survivors(pgid: int) -> list[int]:
    return [
        row.pid for row in process_tree.snapshot() if row.pgrp == pgid and process_tree.alive(row)
    ]


@pytest.fixture
def lab(tmp_path):
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    fifo = ReadyFifo(tmp_path / "ready")
    pgids: list[int] = []

    class Lab:
        marker = str(tmp_path / "marker")
        path = tmp_path

        def argv(self, mode: str, code: int = 0):
            return lambda _recipe: [
                sys.executable,
                str(script),
                mode,
                str(fifo.path),
                self.marker,
                str(code),
            ]

        def ready(self, count: int = 1) -> list[tuple[int, int]]:
            rows = [tuple(map(int, line.split())) for line in fifo.wait_lines(count)]
            pgids.extend(child for child, _ in rows)
            return rows

        def markers(self) -> list[str]:
            return sorted(p.name.split(".", 1)[1] for p in self.path.glob("marker.*"))

    yield Lab()
    for pgid in pgids:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
    fifo.close()


def start(groups: RecipeGroups, env, cwd: Path, results: list, recipe: str = "attest-x"):
    thread = threading.Thread(
        target=lambda: results.append(groups.run(recipe, cwd, env, recipe)), daemon=True
    )
    thread.start()
    return thread


BRANCHES = {
    "inherit": None,
    "piped": {"PATH": os.environ.get("PATH", ""), "PLANTED_DUMMY_NAME": "dummy"},
}


@pytest.fixture(params=sorted(BRANCHES))
def env(request):
    return BRANCHES[request.param]


@pytest.fixture
def spy(monkeypatch):
    sent: list[int] = []
    real = process_tree.signal_process_group
    monkeypatch.setattr(
        process_tree,
        "signal_process_group",
        lambda group, sig: (sent.append(int(sig)), real(group, sig))[1],
    )
    return sent


@pytest.mark.parametrize("code", [0, 3])
def test_no_signal_returns_the_childs_exit_code_unchanged(lab, env, code) -> None:
    groups = RecipeGroups(grace=GRACE, clock=FakeClock(), argv=lab.argv("quick", code))

    assert groups.run("attest-x", lab.path, env, "x") == code


def test_sigterm_the_child_exits_within_grace(lab, env, spy) -> None:
    pids: list[int] = []
    groups = RecipeGroups(grace=GRACE, clock=GatedClock(lambda: pids), argv=lab.argv("exits"))
    results: list[int] = []
    thread = start(groups, env, lab.path, results)
    [(child, grandchild)] = lab.ready()
    pids.extend([child, grandchild])

    groups.deliver(signal.SIGTERM)
    thread.join()

    assert results == [128 + signal.SIGTERM]
    assert spy == [signal.SIGTERM]  # never escalated
    assert lab.markers() == [f"{child}.{int(signal.SIGTERM)}"]  # the group got the SIGTERM
    assert survivors(child) == []


def test_sigterm_a_child_that_ignores_it_is_killed_after_grace(lab, env, spy) -> None:
    clock = FakeClock()
    groups = RecipeGroups(grace=GRACE, clock=clock, argv=lab.argv("ignores"))
    results: list[int] = []
    thread = start(groups, env, lab.path, results)
    [(child, _grandchild)] = lab.ready()

    groups.deliver(signal.SIGTERM)
    thread.join()

    assert results == [128 + signal.SIGTERM]
    assert spy[0] == signal.SIGTERM and signal.SIGKILL in spy
    assert sum(clock.sleeps) >= GRACE  # the injected clock spent the whole grace first
    assert len(lab.markers()) == 1  # it saw the SIGTERM and carried on
    assert survivors(child) == []


@pytest.mark.parametrize("mode", ["exits", "ignores"])
def test_sigint_is_forwarded_and_reported_as_130(lab, env, spy, mode) -> None:
    pids: list[int] = []
    clock = GatedClock(lambda: pids) if mode == "exits" else FakeClock()
    groups = RecipeGroups(grace=GRACE, clock=clock, argv=lab.argv(mode))
    results: list[int] = []
    thread = start(groups, env, lab.path, results)
    [(child, grandchild)] = lab.ready()
    pids.extend([child, grandchild])

    groups.deliver(signal.SIGINT)
    thread.join()

    assert results == [128 + signal.SIGINT] == [130]
    assert spy[0] == signal.SIGTERM  # the group is stopped with SIGTERM first, as for SIGTERM
    assert survivors(child) == []


def test_sigterm_after_the_child_exited_is_not_an_error(lab, env, spy) -> None:
    groups = RecipeGroups(grace=GRACE, clock=FakeClock(), argv=lab.argv("quick", 0))
    assert groups.run("attest-x", lab.path, env, "x") == 0

    groups.deliver(signal.SIGTERM)  # nothing live: no error

    assert groups.run("attest-y", lab.path, env, "y") == 128 + signal.SIGTERM  # not started
    assert groups.run("attest-z", lab.path, env, "z") == 143


def test_a_second_signal_while_stopping_is_ignored(lab, env) -> None:
    groups = RecipeGroups(grace=GRACE, clock=FakeClock(), argv=lab.argv("quick", 0))

    groups.deliver(signal.SIGTERM)
    groups.deliver(signal.SIGINT)

    assert groups.signum == signal.SIGTERM


def test_installed_handlers_forward_a_real_signal_and_are_restored(lab) -> None:
    pids: list[int] = []
    groups = RecipeGroups(grace=GRACE, clock=GatedClock(lambda: pids), argv=lab.argv("exits"))
    before = {sig: signal.getsignal(sig) for sig in validation_recipes.FORWARDED_SIGNALS}
    results: list[int] = []

    with groups.installed():
        thread = start(groups, None, lab.path, results)
        [(child, grandchild)] = lab.ready()
        pids.extend([child, grandchild])
        os.kill(os.getpid(), signal.SIGTERM)  # the handler runs on this (main) thread
        thread.join()

    assert results == [143]
    assert survivors(child) == []
    assert {sig: signal.getsignal(sig) for sig in before} == before


def test_installed_off_the_main_thread_changes_no_handler() -> None:
    groups = RecipeGroups(grace=GRACE, clock=FakeClock())
    before = {sig: signal.getsignal(sig) for sig in validation_recipes.FORWARDED_SIGNALS}
    seen: list[bool] = []

    def inside() -> None:
        with groups.installed():
            seen.append(all(signal.getsignal(sig) == before[sig] for sig in before))

    thread = threading.Thread(target=inside)
    thread.start()
    thread.join()

    assert seen == [True]


def test_the_grant_is_released_when_the_runner_exits_by_signal(lab) -> None:
    """Two recipes hold grants side by side; a SIGTERM stops both and nothing stays leased."""
    write_gate_profile(lab.path)
    pids: list[int] = []
    groups = RecipeGroups(grace=GRACE, clock=GatedClock(lambda: pids), argv=lab.argv("exits"))
    broker = InMemoryBroker(BIG, ManualClock())
    outcome: list[int] = []
    thread = threading.Thread(
        target=lambda: outcome.append(
            validation_recipes.run_recipes(
                ("attest-docs", "attest-unit"),
                cfg={},
                cwd=lab.path,
                engine=broker,
                run=groups.run,
                setup_runner=lambda *_a: 0,
            )
        ),
        daemon=True,
    )
    thread.start()
    rows = lab.ready(2)
    for child, grandchild in rows:
        pids.extend([child, grandchild])
    assert broker.status().running == 2  # both hold a grant while their recipes run

    groups.deliver(signal.SIGTERM)
    thread.join()

    assert outcome == [143]
    status = broker.status()
    assert status.running == 0 and status.queued == 0
    assert status.in_use == Capacity(0, 0, {})
    assert all(survivors(child) == [] for child, _ in rows)


@pytest.mark.reads_repo(paths=["**"])
@pytest.mark.skipif(shutil.which("just") is None, reason="just is not installed")
def test_a_real_just_recipe_and_its_sleeping_grandchild_leave_no_survivor(lab) -> None:
    (lab.path / "justfile").write_text(
        "attest-x:\n"
        f"    {sys.executable} {lab.path / 'child.py'} exits {lab.path / 'ready'} {lab.marker} 0\n"
    )
    pids: list[int] = []
    groups = RecipeGroups(grace=GRACE, clock=GatedClock(lambda: pids))  # real `just`
    results: list[int] = []
    thread = start(groups, None, lab.path, results)
    [(child, grandchild)] = lab.ready()
    pids.extend([child, grandchild])
    [just_group] = {row.pgrp for row in process_tree.snapshot() if row.pid == child}

    groups.deliver(signal.SIGTERM)
    thread.join()

    assert results == [143]
    assert survivors(just_group) == []
