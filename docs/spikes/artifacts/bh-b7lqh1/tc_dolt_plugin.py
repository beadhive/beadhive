"""THROWAWAY spike prototype (bh-b7lqh1): run ``tests/harness/server_store.py``'s stores against a
``dolt sql-server`` in a testcontainers container, with ``bd`` in external-server mode.

Opt-in only. Nothing imports this module; a run loads it explicitly::

    BH_TEST_DOLT_CONTAINERS=per-worker \\
    PYTHONPATH=docs/spikes/artifacts/bh-b7lqh1:<dir holding testcontainers> \\
    uv run pytest -p tc_dolt_plugin -m integration <server_store consumers>

``BH_TEST_DOLT_CONTAINERS`` picks the isolation shape:

* ``per-worker``: one container per xdist worker; each store is its own DATABASE in it, restored
  from the template's Dolt backup (``CALL DOLT_BACKUP('restore', ...)``) and dropped at close;
* ``per-store``: one container per store, the template's backup restored into it, the container
  removed at close.

Unset (or ``off``), the plugin does nothing. Without the ``testcontainers`` package, or without a
reachable Docker daemon, every store a test asks for SKIPS with the reason (never a silent fallback
to a host ``dolt sql-server``).

What it replaces, by monkeypatching ``harness.server_store`` at session start (test code only; no
product module is touched):

* ``init_server``: ``bd init --server --external`` against a builder container, then the template
  database is backed up and the backup is copied OUT of the container (``get_archive``) into
  ``<template>/.tc-backup`` so every file on the host is owned by the test user;
* ``seal``: drops the builder's database (or container) and the files that name a server;
* ``acquire``: copies the template (without ``.tc-backup``), restores the backup into the chosen
  container (``put_archive`` + ``DOLT_BACKUP('restore')``), and points the copy's
  ``.beads/metadata.json`` at it (``dolt_server_port``, ``dolt_database``);
* ``harness.hive._clone_beads_template``: the server-mode hive path (``server_hives`` /
  ``make_hive(stores=...)``) copies only the template's ``.beads`` and adopts the hive's main
  directory without calling ``acquire``; the patch does the same restore after that copy;
* ``server_port`` / ``ServerStore.start``: the container's published port (no ``bd dolt start``:
  bd refuses it for an external server, "port N is busy but cannot identify the process");
* ``stop_server``: ``DROP DATABASE`` (per-worker) or container removal (per-store).

Every container carries the testcontainers session label, so Ryuk removes it when the worker that
started it dies, including on ``SIGKILL``. The port is published on 127.0.0.1 only.

``BH_TC_EVENTS=<dir>`` appends one JSON line per provision/release (wall-clock evidence for the
spike write-up, never asserted on).
"""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import os
import shutil
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

IMAGE = os.environ.get("BH_TC_DOLT_IMAGE", "dolthub/dolt-sql-server:2.7.7")
SHAPES = ("per-worker", "per-store")
BACKUP_DIR = ".tc-backup"
#: Where backups live INSIDE a container (its writable layer, gone with the container).
CONTAINER_BACKUPS = "/var/lib/dolt-backups"
SPIKE_LABEL = {"bh-spike": "b7lqh1"}

_lock = threading.Lock()
_counter = itertools.count(1)
#: store path (resolved str) -> (shape, container wrapper, database name)
_held: dict[str, tuple[str, Any, str]] = {}
_worker_container: list[Any] = []
_loaded_backups: set[tuple[str, str]] = set()
_unavailable: list[str] = []


def _shape() -> str:
    value = os.environ.get("BH_TEST_DOLT_CONTAINERS", "").strip()
    if value in ("", "off", "0"):
        return ""
    if value not in SHAPES:
        raise pytest.UsageError(f"BH_TEST_DOLT_CONTAINERS={value!r}: expected one of {SHAPES}")
    return value


def _event(kind: str, **fields: Any) -> None:
    root = os.environ.get("BH_TC_EVENTS")
    if not root:
        return
    path = Path(root) / f"events-{os.getpid()}.jsonl"
    with path.open("a") as out:
        out.write(json.dumps({"kind": kind, "pid": os.getpid(), **fields}) + "\n")


def _require_docker() -> None:
    """Skip (with the reason) when the prototype cannot run here; checked once per process."""
    if _unavailable:
        pytest.skip(_unavailable[0])
    try:
        import docker  # noqa: F401
        from testcontainers.core.container import DockerContainer  # noqa: F401
    except ImportError as exc:
        _unavailable.append(f"BH_TEST_DOLT_CONTAINERS set but testcontainers is missing: {exc}")
        pytest.skip(_unavailable[0])
    try:
        import docker

        docker.from_env().ping()
    except Exception as exc:  # noqa: BLE001 - any daemon failure is the same skip
        _unavailable.append(f"BH_TEST_DOLT_CONTAINERS set but Docker is unreachable: {exc}")
        pytest.skip(_unavailable[0])


def _start_container() -> Any:
    """A labelled, Ryuk-tracked ``dolt sql-server`` container, ready for root over 127.0.0.1."""
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    started = time.monotonic()
    container = (
        DockerContainer(IMAGE)
        # root may connect from the docker bridge (the published port arrives from the gateway);
        # the port itself is published on loopback only, below
        .with_env("DOLT_ROOT_HOST", "%")
        .with_kwargs(labels=dict(SPIKE_LABEL))
        .waiting_for(LogMessageWaitStrategy("Ready for connections").with_startup_timeout(60))
    )
    container.ports["3306/tcp"] = ("127.0.0.1", None)
    container.start()
    port = int(container.get_exposed_port(3306))
    container.bh_port = port
    _event("container_start", seconds=round(time.monotonic() - started, 3), port=port)
    return container


def _sql(port: int, *statements: str, database: str | None = None) -> None:
    import pymysql

    conn = pymysql.connect(
        host="127.0.0.1", port=port, user="root", password="", database=database, autocommit=True
    )
    try:
        with conn.cursor() as cur:
            for statement in statements:
                cur.execute(statement)
    finally:
        conn.close()


def _metadata(store: Path) -> dict[str, Any]:
    return json.loads((Path(store) / ".beads" / "metadata.json").read_text())


def _write_metadata(store: Path, data: dict[str, Any]) -> None:
    (Path(store) / ".beads" / "metadata.json").write_text(json.dumps(data, indent=2) + "\n")


def _key(store: Path) -> str:
    return str(Path(store).resolve())


def _worker() -> Any:
    with _lock:
        if not _worker_container:
            _worker_container.append(_start_container())
        return _worker_container[0]


def _copy_out(container: Any, src: str, dest: Path) -> None:
    """Extract ``src`` (a directory in the container) under ``dest`` as files the test user owns."""
    stream, _ = container.get_wrapped_container().get_archive(src)
    buf = io.BytesIO(b"".join(stream))
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=buf) as tar:
        tar.extractall(dest, filter="data")


def _copy_in(container: Any, src: Path, dest_parent: str) -> None:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        tar.add(src, arcname=src.name)
    container.get_wrapped_container().exec_run(["mkdir", "-p", dest_parent])
    container.get_wrapped_container().put_archive(dest_parent, buf.getvalue())


# --- the patched harness.server_store surface -------------------------------------------------


def init_server(repo: Path, prefix: str) -> None:
    """``bd init --server --external`` against a builder container, then back the database up out
    of the container into ``repo/.tc-backup/<db>`` (host files, owned by the test user)."""
    from harness.beads import own_store_env

    _require_docker()
    shape = _shape()
    builder = _worker() if shape == "per-worker" else _start_container()
    started = time.monotonic()
    subprocess.run(
        [
            "bd",
            "init",
            "--server",
            "--external",
            "--server-host",
            "127.0.0.1",
            "--server-port",
            str(builder.bh_port),
            "--prefix",
            prefix,
            "--non-interactive",
            "--quiet",
        ],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
        env=own_store_env(),
    )
    database = _metadata(repo)["dolt_database"]
    url = f"file://{CONTAINER_BACKUPS}/{database}"
    _sql(builder.bh_port, f"CALL DOLT_BACKUP('sync-url', '{url}')", database=database)
    _copy_out(builder, f"{CONTAINER_BACKUPS}/{database}", Path(repo) / BACKUP_DIR)
    _held[_key(repo)] = (shape, builder, database)
    _event("template_init", seconds=round(time.monotonic() - started, 3), database=database)


def seal(store: Path) -> None:
    from harness import server_store

    stop_server(store)
    if not (Path(store) / ".beads" / "metadata.json").is_file():
        return  # init never ran (a skip, or a failed bd init): nothing to seal, keep its error
    data = _metadata(store)
    data.pop("dolt_server_port", None)  # a copy gets its own in acquire
    _write_metadata(store, data)
    beads = Path(store) / ".beads"
    for name in server_store.RUNTIME_FILES:
        (beads / name).unlink(missing_ok=True)


def _provision(store: Path, template_root: Path) -> None:
    """Restore the template's backup (``template_root/.tc-backup``) into a container for the copy
    at ``store`` (the directory holding ``.beads``) and point its metadata at it."""
    shape = _shape()
    started = time.monotonic()
    data = _metadata(store)
    source = data["dolt_database"]
    backup = Path(template_root) / BACKUP_DIR / source
    if shape == "per-worker":
        container = _worker()
        database = f"{source}_{os.getpid()}_{next(_counter)}"
    else:
        container = _start_container()
        database = source
    loaded = (container.get_container_id(), str(backup))
    remote = f"{CONTAINER_BACKUPS}/{Path(template_root).name}"
    if loaded not in _loaded_backups:
        _copy_in(container, backup, remote)
        _loaded_backups.add(loaded)
    _sql(
        container.bh_port,
        f"CALL DOLT_BACKUP('restore', 'file://{remote}/{source}', '{database}')",
    )
    data["dolt_server_port"] = container.bh_port
    data["dolt_database"] = database
    _write_metadata(store, data)
    _held[_key(store)] = (shape, container, database)
    _event("acquire", shape=shape, seconds=round(time.monotonic() - started, 3))


def acquire(template: Path, target: Path) -> Path:
    _require_docker()
    shutil.copytree(
        template,
        target,
        symlinks=True,
        ignore=lambda d, names: [BACKUP_DIR] if Path(d) == Path(template) else [],
    )
    _provision(target, template)
    return target


def clone_beads_template(template: Path, destination: Path) -> None:
    """``harness.hive._clone_beads_template``: the server-mode hive path copies only a template's
    ``.beads`` into ``<main>/.beads`` and then ``Stores.adopt``s ``<main>``, so it never calls
    :func:`acquire`. Same copy, then the same restore; the backup sits beside the template's
    ``.beads`` (``init_server`` wrote it to ``<template root>/.tc-backup``)."""
    _require_docker()
    shutil.copytree(template, destination, symlinks=True)
    _provision(Path(destination).parent, Path(template).parent)


def server_port(store: Path) -> int | None:
    held = _held.get(_key(store))
    if held is not None:
        return held[1].bh_port
    return _original["server_port"](store)


def stop_server(store: Path) -> None:
    held = _held.pop(_key(store), None)
    if held is None:
        return _original["stop_server"](store)
    shape, container, database = held
    started = time.monotonic()
    worker = _worker_container[0] if _worker_container else None
    if container is worker:
        with contextlib.suppress(Exception):
            _sql(container.bh_port, f"DROP DATABASE IF EXISTS `{database}`")
    else:
        with contextlib.suppress(Exception):
            container.stop()
    _event("release", shape=shape, seconds=round(time.monotonic() - started, 3))
    return None


def _start(self) -> int:
    port = server_port(self.path)
    if port is None:
        raise AssertionError(f"no container server for {self.path}")
    return port


_original: dict[str, Any] = {}


def pytest_sessionstart(session: pytest.Session) -> None:
    if not _shape():
        return
    from harness import server_store

    for name in ("init_server", "seal", "acquire", "server_port", "stop_server"):
        _original[name] = getattr(server_store, name)
    server_store.init_server = init_server
    server_store.seal = seal
    server_store.acquire = acquire
    server_store.server_port = server_port
    server_store.stop_server = stop_server
    server_store.ServerStore.start = _start
    from harness import hive

    _original["_clone_beads_template"] = hive._clone_beads_template
    hive._clone_beads_template = clone_beads_template
    # a dead container must fail loudly, never fall back to a bd-started host server
    os.environ["BEADS_DOLT_AUTO_START"] = "0"


def pytest_sessionfinish(session: pytest.Session) -> None:
    for held in list(_held):
        with contextlib.suppress(Exception):
            stop_server(Path(held))
    for container in _worker_container:
        with contextlib.suppress(Exception):
            container.stop()
    _worker_container.clear()
