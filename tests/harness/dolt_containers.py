"""The container store backend of :mod:`harness.server_store` for UNFENCED runs (bh-ry0i0n).

Track B of the isolation-fence retirement ADR (``docs/design/isolation-fence-retirement-adr.md``,
section 1; spike ``bh-b7lqh1``). An unfenced run (a developer's ``uv run pytest``, any unfenced
lane) starts no host ``dolt sql-server`` for a ``server_store`` store: each xdist worker runs ONE
``dolt sql-server`` in a testcontainers container, and every store a test acquires is its own
DATABASE in it, restored from its template's Dolt backup and dropped when the store closes. ``bd``
reaches it in external-server mode (``bd init --server --external``): the copy's
``.beads/metadata.json`` names ``127.0.0.1`` and the container's published port, which is what
every ``bd -C <store>`` call reads, whatever its environment (the harness strips the ambient port;
product calls get it pinned by :meth:`harness.server_store.ServerStore.pin_ambient_port`).

What the backend guarantees, and how:

* **Templates.** :func:`init_server` runs ``bd init --server --external`` against this worker's
  container; :func:`seal` backs the database up inside the container
  (``CALL DOLT_BACKUP('sync-url', ...)``), copies the backup OUT with ``get_archive`` into
  ``<template>/.tc-backup`` (extracted by this process, so every file is the test user's) and
  drops the builder database. A copy (:func:`provision`) gets the backup put INTO its worker's
  container with ``put_archive`` once per container and is restored with
  ``CALL DOLT_BACKUP('restore', ...)``. No bind mount carries Dolt data either way, so no
  root-owned file lands on the host.
* **Fail closed.** Every store this backend builds carries ``dolt.auto-start: false`` in its
  ``.beads/config.yaml``, and the harness's own ``bd`` calls and the test's pinned environment add
  ``BEADS_DOLT_AUTO_START=0``: a call that misses the container errors, it never starts a host
  server. :meth:`ServerStore.start` never runs ``bd dolt start`` (bd refuses it for an external
  server); a store this backend did not provision has no port, and asking for one raises.
* **Loopback only.** The Dolt port and Ryuk's control port are published on ``127.0.0.1``.
  testcontainers publishes Ryuk on every interface, so this module starts Ryuk itself
  (:func:`_start_reaper`) before the first container and hands it to testcontainers.
* **Reaping.** Every container carries testcontainers' session label, which this worker's Ryuk
  is told to reap; Ryuk removes them (and their anonymous ``/var/lib/dolt`` volumes) once the
  worker's connection drops, including on ``SIGKILL``. The worker stops its own container at exit
  (:mod:`harness.worker_exit`). No sweep backs Ryuk up (ADR operator decision 6). The Dolt
  container waits for Ryuk's ``ACK`` of that label filter before it starts, so a worker killed
  in between leaves nothing Ryuk has not been told about.

``bd serve`` and its ``bd db-proxy-child`` stay host processes (the ADR's containment item); this
backend neither causes nor fixes their survival of a ``SIGKILL``.

Nothing here waits on a clock: readiness is a log line (the image's "Ready for connections",
Ryuk's "Started!") and an explicit ``ACK``; the startup timeouts are hang backstops only.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The image whose Dolt is the toolchain's pin (``scripts/toolchain.toml`` ``[tools.dolt]``).
IMAGE = os.environ.get("BH_TEST_DOLT_IMAGE", "dolthub/dolt-sql-server:2.7.7")
#: The label every Dolt container of this backend carries (Ryuk's session label is added too).
LABEL = {"org.beadhive.test-store": "dolt"}
#: Where a sealed template keeps its Dolt backup on the host (beside its ``.beads``).
BACKUP_DIR = ".tc-backup"
#: Where backups live INSIDE a container (its writable layer: gone with the container).
CONTAINER_BACKUPS = "/var/lib/dolt-backups"
#: The fail-closed setting written into every store's ``.beads/config.yaml``.
AUTO_START_OFF = "dolt.auto-start: false"
#: Hang backstops, never pacing: a healthy container is ready in a few seconds.
STARTUP_TIMEOUT = 120
INIT_TIMEOUT = 180

_lock = threading.RLock()
_counter = itertools.count(1)
_unavailable: list[str] = []
_worker: list[WorkerServer] = []
#: store path (resolved) -> the database it owns in this worker's container
_held: dict[str, Held] = {}


@dataclass(frozen=True)
class Held:
    server: WorkerServer
    database: str


def unavailable_reason() -> str | None:
    """Why this process cannot run the backend (``None`` when it can); probed once per process.

    The reason names what is missing (the ``testcontainers`` package, or a Docker daemon that
    answers), so a test that needs a store skips with it rather than falling back to a host
    server."""
    with _lock:
        if _unavailable:
            return _unavailable[0]
        if _worker:
            return None
        try:
            import docker
            import testcontainers.core.container  # noqa: F401
        except ImportError as exc:
            _unavailable.append(
                f"no Docker for the Dolt container backend: testcontainers is missing ({exc})"
            )
            return _unavailable[0]
        try:
            client = docker.from_env()
            try:
                client.ping()
            finally:
                client.close()
        except Exception as exc:  # noqa: BLE001 - any daemon failure is the same answer
            _unavailable.append(
                f"no Docker for the Dolt container backend: Docker is unreachable ({exc})"
            )
            return _unavailable[0]
        return None


def _start_reaper() -> None:
    """Start this process's Ryuk with its control port on loopback and register the session
    label filter, then hand it to testcontainers (which would otherwise start its own on every
    interface). Idempotent within a process."""
    from testcontainers.core.config import testcontainers_config as tc_config
    from testcontainers.core.container import DockerContainer, Reaper
    from testcontainers.core.labels import LABEL_SESSION_ID, SESSION_ID
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    if Reaper._instance is not None:
        return
    ryuk = (
        DockerContainer(tc_config.ryuk_image)
        .with_name(f"testcontainers-ryuk-{SESSION_ID}")
        .with_volume_mapping(tc_config.ryuk_docker_socket, "/var/run/docker.sock", "rw")
        .with_kwargs(privileged=tc_config.ryuk_privileged, auto_remove=True)
        .with_env("RYUK_RECONNECTION_TIMEOUT", tc_config.ryuk_reconnection_timeout)
        .waiting_for(LogMessageWaitStrategy(r".* Started!").with_startup_timeout(STARTUP_TIMEOUT))
    )
    ryuk.ports["8080/tcp"] = ("127.0.0.1", None)
    ryuk.start()  # the Ryuk image is exempt from testcontainers' own reaper start
    port = int(ryuk.get_exposed_port(8080))
    control = socket.create_connection(("127.0.0.1", port), timeout=STARTUP_TIMEOUT)
    control.sendall(f"label={LABEL_SESSION_ID}={SESSION_ID}\n".encode())
    ack = control.makefile("rb").readline()
    if ack.strip() != b"ACK":
        control.close()
        ryuk.stop()
        raise RuntimeError(f"Ryuk did not acknowledge the session filter: {ack!r}")
    control.settimeout(None)  # held open for the life of the worker; its close is the signal
    Reaper._container, Reaper._socket, Reaper._instance = ryuk, control, Reaper()


class WorkerServer:
    """This worker's ``dolt sql-server`` container: loopback port, Ryuk-tracked, labelled."""

    def __init__(self) -> None:
        from testcontainers.core.container import DockerContainer
        from testcontainers.core.wait_strategies import LogMessageWaitStrategy

        _start_reaper()
        container = (
            DockerContainer(IMAGE)
            # root may connect from the docker bridge (published-port traffic arrives from the
            # gateway); the port itself is published on loopback only, below
            .with_env("DOLT_ROOT_HOST", "%")
            .with_kwargs(labels=dict(LABEL))
            .waiting_for(
                LogMessageWaitStrategy("Ready for connections").with_startup_timeout(
                    STARTUP_TIMEOUT
                )
            )
        )
        container.ports["3306/tcp"] = ("127.0.0.1", None)
        container.start()
        self.container = container
        self.id: str = container.get_container_id()
        self.port = int(container.get_exposed_port(3306))
        self._loaded: dict[str, str] = {}  # host backup dir -> its directory in the container

    def sql(self, *statements: str, database: str | None = None) -> None:
        import pymysql

        conn = pymysql.connect(
            host="127.0.0.1",
            port=self.port,
            user="root",
            password="",
            database=database,
            autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                for statement in statements:
                    cur.execute(statement)
        finally:
            conn.close()

    def databases(self) -> set[str]:
        import pymysql

        conn = pymysql.connect(host="127.0.0.1", port=self.port, user="root", password="")
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW DATABASES")
                return {row[0] for row in cur.fetchall()}
        finally:
            conn.close()

    def copy_out(self, source: str, destination: Path) -> None:
        """Extract ``source`` (a directory in the container) under ``destination``: files this
        process writes, so the test user owns every one."""
        stream, _ = self.container.get_wrapped_container().get_archive(source)
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as tar:
            tar.extractall(destination, filter="data")

    def load_backup(self, backup: Path) -> str:
        """Put the host backup directory ``backup`` into the container, once per container, and
        return the directory that holds it there."""
        key = str(backup.resolve())
        with _lock:
            if key not in self._loaded:
                remote = f"{CONTAINER_BACKUPS}/{hashlib.sha256(key.encode()).hexdigest()[:16]}"
                buffer = io.BytesIO()
                with tarfile.open(fileobj=buffer, mode="w") as tar:
                    tar.add(backup, arcname=backup.name)
                wrapped = self.container.get_wrapped_container()
                made = wrapped.exec_run(["mkdir", "-p", remote])
                if made.exit_code != 0:
                    raise RuntimeError(f"mkdir {remote} in {self.id[:12]}: {made.output!r}")
                if not wrapped.put_archive(remote, buffer.getvalue()):
                    raise RuntimeError(f"put_archive {backup} into {self.id[:12]} failed")
                self._loaded[key] = remote
            return self._loaded[key]

    def stop(self) -> None:
        self.container.stop()


def worker_server() -> WorkerServer:
    """This process's container, started on first use (and stopped at worker exit)."""
    from harness import worker_exit

    with _lock:
        if not _worker:
            _worker.append(WorkerServer())
            worker_exit.at_exit(close, key="harness.dolt_containers")
        return _worker[0]


def close() -> None:
    """Stop this worker's container (Ryuk would remove it anyway once the worker is gone)."""
    with _lock:
        _held.clear()
        servers, _worker[:] = list(_worker), []
    for server in servers:
        with contextlib.suppress(Exception):
            server.stop()


def _key(store: Path) -> str:
    return str(Path(store).resolve())


def _metadata_path(store: Path) -> Path:
    return Path(store) / ".beads" / "metadata.json"


def _read_metadata(store: Path) -> dict[str, Any]:
    return json.loads(_metadata_path(store).read_text())


def _write_metadata(store: Path, data: dict[str, Any]) -> None:
    _metadata_path(store).write_text(json.dumps(data, indent=2) + "\n")


def _auto_start_off(store: Path) -> None:
    config = Path(store) / ".beads" / "config.yaml"
    text = config.read_text() if config.is_file() else ""
    if AUTO_START_OFF not in text.splitlines():
        with config.open("a") as stream:
            stream.write(f"\n{AUTO_START_OFF}\n")


def fail_closed_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` with bd's auto-start off: a call that misses its container errors."""
    return {**env, "BEADS_DOLT_AUTO_START": "0"}


def holds(store: Path) -> bool:
    """Whether ``store`` is a database this worker's container serves."""
    return _key(store) in _held


def port(store: Path) -> int | None:
    held = _held.get(_key(store))
    return None if held is None else held.server.port


def database(store: Path) -> str | None:
    held = _held.get(_key(store))
    return None if held is None else held.database


def _fresh_database(prefix: str) -> str:
    """A database name no other store of this worker's container has: bd's own default is the
    prefix alone, so two live stores with one prefix (the conformance kit's shared hive and its
    default hive, both ``cf``) would be ONE database, and releasing either drops both (bh-nivsty).
    """
    stem = re.sub(r"[^0-9A-Za-z_]", "_", prefix) or "store"
    return f"{stem}_{os.getpid()}_{next(_counter)}"


def init_server(repo: Path, prefix: str) -> None:
    """``bd init --server --external`` in ``repo`` against this worker's container, in a database
    of its own (:func:`_fresh_database`); the issue prefix is still ``prefix``."""
    from harness.beads import own_store_env

    server = worker_server()
    subprocess.run(
        [
            "bd",
            "init",
            "--server",
            "--external",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(server.port),
            "--database",
            _fresh_database(prefix),
            "--prefix",
            prefix,
            "--non-interactive",
            "--quiet",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        timeout=INIT_TIMEOUT,
        env=fail_closed_env(own_store_env()),
    )
    _auto_start_off(repo)
    _held[_key(repo)] = Held(server, _read_metadata(repo)["dolt_database"])


def seal(store: Path, runtime_files: tuple[str, ...]) -> None:
    """Make the template at ``store`` copyable: back its database up OUT of the container into
    ``store/.tc-backup``, drop the builder database, and drop the port from its metadata (each
    copy gets its own worker's)."""
    held = _held[_key(store)]
    # a fresh directory per seal: the archive extracts as ``.tc-backup/<database>``
    remote = f"{CONTAINER_BACKUPS}/seal-{next(_counter)}/{held.database}"
    held.server.sql(f"CALL DOLT_BACKUP('sync-url', 'file://{remote}')", database=held.database)
    held.server.copy_out(remote, Path(store) / BACKUP_DIR)
    release(store)
    data = _read_metadata(store)
    data.pop("dolt_server_port", None)
    _write_metadata(store, data)
    for name in runtime_files:
        (Path(store) / ".beads" / name).unlink(missing_ok=True)


def provision(store: Path, template_root: Path) -> None:
    """Serve the copy at ``store`` (the directory holding ``.beads``) from a fresh database in
    this worker's container, restored from ``template_root``'s backup, and point its metadata at
    it."""
    data = _read_metadata(store)
    source = data["dolt_database"]
    backup = Path(template_root) / BACKUP_DIR / source
    if not backup.is_dir():
        raise AssertionError(f"{template_root} carries no container backup for {source}")
    server = worker_server()
    remote = server.load_backup(backup)
    name = f"{source}_{os.getpid()}_{next(_counter)}"
    server.sql(f"CALL DOLT_BACKUP('restore', 'file://{remote}/{source}', '{name}')")
    data["dolt_server_host"] = "127.0.0.1"
    data["dolt_server_port"] = server.port
    data["dolt_database"] = name
    _write_metadata(store, data)
    _auto_start_off(store)
    _held[_key(store)] = Held(server, name)


def acquire(template: Path, target: Path) -> Path:
    """Copy ``template`` (without its backup) to ``target`` and provision the copy."""
    shutil.copytree(
        template,
        target,
        symlinks=True,
        ignore=lambda folder, _names: [BACKUP_DIR] if Path(folder) == Path(template) else [],
    )
    provision(target, template)
    return target


def clone_beads(template_beads: Path, destination_beads: Path) -> None:
    """The server-mode hive path: copy a template's ``.beads`` and provision the copy (the
    template's backup sits beside its ``.beads``)."""
    shutil.copytree(template_beads, destination_beads, symlinks=True)
    provision(Path(destination_beads).parent, Path(template_beads).parent)


def release(store: Path) -> None:
    """Drop ``store``'s database. Idempotent; a store this backend does not hold is nothing."""
    held = _held.pop(_key(store), None)
    if held is not None:
        held.server.sql(f"DROP DATABASE IF EXISTS `{held.database}`")
