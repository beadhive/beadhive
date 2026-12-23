"""Server-mode test stores, copied from run-wide templates, each with its OWN ``dolt sql-server``
and, on demand, its own disposable ``bd serve`` (bh-9u3pu8).

bh never runs a Beads store in embedded mode, yet 112 integration tests built embedded stores.
Spike bh-pngkmf (Evidence 5) measured their bead CRUD at about 0.47 s per ``bd`` call against
about 0.25 s on a server-mode store, and the API-ready share of it at a few milliseconds over the
Beads API. A server-mode store per test with ``bd init --server`` costs about 8 s, so it is built
ONCE per run as a template (:func:`server_template`, on
:func:`harness.shared_build.build_tree_once`) and every test copies it (copy-on-acquire,
:func:`acquire`):

* the template is SEALED before it is published: its ``dolt sql-server`` is stopped by the pid bd
  recorded under the template, and the run-time files that name that server (pid, port, lock,
  log, and the generated server config, which holds the template's absolute path) are removed.
  The copy is path-independent: the first ``bd`` call against it auto-starts the copy's own
  server on a free port and writes those files afresh, inside the copy;
* every ``bd`` call the harness makes against such a store uses :func:`own_store_env`: no
  shared-server controls, so bd always talks to the store's own server, never the sandbox's
  shared-server target (or, unsandboxed, the host's);
* :class:`ServerStore` owns one copy: it starts the server, starts a :class:`~harness.bd_serve.
  BdServe` only when a test asks for the API route, pins the ambient ``BEADS_DOLT_SERVER_PORT``
  to the store's own port when product code spawns ``bd`` with the test's environment
  (:meth:`ServerStore.pin_ambient_port`), and stops the service and then the server, BY PID, at
  close. Nothing is ever stopped by name.

A test whose subject IS embedded behaviour does not use this module; see bh-9u3pu8's notes.

WHERE THE SERVER RUNS (bh-ry0i0n, isolation-fence retirement ADR track B). :func:`backend` picks
one explicitly, never a silent fallback:

* inside the fence marker (``scripts/isolate``, the gate's fenced keys): ``host``, the
  per-store ``dolt sql-server`` described above, unchanged;
* outside it: ``container``, :mod:`harness.dolt_containers`: one ``dolt sql-server`` container
  per xdist worker, one database per store, no host server at all. When Docker (or the
  ``testcontainers`` package) is missing, every store request SKIPS with the reason;
* ``BH_TEST_DOLT_BACKEND=host|container`` overrides the choice (``auto``, the default, is the
  rule above).

The functions below keep their signatures on both backends, so no consuming module changes.

WHEN TEARDOWN NEVER RUNS (a hard-killed xdist worker: ``SIGKILL``, the OOM killer, the watchdog).
:meth:`Stores.close` is a fixture finalizer, so it does not run, and each store the test held
can leave its ``dolt sql-server`` (host backend), its ``bd serve`` and the ``bd db-proxy-child``
that service fork+execs. What reaps them, and what does not:

* ``bd serve`` and its proxy, on Linux, on either backend: the service runs under the
  :mod:`harness.bd_contain` supervisor, which watches the worker through a pidfd and, when the
  worker dies, stops ``bd serve`` and every orphan it left by pid (bh-pi6b33): the proxy and,
  on the host backend, a ``dolt sql-server`` that ``bd serve`` auto-started, both reparented to
  the supervisor, a child subreaper. The same happens at a normal close, before
  :func:`stop_server` (which then finds that server gone). The one residual: a supervisor that
  is itself ``SIGKILL``-ed takes ``bd serve`` with it (a parent-death signal) but orphans the
  proxy;
* a container store's database: Ryuk removes the worker's container (and its volume);
* inside the bwrap fence (``scripts/isolate``, the gate's path on Linux) the run has its own PID
  namespace and ``--die-with-parent``: everything dies when the fence exits, at the end of the
  run. Until then a host ``dolt sql-server`` holds its port and memory;
* without the fence the host ``dolt sql-server`` is a
  :func:`harness.world.sweep_orphaned_dolt_servers` candidate (its ``--config`` is the copy's
  ``.beads/dolt-server-config.yaml``, under the pytest tmp root), reaped by a LATER run once
  pytest's directory retention has removed the copy;
* on macOS (no pidfds, no subreaper) ``bd serve`` and its proxy are started directly and stay
  until they are stopped by hand, by pid (the service's pid is in its endpoint record, the
  proxy's in ``.beads/dolt/proxy.pid``). Never by name.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from harness.beads import own_store_env

#: Chooses the backend (:func:`backend`): ``auto`` (default), ``host`` or ``container``.
BACKEND_ENV = "BH_TEST_DOLT_BACKEND"
HOST, CONTAINER = "host", "container"
BACKENDS = ("auto", HOST, CONTAINER)

#: What :func:`seal` strips: every file that names a RUNNING server of the store (bd writes them
#: again when it starts the copy's own server). ``dolt-server-config.yaml`` holds the store's
#: absolute ``cfg_dir``, so a template copied with it would point its copy at the template.
RUNTIME_FILES = (
    "dolt-server.pid",
    "dolt-server.port",
    "dolt-server.lock",
    "dolt-server.log",
    "dolt-server-config.yaml",
    "dolt.gate.lock",
)
#: ``bd init`` (about 8 s on an idle host) and the first auto-start of a copy's server.
INIT_TIMEOUT = 180
#: How long :func:`stop_server` gives the server to exit on ``SIGTERM`` before ``SIGKILL``.
STOP_SECONDS = 10.0


def backend(env: Mapping[str, str] | None = None) -> str:
    """Where this run's stores are served: :data:`HOST` or :data:`CONTAINER` (module docstring).

    ``auto`` is decided by the fence marker only (:func:`scripts.isolation.inside_fence`):
    testcontainers cannot run inside any fence, which hides the container-runtime socket."""
    from harness.isolation_port import isolation

    env = os.environ if env is None else env
    choice = env.get(BACKEND_ENV, "").strip() or "auto"
    if choice not in BACKENDS:
        raise pytest.UsageError(f"{BACKEND_ENV}={choice!r}: expected one of {', '.join(BACKENDS)}")
    if choice == "auto":
        return HOST if isolation.inside_fence(env) else CONTAINER
    return choice


def _containers() -> Any:
    """The container backend, or SKIP the calling test with the reason it cannot run here."""
    from harness import dolt_containers

    reason = dolt_containers.unavailable_reason()
    if reason is not None:
        pytest.skip(f"{reason}; unfenced runs serve Dolt stores from containers ({BACKEND_ENV})")
    return dolt_containers


def _held_by_container(store: Path) -> bool:
    from harness import dolt_containers

    return dolt_containers.holds(store)


def init_server(repo: Path, prefix: str) -> None:
    """``bd init --server`` in ``repo``: a store with its OWN ``dolt sql-server`` (never a shared
    one), started by bd and recorded under ``repo/.beads``. Runs with cwd (``-C`` needs an
    existing project, and init is what creates it). On the container backend: a database in
    this worker's container instead (``bd init --server --external``)."""
    if backend() == CONTAINER:
        _containers().init_server(repo, prefix)
        return
    subprocess.run(
        ["bd", "init", "--server", "--prefix", prefix, "--non-interactive", "--quiet"],
        cwd=str(repo),
        check=True,
        capture_output=True,
        text=True,
        timeout=INIT_TIMEOUT,
        env=own_store_env(),
    )


def bd(store: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """``bd -C <store> <args>`` with :func:`own_store_env` (auto-start off for a container
    store: it fails closed); raise with bd's own words on failure."""
    env = own_store_env()
    if _held_by_container(store):
        env = {**env, "BEADS_DOLT_AUTO_START": "0"}
    done = subprocess.run(
        ["bd", "-C", str(store), *args],
        capture_output=True,
        text=True,
        timeout=INIT_TIMEOUT,
        env=env,
    )
    if check and done.returncode != 0:
        raise AssertionError(
            f"bd {' '.join(args)} -> {done.returncode}\n{done.stdout}{done.stderr}"
        )
    return done


def server_pid(store: Path) -> int | None:
    """The pid bd recorded for ``store``'s own server, or ``None``."""
    with contextlib.suppress(OSError, ValueError):
        return int((Path(store) / ".beads" / "dolt-server.pid").read_text().strip())
    return None


def server_port(store: Path) -> int | None:
    """The port bd recorded for ``store``'s own server (its container's, on the container
    backend), or ``None``."""
    from harness import dolt_containers

    if dolt_containers.holds(store):
        return dolt_containers.port(store)
    with contextlib.suppress(OSError, ValueError):
        return int((Path(store) / ".beads" / "dolt-server.port").read_text().strip())
    return None


def names_server_for(command: str, store: Path) -> bool:
    """Whether ``command`` is the ``dolt sql-server`` bd runs for exactly ``store``: its
    ``--config`` is that store's own generated config (bd writes it under ``.beads``)."""
    configs = {
        str(Path(store) / ".beads" / "dolt-server-config.yaml"),
        str(Path(store).resolve() / ".beads" / "dolt-server-config.yaml"),
    }
    padded = f" {command} "
    return " sql-server " in padded and any(
        f" --config {config} " in padded or f" --config={config} " in padded for config in configs
    )


def stop_server(store: Path) -> None:
    """Stop ``store``'s own ``dolt sql-server``, by the pid bd recorded under the store only, and
    only while that pid's command line is still this store's server (a recycled pid is never
    hit). ``SIGTERM``, then ``SIGKILL`` if it has not fully exited within :data:`STOP_SECONDS`.
    Idempotent: no pidfile, or a pid that is gone, is nothing to stop. A container store's
    database is dropped instead."""
    from harness import dolt_containers
    from harness.bd_serve import _command_line

    if dolt_containers.holds(store):
        dolt_containers.release(store)
        return
    from harness.world import _terminate
    from harness.writer_fencing import pid_alive, wait_exited

    pid = server_pid(store)
    if pid is None:
        return
    command = _command_line(pid)
    if command is None or not names_server_for(command, store):
        return
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGTERM)
    if wait_exited([pid], STOP_SECONDS):  # no pidfd (not Linux): the pidfile reap's own poll
        _terminate(pid)
    elif pid_alive(pid):
        command = _command_line(pid)  # re-checked: it may have exited and its pid been reused
        if command is not None and names_server_for(command, store):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def seal(store: Path) -> None:
    """Make ``store`` a copyable template: stop its server, drop the files that name it. A
    container template is backed up out of its container first (:func:`harness.dolt_containers.
    seal`)."""
    if _held_by_container(store):
        from harness import dolt_containers

        dolt_containers.seal(store, RUNTIME_FILES)
        return
    stop_server(store)
    beads = Path(store) / ".beads"
    for name in RUNTIME_FILES:
        (beads / name).unlink(missing_ok=True)


def server_template(tmp_path_factory, name: str, build: Callable[[Path], None]) -> Path:
    """The run-wide sealed template ``build`` fills (it runs at most once per run, across xdist
    workers). ``build`` receives an empty directory and leaves a server-mode store in it (see
    :func:`init_server`); this seals it before it is published. Copy it (:func:`acquire`); never
    write into it."""
    from harness.shared_build import build_tree_once

    def built(root: Path) -> None:
        try:
            build(root)
        except BaseException:
            stop_server(root)  # never published: stop (or drop) it, keep the build's own error
            raise
        seal(root)

    return build_tree_once(tmp_path_factory, name, built)


def store_template(tmp_path_factory, prefix: str, *, git_repo: bool = False) -> Path:
    """The run-wide sealed template of an empty server-mode store with ``prefix``; with
    ``git_repo`` its directory is also a fresh ``git init -b main`` repository (no commits)."""
    from harness.world import git

    def build(root: Path) -> None:
        if git_repo:
            git("init", "-q", "-b", "main", cwd=root)
        init_server(root, prefix)

    name = f"server-store-{prefix}" + ("-git" if git_repo else "")
    return server_template(tmp_path_factory, name, build)


def acquire(template: Path, target: Path) -> Path:
    """Copy ``template`` to ``target`` (which must not exist) and return it. The copy has no
    server yet; the first ``bd`` call (or :meth:`ServerStore.start`) starts its own. On the
    container backend the copy is a fresh database in this worker's container, already served."""
    if backend() == CONTAINER:
        return _containers().acquire(template, target)
    shutil.copytree(template, target, symlinks=True)
    return target


def clone_beads(template: Path, destination: Path) -> None:
    """Copy a template's ``.beads`` (``template``) to ``destination`` for a store whose
    directory is ``destination.parent`` (the server-mode hive path, :func:`harness.hive.
    make_hive`, which then :meth:`Stores.adopt` s it). The metadata project id is the
    database's identity and moves with the copy. On the container backend the copy is
    provisioned as :func:`acquire` does."""
    if backend() == CONTAINER:
        _containers().clone_beads(template, destination)
        return
    shutil.copytree(template, destination, symlinks=True)


class ServerStore:
    """One server-mode store at ``path`` (a copy of a template, or a fresh ``bd init --server``)
    that this test owns: :meth:`close` stops its service and its server by pid."""

    def __init__(self, path: Path) -> None:
        #: The directory ``bd -C`` takes (the repository root holding ``.beads``).
        self.path = Path(path)
        self._serve: Any = None

    def start(self) -> int:
        """Start the store's own server (bd's auto-start, on a free port) and return its port.
        A container store is served already; one the backend never provisioned fails closed
        (bd refuses ``bd dolt start`` for an external server, and no host server is started)."""
        if backend() == CONTAINER:
            raise AssertionError(f"no container database serves {self.path} (not provisioned)")
        bd(self.path, "dolt", "start")
        port = server_port(self.path)
        if port is None:
            raise AssertionError(f"bd recorded no server port for {self.path}")
        return port

    @property
    def port(self) -> int:
        return server_port(self.path) or self.start()

    def pin_ambient_port(self, monkeypatch) -> int:
        """Point the test's ambient ``BEADS_DOLT_SERVER_PORT`` at this store's own server.

        Product code spawns ``bd`` with the test's environment, whose sandbox port
        (``_sandbox_shared_server``) would make bd refuse a server-mode store whose own server
        runs elsewhere ("configured at port N … is unreachable"). Pinning it to the store's port
        keeps every such call on this store's server, and a stray shared-server call on a local,
        disposable server, never the host's. A container store also turns bd's auto-start off
        for the test, so a product call that misses the container fails closed."""
        port = self.port
        monkeypatch.setenv("BEADS_DOLT_SERVER_PORT", str(port))
        if _held_by_container(self.path):
            monkeypatch.setenv("BEADS_DOLT_AUTO_START", "0")
        return port

    @property
    def serving(self) -> bool:
        """Whether this store's ``bd serve`` has been started (and not yet closed)."""
        return self._serve is not None

    def serve(self, *, spec: Any = None) -> Any:
        """This store's :class:`~harness.bd_serve.BdServe`, started on first use. ``spec`` binds it
        where the product resolves a REGISTERED hive's service
        (:func:`beadhive.host_beads.service_spec`); without one it lives in the store's sandbox
        under its own ``test-store:`` workspace."""
        if self._serve is None:
            from harness.bd_serve import BdServe

            # ``bd serve`` starts the store's own server itself when it is not running yet (and
            # records it under the store, where :func:`stop_server` finds it): no extra ``bd``
            self._serve = BdServe(
                self.path, self.path.parent / f"{self.path.name}-serve", spec=spec
            )
        return self._serve

    def session_factory(self, capabilities: frozenset[str] | None = None) -> Callable[..., Any]:
        """A product session seam (``(main, entry) -> unopened BeadsSession``) answered by this
        store's own service: what ``dispatch_state.session_factory`` and its siblings call.

        ``capabilities`` are what opening the session verifies (default: the base set the test
        service is started with); the product's routing table still checks every operation's
        capability against the service's own context before it sends anything."""
        from harness.bd_serve import CAPABILITIES

        required = CAPABILITIES if capabilities is None else capabilities

        def factory(*_args: Any, **_kwargs: Any) -> Any:
            return self.serve().new_session(required)

        return factory

    def close(self) -> None:
        """Stop the service (it holds connections to the server), then the server. Idempotent."""
        serve, self._serve = self._serve, None
        try:
            if serve is not None:
                serve.close()
        finally:
            stop_server(self.path)


class Stores:
    """Every :class:`ServerStore` one test acquires; the ``server_stores`` fixtures close them."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._held: list[ServerStore] = []

    def copy(self, template: Path, name: str = "store") -> ServerStore:
        """A fresh copy of ``template`` at ``<root>/<name>``, owned by this test."""
        return self.adopt(acquire(template, self._root / name))

    def copy_to(self, template: Path, target: Path) -> ServerStore:
        """A fresh copy of ``template`` at ``target`` (anywhere the test owns), owned by this
        test. ``target``'s parent must exist and ``target`` itself must not."""
        return self.adopt(acquire(template, target))

    def adopt(self, path: Path) -> ServerStore:
        """Own the server-mode store already at ``path`` (stopped at close)."""
        store = ServerStore(path)
        self._held.append(store)
        return store

    def close(self) -> None:
        """Close every store, newest first; one that fails to stop never leaves the rest running
        (the first failure is raised after all of them were tried)."""
        held, self._held = self._held, []
        failure: BaseException | None = None
        for store in reversed(held):
            try:
                store.close()
            except Exception as exc:  # noqa: BLE001 - re-raised below, after the others stop
                failure = failure or exc
        if failure is not None:
            raise failure


@contextlib.contextmanager
def stores(root: Path) -> Iterator[Stores]:
    """A test's :class:`Stores` under ``root``: every store acquired through it is stopped (its
    service, then its server, by pid) on exit, pass or fail. A consuming module wraps it in its
    own function-scoped fixture."""
    held = Stores(root)
    try:
        yield held
    finally:
        held.close()
