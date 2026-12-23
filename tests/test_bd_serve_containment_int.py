"""A ``SIGKILL``-ed API-route test run leaves no ``bd serve`` and no ``bd db-proxy-child``
(bh-pi6b33; the named gap in the isolation-fence retirement ADR, section 1).

A stand-in test run, spawned through :mod:`harness.processes`, starts a real
:class:`harness.bd_serve.BdServe` for a store this test owns (either backend), reports the tree
it started once the service answers (the readiness handshake: ``BdServe`` returns only with a
context-verified session), and blocks. This test kills it with ``SIGKILL``, so no teardown runs,
and then waits for the supervisor, ``bd serve`` and the proxy to be gone through pidfds: an
event, never a clock (a process that never exits is left to pytest-timeout). The store itself is
this test's, so its server or database is stopped at this test's own close, as for any store.

The mechanism, and its one residual, is :mod:`harness.bd_contain`; its stand-in-``bd`` cases are
``tests/test_bd_contain.py``.
"""

from __future__ import annotations

import json
import os
import signal
from pathlib import Path

import pytest

from harness import bd_contain
from harness.beads import skip_if_no_bd
from harness.processes import process_context, wait_all_exited, wait_for_signal, watch_exits
from harness.server_store import store_template, stores

pytestmark = [
    pytest.mark.integration,
    skip_if_no_bd,
    pytest.mark.skipif(
        not bd_contain.supported(), reason="containment needs Linux pidfds and a child subreaper"
    ),
]


def _children(pid: int) -> list[int]:
    return [int(child) for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]


def _parent(pid: int) -> int:
    return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])


def _cmdline(pid: int) -> list[str]:
    return Path(f"/proc/{pid}/cmdline").read_bytes().decode().rstrip("\0").split("\0")


def _hold_a_bd_serve(report, store: str, runtime: str, record: str) -> None:
    """A stand-in API-route test run (spawned): start ``store``'s ``bd serve``, write the tree
    it started to ``record``, signal on ``report``, then block until it is killed."""
    from harness.bd_serve import BdServe

    serve = BdServe(Path(store), Path(runtime))
    (service,) = _children(serve.pid)
    proxy = json.loads((Path(store) / ".beads" / "dolt" / "proxy.pid").read_text())["pid"]
    Path(record).write_text(json.dumps({"supervisor": serve.pid, "serve": service, "proxy": proxy}))
    report.send("ready")
    report.recv()  # never answered: the parent kills this process


def test_a_sigkilled_api_route_run_leaves_no_bd_serve_and_no_proxy(
    tmp_path_factory, tmp_path
) -> None:
    template = store_template(tmp_path_factory, "pdk")
    with stores(tmp_path) as held:
        store = held.copy(template)
        store.port  # noqa: B018 - the store's own server runs before the service starts
        context = process_context()
        ours, theirs = context.Pipe()
        record = tmp_path / "run.json"
        args = (theirs, str(store.path), str(tmp_path / "serve"), str(record))
        run = context.Process(target=_hold_a_bd_serve, args=args)
        run.start()
        try:
            reported = wait_for_signal(ours, run)
            assert reported, f"the run died before bd serve was ready (exit {run.exitcode})"
            pids = json.loads(record.read_text())
            # what used to survive: run -> bd serve -> detached proxy; now under the supervisor
            assert _parent(pids["supervisor"]) == run.pid
            assert _parent(pids["serve"]) == pids["supervisor"]
            assert _parent(pids["proxy"]) == pids["serve"]
            assert "serve" in _cmdline(pids["serve"])
            assert "db-proxy-child" in _cmdline(pids["proxy"])
            assert os.getsid(pids["proxy"]) != os.getsid(pids["serve"])
            watched = watch_exits(pids)
        finally:
            if run.is_alive():
                os.kill(run.pid, signal.SIGKILL)
            run.join()
        assert run.exitcode == -signal.SIGKILL

        wait_all_exited(watched)  # the supervisor saw its run die and stopped both
