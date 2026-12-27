"""Opt-in conformance: the route-aware shell reads (bh-6jtufc) against a REAL Beads service and a
real ``bd`` CLI, on a disposable scratch store this test creates itself (never a managed hive).

What is proven that the transport fixture in ``test_bd_session_reads.py`` cannot prove: with an
open session bound, ``bd.show`` / ``child_rows`` / ``children`` / ``config_list`` return what the
``bd`` subprocess returns for the same store, field for field — including a closed child, a
detached dotted child (bd's ``--parent`` prefix match), labels, a dependency edge and a comment
``bd show`` omits — and a ``bh.`` setting the service redacts by name is answered by ``bd``.

Opt-in via ``BEADS_READS_SCRATCH=1``, the same explicit-env self-skip convention as the other
``real_service`` tests (``bd serve`` needs an OWNED-mode ``bd init --server`` store). It holds no
wall-clock wait of its own: the session's ``LocalEndpoint`` owns the service's start and stop::

    BEADS_READS_SCRATCH=1 uv run pytest tests/test_bd_session_reads_real_service.py -m real_service
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from beadhive import bd, beads_routing
from beadhive_beads_client import (
    BeadsSession,
    ExpectedContext,
    IncompatibleService,
    LocalEndpoint,
    RemoteEndpoint,
    ServiceProblem,
)
from harness import server_store

pytestmark = pytest.mark.real_service


_SHARED_SERVER_ENV = frozenset(
    {"BEADS_DOLT_SHARED_SERVER", "BEADS_SHARED_SERVER_DIR", "BEADS_DOLT_SERVER_PORT"}
)


def _own_store_env() -> dict[str, str]:
    """Environment for ``bd init --server``: no sandbox shared-server variable, so bd creates and
    runs the store's OWN server (bd 1.4.0 reads ``BEADS_DOLT_SERVER_PORT`` as an external one)."""
    return {k: v for k, v in os.environ.items() if k not in _SHARED_SERVER_ENV}


def _bd(*args: str, cwd: Path) -> Any:
    result = subprocess.run(
        ["bd", *args, "--json"],
        cwd=cwd,
        env=_own_store_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout) if result.stdout.strip() else None


def _reap(beads_dir: Path) -> None:
    """Signal the Dolt SQL server and the detached ``bd db-proxy-child`` an OWNED-mode scratch
    store leaves behind. No wait: under the bwrap fence the run's PID namespace takes them
    with it (primary), and with no namespace the session sweep is the backstop (proven by
    ``test_dolt_server_sweep``); this helper never relies on either alone."""
    for pid_file, is_json in (
        (beads_dir / "dolt-server.pid", False),
        (beads_dir / "dolt" / "proxy.pid", True),
    ):
        if not pid_file.is_file():
            continue
        with contextlib.suppress(OSError, ValueError, json.JSONDecodeError, KeyError):
            text = pid_file.read_text().strip()
            os.kill(int(json.loads(text)["pid"]) if is_json else int(text), signal.SIGTERM)


def _free_port() -> int:
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return int(reservation.getsockname()[1])


@pytest.fixture
def store(tmp_path, monkeypatch):
    if not os.environ.get("BEADS_READS_SCRATCH"):
        pytest.skip("set BEADS_READS_SCRATCH=1 to run the real-bd scratch-store proof")
    # product code under test spawns bd with this process's environment: the store owns its
    # server, so no sandbox shared-server variable may reach it (bd 1.4.0 reads one as external)
    for key in _SHARED_SERVER_ENV:
        monkeypatch.delenv(key, raising=False)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    # the store's own server inside the fence, a database in the worker's container outside it
    server_store.init_server(tmp_path, "rsr")
    try:
        epic = _bd("create", "epic", "-t", "epic", cwd=tmp_path)["id"]
        kids = [
            _bd("create", f"child {n}", "-t", "task", "--parent", epic, cwd=tmp_path)["id"]
            for n in range(4)
        ]
        _bd("label", "add", kids[0], "review:pending", cwd=tmp_path)
        _bd("dep", "add", kids[1], kids[0], cwd=tmp_path)
        _bd("comments", "add", kids[0], "a comment bd show omits", cwd=tmp_path)
        _bd("close", kids[2], cwd=tmp_path)
        subprocess.run(
            ["bd", "dep", "remove", kids[3], epic],
            cwd=tmp_path,
            env=_own_store_env(),
            capture_output=True,
        )
        for key, value in (
            ("bh.pairing.enabled", "true"),
            ("bh.reclaim.failover.mode", "report"),
            ("bh.pairing.secret_scan.enabled", "false"),
        ):
            subprocess.run(
                ["bd", "config", "set", key, value],
                cwd=tmp_path,
                env=_own_store_env(),
                check=True,
                capture_output=True,
            )
        context = _bd("context", cwd=tmp_path)
        expected = ExpectedContext(
            context["project_id"], context["database"], frozenset({"issues.get"}), tmp_path
        )
        # LocalEndpoint starts `bd serve` itself and opens only once it answers (the client's
        # bounded startup handshake), and stops it on close
        yield tmp_path, epic, kids, BeadsSession(LocalEndpoint(tmp_path, _free_port()), expected)
    finally:
        server_store.stop_server(tmp_path)
        _reap(tmp_path / ".beads")


def _reads(hive: Path, epic: str, kids: list[str]) -> dict[str, Any]:
    return {
        **{f"show {bead}": bd.show(bead, hive) for bead in (epic, *kids)},
        "show missing": bd.show("rsr-nope", hive),
        "child_rows": bd.child_rows(epic, hive, ["--include-infra"], include_closed=True),
        "child_rows open": bd.child_rows(epic, hive),
        "children": bd.children(epic, hive, ["--all"]),
        "config bh.": bd.config_list(hive, prefix="bh."),
        "config get": bd.config_get("issue_prefix", hive)["value"],
        "config get redacted": bd.config_get("bh.pairing.secret_scan.enabled", hive)["value"],
        # never set on this store: hash ids, so ``engine._id_mode`` must read "" — not "counter"
        "config get unset": bd.config_get("issue_id_mode", hive)["value"],
    }


def test_bound_reads_equal_the_bd_subprocess_reads(store):
    hive, epic, kids, session = store
    via_bd = _reads(hive, epic, kids)
    with session, beads_routing.bind_reads(hive, session):
        via_session = _reads(hive, epic, kids)

    assert via_session == via_bd
    assert via_bd["show missing"] is None
    assert kids[3] in {row["id"] for row in via_bd["child_rows"]}  # bd's dotted prefix match
    assert kids[3] not in {row["id"] for row in via_bd["children"]}  # narrowed to the edge
    assert via_bd["config bh."]["bh.pairing.secret_scan.enabled"] == "false"  # redacted: from bd
    assert via_bd["config get redacted"] == "false"
    assert via_bd["config get unset"] == ""


def test_a_bound_read_sees_the_bd_write_made_before_it(store):
    """Read-after-write: a ``bd`` subprocess write (as a command's own ``bd label add``) is
    committed to the same server when its process exits, so the next bound read — a fresh
    request over the session — returns it."""
    hive, _epic, kids, session = store
    with session, beads_routing.bind_reads(hive, session):
        assert bd.bound_reads(hive) is not None
        assert "rsr:written" not in (bd.show(kids[1], hive) or {}).get("labels", [])
        _bd("label", "add", kids[1], "rsr:written", cwd=hive)
        assert "rsr:written" in (bd.show(kids[1], hive) or {}).get("labels", [])


_REFUSALS = (IncompatibleService, ServiceProblem, httpx.HTTPError)


def _fails(read) -> bool:
    try:
        read()
    except _REFUSALS:
        return True
    return False


def test_a_session_is_refused_wherever_a_ready_read_would_fail(store):
    """What opening a session proves (bh-tax7xm). On a server that can filter on the defer date
    its readiness read lists for a due defer (and asks for ready work only if there is one);
    ``bd``'s own suggestion, ``ready?limit=1``, computes all ready work first. Both are asked of
    one store broken in turn: wherever the ready read fails, the readiness read and the opening
    of a session fail too."""
    hive, _epic, _kids, unopened = store
    expected = unopened.expected
    token_file = hive / "planted-token"
    token_file.write_text("planted-token\n")
    port = _free_port()
    endpoint = RemoteEndpoint(f"http://127.0.0.1:{port}", "planted-token")

    def opens(to: RemoteEndpoint = endpoint, context: ExpectedContext = expected) -> None:
        with BeadsSession(to, context):
            pass

    with BeadsSession(LocalEndpoint(hive, port, token_file=token_file), expected) as session:
        probe = session._probe_store
        assert not _fails(probe) and not _fails(opens)

        for token in ("planted-token-wrong", None):
            assert _fails(lambda t=token: opens(RemoteEndpoint(endpoint.url, t))), token
        other = ExpectedContext("planted-other", expected.database, repo_root=hive)
        with pytest.raises(IncompatibleService, match="identity mismatch"):
            opens(context=other)
        # the project stamp is checked on the readiness read itself
        assert session._http is not None
        stamp = session._http.headers["Bd-Project-Id"]
        session._http.headers["Bd-Project-Id"] = "planted-other"
        assert _fails(probe)
        session._http.headers["Bd-Project-Id"] = stamp

        # a store that cannot be read, one table at a time (``bd sql`` itself needs ``config``
        # and ``wisps``, so those two could not be put back and are left out)
        for table in ("issues", "dependencies", "labels", "comments"):
            _bd("sql", f"RENAME TABLE {table} TO {table}_gone", cwd=hive)
            try:
                ready, read = _fails(lambda: session.list_ready(limit=1)), _fails(probe)
                assert read or not ready, table
                assert _fails(opens) == read, table
            finally:
                _bd("sql", f"RENAME TABLE {table}_gone TO {table}", cwd=hive)
        assert not _fails(probe)

        server_store.stop_server(hive)  # the store's own server is gone
        ready, read = _fails(lambda: session.list_ready(limit=1)), _fails(probe)
        assert read or not ready
        assert _fails(opens) == read

    assert _fails(opens)  # the service is gone
