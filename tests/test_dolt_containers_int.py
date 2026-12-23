"""The container store backend on a real Docker daemon (bh-ry0i0n, ADR track B).

Runs only where ``harness.server_store`` picks the container backend (an unfenced run with Docker
answering); elsewhere every case skips with the reason. What it proves, against the outcome table
of bh-ry0i0n:

* every store is its own database in ONE container per worker, and no host ``dolt sql-server``
  is started for it (no pid file, no data under ``.beads/dolt``);
* a store the backend never provisioned fails closed: bd refuses, nothing is started;
* the template moves by archive only (no bind mount, every host file the test user's), and the
  published ports, Ryuk's included, are bound to ``127.0.0.1``;
* a worker killed with ``SIGKILL`` leaves its container (and its volume) to Ryuk.

Every wait below is on an event (a pipe message, a process exit, Docker's ``removed`` condition),
never on a clock. The stand-in worker is spawned through :mod:`harness.processes`.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
from pathlib import Path
from typing import Any

import pytest

from harness import dolt_containers, server_store
from harness.beads import skip_if_no_bd
from harness.processes import process_context, wait_for_signal
from harness.server_store import bd, server_pid, store_template, stores

pytestmark = [pytest.mark.integration, skip_if_no_bd]

#: What bd writes under ``.beads`` when it starts a store's own host server.
SERVER_FILES = ("dolt-server.pid", "dolt-server.port", "dolt-server-config.yaml")


@pytest.fixture(autouse=True)
def _container_backend() -> None:
    if server_store.backend() != server_store.CONTAINER:
        pytest.skip("the host backend serves this run (inside the fence, or BH_TEST_DOLT_BACKEND)")
    reason = dolt_containers.unavailable_reason()
    if reason is not None:
        pytest.skip(reason)


@pytest.fixture
def template(tmp_path_factory) -> Path:
    return store_template(tmp_path_factory, "tcb")


def _docker():
    import docker

    return docker.from_env()


def _titles(store: Path) -> list[str]:
    return [row["title"] for row in json.loads(bd(store, "list", "--json").stdout or "[]")]


def test_each_store_is_its_own_database_in_the_one_worker_container(template, tmp_path) -> None:
    with stores(tmp_path) as held:
        first, second = held.copy(template, "first"), held.copy(template, "second")
        names = {dolt_containers.database(first.path), dolt_containers.database(second.path)}

        assert first.port == second.port == dolt_containers.worker_server().port
        assert len(names) == 2 and names <= dolt_containers.worker_server().databases()
        bd(first.path, "create", "only in the first store", "--json")
        assert _titles(first.path) == ["only in the first store"]
        assert _titles(second.path) == []
        for store in (first, second):  # no host server: nothing bd would record or keep
            assert server_pid(store.path) is None
            assert not any((store.path / ".beads" / "dolt").iterdir())
            assert not (store.path / dolt_containers.BACKUP_DIR).exists()

    assert not names & dolt_containers.worker_server().databases()  # dropped at close


def test_two_live_stores_initialised_with_one_prefix_are_two_databases(tmp_path) -> None:
    """bd names a store's database after its prefix unless told otherwise: the conformance kit's
    shared hive and its default hive (both ``cf``) were one database, and releasing either dropped
    the other's data (bh-nivsty)."""
    first, second = tmp_path / "first", tmp_path / "second"
    with stores(tmp_path) as held:
        for path in (first, second):
            path.mkdir()
            server_store.init_server(path, "cf")
            held.adopt(path)
        names = {dolt_containers.database(first), dolt_containers.database(second)}
        assert len(names) == 2 and names <= dolt_containers.worker_server().databases()
        bead = json.loads(bd(second, "create", "in the second store", "--json").stdout)["id"]
        assert bead.startswith("cf-")  # the prefix is unchanged; only the database is its own

        server_store.stop_server(first)
        assert _titles(second) == ["in the second store"]


def test_a_store_missed_by_provisioning_fails_closed(template, tmp_path) -> None:
    """A plain copy of the sealed template names no port: bd must refuse it rather than start a
    host server, because the template carries ``dolt.auto-start: false``."""
    missed = tmp_path / "missed"
    shutil.copytree(template, missed, ignore=shutil.ignore_patterns(dolt_containers.BACKUP_DIR))
    assert dolt_containers.AUTO_START_OFF in (missed / ".beads" / "config.yaml").read_text()

    refused = bd(missed, "list", "--json", check=False)

    assert refused.returncode != 0
    # bd recorded no server of its own (it may take its gate lock; that names no server)
    assert not [name for name in SERVER_FILES if (missed / ".beads" / name).exists()]
    assert not any((missed / ".beads" / "dolt").iterdir())
    with pytest.raises(AssertionError, match="not provisioned"):
        server_store.ServerStore(missed).start()


def test_the_template_moves_by_archive_and_the_ports_are_loopback_only(template) -> None:
    from testcontainers.core.container import Reaper

    backup = template / dolt_containers.BACKUP_DIR
    files = list(backup.rglob("*"))
    assert files and all(path.lstat().st_uid == os.getuid() for path in files)

    client = _docker()
    try:
        dolt = client.containers.get(dolt_containers.worker_server().id)
        ryuk = client.containers.get(Reaper._container.get_container_id())
        assert [mount["Type"] for mount in dolt.attrs["Mounts"]] == ["volume"]  # no bind mount
        for container, port in ((dolt, "3306/tcp"), (ryuk, "8080/tcp")):
            bindings = container.attrs["NetworkSettings"]["Ports"][port]
            assert bindings and {binding["HostIp"] for binding in bindings} == {"127.0.0.1"}
    finally:
        client.close()


def _hold_a_worker_container(report: Any, record: str) -> None:
    """A stand-in xdist worker (spawned): start the backend's container, write its id and
    volumes to ``record``, signal on ``report``, then block until it is killed."""
    server = dolt_containers.worker_server()
    client = _docker()
    mounts = client.containers.get(server.id).attrs["Mounts"]
    client.close()
    volumes = [mount["Name"] for mount in mounts if "Name" in mount]
    Path(record).write_text(json.dumps({"container": server.id, "volumes": volumes}))
    report.send("ready")
    report.recv()  # never answered: the parent kills this process


def test_a_sigkilled_worker_leaves_its_container_and_volume_to_ryuk(tmp_path) -> None:
    import docker

    context = process_context()
    ours, theirs = context.Pipe()
    record = tmp_path / "worker.json"
    worker = context.Process(target=_hold_a_worker_container, args=(theirs, str(record)))
    worker.start()
    try:
        reported = wait_for_signal(ours, worker)
    finally:
        if worker.is_alive():
            os.kill(worker.pid, signal.SIGKILL)
        worker.join()
    assert reported, f"the worker died before it reported (exit {worker.exitcode})"
    assert worker.exitcode == -signal.SIGKILL
    held = json.loads(record.read_text())

    client = _docker()
    try:
        with contextlib.suppress(docker.errors.NotFound):
            client.api.wait(held["container"], condition="removed")  # until Ryuk removed it
        with pytest.raises(docker.errors.NotFound):
            client.containers.get(held["container"])
        for volume in held["volumes"]:
            with pytest.raises(docker.errors.NotFound):
                client.volumes.get(volume)
    finally:
        client.close()
