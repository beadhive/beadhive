"""The ``bd serve`` containment supervisor, on a stand-in ``bd`` (bh-pi6b33).

The stand-in does what ``bd serve`` does to the test run: it starts a detached grandchild in its
own session (``bd db-proxy-child``), and it reports both pids once that grandchild runs, so
every case starts on that readiness handshake. Each case then ends the run one way and waits for
every process to be gone through pidfds (an event, never a clock; a process that never exits is
left to pytest-timeout):

| How the run ends | What is left |
| --- | --- |
| the run that started the supervisor is ``SIGKILL``-ed | nothing: all three exit |
| the supervisor is sent ``SIGTERM`` (``service.stop``) | nothing; it exits ``128 + SIGTERM`` |
| the service dies on its own | nothing: the proxy is reaped; it exits ``128 + SIGKILL`` |

Real ``bd serve`` under the same supervisor: ``tests/test_bd_serve_containment_int.py``.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from harness import bd_contain
from harness.processes import process_context, wait_all_exited, wait_for_signal, watch_exits

pytestmark = pytest.mark.skipif(
    not bd_contain.supported(), reason="containment needs Linux pidfds and a child subreaper"
)

#: The stand-in service: start a detached "proxy" (its own session, as ``bd`` starts it), print
#: ``{"serve": pid, "proxy": pid}`` once it runs, then wait to be signalled.
SERVICE = """
import json, os, signal, subprocess, sys
proxy = subprocess.Popen(
    [sys.executable, "-c", "import signal; signal.pause()"], start_new_session=True
)
print(json.dumps({"serve": os.getpid(), "proxy": proxy.pid}), flush=True)
signal.pause()
"""


def _start(shim: Path) -> tuple[subprocess.Popen[str], dict[str, int]]:
    """The supervisor running the stand-in, and the pids it reported (the handshake)."""
    supervisor = subprocess.Popen(
        [str(shim), "-c", SERVICE], stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True
    )
    line = supervisor.stdout.readline()
    assert line, f"the stand-in service exited before it reported ({supervisor.wait()})"
    return supervisor, {"supervisor": supervisor.pid, **json.loads(line)}


def _parent(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])


def _hold_a_contained_service(report, shim: str, record: str) -> None:
    """A stand-in test run (spawned): start the supervised service, write its pids to
    ``record``, signal on ``report``, then block until it is killed."""
    _supervisor, pids = _start(Path(shim))
    Path(record).write_text(json.dumps(pids))
    report.send("ready")
    report.recv()  # never answered: the parent kills this process


@pytest.fixture
def shim(tmp_path) -> Path:
    return bd_contain.wrap(sys.executable, tmp_path / "serve")


def test_a_sigkilled_test_run_leaves_no_service_and_no_proxy(shim, tmp_path) -> None:
    context = process_context()
    ours, theirs = context.Pipe()
    record = tmp_path / "run.json"
    run = context.Process(target=_hold_a_contained_service, args=(theirs, str(shim), str(record)))
    run.start()
    try:
        reported = wait_for_signal(ours, run)
        assert reported, f"the run died before it reported (exit {run.exitcode})"
        pids = json.loads(record.read_text())
        # the tree a SIGKILL used to orphan: run -> supervisor -> service -> detached proxy
        assert _parent(pids["supervisor"]) == run.pid
        assert _parent(pids["serve"]) == pids["supervisor"]
        assert _parent(pids["proxy"]) == pids["serve"]
        assert os.getsid(pids["proxy"]) != os.getsid(pids["serve"])  # setsid is no escape
        watched = watch_exits(pids)
    finally:
        if run.is_alive():
            os.kill(run.pid, signal.SIGKILL)
        run.join()
    assert run.exitcode == -signal.SIGKILL

    wait_all_exited(watched)  # the supervisor saw its parent die and stopped the service and proxy


def test_a_signalled_supervisor_stops_the_service_and_its_proxy(shim) -> None:
    supervisor, pids = _start(shim)
    watched = watch_exits({name: pid for name, pid in pids.items() if name != "supervisor"})

    supervisor.send_signal(signal.SIGTERM)  # what ``service.stop`` sends the recorded pid

    assert supervisor.wait() == 128 + signal.SIGTERM  # the service's own end, passed on
    wait_all_exited(watched)


def test_a_service_that_dies_on_its_own_takes_its_orphaned_proxy_down(shim) -> None:
    supervisor, pids = _start(shim)
    watched = watch_exits({"proxy": pids["proxy"]})

    os.kill(pids["serve"], signal.SIGKILL)

    assert supervisor.wait() == 128 + signal.SIGKILL
    wait_all_exited(watched)


def test_the_shim_is_a_transparent_bd(shim) -> None:
    ran = subprocess.run(
        [str(shim), "-c", "import sys; print(sys.argv[1:]); sys.exit(3)", "a b", "c"],
        capture_output=True,
        text=True,
    )
    assert (ran.returncode, ran.stdout) == (3, "['a b', 'c']\n")


def test_without_containment_the_bd_is_returned_unchanged(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(bd_contain, "supported", lambda: False)
    assert bd_contain.wrap("/opt/bd", tmp_path / "serve") == Path("/opt/bd")
    assert not (tmp_path / "serve").exists()
