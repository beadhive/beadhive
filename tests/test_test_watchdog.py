"""Executable contract for the bounded parallel-gate watchdog."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.readiness import wait_pid_gone

pytestmark = pytest.mark.reads_repo(paths=["**"])

ROOT = Path(__file__).resolve().parents[1]
WATCHDOG = ROOT / "scripts" / "test-watchdog.py"


def test_timeout_reports_process_diagnostics_without_signaling_unregistered_python() -> None:
    child = "import time; time.sleep(300)"
    started_at = time.monotonic()
    result = subprocess.run(
        [
            sys.executable,
            str(WATCHDOG),
            "--timeout",
            "0.3",
            "--grace",
            "0.2",
            "--",
            sys.executable,
            "-u",
            "-c",
            child,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=5,
    )
    elapsed = time.monotonic() - started_at
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 124
    assert elapsed < 3
    assert "TEST WATCHDOG TIMEOUT" in diagnostics
    assert "child process diagnostics" in diagnostics
    assert "requesting registered pytest stacks from 0 process(es)" in diagnostics
    assert "no registered pytest stacks were captured" in diagnostics


def test_child_failure_is_preserved_instead_of_turning_green() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(WATCHDOG),
            "--timeout",
            "5",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(17)",
        ],
        cwd=ROOT,
        timeout=5,
    )
    assert result.returncode == 17


@pytest.mark.skipif(os.name != "posix", reason="SIGUSR1 diagnostics are POSIX-only")
def test_xdist_timeout_reports_safe_active_tests_and_registered_stacks(tmp_path) -> None:
    secret = "must-not-appear-in-watchdog-output"
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        "import time\n"
        "import pytest\n\n"
        f"@pytest.mark.parametrize('token', [{secret!r}])\n"
        "def test_hangs(token):\n"
        "    time.sleep(300)\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "tests"), env.get("PYTHONPATH", "")]).rstrip(
        os.pathsep
    )
    result = subprocess.run(
        [
            sys.executable,
            str(WATCHDOG),
            "--timeout",
            "8",
            "--grace",
            "0.5",
            "--",
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-n",
            "2",
            "-p",
            "harness.watchdog_diagnostics",
            str(probe),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    diagnostics = result.stdout + result.stderr
    assert result.returncode == 124
    assert "active pytest tests" in diagnostics
    assert "worker gw" in diagnostics
    assert "test_probe.py::test_hangs" in diagnostics
    assert "pytest stack diagnostics" in diagnostics
    assert "test_hangs" in diagnostics
    assert secret not in diagnostics


@pytest.mark.skipif(os.name != "posix", reason="process-group cleanup is POSIX-only")
def test_timeout_kills_stubborn_descendant_after_leader_exits() -> None:
    grandchild = (
        "import signal,time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "signal.signal(signal.SIGUSR1, signal.SIG_IGN); "
        "time.sleep(300)"
    )
    leader = (
        "import subprocess,sys,time; "
        f"child=subprocess.Popen([sys.executable, '-c', {grandchild!r}], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print(child.pid, flush=True); "
        "time.sleep(300)"
    )
    result = subprocess.run(
        [
            sys.executable,
            str(WATCHDOG),
            "--timeout",
            "0.3",
            "--grace",
            "0.2",
            "--",
            sys.executable,
            "-u",
            "-c",
            leader,
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=5,
    )
    grandchild_pid = int(result.stdout.strip())
    try:
        wait_pid_gone(grandchild_pid, 10.0)
        assert result.returncode == 124
        assert not _process_exists(grandchild_pid)
    finally:
        if _process_exists(grandchild_pid):
            os.kill(grandchild_pid, signal.SIGKILL)


def _process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ---- the run owns its whole process tree (bh-k02fo2) ------------------------------------------
#
# The factory found dolt sql-server, bd serve, bh-git-broker.py and isolate/bwrap processes alive
# hours after watchdog-killed runs, all re-parented to init: they ran in their own sessions, so
# the process-group kill never reached them. Each case below starts such daemons, ends the run
# (through a fake clock, or by signalling the watchdog), and checks that every one is gone and
# that a look-alike OUTSIDE the run -- same command line, so a name-pattern kill would hit it --
# saw no signal at all.

#: A daemon that records every catchable signal it gets and survives it: only SIGKILL ends it.
DAEMON = """\
import os, signal, sys
records = sys.argv[1]

def record(signum, frame):
    with open(os.path.join(records, f"{os.getpid()}.signals"), "a") as handle:
        handle.write(signal.Signals(signum).name + "\\n")

for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGUSR1, signal.SIGUSR2):
    signal.signal(sig, record)
print("armed", flush=True)
while True:
    signal.pause()
"""

#: Starts DAEMON in its own session, prints its pid once it is armed, and exits: the daemon is
#: orphaned (the double-fork daemonisation the factory's leaked servers did).
INTERMEDIATE = """\
import subprocess, sys
daemon = subprocess.Popen(
    [sys.executable, *sys.argv[1:]], start_new_session=True,
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
)
daemon.stdout.readline()
print(daemon.pid, flush=True)
"""

#: The command under the watchdog: starts the daemons, prints ``ready <json pids>`` once every
#: one is armed (an orphaned one only after its parent has exited), then waits to be killed.
LEADER = """\
import json, os, signal, subprocess, sys
daemon, records, fence_tmp, intermediate, use_bwrap = sys.argv[1:6]
python = sys.executable
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

def start(argv, **kwargs):
    process = subprocess.Popen(argv, **quiet, **kwargs)
    assert process.stdout.readline().startswith("armed")
    return process

def descendants(root):
    rows = {}
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                stat = open(f"/proc/{name}/stat", "rb").read()
            except OSError:
                continue
            rows[int(name)] = int(stat[stat.rindex(b")") + 2 :].split()[1])
    found, parents = [], {root}
    while parents:
        children = [pid for pid, parent in rows.items() if parent in parents]
        found += children
        parents = set(children)
    return found

pids = []
# a daemon in its own session, whose TMPDIR is the run's isolation-fence scratch
own_session = start(
    [python, daemon, records], start_new_session=True, env={**os.environ, "TMPDIR": fence_tmp}
)
pids.append(own_session.pid)
# a daemon whose parent has exited (re-parented away from this command)
middle = subprocess.Popen([python, intermediate, daemon, records], **quiet)
pids.append(int(middle.stdout.readline()))
middle.wait()
if use_bwrap == "1":  # a daemon inside a bwrap pid namespace: bwrap and every process under it
    bwrap = ["bwrap", "--dev-bind", "/", "/", "--unshare-pid", "--"]
    fenced = start([*bwrap, python, daemon, records])
    pids += [fenced.pid, *descendants(fenced.pid)]
print("ready", json.dumps(pids), flush=True)
while True:
    signal.pause()
"""

#: Runs the watchdog's ``run`` with a fake clock: the deadline passes only once the leader is
#: ready, without waiting for it.
FAKE_CLOCK_DRIVER = """\
import importlib.util, subprocess, sys
from harness.clock import FakeClock

spec = importlib.util.spec_from_file_location("watchdog_under_test", sys.argv[1])
watchdog = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watchdog)
clock = FakeClock()

def started(process):
    sys.stdout.write(process.stdout.readline().decode())  # the leader's ready line
    sys.stdout.flush()
    clock.advance(3600.0)  # past the 60 s deadline, on the fake clock only

code = watchdog.run(
    sys.argv[3:], timeout=60.0, grace=0.2, clock=clock, scratch_roots=[sys.argv[2]],
    on_start=started, stdout=subprocess.PIPE,
)
raise SystemExit(code)
"""


def _bwrap_usable() -> bool:
    if shutil.which("bwrap") is None:
        return False
    probe = subprocess.run(
        ["bwrap", "--dev-bind", "/", "/", "--unshare-pid", "--", "true"],
        capture_output=True,
        timeout=30,
    )
    return probe.returncode == 0


class _Scene:
    """The daemons' scripts and directories under ``tmp_path``, and the processes the test itself
    starts OUTSIDE the watchdog's tree."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.records = tmp_path / "records"
        self.scratch = tmp_path / "scratch"  # given to the watchdog as --scratch-root
        self.fence = tmp_path / "bh-hermetic-run"  # found as a tree member's TMPDIR
        self.elsewhere = tmp_path / "elsewhere"  # nobody's scratch
        for directory in (self.records, self.scratch / "store", self.fence / "store"):
            directory.mkdir(parents=True)
        self.elsewhere.mkdir()
        self.daemon = tmp_path / "daemon.py"
        self.daemon.write_text(DAEMON)
        self.intermediate = tmp_path / "intermediate.py"
        self.intermediate.write_text(INTERMEDIATE)
        self.leader = tmp_path / "leader.py"
        self.leader.write_text(LEADER)
        self.outside: list[subprocess.Popen[str]] = []

    def leader_command(self, use_bwrap: bool) -> list[str]:
        return [
            sys.executable,
            str(self.leader),
            str(self.daemon),
            str(self.records),
            str(self.fence),
            str(self.intermediate),
            "1" if use_bwrap else "0",
        ]

    def start_outside(self, cwd: Path) -> subprocess.Popen[str]:
        """DAEMON with the tree's daemons' exact command line, started by the test (so outside the
        watchdog's tree), in its own session, working in ``cwd``."""
        process = subprocess.Popen(
            [sys.executable, str(self.daemon), str(self.records)],
            cwd=cwd,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self.outside.append(process)
        assert process.stdout.readline().startswith("armed")
        return process

    def signals_seen(self, pid: int) -> str:
        path = self.records / f"{pid}.signals"
        return path.read_text() if path.exists() else ""

    def close(self) -> None:
        for process in self.outside:
            if process.poll() is None:
                process.kill()
            process.wait()
            process.stdout.close()


def _ready_pids(line: str) -> list[int]:
    word, _, payload = line.partition(" ")
    assert word == "ready", line
    return [int(pid) for pid in json.loads(payload)]


def _assert_run_stopped(scene: _Scene, tree: list[int], escaped: list[subprocess.Popen[str]]):
    for pid in tree:
        assert wait_pid_gone(pid, 30.0), f"pid {pid} of the run's tree outlived the run"
    for process in escaped:  # outside the tree, but rooted in the run's scratch: swept
        assert process.wait(timeout=30) == -signal.SIGKILL


def _assert_untouched(scene: _Scene, bystander: subprocess.Popen[str]) -> None:
    assert bystander.poll() is None, "a process outside the run was killed"
    assert scene.signals_seen(bystander.pid) == "", "a process outside the run was signalled"


@pytest.fixture
def scene(tmp_path):
    held = _Scene(tmp_path)
    try:
        yield held
    finally:
        held.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="subreaper and sweep are Linux")
@pytest.mark.reads_host(kinds=["proc"])
@pytest.mark.parametrize("use_bwrap", [False, True], ids=["setsid", "setsid+bwrap"])
def test_a_timeout_on_the_fake_clock_stops_every_descendant_and_only_the_run(
    scene, use_bwrap
) -> None:
    if use_bwrap and not _bwrap_usable():
        pytest.skip("bwrap cannot create a pid namespace here")
    driver = scene.tmp / "driver.py"
    driver.write_text(FAKE_CLOCK_DRIVER)
    escaped = [scene.start_outside(scene.scratch / "store"), scene.start_outside(scene.fence)]
    bystander = scene.start_outside(scene.elsewhere)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "tests")}

    result = subprocess.run(
        [
            sys.executable,
            str(driver),
            str(WATCHDOG),
            str(scene.scratch),
            *scene.leader_command(use_bwrap),
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )

    assert result.returncode == 124, result.stderr
    tree = _ready_pids(result.stdout.splitlines()[0])
    assert len(tree) >= (4 if use_bwrap else 2)
    assert "TEST WATCHDOG TIMEOUT" in result.stderr
    assert "in the run's tree" in result.stderr
    assert "rooted in the run's scratch" in result.stderr
    _assert_run_stopped(scene, tree, escaped)
    _assert_untouched(scene, bystander)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="subreaper and sweep are Linux")
@pytest.mark.reads_host(kinds=["proc"])
@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_a_signalled_watchdog_stops_every_descendant_and_only_the_run(scene, sig) -> None:
    escaped = [scene.start_outside(scene.scratch / "store"), scene.start_outside(scene.fence)]
    bystander = scene.start_outside(scene.elsewhere)
    watchdog = subprocess.Popen(
        [
            sys.executable,
            str(WATCHDOG),
            "--timeout",
            "86400",  # never reached: the signal ends the run
            "--grace",
            "0.2",
            "--scratch-root",
            str(scene.scratch),
            "--",
            *scene.leader_command(_bwrap_usable()),
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        tree = _ready_pids(watchdog.stdout.readline().strip())
        watchdog.send_signal(sig)
        _, stderr = watchdog.communicate(timeout=120)
    finally:
        if watchdog.poll() is None:
            watchdog.kill()
            watchdog.communicate()

    assert watchdog.returncode == 128 + sig, stderr
    assert f"received {signal.Signals(sig).name}" in stderr
    _assert_run_stopped(scene, tree, escaped)
    _assert_untouched(scene, bystander)


def _load_watchdog():
    spec = importlib.util.spec_from_file_location("watchdog_paths_under_test", WATCHDOG)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def test_a_sweep_root_is_never_the_filesystem_a_top_level_dir_or_a_protected_path() -> None:
    watchdog = _load_watchdog()
    roots = watchdog.valid_roots(
        ["/", "/tmp", "relative/dir", "/home/u", "/tmp/run/bh-hermetic-a", "/tmp/run/x/"],
        protected=["/home/u/checkout", "/tmp/run/x"],
    )
    assert roots == ["/tmp/run/bh-hermetic-a"]


def test_a_path_is_rooted_only_on_a_whole_path_segment() -> None:
    watchdog = _load_watchdog()
    roots = ["/tmp/run/bh-hermetic-a"]
    assert watchdog.rooted_in(["/tmp/run/bh-hermetic-a/pytest/store"], roots)
    assert watchdog.rooted_in(["/tmp/run/bh-hermetic-a"], roots)
    assert not watchdog.rooted_in(["/tmp/run/bh-hermetic-ab/store"], roots)
    assert not watchdog.rooted_in(["/tmp/run"], roots)


def test_the_tree_is_built_from_parent_pids_only() -> None:
    watchdog = _load_watchdog()
    rows = [
        watchdog.Proc(10, 1, "S", "1"),  # the root
        watchdog.Proc(11, 10, "S", "2"),
        watchdog.Proc(12, 11, "S", "3"),  # a grandchild in its own session: still in the tree
        watchdog.Proc(20, 1, "S", "4"),  # same name, same session as anything: not descended
    ]
    assert sorted(row.pid for row in watchdog._subtree({10}, rows)) == [10, 11, 12]
