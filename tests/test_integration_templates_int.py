"""Build counts and copy isolation of the integration lane's shared templates (bh-tx6h9q).

The churn guard (``test_integration_template_churn``) proves no consuming module re-acquires a
template when modules interleave. This proves what is behind that acquisition, on the real
providers: each template is BUILT at most once per worker (the intake store once per run), and a
test that mutates its copy leaves the template as it was. Counts, never elapsed time.

The conformance ``bd_hive`` also carries its own disposable ``bd serve`` (bh-1q9kbi): its bead
CRUD takes the Beads API route, and that service is bound to the hive's own scratch store, never
the host's service or another store's. The intake template is a sealed server-mode store
(bh-9u3pu8): each copy starts its own server and its own ``bd serve``, both stopped by pid.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import test_hq_authority_backend as git_hq
from beadhive import host_beads, store_locator
from beadhive.runtime.conformance.bdhive import ACTOR
from harness import bd_contain, server_store
from harness.bd_serve import _command_line, reap_proxy
from harness.beads import bd_json, create, skip_if_no_bd
from harness.integration_templates import (
    BD_HIVE,
    INTAKE_TEMPLATE,
    intake_store_template,
    shared_bd_hive,
)
from harness.server_store import RUNTIME_FILES, names_server_for, server_pid, server_port, stores
from harness.shared_build import build_count, tree_digest, worker_build_count
from harness.writer_fencing import pid_alive

pytestmark = [pytest.mark.integration, skip_if_no_bd]

# The real SSH-signed Git HQ: its per-worker prepared tree, restored into place for each test.
backend, _prepared_hqs = git_hq.backend, git_hq._prepared_hqs


def test_the_intake_store_template_is_built_once_per_run(tmp_path_factory) -> None:
    first = intake_store_template(tmp_path_factory)
    # a second consuming module acquires the same tree; nothing is built again
    assert intake_store_template(tmp_path_factory) == first
    assert build_count(tmp_path_factory, INTAKE_TEMPLATE) == 1


def test_a_test_mutating_its_intake_copy_leaves_the_template_unchanged(
    tmp_path_factory, tmp_path
) -> None:
    template = intake_store_template(tmp_path_factory)
    before = tree_digest(template)
    with stores(tmp_path) as held:
        copy = held.copy(template).path

        bead = create(copy, "mutates the copy only")  # a real bd write into the copy

        assert bd_json("show", bead, cwd=copy)
        assert tree_digest(copy) != before  # the copy really changed
    assert tree_digest(template) == before


def test_the_intake_store_template_is_a_sealed_server_mode_store(tmp_path_factory) -> None:
    """bh-9u3pu8: server mode (its copies take the Beads API route), and sealed: its own server
    is stopped and no file names it, so a copy starts its own and never reaches the template's."""
    template = intake_store_template(tmp_path_factory)

    assert store_locator.dolt_mode(template) == "server"
    assert (template / ".beads" / "dolt").is_dir()  # the store's own server data, not a shared one
    assert not [name for name in RUNTIME_FILES if (template / ".beads" / name).exists()]


def _service_tree(serve) -> list[int]:
    """The pids a copy's ``bd serve`` runs as: the recorded one and, under the Linux containment
    supervisor (:mod:`harness.bd_contain`), ``bd serve`` and the proxy it started."""
    pids = [serve.pid]
    if bd_contain.supported():
        (service,) = Path(f"/proc/{serve.pid}/task/{serve.pid}/children").read_text().split()
        proxy = serve.store / ".beads" / "dolt" / "proxy.pid"
        pids += [int(service), int(json.loads(proxy.read_text())["pid"])]
    return pids


def test_an_intake_copy_runs_its_own_bd_serve_stopped_by_pid_at_close(
    tmp_path_factory, tmp_path
) -> None:
    """Either backend: the copy's service is bound to the copy, and it (with its proxy) is gone
    once the copy is closed, stopped by the pid its record holds."""
    template = intake_store_template(tmp_path_factory)
    with stores(tmp_path) as held:
        store = held.copy(template)
        serve = store.serve()
        assert serve.session.context.repo_root == str(store.path.resolve())
        service = _service_tree(serve)
        assert all(pid_alive(pid) for pid in service)
    assert not [pid for pid in service if pid_alive(pid)]


def test_an_intake_copy_runs_its_own_host_server_stopped_by_pid_at_close(
    tmp_path_factory, tmp_path
) -> None:
    if server_store.backend() == server_store.CONTAINER:
        pytest.skip("host backend only (its pids); containers: tests/test_dolt_containers_int.py")
    template = intake_store_template(tmp_path_factory)
    with stores(tmp_path) as held:
        store = held.copy(template)
        store.serve()  # the service holds connections to the server, as in every API-route test
        server = server_pid(store.path)
        assert names_server_for(_command_line(server) or "", store.path)
        assert server_port(store.path) is not None
    # stopped at close, by the pid recorded for this copy
    assert not pid_alive(server)


@pytest.fixture(scope="session")
def bd_hive(tmp_path_factory):
    """As in test_runtime_conformance: this worker's shared store, closed at session end."""
    hive = shared_bd_hive(tmp_path_factory)
    yield hive
    hive.close()


def test_the_conformance_bd_hive_is_built_once_per_worker(bd_hive, tmp_path_factory) -> None:
    # a second consuming module acquires the same live store; nothing is built again
    assert shared_bd_hive(tmp_path_factory) is bd_hive
    assert worker_build_count(BD_HIVE) == 1


def test_the_conformance_bd_hive_takes_the_api_route_for_its_bead_crud(
    bd_hive, monkeypatch
) -> None:
    sent: list[tuple[str, ...]] = []
    via_bd = bd_hive.bd

    def recording(*args: str) -> str:
        sent.append(args)
        return via_bd(*args)

    monkeypatch.setattr(bd_hive, "bd", recording)

    bead = bd_hive.create_bead()
    bd_hive.add_label(bead, "api-label")
    bd_hive.set_metadata(bead, "api.key", {"n": 1})
    assert bd_hive.record_outcome(bead, "api-session", "") is True
    assert bd_hive.record_outcome(bead, "api-session", "") is False  # read back over the API
    state = bd_hive.snapshot(bead)

    # create, claim, label, metadata and every read went over the session; only the gate is bd's
    assert {args[0] for args in sent} == {"gate"}
    assert (state.status, state.assignee) == ("in_progress", ACTOR)
    assert state.labels == {"conformance", "api-label"}
    assert state.metadata["note"] == "pre-existing metadata"  # merged, never replaced
    assert state.metadata["api.key"] == {"n": 1}
    assert "bh.outcome.api-session" in state.metadata
    assert list(state.gates.values()) == ["open"]

    # a runtime that writes through bd directly is still seen by the API reads: one server
    via_bd("update", bead, "--add-label", "bd-label")
    assert "bd-label" in bd_hive.snapshot(bead).labels


def test_the_conformance_bd_hive_service_is_its_own_store_s_and_not_the_host_s(bd_hive) -> None:
    serve = bd_hive.serve
    context = serve.session.context
    store = bd_hive.store.resolve()

    # bound by identity to the hive's own scratch store
    assert context.repo_root == str(store)
    assert context.project_id == store_locator.project_id(store)
    assert context.database == store_locator.server_database(store)
    assert serve.url.startswith("http://127.0.0.1:")
    # its endpoint record lives in the test's sandbox, never the host's service directory
    assert serve.spec.paths.directory.is_relative_to(bd_hive.root)
    assert not serve.spec.paths.directory.is_relative_to(host_beads.runtime_root())
    # the pid it is stopped by is a live `bd serve` for this store
    if Path("/proc").is_dir():
        argv = Path(f"/proc/{serve.pid}/cmdline").read_bytes().split(b"\0")
        assert b"serve" in argv and str(store).encode() in argv


def _held(*argv: str, ignore_term: bool = False) -> subprocess.Popen[str]:
    """A process whose command line reads ``argv`` and that blocks on stdin, ready (its handler
    installed) once it has printed one line."""
    install = "signal.signal(signal.SIGTERM, signal.SIG_IGN); " if ignore_term else ""
    hold = f"import signal, sys; {install}print(flush=True); sys.stdin.read()"
    proc = subprocess.Popen(
        [sys.executable, "-c", hold, *argv],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    proc.stdout.readline()
    return proc


def _release(*procs: subprocess.Popen[str]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.stdin.close()
        proc.stdout.close()
        proc.wait()


def test_the_proxy_reap_signals_only_a_proxy_for_exactly_its_store_s_root(tmp_path) -> None:
    store = tmp_path / "store"
    root = store / ".beads" / "dolt"
    root.mkdir(parents=True)
    sibling = tmp_path / "store2" / ".beads" / "dolt"  # its path starts with ``store``
    pid_file = root / "proxy.pid"
    sibling_proxy = _held("db-proxy-child", "--root", str(sibling), "--port", "0")
    not_a_proxy = _held("serve", "--root", str(root))
    ours = _held("db-proxy-child", "--root", str(root), "--port", "0")
    try:
        for recycled in (sibling_proxy, not_a_proxy):  # a recycled pid: untouched
            pid_file.write_text(f'{{"pid": {recycled.pid}}}')
            reap_proxy(store)
            assert recycled.poll() is None
        pid_file.write_text(f'{{"pid": {ours.pid}}}')
        reap_proxy(store)
        assert ours.wait() == -signal.SIGTERM
    finally:
        _release(sibling_proxy, not_a_proxy, ours)


def test_the_proxy_reap_escalates_to_sigkill_when_sigterm_is_ignored(tmp_path, monkeypatch) -> None:
    import harness.bd_serve as bd_serve

    root = tmp_path / "store" / ".beads" / "dolt"
    root.mkdir(parents=True)
    stubborn = _held("db-proxy-child", "--root", str(root), ignore_term=True)
    monkeypatch.setattr(bd_serve, "PROXY_POLL_SECONDS", 0)  # spend the budget, not a clock
    try:
        (root / "proxy.pid").write_text(f'{{"pid": {stubborn.pid}}}')
        reap_proxy(tmp_path / "store")
        assert stubborn.wait() == -signal.SIGKILL
    finally:
        _release(stubborn)


def test_the_prepared_hq_is_built_once_per_worker_and_a_test_mutating_it_leaves_the_snapshot(
    backend, _prepared_hqs
) -> None:
    prepared = _prepared_hqs(("bh",), False)
    assert worker_build_count((git_hq.PREPARED_HQ, "signed", ("bh",), False)) == 1
    snapshot = tree_digest(prepared.snap)

    repo = backend["repo"]
    (repo / "mutated").write_text("a test's own change\n")
    git_hq.git(repo, "add", "mutated")
    git_hq.git(repo, "commit", "-qm", "mutate the restored copy")

    assert tree_digest(prepared.snap) == snapshot
    prepared.restore()  # what the next test's acquisition does
    assert tree_digest(prepared.live) == snapshot
