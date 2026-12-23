"""A disposable ``bd serve`` for a server-mode test store, so the store's API-ready bead CRUD takes
the Beads API route instead of a ``bd`` subprocess per call (bh-1q9kbi).

Spike bh-pngkmf (Evidence 5) measured the integration lane's server-mode test stores sending
1,452 API-ready CRUD calls (363.8 s) through subprocesses; almost all of them come from the
runtime conformance kit's real-``bd`` hive (:class:`~beadhive.runtime.conformance.BdHive`).
Over the API one of those calls costs a few milliseconds instead of ~0.25 s.

:class:`BdServe` owns ONE service for ONE store:

* it is started through the Beads client's own owner (``beadhive_beads_client.service.start``) on
  a free loopback port, with its endpoint record and token file in a directory UNDER THE TEST'S
  OWN SANDBOX (never ``$BH_HOME/run/beads-serve``), and stopped by the pid that record holds;
* it is bound to the store by identity: the session refuses a service whose project, database or
  repository root is not this store's, so it can never be the host's service, another hive's, or
  the shared Dolt server's;
* on Linux it runs under the :mod:`harness.bd_contain` supervisor, so a test process that dies
  without its teardown (``SIGKILL``) still takes ``bd serve`` and its proxy with it (bh-pi6b33);
* ``bd serve`` starts WITHOUT the caller's shared-server controls (the conformance kit's
  :func:`~beadhive.runtime.conformance.bdhive.scrubbed_env` keys), exactly as the store's own
  ``bd`` calls do, so it talks to the store's own ``dolt sql-server``.

:class:`ApiBdHive` is the conformance kit's real-``bd`` hive with such a service: the bead CRUD it
does itself (create, claim, show, label, status, metadata) goes over the session; the gate and
everything a runtime under test does through ``bd`` stay ``bd`` (Beads 1.3.4 has no gate route),
and the hive's ``snapshot`` still sees those ``bd`` writes because both reach the one server.
"""

from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from beadhive import store_locator
from beadhive.runtime.conformance.bdhive import ACTOR, BdHive, scrubbed_env
from beadhive.runtime.conformance.hive import OUTCOME_PREFIX
from harness import bd_contain
from harness.bd_binary import bd_executable

#: The operations :class:`ApiBdHive` sends over its session; the service must offer all of them.
CAPABILITIES = frozenset({"issues.get", "issues.create", "issues.claim", "issues.update"})
#: What the service's refusal text tells a reader to do: this fixture, not ``bh host beads``.
START_COMMAND = "the test fixture harness.bd_serve.BdServe"


@contextlib.contextmanager
def _without_shared_server_env() -> Iterator[None]:
    """``bd serve`` inherits this process's environment; drop the shared-server controls for the
    spawn, as the store's own ``bd`` calls do, and put them back after."""
    saved = {key: os.environ.pop(key) for key in os.environ.keys() - scrubbed_env().keys()}
    try:
        yield
    finally:
        os.environ.update(saved)


#: How long :func:`reap_proxy` lets the proxy exit on ``SIGTERM`` before ``SIGKILL``: polls x step.
PROXY_POLLS, PROXY_POLL_SECONDS = 50, 0.1


def _command_line(pid: int) -> str | None:
    """``pid``'s command line, its arguments joined by single spaces: ``/proc`` on Linux, else
    ``ps -ww -o command= -p`` (macOS); ``None`` when it cannot be read (gone, or no ``ps``)."""
    with contextlib.suppress(OSError):
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        return " ".join(arg.decode(errors="replace") for arg in argv)
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        shown = subprocess.run(
            ["ps", "-ww", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=True,
        )
        return shown.stdout.strip() or None
    return None


def names_proxy_for(command: str, root: Path) -> bool:
    """Whether ``command`` is a ``bd db-proxy-child`` for exactly ``root``: the ``--root`` value
    must be that path as a whole argument, so a sibling store whose path merely starts with it
    (``store`` vs ``store2``) never matches."""
    padded = f" {command} "
    return " db-proxy-child " in padded and (
        f" --root {root} " in padded or f" --root={root} " in padded
    )


def reap_proxy(store: Path) -> None:
    """Stop the detached ``bd db-proxy-child`` that ``bd serve`` fork+execs for this store's
    ``.beads/dolt`` (Beads 1.3.4: its parent is the service, but it outlives the service's exit,
    and ``BdHive.close`` stops only the store's sql-server). Only that store's pidfile is read, and
    the pid is signalled only while its command line (``/proc``, or ``ps`` on macOS) is still a
    proxy for this store's root, so a recycled pid is never hit. ``SIGTERM``, then ``SIGKILL`` if
    it has not exited within ``PROXY_POLLS x PROXY_POLL_SECONDS``.

    On Linux the :mod:`harness.bd_contain` supervisor has already stopped the proxy by the time
    :meth:`BdServe.close` calls this, so it finds the pid gone; it still covers macOS and a
    supervisor that had to be killed."""
    from beadhive_beads_client.service import process_alive

    root = store / ".beads" / "dolt"
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        pid = int(json.loads((root / "proxy.pid").read_text())["pid"])
        command = _command_line(pid)
        if command is None or not names_proxy_for(command, root):
            return
        os.kill(pid, signal.SIGTERM)
        for _ in range(PROXY_POLLS):
            if not process_alive(pid):
                return
            time.sleep(PROXY_POLL_SECONDS)
        command = _command_line(pid)  # re-checked: it may have exited and its pid been reused
        if command is not None and names_proxy_for(command, root):
            os.kill(pid, signal.SIGKILL)


class BdServe:
    """One disposable ``bd serve`` for the server-mode store at ``store``, its endpoint record and
    token under ``runtime`` (a directory inside the test sandbox). ``session`` is open and
    context-verified once this returns; :meth:`close` stops the service by its recorded pid.

    On Linux the recorded pid (:attr:`pid`) is the :mod:`harness.bd_contain` supervisor whose one
    child is ``bd serve``: it stops ``bd serve`` and the ``bd db-proxy-child`` it leaves when it
    is signalled (``close``) and when the test process that started it dies without a teardown
    (``SIGKILL``). Elsewhere it is ``bd serve`` itself."""

    def __init__(
        self,
        store: Path,
        runtime: Path,
        capabilities: frozenset[str] = CAPABILITIES,
        *,
        spec: Any = None,
    ):
        """``spec`` (a ``ServiceSpec``) replaces the test-store spec built here: a registered
        test hive passes the one the product resolves (``beadhive.host_beads.service_spec``,
        under the test's sandboxed ``$BH_HOME``), so the product's own resolution finds this
        service (bh-9u3pu8). ``runtime`` is then unused."""
        from beadhive_beads_client import service as beads_service

        self.store = Path(store).resolve()
        if store_locator.dolt_mode(self.store) != "server":
            raise ValueError(f"{self.store} is not a server-mode store; bd serve cannot serve it")
        executable = bd_executable()  # BH_TEST_BD (the test lane), else bd on PATH
        if executable is None:
            raise FileNotFoundError("bd is not on PATH")
        self._service = beads_service
        spec = spec or beads_service.ServiceSpec(
            workspace=f"test-store:{self.store}",
            repo_root=self.store,
            project_id=store_locator.project_id(self.store),
            database=store_locator.server_database(self.store),
            bd_executable=Path(executable).resolve(),
            paths=beads_service.ServicePaths(Path(runtime)),
            start_command=START_COMMAND,
        )
        # Started through the containment shim (Linux), so a SIGKILLed test process takes the
        # service and its proxy with it (bh-pi6b33); the shim lives beside the endpoint record.
        self.spec = dataclasses.replace(
            spec, bd_executable=bd_contain.wrap(spec.bd_executable, spec.paths.directory)
        )
        self.session: Any = None
        with _without_shared_server_env():
            started = beads_service.start(self.spec)
        self.pid: int = started.record.pid
        self.url: str = started.record.url
        # This process spawned the service, so it must reap it: a reaper thread waits on it from
        # now on, so the moment ``stop`` signals it, it is gone, never a zombie. (``stop`` waits
        # until the pid is gone; it reads a zombie as gone only where ``/proc`` shows its state,
        # so on macOS an unreaped service would cost it the whole stop budget plus ``SIGKILL``.)
        self._process = started.process
        if self._process is not None:
            threading.Thread(
                target=self._process.wait, name=f"bd-serve-reaper-{self.pid}", daemon=True
            ).start()
        try:
            self.session = self.new_session(capabilities).open()
        except BaseException:
            self.close()
            raise

    def new_session(self, capabilities: frozenset[str]) -> Any:
        """An UNOPENED session over this service expecting ``capabilities``: what a product
        session seam returns (opening it re-verifies project, database and capabilities)."""
        from beadhive_beads_client import BeadsSession, ExpectedContext

        endpoint = self._service.resolve(self.spec, capabilities)
        expected = ExpectedContext(
            self.spec.project_id, self.spec.database, capabilities, self.spec.repo_root
        )
        return BeadsSession(endpoint, expected)

    def close(self) -> None:
        """Close the session, stop the service by its recorded pid and collect its exit, stop its
        proxy. Idempotent."""
        session, self.session = self.session, None
        if session is not None:
            session.close()
        with contextlib.suppress(OSError, self._service.ServiceError):
            self._service.stop(self.spec)
        process, self._process = self._process, None
        if process is not None:  # collect its exit status; kill it if ``stop`` could not end it
            try:
                process.wait(timeout=self.spec.stop_seconds)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        reap_proxy(self.store)


class ApiBdHive(BdHive):
    """The conformance kit's real-``bd`` hive whose own bead CRUD takes the Beads API route.

    Same store, same answers: ``create_bead`` leaves the bead labelled, annotated and claimed by
    the kit's actor exactly as ``bd q`` + ``bd update --claim --add-label`` + ``bd update
    --set-metadata`` do, and every read is ``bd show``'s object. The gate stays ``bd``.
    """

    def __init__(self, root: str | os.PathLike[str]):
        super().__init__(root)
        self.serve: BdServe | None = None
        try:
            self.serve = BdServe(self.store, self.root / "beads-serve")
        except BaseException:
            self.close()
            raise

    def _init_store(self) -> None:
        """The kit's own ``bd init --server`` on host servers; a database in this worker's Dolt
        container on the container backend (:mod:`harness.conformance_store`, bh-nivsty)."""
        from harness import conformance_store

        if conformance_store.on_container():
            conformance_store.init_store(self.store)
        else:
            super()._init_store()

    @property
    def session(self) -> Any:
        if self.serve is None or self.serve.session is None:
            raise RuntimeError("the hive's bd serve is closed")
        return self.serve.session

    def _update(self, bead_id: str, **patch: Any) -> None:
        from bd_api_v0_client.models import IssuePatchBody, UpdateIssueRequest

        self.session.update_issue(
            bead_id, UpdateIssueRequest(actor=ACTOR, patch=IssuePatchBody(**patch))
        )

    @staticmethod
    def _merge(values: dict[str, Any]) -> Any:
        """``bd update --metadata <json>``: merged into the bead's document, never replacing it."""
        from bd_api_v0_client.models import ApplyMetadataPatch

        return ApplyMetadataPatch(merge=values)

    def _show(self, bead_id: str) -> dict:
        from beadhive.beads_routing import spelled_as_bd  # ``Z`` timestamps, as ``bd`` prints

        return spelled_as_bd(self.session.get_issue(bead_id).to_dict())

    def create_bead(self) -> str:
        from bd_api_v0_client.models import ClaimRequest, CreateIssueRequest

        created = self.session.create_issue(
            CreateIssueRequest(
                actor=ACTOR,
                title="conformance bead",
                issue_type="task",  # ``bd q``'s defaults; the service requires them spelled
                priority=2,
                labels=["conformance"],
                metadata={"note": "pre-existing metadata"},
            )
        )
        bead_id = str(created.id)
        self.session.claim_issue(bead_id, ClaimRequest(actor=ACTOR))
        gate = json.loads(
            self.bd("gate", "create", "--blocks", bead_id, "--type", "human", "--json")
        )
        self._gates[bead_id] = gate["id"]
        return bead_id

    def record_outcome(self, bead_id: str, session_id: str, seat_stdout: str) -> bool:
        from beadhive import outcome

        key = OUTCOME_PREFIX + session_id
        if key in (self._show(bead_id).get("metadata") or {}):
            return False
        document = outcome.record_document(seat_stdout, session_id, exit_code=None)
        self._update(bead_id, metadata=self._merge({key: document}))
        return True

    def add_label(self, bead_id: str, label: str) -> None:
        self._update(bead_id, add_labels=[label])

    def set_status(self, bead_id: str, status: str) -> None:
        self._update(bead_id, status=status)

    def set_metadata(self, bead_id: str, key: str, value: object) -> None:
        self._update(bead_id, metadata=self._merge({key: value}))

    def close(self) -> None:
        """Stop the service first (it holds connections to the store's server), then the store
        (its own server on host servers; its container database on the container backend)."""
        from harness import conformance_store

        serve, self.serve = self.serve, None
        if serve is not None:
            serve.close()
        super().close()
        conformance_store.release(self.store)
