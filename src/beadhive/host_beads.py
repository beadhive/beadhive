"""The host runtime's owner of one supervised loopback ``bd serve`` per server-mode hive.

``docs/spikes/bh-ie41e.5-bd-serve-adoption-decision.md`` makes the Beadhive host runtime the
product-level owner of the Beads API service: one process bound to exactly one workspace,
loopback only, never started per request or per agent. This module binds the package-level
contract in :mod:`beadhive_beads_client.service` to Beadhive's hive identity and runtime
directory, and exposes three ways to own a service without choosing a Factory owner:

* ``bh host beads start|stop|status`` — a detached service for local/dev use;
* ``bh host beads run`` — a foreground supervisor (a terminal, or any service manager that runs
  it as its main process) with bounded-backoff restart and graceful ``SIGTERM``;
* ``bh host beads enable|disable`` — durable intent that the host daemon, while running,
  supervises the hive's service as a child (:class:`DaemonBeadsSupervision`).

Every owner publishes the same token-free endpoint record under
``$BH_HOME/run/beads-serve/<hive-slug>/endpoint.json``. Consumers never spawn ``bd serve``:
they call :func:`resolve_endpoint` (or :func:`resolve_session`), which fails closed with
``start it with `bh host beads start --hive <hive>``` when the service is absent, stale, or bound
to another workspace.

The client package is resolved lazily by name (``scripts/check_package_imports.py``), so plain
``bh`` commands never import it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib
import json
import logging
import os
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import registry, store_locator
from .config_consumer_ports import daemon_settings as config

INTENT_FILE = "supervise.json"
SUPERVISION_FILE = "supervision.json"
_RUNTIME = Path("run") / "beads-serve"


class HiveNotServable(RuntimeError):
    """The hive cannot be served over the Beads API (embedded Dolt, no ``bd``, not a hive)."""


def service_module() -> Any:
    """``beadhive_beads_client.service``, imported on first use only.

    httpx logs every request at INFO; on this path those lines are per-probe transport noise
    (and would interleave with ``--json`` output), so they are raised to WARNING.
    """
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return importlib.import_module("beadhive_beads_client.service")


def runtime_root(home: Path | None = None) -> Path:
    """Where every per-hive service directory lives: ``$BH_HOME/run/beads-serve``."""
    return (home if home is not None else config.home()) / _RUNTIME


def start_command(hive: str) -> str:
    return f"{config.BINARY_ALIAS} host beads start --hive {hive}"


def stop_command(hive: str) -> str:
    return f"{config.BINARY_ALIAS} host beads stop --hive {hive}"


def status_command(hive: str) -> str:
    return f"{config.BINARY_ALIAS} host beads status --hive {hive}"


_LADDER_CAUSE = {
    "stale": "the endpoint record is stale (its process is gone, or the record is unreadable)",
    "mismatch": "the running service is bound to a different workspace than this hive",
    "unready": "the service is alive but not answering its readiness probe",
}


def remediation_ladder(hive: str, state: str = "", detail: str = "") -> list[str]:
    """The ``status -> stop -> start`` recovery ladder for a refused or failed start.

    ``state`` is the failed check (``stale`` / ``mismatch`` / ``unready``; blank when unknown) and
    ``detail`` the refusal text, so the operator is told which check failed, not only to retry.
    """
    cause = _LADDER_CAUSE.get(state, "the service could not be verified for this hive")
    lines = [f"  cause: {cause}" + (f" ({detail})" if detail else "")]
    lines += [
        f"  1. inspect:  {status_command(hive)}",
        f"  2. release:  {stop_command(hive)}"
        "   (removes the stale record / ends the mismatched or unready service;"
        " if the host daemon owns it, `bh host beads disable` first)",
        f"  3. restart:  {start_command(hive)}",
        "  see docs/BEADS-SERVICE.md, section Recovery when start is refused",
    ]
    return lines


def service_spec(main: Path, hive: str, *, root: Path | None = None) -> Any:
    """The :class:`ServiceSpec` for hive ``hive`` whose main clone is ``main``.

    Refuses embedded-Dolt hives: Beads 1.3 serves its HTTP API only from a Dolt SQL server, and
    this path deliberately does not support embedded Dolt.
    """
    main = Path(main)
    if store_locator.dolt_mode(main) is None:
        raise HiveNotServable(f"{main} has no recorded Beads store mode")
    if store_locator.is_embedded_mode(main):
        raise HiveNotServable(
            f"{hive} uses embedded Dolt; the Beads API service needs a Dolt SQL server — "
            f"migrate the hive to server mode first"
        )
    executable = shutil.which("bd")
    if executable is None:
        raise HiveNotServable("bd is not on PATH")
    service = service_module()
    return service.ServiceSpec(
        workspace=hive,
        repo_root=main,
        project_id=store_locator.project_id(main),
        database=store_locator.server_database(main),
        bd_executable=Path(executable).resolve(),
        paths=service.ServicePaths((root or runtime_root()) / registry.sanitize(hive)),
        start_command=start_command(hive),
    )


def locate(cfg: dict, hive: str = "") -> tuple[Path, str]:
    """``(main clone, hive key)`` for ``--hive`` (default: the hive owning cwd)."""
    main = registry.hive_dir_for(cfg, hive)
    entry = registry.entry_for_dir(cfg, main)
    if not entry:
        raise HiveNotServable(f"{main} belongs to no managed hive; pass --hive")
    return Path(main), registry.hive_key(entry)


def spec_for_hive(cfg: dict, hive: str = "") -> Any:
    main, key = locate(cfg, hive)
    return service_spec(main, key)


def spec_for_dir(main: Path, *, cfg: dict | None = None, entry: dict | None = None) -> Any:
    """The spec for the hive whose main clone (or managed worktree) is ``main``.

    Pass the hive's registry ``entry`` when the caller already holds it (``worktree.locate``
    returns one): that skips the cwd/workspace identity lookup, the slow part of resolution.
    """
    if not entry:
        entry = registry.entry_for_dir(cfg if cfg is not None else config.load(), Path(main))
    if not entry:
        raise HiveNotServable(f"{main} belongs to no managed hive")
    return service_spec(registry.hive_dir(entry), registry.hive_key(entry))


# ---- consumer API ----------------------------------------------------------------------------


def resolve_endpoint(
    main: Path,
    required_capabilities: frozenset[str] | None = None,
    *,
    cfg: dict | None = None,
    entry: dict | None = None,
) -> Any:
    """A context-verified loopback ``RemoteEndpoint`` for the hive at ``main``.

    Raises ``beadhive_beads_client.service.ServiceUnavailable`` (a ``RuntimeError`` whose
    message ends ``start it with `bh host beads start --hive <hive>```) when the service is
    absent, stale, unready, or bound to another workspace; :class:`HiveNotServable` for an
    embedded-Dolt hive. Never spawns ``bd serve``.
    """
    return service_module().resolve(spec_for_dir(main, cfg=cfg, entry=entry), required_capabilities)


@dataclass
class _Shared:
    """The open sessions of one command, owned by the thread that entered its scope."""

    thread: int
    by_identity: dict[tuple[object, ...], Any]
    opened: list[Any]


_SHARED: contextvars.ContextVar[_Shared | None] = contextvars.ContextVar(
    "bh_beads_sessions", default=None
)


def _shared() -> _Shared | None:
    scope = _SHARED.get()
    if scope is None or scope.thread != threading.get_ident():
        return None
    return scope


@contextlib.contextmanager
def command_sessions() -> Iterator[None]:
    """For the length of one command, open one Beads session per store and hand it to every
    caller of :func:`resolve_session`, then close them all.

    Only a connection is shared: every read is still sent. Outside this block, and on any other
    thread, each caller gets its own session, so a long-running process holds none."""
    if _shared() is not None:
        yield
        return
    scope = _Shared(threading.get_ident(), {}, [])
    token = _SHARED.set(scope)
    try:
        yield
    finally:
        _SHARED.reset(token)
        for session in scope.opened:
            with contextlib.suppress(Exception):
                session.close()


def forget_session(session: Any) -> None:
    """Stop handing ``session`` out, so the next caller negotiates afresh. It stays open for
    whoever already holds it, until the command ends."""
    scope = _shared()
    if scope is None:
        return
    for identity, held in list(scope.by_identity.items()):
        if held is session:
            del scope.by_identity[identity]


def resolve_session(
    main: Path,
    required_capabilities: frozenset[str] | None = None,
    *,
    cfg: dict | None = None,
    entry: dict | None = None,
) -> Any:
    """A ``BeadsSession`` for the hive at ``main``, expecting this hive's context.

    The record, serving process and identity are checked on every call. Opening the session
    verifies the rest, including ``required_capabilities``, with one negotiation. Inside
    :func:`command_sessions` an already open session for the same store, process and token is
    returned instead; otherwise the session is unopened and the caller's to close.
    """
    spec = spec_for_dir(main, cfg=cfg, entry=entry)
    service = service_module()
    session = service.connect(spec, required_capabilities)
    scope = _shared()
    if scope is None:
        return session
    held = scope.by_identity.get(session.identity)
    if held is not None and held.context is not None:
        missing = session.expected.required_capabilities.difference(held.context.capabilities)
        if missing:
            raise service.ServiceUnavailable(
                f"no verified bd serve for {spec.workspace} (mismatch: Beads capability "
                f"missing: {', '.join(sorted(missing))})",
                state="mismatch",
                start_command=spec.start_command,
            )
        return held

    def share(opened: Any) -> None:
        scope.by_identity[opened.identity] = opened
        scope.opened.append(opened)

    session.keep_open = True
    session.on_open = share
    return session


# ---- host-daemon ownership intent ------------------------------------------------------------


def enable(spec: Any) -> Path:
    """Record durable intent that the host daemon supervises ``spec``'s service."""
    directory: Path = spec.paths.directory
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    intent = directory / INTENT_FILE
    temporary = directory / f".{INTENT_FILE}.{os.getpid()}"
    temporary.write_text(
        json.dumps({"hive": spec.workspace, "main": str(spec.repo_root)}, sort_keys=True) + "\n"
    )
    os.replace(temporary, intent)
    return intent


def disable(spec: Any) -> bool:
    intent: Path = spec.paths.directory / INTENT_FILE
    existed = intent.exists()
    intent.unlink(missing_ok=True)
    return existed


def is_enabled(spec: Any) -> bool:
    return (spec.paths.directory / INTENT_FILE).is_file()


def supervision_status(spec: Any) -> dict[str, Any] | None:
    """Token-free diagnostic state published by the daemon that owns this intent."""
    if not is_enabled(spec):
        return None
    try:
        value = json.loads((spec.paths.directory / SUPERVISION_FILE).read_text())
    except (OSError, ValueError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("hive") != spec.workspace
        or not isinstance(value.get("state"), str)
        or not isinstance(value.get("detail"), str)
        or not isinstance(value.get("failures"), int)
    ):
        return None
    return value


@dataclass(frozen=True)
class Intent:
    hive: str
    main: Path


def iter_intents(root: Path) -> Iterator[Intent]:
    """Every readable ``supervise.json`` intent under ``root`` (malformed ones are skipped)."""
    if not root.is_dir():
        return
    for intent in sorted(root.glob(f"*/{INTENT_FILE}")):
        try:
            value = json.loads(intent.read_text())
            yield Intent(str(value["hive"]), Path(value["main"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue


def iter_published(root: Path) -> Iterator[str]:
    """Hive keys with an endpoint record or a supervision intent under ``root``."""
    if not root.is_dir():
        return
    for directory in sorted(path for path in root.iterdir() if path.is_dir()):
        for name, key in (("endpoint.json", "workspace"), (INTENT_FILE, "hive")):
            try:
                hive = json.loads((directory / name).read_text())[key]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if isinstance(hive, str) and hive:
                yield hive
                break


class DaemonBeadsSupervision:
    """Host-daemon child ownership: one :class:`ServiceSupervisor` per enabled hive.

    :meth:`reconcile` is one synchronous pass (run off the event loop): it starts supervisors
    for new intents, ticks each one (bounded-backoff restart), and shuts down supervisors whose
    intent was disabled. A lock serializes passes with :meth:`shutdown`, so the daemon's drain
    never races an in-flight start.
    """

    def __init__(
        self,
        root: Path,
        *,
        interval: float = 2.0,
        spec_factory: Callable[[Path, str], Any] | None = None,
        supervisor_factory: Callable[[Any], Any] | None = None,
    ) -> None:
        self.root = root
        self.interval = interval
        self._spec_factory = spec_factory or (
            lambda main, hive: service_spec(main, hive, root=root)
        )
        self._supervisor_factory = supervisor_factory or (
            lambda spec: service_module().ServiceSupervisor(spec, kind="host-daemon")
        )
        self.supervisors: dict[str, Any] = {}
        self.errors: dict[str, str] = {}
        self._lock = threading.Lock()
        self._closed = False

    def _publish(self, hive: str, state: str, detail: str, failures: int = 0) -> None:
        directory = self.root / registry.sanitize(hive)
        payload = {"hive": hive, "state": state, "detail": detail, "failures": failures}
        temporary = directory / f".{SUPERVISION_FILE}.{os.getpid()}"
        try:
            temporary.write_text(json.dumps(payload, sort_keys=True) + "\n")
            temporary.chmod(0o600)
            os.replace(temporary, directory / SUPERVISION_FILE)
        except OSError as exc:
            # Diagnostics must never stop supervision of this or another hive. The daemon
            # log remains available when the runtime directory itself cannot be written.
            logging.getLogger(__name__).warning(
                "Cannot publish Beads supervision state for %s at %s: %s",
                hive,
                directory,
                exc,
            )
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def reconcile(self) -> None:
        with self._lock:
            if self._closed:
                return
            wanted = {intent.hive: intent for intent in iter_intents(self.root)}
            for hive in [hive for hive in self.supervisors if hive not in wanted]:
                try:
                    self.supervisors.pop(hive).shutdown()
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Cannot stop disabled Beads supervisor for %s", hive
                    )
                try:
                    (self.root / registry.sanitize(hive) / SUPERVISION_FILE).unlink(missing_ok=True)
                except OSError as exc:
                    logging.getLogger(__name__).warning(
                        "Cannot remove disabled Beads supervision state for %s: %s", hive, exc
                    )
                self.errors.pop(hive, None)
            for hive, intent in wanted.items():
                supervisor = self.supervisors.get(hive)
                if supervisor is None:
                    try:
                        spec = self._spec_factory(intent.main, hive)
                        supervisor = self._supervisor_factory(spec)
                    except (HiveNotServable, OSError) as exc:
                        self.errors[hive] = str(exc)
                        self._publish(hive, "failed", str(exc))
                        continue
                    self.errors.pop(hive, None)
                    self.supervisors[hive] = supervisor
                try:
                    snapshot = supervisor.tick()
                except (OSError, ValueError) as exc:
                    self.errors[hive] = str(exc)
                    self._publish(hive, "failed", str(exc))
                    continue
                if snapshot is not None:
                    self.errors.pop(hive, None)
                    self._publish(hive, snapshot.state, snapshot.detail, snapshot.failures)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            supervisors, self.supervisors = self.supervisors, {}
        for hive, supervisor in supervisors.items():
            try:
                supervisor.shutdown()
            except Exception as exc:
                self.errors[hive] = str(exc)
                logging.getLogger(__name__).exception("Cannot stop Beads supervisor for %s", hive)
                self._publish(hive, "failed", f"host daemon shutdown failed: {exc}")
                continue
            self._publish(hive, "stopped", "host daemon stopped")

    async def run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.reconcile)
            except OSError:
                logging.getLogger(__name__).exception("Cannot reconcile Beads supervision intents")
            await asyncio.sleep(self.interval)

    def component(self) -> Any:
        from .kernel.lifecycle import HostDaemonLifespanComponent, HostDaemonShutdownPhase

        @asynccontextmanager
        async def lifespan(_app: Any):
            task = asyncio.create_task(self.run(), name="beads-service-supervision")
            try:
                yield
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                await asyncio.to_thread(self.shutdown)

        return HostDaemonLifespanComponent(
            name="beads-service-supervision",
            lifespan=lifespan,
            shutdown_phase=HostDaemonShutdownPhase.CANCEL_PROCESSES,
        )


__all__ = [
    "INTENT_FILE",
    "DaemonBeadsSupervision",
    "HiveNotServable",
    "Intent",
    "disable",
    "enable",
    "is_enabled",
    "iter_intents",
    "iter_published",
    "locate",
    "resolve_endpoint",
    "resolve_session",
    "runtime_root",
    "service_module",
    "service_spec",
    "spec_for_dir",
    "spec_for_hive",
    "start_command",
    "supervision_status",
]
