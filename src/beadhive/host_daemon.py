"""The single-process Beadhive host daemon core.

The daemon is deliberately an additive runtime.  Importing this module does not start it,
ordinary ``bh`` commands never connect to it, and :mod:`beadhive.mcp` keeps owning the stdio
entrypoint.  Network surfaces join the daemon through :func:`build_application`; they do not
create another listener or lifespan.

Lifecycle ordering is explicit.  Startup callbacks run in ``StartupPhase`` order, followed by
component lifespan entry, before readiness is published.  Shutdown first makes readiness and
``accepting`` false, then runs callbacks and component exits in ``ShutdownPhase`` order.  Within
one phase callbacks retain registration order and components exit in reverse startup order.  A
single finite deadline covers the whole drain.
"""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import hmac
import inspect
import ipaddress
import json
import os
import platform
import secrets
import ssl
import subprocess
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import IntEnum
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from . import daemon_local_state as _daemon_local_state
from . import host as host_identity
from .config_consumer_ports import daemon_settings as config
from .daemon_contract import CONTRACT_VERSION, WIRE_SCHEMA_VERSION, HealthResponse
from .kernel.daemon.contracts.identity import DaemonKey as _DaemonKey
from .kernel.daemon.contracts.identity import DaemonPaths
from .kernel.lifecycle import (
    HostDaemonLifespanComponent as LifespanComponent,
)
from .kernel.lifecycle import (
    HostDaemonShutdownPhase as ShutdownPhase,
)
from .kernel.lifecycle import (
    HostDaemonStartupPhase as StartupPhase,
)

if TYPE_CHECKING:
    from .daemon_config import HostDaemonConfig
    from .daemon_network import NetworkAdmissionPolicy

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8737
DEFAULT_SHUTDOWN_BUDGET = 30.0
_CONTROL_KEY_BYTES = 32


def _secure_ssl_context(
    _uvicorn_config: Any,
    default_factory: Callable[[], ssl.SSLContext],
    *,
    minimum_version: str,
) -> ssl.SSLContext:
    """Harden Uvicorn's certificate-loaded context with the configured protocol floor."""

    context = default_factory()
    context.minimum_version = {
        "TLSv1.2": ssl.TLSVersion.TLSv1_2,
        "TLSv1.3": ssl.TLSVersion.TLSv1_3,
    }[minimum_version]
    context.options |= ssl.OP_NO_COMPRESSION
    return context


class DaemonError(RuntimeError):
    """Base class for operator-facing daemon startup failures."""


class AlreadyRunningError(DaemonError):
    """The singleton lock is owned by another process."""


class ListenerConfigurationError(DaemonError):
    """The phase-one listener configuration is unsafe or invalid."""


AsyncCallback = Callable[[], Awaitable[None]]
LifespanFactory = Callable[[Starlette], AbstractAsyncContextManager[Any]]


@dataclass(frozen=True)
class CallbackResult:
    name: str
    phase: str
    status: str
    duration_seconds: float
    error: str = ""


@dataclass(frozen=True)
class _RegisteredCallback:
    phase: IntEnum
    order: int
    name: str
    callback: AsyncCallback


class DaemonRuntime:
    """Readiness, admission, and ordered lifecycle state shared by every route."""

    def __init__(self, *, shutdown_budget: float = DEFAULT_SHUTDOWN_BUDGET) -> None:
        if not 0 < shutdown_budget < float("inf"):
            raise ValueError("shutdown budget must be finite and greater than zero")
        self.shutdown_budget = float(shutdown_budget)
        self.ready = False
        self.accepting = False
        self.shutdown_started = False
        self.shutdown_results: tuple[CallbackResult, ...] = ()
        #: Why a daemon that is up refuses work although it is not draining (the
        #: ``load-inconclusive`` hold); ``None`` otherwise.
        self.not_ready_reason: str | None = None
        #: The host runtime's alerts (:class:`~beadhive.host_runtime_alerts.RuntimeAlerts`),
        #: shown in ``/health``; ``None`` when this daemon keeps none.
        self.alerts: Any = None
        self._ready_listeners: list[Callable[[], None]] = []
        self._startup: list[_RegisteredCallback] = []
        self._drain: list[_RegisteredCallback] = []
        self._order = 0

    def _next_order(self) -> int:
        self._order += 1
        return self._order

    @staticmethod
    def _require_async(callback: AsyncCallback) -> None:
        if not inspect.iscoroutinefunction(callback):
            raise TypeError("daemon lifecycle callbacks must be async functions")

    def register_startup(self, phase: StartupPhase, name: str, callback: AsyncCallback) -> None:
        """Register an async startup callback; equal-phase callbacks keep registration order."""
        self._require_async(callback)
        self._startup.append(_RegisteredCallback(phase, self._next_order(), name, callback))

    def register_drain(self, phase: ShutdownPhase, name: str, callback: AsyncCallback) -> None:
        """Register an async drain callback under the daemon's one shutdown deadline."""
        self._require_async(callback)
        self._drain.append(_RegisteredCallback(phase, self._next_order(), name, callback))

    async def start(self) -> None:
        """Run ordered startup callbacks and leave admission closed until the caller is ready."""
        for item in sorted(self._startup, key=lambda value: (value.phase, value.order)):
            await item.callback()

    def add_ready_listener(self, listener: Callable[[], None]) -> None:
        """Call *listener* (synchronously, on the event loop) right after readiness is
        published: the health gate's immediate ready report."""
        self._ready_listeners.append(listener)

    def mark_ready(self) -> None:
        if self.shutdown_started:
            raise RuntimeError("a draining daemon cannot become ready")
        self.accepting = True
        self.ready = True
        for listener in self._ready_listeners:
            try:
                listener()
            except Exception:  # noqa: BLE001 - a listener never blocks readiness
                _log().exception("ready listener failed")

    def begin_shutdown(self) -> None:
        """Close admission synchronously, before any potentially-blocking drain work."""
        self.ready = False
        self.accepting = False
        self.shutdown_started = True

    async def shutdown(
        self, extra_callbacks: Sequence[_RegisteredCallback] = ()
    ) -> tuple[CallbackResult, ...]:
        """Drain under one deadline, then propagate the first observed task cancellation.

        ``CancelledError`` is a ``BaseException``.  Treating it like an ordinary callback error
        would be wrong, but propagating it immediately would strand the remaining component
        contexts and leave their async generators for event-loop finalization.  Record it,
        continue bounded cleanup in this task/context, publish every deterministic outcome, and
        only then preserve cancellation semantics by re-raising the first cancellation.
        """
        self.begin_shutdown()
        deadline = time.monotonic() + self.shutdown_budget
        callbacks = sorted(
            (*self._drain, *extra_callbacks), key=lambda item: (item.phase, item.order)
        )
        results: list[CallbackResult] = []
        pending_cancellation: asyncio.CancelledError | None = None

        for index, item in enumerate(callbacks):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                results.extend(
                    CallbackResult(
                        name=pending.name,
                        phase=pending.phase.name.lower(),
                        status="skipped_budget_exhausted",
                        duration_seconds=0.0,
                    )
                    for pending in callbacks[index:]
                )
                break
            started = time.monotonic()
            try:
                # ``asyncio.timeout`` keeps the callback in this Task/Context.  Lifespan
                # managers (including FastMCP's) set ContextVar tokens on entry and must reset
                # them from that same context on exit; ``wait_for`` would spawn a child Task and
                # make an otherwise-correct composed lifespan fail during token reset.
                async with asyncio.timeout(remaining):
                    await item.callback()
            except asyncio.CancelledError as exc:
                if pending_cancellation is None:
                    pending_cancellation = exc
                results.append(
                    CallbackResult(
                        name=item.name,
                        phase=item.phase.name.lower(),
                        status="cancelled",
                        duration_seconds=time.monotonic() - started,
                        error="CancelledError",
                    )
                )
            except TimeoutError:
                results.append(
                    CallbackResult(
                        name=item.name,
                        phase=item.phase.name.lower(),
                        status="timed_out",
                        duration_seconds=time.monotonic() - started,
                    )
                )
            except Exception as exc:  # cleanup is best-effort; later owners still get their turn
                results.append(
                    CallbackResult(
                        name=item.name,
                        phase=item.phase.name.lower(),
                        status="error",
                        duration_seconds=time.monotonic() - started,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
            else:
                results.append(
                    CallbackResult(
                        name=item.name,
                        phase=item.phase.name.lower(),
                        status="completed",
                        duration_seconds=time.monotonic() - started,
                    )
                )

        self.shutdown_results = tuple(results)
        if pending_cancellation is not None:
            raise pending_cancellation
        return self.shutdown_results


class DaemonKey(_DaemonKey):
    """The v1 singleton scope: account, canonical ``BH_HOME``, and stable host id."""

    @classmethod
    def current(cls) -> DaemonKey:
        home = str(config.home().expanduser().resolve(strict=False))
        account = f"uid:{os.getuid()}" if hasattr(os, "getuid") else f"user:{getpass.getuser()}"
        return cls(account_id=account, bh_home=home, host_id=host_identity.host_id())


@dataclass(frozen=True)
class ControlRecord:
    contract: str
    account_id: str
    bh_home: str
    host_id: str
    instance_id: str
    pid: int
    process_start: str
    listener_host: str
    listener_port: int
    started_at: str
    authentication: str = ""

    @classmethod
    def create(
        cls,
        key: DaemonKey,
        *,
        listener_host: str,
        listener_port: int,
        verification_key: bytes,
    ) -> ControlRecord:
        record = cls(
            contract=CONTRACT_VERSION,
            account_id=key.account_id,
            bh_home=key.bh_home,
            host_id=key.host_id,
            instance_id=str(uuid.uuid4()),
            pid=os.getpid(),
            process_start=_process_start_token(os.getpid()),
            listener_host=listener_host,
            listener_port=listener_port,
            started_at=datetime.now(UTC).isoformat(),
            authentication="",
        )
        return record.authenticated(verification_key)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ControlRecord:
        record = cls(
            contract=str(value["contract"]),
            account_id=str(value["account_id"]),
            bh_home=str(value["bh_home"]),
            host_id=str(value["host_id"]),
            instance_id=str(value["instance_id"]),
            pid=int(value["pid"]),
            process_start=str(value["process_start"]),
            listener_host=str(value["listener_host"]),
            listener_port=int(value["listener_port"]),
            started_at=str(value["started_at"]),
            authentication=str(value["authentication"]),
        )
        uuid.UUID(record.instance_id)
        if len(record.authentication) != hashlib.sha256().digest_size * 2:
            raise ValueError("control record authentication has the wrong size")
        return record

    def authenticated(self, verification_key: bytes) -> ControlRecord:
        """Return a record carrying an HMAC over its canonical public fields."""
        if len(verification_key) != _CONTROL_KEY_BYTES:
            raise ValueError("daemon control verification key has the wrong size")
        return replace(
            self,
            authentication=hmac.new(
                verification_key, self._authentication_payload(), hashlib.sha256
            ).hexdigest(),
        )

    def verify(self, verification_key: bytes) -> bool:
        expected = hmac.new(
            verification_key, self._authentication_payload(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(self.authentication, expected)

    def _authentication_payload(self) -> bytes:
        values = asdict(self)
        values.pop("authentication")
        return json.dumps(values, sort_keys=True, separators=(",", ":")).encode()

    def matches(self, key: DaemonKey) -> bool:
        return (
            self.contract == CONTRACT_VERSION
            and self.account_id == key.account_id
            and self.bh_home == key.bh_home
            and self.host_id == key.host_id
        )


@dataclass(frozen=True)
class DaemonStatus:
    state: str
    running: bool
    verified: bool
    detail: str
    key: DaemonKey
    record: ControlRecord | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "running": self.running,
            "verified": self.verified,
            "detail": self.detail,
            "key": asdict(self.key),
            "record": asdict(self.record) if self.record else None,
        }


def _process_start_token(pid: int) -> str:
    """A read-only PID-reuse fence, not a liveness signal and never a kill/adoption action."""
    proc_stat = Path(f"/proc/{pid}/stat")
    try:
        raw = proc_stat.read_text()
        # ``comm`` is parenthesized and may contain spaces or ``)``; fields after its final
        # parenthesis start at field 3.  Start time is field 22, hence offset 19 here.
        fields = raw[raw.rfind(")") + 2 :].split()
        return f"linux:{fields[19]}"
    except (OSError, IndexError):
        pass

    if platform.system() in {"Darwin", "FreeBSD"}:
        try:
            result = subprocess.run(
                ["ps", "-o", "lstart=", "-p", str(pid)],
                check=False,
                capture_output=True,
                text=True,
                timeout=1.0,
            )
            if result.returncode == 0 and result.stdout.strip():
                return f"ps:{result.stdout.strip()}"
        except (OSError, subprocess.SubprocessError):
            pass
    return "unavailable"


def _read_control(
    path: Path, verification_key: bytes | None = None
) -> tuple[ControlRecord | None, str]:
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError("control record root is not an object")
        record = ControlRecord.from_dict(value)
        if verification_key is not None and not record.verify(verification_key):
            raise ValueError("control record authentication failed")
        return record, ""
    except FileNotFoundError:
        return None, "missing control record"
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        return None, f"invalid control record: {exc}"


def _lock_held(path: Path) -> bool:
    """Probe the named flock only; never inspect, signal, kill, or adopt its owning PID."""
    if not path.exists():
        return False
    import fcntl

    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class DaemonSingleton:
    """An owned flock plus incarnation-scoped control record."""

    def __init__(
        self,
        *,
        key: DaemonKey,
        paths: DaemonPaths,
        fd: int,
        record: ControlRecord,
        verification_key: bytes,
    ):
        self.key = key
        self.paths = paths
        self.fd = fd
        self.record = record
        self.verification_key = verification_key
        self._released = False
        #: The host runtime's alerts, written beside the authenticated fields (``runtime``):
        #: advisory, outside the HMAC, so a reader of another release still verifies the
        #: record. ``None``: no ``runtime`` member.
        self.runtime: dict[str, Any] | None = None
        self._write_lock = threading.Lock()

    @classmethod
    def acquire(cls, key: DaemonKey, *, listener_host: str, listener_port: int) -> DaemonSingleton:
        import fcntl

        paths = DaemonPaths.for_key(key)
        paths.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            paths.directory.chmod(0o700)
        except OSError:
            pass
        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(paths.lock, flags, 0o600)
        os.fchmod(fd, 0o600)
        os.set_inheritable(fd, False)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(fd)
            record, problem = _read_verified_control(paths)
            owner = f"pid {record.pid}, instance {record.instance_id}" if record else problem
            raise AlreadyRunningError(
                f"host daemon singleton is already held for this account/BH_HOME/host_id ({owner})"
            ) from exc

        try:
            verification_key = secrets.token_bytes(_CONTROL_KEY_BYTES)
            _write_verification_key(fd, verification_key)
            record = ControlRecord.create(
                key,
                listener_host=listener_host,
                listener_port=listener_port,
                verification_key=verification_key,
            )
            _write_control(paths.control, record)
        except Exception:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
            raise
        return cls(
            key=key,
            paths=paths,
            fd=fd,
            record=record,
            verification_key=verification_key,
        )

    def refresh(self) -> None:
        """Rewrite this incarnation's control record unchanged, so its modification time moves.

        The launcher's liveness rule (docs/HOST-RUNTIME.md, "The launcher") reads that time: a
        daemon whose control record stops changing for ``ready_timeout_s`` is a hang. The record
        is replaced atomically (a fresh temporary and a rename), and recreated if it was removed.
        """
        with self._write_lock:
            if not self._released:
                _write_control(self.paths.control, self.record, self.runtime)

    def set_runtime(self, runtime: dict[str, Any] | None) -> None:
        """Record the host runtime's alerts in the control record, now, when they changed."""
        with self._write_lock:
            if runtime == self.runtime:
                return
            self.runtime = runtime
            if not self._released:
                _write_control(self.paths.control, self.record, self.runtime)

    def relisten(self, listener_host: str, listener_port: int) -> None:
        """Record a listener the loaded config moved (after a ``load-inconclusive`` start)."""
        if (listener_host, listener_port) == (
            self.record.listener_host,
            self.record.listener_port,
        ):
            return
        with self._write_lock:
            self.record = replace(
                self.record, listener_host=listener_host, listener_port=listener_port
            ).authenticated(self.verification_key)
            _write_control(self.paths.control, self.record, self.runtime)

    def release(self) -> None:
        """Remove only this incarnation's record, then release its lock; idempotent."""
        with self._write_lock:
            if self._released:
                return
            self._released = True
        import fcntl

        try:
            current, _problem = _read_control(self.paths.control, self.verification_key)
            if current is not None and current.instance_id == self.record.instance_id:
                self.paths.control.unlink(missing_ok=True)
        finally:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)

    def __enter__(self) -> DaemonSingleton:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.release()


def _write_control(
    path: Path, record: ControlRecord, runtime: dict[str, Any] | None = None
) -> None:
    temporary = path.with_name(f".{path.name}.{record.instance_id}.tmp")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC
    fd = os.open(temporary, flags, 0o600)
    try:
        try:
            document: dict[str, Any] = asdict(record)
            if runtime is not None:
                document["runtime"] = runtime  # advisory; not covered by `authentication`
            payload = (json.dumps(document, sort_keys=True, indent=2) + "\n").encode()
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(fd)
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        # ENOSPC can surface while writing/fsyncing, before os.replace is reached.  Never
        # strand an incarnation-named partial record for status/restart recovery to trip over.
        temporary.unlink(missing_ok=True)


def _write_verification_key(fd: int, verification_key: bytes) -> None:
    if len(verification_key) != _CONTROL_KEY_BYTES:
        raise ValueError("daemon control verification key has the wrong size")
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    written = os.write(fd, verification_key)
    if written != len(verification_key):  # pragma: no cover - defensive short-write guard
        raise OSError("short write while installing daemon control verification key")
    os.fsync(fd)


def _read_verification_key(path: Path) -> bytes | None:
    try:
        verification_key = path.read_bytes()
    except OSError:
        return None
    return verification_key if len(verification_key) == _CONTROL_KEY_BYTES else None


def _read_verified_control(paths: DaemonPaths) -> tuple[ControlRecord | None, str]:
    verification_key = _read_verification_key(paths.lock)
    if verification_key is not None:
        return _read_control(paths.control, verification_key)
    record, problem = _read_control(paths.control)
    if record is None:
        return None, problem
    return None, "invalid control record: verification key is missing or invalid"


def daemon_status(key: DaemonKey | None = None) -> DaemonStatus:
    """Verify local singleton ownership and process incarnation without probing the port."""
    expected = key or DaemonKey.current()
    paths = DaemonPaths.for_key(expected)
    held = _lock_held(paths.lock)
    record, problem = _read_verified_control(paths)

    if not held:
        if record is None and problem == "missing control record":
            return DaemonStatus("stopped", False, False, "no daemon owns the singleton", expected)
        detail = problem if record is None else "a stale control record remains"
        return DaemonStatus(
            "stale",
            False,
            False,
            f"singleton is free but {detail}",
            expected,
            record,
        )
    if record is None:
        return DaemonStatus("unverified", True, False, problem, expected)
    if not record.matches(expected):
        return DaemonStatus(
            "unverified",
            True,
            False,
            "control record identity does not match this host",
            expected,
            record,
        )
    current_start = _process_start_token(record.pid)
    if current_start == "unavailable" or current_start != record.process_start:
        return DaemonStatus(
            "unverified",
            True,
            False,
            "control record PID incarnation could not be verified",
            expected,
            record,
        )
    return DaemonStatus(
        "running",
        True,
        True,
        "singleton, host identity, and process incarnation verified",
        expected,
        record,
    )


_daemon_local_state.configure_compatibility_facade(
    key_factory=lambda: DaemonKey.current(),
    status_reader=lambda key: daemon_status(key),
)


class _DrainGateMiddleware:
    def __init__(self, app: ASGIApp, *, runtime: DaemonRuntime) -> None:
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] in {"http", "websocket"}
            and scope.get("path") != "/health"
            and not self.runtime.accepting
        ):
            holding = self.runtime.not_ready_reason is not None
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1013})
            else:
                await JSONResponse(
                    {
                        "schemaVersion": WIRE_SCHEMA_VERSION,
                        "error": {
                            "code": "daemon_not_ready" if holding else "daemon_draining",
                            "message": (
                                f"The daemon is up but not ready ({self.runtime.not_ready_reason})."
                                if holding
                                else "The daemon is draining and cannot accept new work."
                            ),
                            "retryable": True,
                            "action": "retry",
                            "requestId": None,
                        },
                    },
                    status_code=503,
                )(scope, receive, send)
            return
        await self.app(scope, receive, send)


class _McpMethodPassthroughMiddleware:
    """Keep the operator method policy while admitting FastMCP's own HTTP verbs."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        fallback_middleware: Callable[[ASGIApp], ASGIApp],
    ) -> None:
        self.app = app
        self.fallback = fallback_middleware(app)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope["type"] == "http" and (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return
        await self.fallback(scope, receive, send)


@dataclass
class _McpLiveSession:
    session_id: str = field(repr=False)
    credential_session: Any = field(repr=False)
    created_at: float
    last_seen_at: float
    active_requests: int = 0
    telemetry_connection: Any = field(default=None, repr=False)


class _McpSessionLifecycle:
    """Join FastMCP transports to daemon credential and capacity ownership."""

    def __init__(
        self,
        *,
        credential_sessions: Any,
        network_policy: Any,
        idle_seconds: float,
        absolute_seconds: float,
        telemetry: Any | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._credential_sessions = credential_sessions
        self._network_policy = network_policy
        self._idle_seconds = idle_seconds
        self._absolute_seconds = absolute_seconds
        self._telemetry = telemetry
        self._monotonic = monotonic
        self._manager: Any = None
        self._sessions: dict[str, _McpLiveSession] = {}
        self._lock = asyncio.Lock()
        self._creation_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._stopping = False

    @property
    def active_session_count(self) -> int:
        return len(self._sessions)

    def attach_manager(self, manager: Any) -> None:
        self._manager = manager
        original_handle_request = manager.handle_request

        async def handle_with_creation_ownership(
            scope: Scope,
            receive: Receive,
            send: Send,
        ) -> None:
            # The upstream SDK exposes no transport-created callback.  Serialize only new
            # session requests so the manager-map delta is request-local; established sessions
            # remain concurrent.  Exact ASGI ownership then decides whether a newly-created
            # transport was actually exposed to this authenticated request.
            if manager.stateless or _mcp_session_header(scope.get("headers", ())) is not None:
                await original_handle_request(scope, receive, send)
                return

            async with self._creation_lock:
                from mcp.server.auth.middleware.bearer_auth import (
                    AuthenticatedUser,
                    authorization_context,
                )

                before = frozenset(manager._server_instances)
                exposed_session_id: str | None = None
                user = scope.get("user")
                expected_owner = (
                    authorization_context(user) if isinstance(user, AuthenticatedUser) else None
                )

                async def observe(message: dict[str, Any]) -> None:
                    nonlocal exposed_session_id
                    if message["type"] == "http.response.start":
                        candidate = _mcp_session_header(message.get("headers", ()))
                        if (
                            candidate is not None
                            and candidate not in before
                            and candidate in manager._server_instances
                            and manager._session_owners.get(candidate) == expected_owner
                        ):
                            exposed_session_id = candidate
                    await send(message)

                try:
                    await original_handle_request(scope, receive, observe)
                finally:
                    created = tuple(
                        session_id
                        for session_id in manager._server_instances
                        if session_id not in before
                    )
                    for session_id in created:
                        if session_id != exposed_session_id:
                            await self.terminate(session_id)

        manager.handle_request = handle_with_creation_ownership

    async def register(self, session_id: str, *, bearer: Any, principal: Any) -> None:
        from .daemon_contract import AuthScope

        async with self._lock:
            if session_id in self._sessions:
                return

            async def close_invalidated(reason: Any) -> None:
                await self.terminate(
                    session_id,
                    unregister=False,
                    reason=str(getattr(reason, "value", "cancelled")),
                )

            credential_session = self._credential_sessions.open(
                bearer,
                required_scope=AuthScope.MCP_CONTROL,
                expected_principal=principal.principal,
                close=close_invalidated,
            )
            now = self._monotonic()
            self._sessions[session_id] = _McpLiveSession(
                session_id=session_id,
                credential_session=credential_session,
                created_at=now,
                last_seen_at=now,
                telemetry_connection=(
                    self._telemetry.open_connection("mcp") if self._telemetry is not None else None
                ),
            )
            self._wake.set()

    async def begin_request(self, session_id: str, *, principal: Any) -> bool:
        timed_out = False
        async with self._lock:
            session = self._sessions.get(session_id)
            owner = session.credential_session.principal if session is not None else None
            if owner is not None and (
                owner.credential_id,
                owner.principal,
                owner.audience,
            ) == (
                principal.credential_id,
                principal.principal,
                principal.audience,
            ):
                now = self._monotonic()
                timed_out = (
                    now - session.last_seen_at >= self._idle_seconds
                    or now - session.created_at >= self._absolute_seconds
                )
                if not timed_out:
                    session.last_seen_at = now
                    session.active_requests += 1
                    self._wake.set()
                    return True
        if timed_out:
            await self.terminate(session_id, reason="timeout")
        return False

    async def end_request(self, session_id: str) -> None:
        async with self._lock:
            session = self._sessions.get(session_id)
            if session is not None:
                if session.active_requests <= 0:
                    raise RuntimeError("MCP request ownership released more than once")
                session.active_requests -= 1
                self._wake.set()
        await self.expire_due()

    async def terminate(
        self,
        session_id: str,
        *,
        unregister: bool = True,
        reason: str = "client_closed",
    ) -> None:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
            manager = self._manager
            transport = (
                manager._server_instances.pop(session_id, None) if manager is not None else None
            )
            if manager is not None:
                manager._session_owners.pop(session_id, None)
        if unregister and session is not None:
            self._credential_sessions.unregister(session.credential_session)
        if (
            session is not None
            and session.telemetry_connection is not None
            and self._telemetry is not None
        ):
            self._telemetry.close_connection(session.telemetry_connection, reason=reason)
        try:
            if transport is not None:
                await transport.terminate()
        finally:
            await self._network_policy.forget_mcp_session(session_id)

    async def expire_due(self) -> None:
        now = self._monotonic()
        async with self._lock:
            candidates = tuple(
                session_id
                for session_id, session in self._sessions.items()
                if session.active_requests == 0
                and (
                    now - session.last_seen_at >= self._idle_seconds
                    or now - session.created_at >= self._absolute_seconds
                )
            )
        for session_id in candidates:
            async with self._lock:
                session = self._sessions.get(session_id)
                current = self._monotonic()
                still_due = (
                    session is not None
                    and session.active_requests == 0
                    and (
                        current - session.last_seen_at >= self._idle_seconds
                        or current - session.created_at >= self._absolute_seconds
                    )
                )
            if still_due:
                await self.terminate(session_id, reason="timeout")

    async def _run_reaper(self) -> None:
        while not self._stopping:
            self._wake.clear()
            await self.expire_due()
            async with self._lock:
                now = self._monotonic()
                timeout = (
                    min(
                        min(
                            session.last_seen_at + self._idle_seconds,
                            session.created_at + self._absolute_seconds,
                        )
                        for session in self._sessions.values()
                    )
                    - now
                    if self._sessions
                    else max(self._idle_seconds, self._absolute_seconds)
                )
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=max(0.001, timeout))
            except TimeoutError:
                pass

    @asynccontextmanager
    async def lifespan(self):
        self._stopping = False
        reaper = asyncio.create_task(self._run_reaper(), name="daemon-mcp-session-reaper")
        try:
            yield self
        finally:
            self._stopping = True
            self._wake.set()
            await reaper
            async with self._lock:
                session_ids = tuple(self._sessions)
            for session_id in session_ids:
                await self.terminate(session_id, reason="daemon_shutdown")


class _McpSessionLifecycleMiddleware:
    """Observe successful MCP responses and keep all session owners in lockstep."""

    def __init__(self, app: ASGIApp, *, lifecycle: _McpSessionLifecycle) -> None:
        self.app = app
        self.lifecycle = lifecycle

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope.get("type") != "http" or not (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return

        await self.lifecycle.expire_due()
        request_id = _mcp_session_header(scope.get("headers", ()))
        method = str(scope.get("method", ""))
        active_request = False
        if request_id is not None:
            active_request = await self.lifecycle.begin_request(
                request_id,
                principal=scope.get("state", {})["auth_principal"],
            )
        registered_id: str | None = None
        successful = False
        complete = False

        async def observe(message: dict[str, Any]) -> None:
            nonlocal registered_id, successful, complete
            if message["type"] == "http.response.start":
                successful = 200 <= int(message.get("status", 500)) < 300
                if successful and request_id is None:
                    response_id = _mcp_session_header(message.get("headers", ()))
                    if response_id is not None:
                        registered_id = response_id
                        state = scope.get("state", {})
                        await self.lifecycle.register(
                            registered_id,
                            bearer=state["auth_bearer"],
                            principal=state["auth_principal"],
                        )
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                complete = True

        try:
            await self.app(scope, receive, observe)
        finally:
            if registered_id is not None and not complete:
                await self.lifecycle.terminate(registered_id, reason="cancelled")
            if successful and request_id is not None and method == "DELETE":
                await self.lifecycle.terminate(request_id)
            if active_request and request_id is not None:
                await self.lifecycle.end_request(request_id)


def _mcp_session_header(headers: Sequence[tuple[bytes, bytes]]) -> str | None:
    values = [value for name, value in headers if name.lower() == b"mcp-session-id"]
    if len(values) != 1 or not 1 <= len(values[0]) <= 256:
        return None
    if not all(0x21 <= value <= 0x7E for value in values[0]):
        return None
    return values[0].decode("ascii")


def _mcp_component(
    *,
    stateless_http: bool,
    server_factory: Callable[[], Any],
    session_lifecycle: _McpSessionLifecycle | None = None,
) -> tuple[LifespanComponent, list[BaseRoute]]:
    server = server_factory()
    mcp_app = server.http_app(
        path="/mcp",
        transport="streamable-http",
        stateless_http=stateless_http,
        json_response=False,
    )
    routes = list(mcp_app.routes)
    if session_lifecycle is not None:
        route = next(route for route in routes if getattr(route, "path", None) == "/mcp")

        @asynccontextmanager
        async def mcp_lifespan(app: Starlette):
            async with mcp_app.lifespan(app):
                # FastMCP binds the running manager while entering its lifespan.
                session_lifecycle.attach_manager(route.endpoint.session_manager)
                async with session_lifecycle.lifespan():
                    yield

        component_lifespan = mcp_lifespan
    else:
        component_lifespan = mcp_app.lifespan
    return (
        LifespanComponent(
            name="fastmcp-http",
            lifespan=component_lifespan,
            startup_phase=StartupPhase.RESOURCES,
            shutdown_phase=ShutdownPhase.CLOSE_SESSIONS,
        ),
        routes,
    )


def _health_runtime(alerts: Any) -> Any:
    """``/health``'s ``runtime`` member from the daemon's alerts: codes, severities and times,
    never their wording (it names releases). ``None`` without alerts, or if they cannot be
    shown: an alert never fails health."""
    if alerts is None:
        return None
    from .daemon_contract import HealthCrashLoop, HealthRuntime, HealthRuntimeAlert

    try:
        payload = alerts.payload()
        loop = payload.get("crash_loop")
        return HealthRuntime(
            alerts=tuple(
                HealthRuntimeAlert(code=a["code"], severity=a["severity"], since=a["since"])
                for a in payload.get("alerts", ())
            ),
            crash_loop=None
            if loop is None
            else HealthCrashLoop(
                history=loop["history"],
                crash_looping=loop["crash_looping"],
                quick_exits=loop["quick_exits"],
                backoff_until=loop["backoff_until"],
            ),
        )
    except Exception:  # noqa: BLE001 - health is answered whatever the alerts hold
        _log().exception("runtime alerts cannot be shown in /health")
        return None


def build_application(
    *,
    runtime: DaemonRuntime | None = None,
    routes: Sequence[BaseRoute] = (),
    components: Sequence[LifespanComponent] = (),
    enable_mcp_http: bool = False,
    stateless_mcp_http: bool = False,
    mcp_server_factory: Callable[[], Any] | None = None,
    mcp_session_lifecycle: _McpSessionLifecycle | None = None,
    middleware: Sequence[Middleware] = (),
    network_policy: NetworkAdmissionPolicy | None = None,
    publish_ready: bool = True,
) -> Starlette:
    """Build the one host application and its one outer lifespan.

    ``publish_ready=False`` never publishes readiness: ``/health`` answers ``ready: false`` and
    every other route is refused, the ``load-inconclusive`` hold (host runtime ADR Decision 5).

    Phase one intentionally leaves ``enable_mcp_http`` false.  The explicit switch proves the
    composition needed by the later MCP-HTTP bead without accidentally exposing control tools in
    the unauthenticated first-UI daemon.
    """
    daemon_runtime = runtime or DaemonRuntime()
    owned_components = list(components)
    owned_routes = list(routes)
    if enable_mcp_http:
        if mcp_server_factory is None:
            from .mcp import build_server

            mcp_server_factory = build_server
        mcp_component, mcp_routes = _mcp_component(
            stateless_http=stateless_mcp_http,
            server_factory=mcp_server_factory,
            session_lifecycle=mcp_session_lifecycle,
        )
        owned_components.append(mcp_component)
        owned_routes.extend(mcp_routes)

    async def health(_request: Request) -> JSONResponse:
        return JSONResponse(
            HealthResponse(
                status="stopping" if daemon_runtime.shutdown_started else "live",
                ready=daemon_runtime.ready,
                runtime=_health_runtime(daemon_runtime.alerts),
            ).to_wire()
        )

    @asynccontextmanager
    async def lifespan(app: Starlette):
        entered: list[tuple[LifespanComponent, AbstractAsyncContextManager[Any]]] = []
        app.state.daemon_runtime = daemon_runtime
        try:
            await daemon_runtime.start()
            for component in sorted(owned_components, key=lambda value: value.startup_phase):
                context = component.lifespan(app)
                await context.__aenter__()
                entered.append((component, context))
            if publish_ready:
                daemon_runtime.mark_ready()
            yield
        finally:
            daemon_runtime.begin_shutdown()
            exits: list[_RegisteredCallback] = []
            # Large positive orders put component exits after ordinary callbacks in the same
            # phase; enumerating ``reversed(entered)`` preserves reverse startup order.
            for index, (component, context) in enumerate(reversed(entered)):

                async def close_component(
                    context: AbstractAsyncContextManager[Any] = context,
                ) -> None:
                    await context.__aexit__(None, None, None)

                exits.append(
                    _RegisteredCallback(
                        component.shutdown_phase,
                        1_000_000 + index,
                        component.name,
                        close_component,
                    )
                )
            await daemon_runtime.shutdown(exits)

    network_middleware: list[Middleware] = []
    if network_policy is not None:
        from .daemon_network import SecureNetworkBoundaryMiddleware

        network_middleware.append(
            Middleware(SecureNetworkBoundaryMiddleware, policy=network_policy)
        )

    app = Starlette(
        routes=[Route("/health", health, methods=["GET"]), *owned_routes],
        middleware=[
            *network_middleware,
            *middleware,
            Middleware(_DrainGateMiddleware, runtime=daemon_runtime),
        ],
        lifespan=lifespan,
    )
    app.state.daemon_runtime = daemon_runtime
    return app


def build_product_application(
    *,
    runtime: DaemonRuntime,
    state_broker_factory: Callable[..., Any],
    control_record: ControlRecord | None = None,
    listener_host: str = DEFAULT_HOST,
    listener_port: int = DEFAULT_PORT,
    allowed_origin: str | None = None,
    cfg: dict | None = None,
    settings: HostDaemonConfig | None = None,
    failover_loop: Any = None,
    release_catalog_loop: Any = None,
    intake_discovery_loop: Any = None,
    host_runtime_components: Sequence[LifespanComponent] = (),
    tenure_loop: Any = None,
    sync_loop: Any = None,
) -> Starlette:
    """Assemble the installed daemon's current routes on the shared composition seam.

    Operator sources extend this one factory with injected routes and middleware; they do not
    replace :func:`serve` or create a listener. MCP HTTP is mounted only for the typed,
    authenticated daemon profile; the historical unauthenticated compatibility profile remains
    read-only and does not expose control tools.
    """
    from .daemon_activity import DurableActivityStore
    from .daemon_activity_api import ActivityPublicationService
    from .daemon_telemetry import DaemonTelemetry, DaemonTelemetryMiddleware
    from .operator_api import LocalReadPolicyMiddleware, OperatorAPI, ReadOnlyMethodMiddleware
    from .operator_sse import OperatorEventRelay

    host_id = control_record.host_id if control_record is not None else host_identity.host_id()
    instance_id = control_record.instance_id if control_record is not None else uuid.uuid4().hex
    telemetry = DaemonTelemetry(
        cfg=cfg or {},
        host_id=host_id,
        instance_id=instance_id,
        flush_budget_seconds=(
            settings.shutdown.telemetry_flush_seconds
            if settings is not None
            else config.otel_flush_timeout(cfg or {})
        ),
    )
    state_broker = state_broker_factory(
        runtime=runtime,
        host_id=host_id,
        cfg=cfg,
        settings=settings,
        relay_factory=OperatorEventRelay,
    )
    sources = state_broker.sources
    feed = state_broker.feed
    relay = state_broker.relay
    relay.telemetry = telemetry
    activity_store = None
    activity_publication = None
    if settings is not None:
        key = (
            DaemonKey(
                account_id=control_record.account_id,
                bh_home=control_record.bh_home,
                host_id=control_record.host_id,
            )
            if control_record is not None
            else DaemonKey.current()
        )
        activity_store = DurableActivityStore(
            DaemonPaths.for_key(key).directory / f"activity-{key.digest}.sqlite3",
            max_record_bytes=settings.activity.max_body_bytes,
            max_records_per_read=settings.activity.max_records_per_read,
            idempotency_retention_seconds=settings.activity.idempotency_retention_seconds,
        )
        activity_publication = ActivityPublicationService(
            sources=sources,
            store=activity_store,
        )
        feed.configure_durable_activity_reader(activity_publication.durable_records)

    async def publish_activity(run_id, body, principal):
        if activity_publication is None:
            raise RuntimeError("activity publication is not configured")
        result = await activity_publication.publish(run_id, body, principal)
        await state_broker.project_latest_activity(run_id)
        return result

    operator = OperatorAPI(
        sources=sources,
        feed=feed,
        host_id=host_id,
        instance_id=instance_id,
        ready=lambda: runtime.ready,
        accepting=lambda: runtime.accepting,
        started_at=(
            max(
                0,
                int(
                    datetime.fromisoformat(
                        control_record.started_at.replace("Z", "+00:00")
                    ).timestamp()
                    * 1_000
                ),
            )
            if control_record is not None
            else time.time_ns() // 1_000_000
        ),
        journal_stale_after_seconds=(
            settings.status.run_journal_stale_after_seconds if settings is not None else 900.0
        ),
        dolt_probe_timeout_seconds=(
            settings.status.dependency_probe_timeout_seconds if settings is not None else 2.0
        ),
        events=state_broker.events,
        snapshot_reader=state_broker.read_snapshot,
        activity_reader=state_broker.read_activity,
        activity_publisher=(publish_activity if activity_publication is not None else None),
        activity_max_body_bytes=(
            settings.activity.max_body_bytes if settings is not None else None
        ),
    )
    operator.factory_directory.telemetry = telemetry
    product_middleware: list[Middleware]

    @asynccontextmanager
    async def telemetry_lifespan(_app: Starlette):
        await telemetry.start()
        try:
            yield
        finally:
            await telemetry.stop()

    product_components = [
        LifespanComponent(
            name="daemon-telemetry",
            lifespan=telemetry_lifespan,
            startup_phase=StartupPhase.TELEMETRY,
            shutdown_phase=ShutdownPhase.FLUSH_TELEMETRY,
        ),
        state_broker.component(),
    ]
    if settings is not None:
        # Host-daemon child ownership of each hive's supervised Beads API service (bh-bwnys.4).
        # Only hives with a `bh host beads enable` intent are supervised; none by default.
        from .host_beads import DaemonBeadsSupervision, runtime_root

        bh_home = Path(
            control_record.bh_home if control_record is not None else DaemonKey.current().bh_home
        )
        product_components.append(DaemonBeadsSupervision(runtime_root(bh_home)).component())
    if failover_loop is not None:
        # The director's unattended failover loop (bh-16347.5): only when
        # host.daemon.failover.enabled built one in `serve`; off by default.
        product_components.append(failover_loop.component())
    if release_catalog_loop is not None:
        # Opt-in release catalog auto-import (bh-vfrem.4): hq.release_catalog.auto_import.
        product_components.append(release_catalog_loop.component())
    if intake_discovery_loop is not None:
        # Opt-in external-issue discovery (bh-df64b): intake.external.discovery.enabled.
        product_components.append(intake_discovery_loop.component())
    if tenure_loop is not None:
        # The elected-tenure cache refresher (bh-ofszz): only on a SQL-HQ host with the cache
        # on, built in `serve`. Commands read what it writes and never refresh it themselves.
        product_components.append(tenure_loop.component())
    if settings is not None and settings.config_refresh.enabled:
        # Refresh the effective-config entry before it runs out (bh-73lptm): opt-in per host.
        from .config_refresh import build_loop

        product_components.append(build_loop().component())
    if sync_loop is not None:
        # The hive.sync loop (bh-midl0): only when some hive has auto-push or auto-pull on,
        # built in `serve`. Verbs never wait on it unless they pass --await-sync.
        product_components.append(sync_loop.component())
    # The control-record refresh and, during an unconfirmed switch, the health gate (bh-gb9kb7),
    # first in the list: the refresh (TELEMETRY phase) then starts before every other component.
    product_components[:0] = host_runtime_components
    network_policy = None
    credential_sessions = None
    mcp_sessions = None
    if settings is None:
        # Compatibility for callers constructing the historical phase-one application without
        # the typed daemon settings.  Installed ``serve`` always supplies settings and therefore
        # uses the shared authenticated network boundary below.
        product_middleware = [
            Middleware(DaemonTelemetryMiddleware, telemetry=telemetry),
            Middleware(
                LocalReadPolicyMiddleware,
                listener_host=listener_host,
                listener_port=listener_port,
                allowed_origin=allowed_origin,
            ),
        ]
    else:
        from .daemon_auth import (
            BearerAuthMiddleware,
            CredentialAuthority,
            CredentialSessionRegistry,
        )
        from .daemon_network import SecureNetworkAdmissionPolicy

        credential_file = settings.auth.credential_file
        if credential_file is None:  # also guarded structurally at configured startup
            raise ListenerConfigurationError("authenticated daemon requires a credential file")
        authority = CredentialAuthority(
            credential_file,
            audience=settings.auth.audience,
            session_revalidation_seconds=settings.auth.session_revalidation_seconds,
        )
        credential_sessions = CredentialSessionRegistry(authority)

        @asynccontextmanager
        async def credential_session_lifespan(_app: Starlette):
            async with credential_sessions.lifespan():
                yield

        product_components.insert(
            0,
            LifespanComponent(
                name="credential-sessions",
                lifespan=credential_session_lifespan,
                startup_phase=StartupPhase.SECURITY,
                shutdown_phase=ShutdownPhase.CLOSE_SESSIONS,
            ),
        )
        network_policy = SecureNetworkAdmissionPolicy(settings)
        if settings.mcp.mode == "sessionful":
            mcp_sessions = _McpSessionLifecycle(
                credential_sessions=credential_sessions,
                network_policy=network_policy,
                idle_seconds=settings.mcp.session_idle_seconds,
                absolute_seconds=settings.mcp.session_absolute_seconds,
                telemetry=telemetry,
            )
        product_middleware = [
            Middleware(DaemonTelemetryMiddleware, telemetry=telemetry),
            Middleware(BearerAuthMiddleware, authority=authority),
            *(
                [Middleware(_McpSessionLifecycleMiddleware, lifecycle=mcp_sessions)]
                if mcp_sessions is not None
                else []
            ),
            Middleware(
                _McpMethodPassthroughMiddleware,
                fallback_middleware=partial(
                    ReadOnlyMethodMiddleware,
                    allow_activity_publish=True,
                    allow_terminal_unavailable=True,
                ),
            ),
        ]

    app = build_application(
        runtime=runtime,
        routes=operator.routes(),
        components=product_components,
        enable_mcp_http=settings is not None,
        stateless_mcp_http=settings is not None and settings.mcp.mode == "stateless",
        mcp_session_lifecycle=mcp_sessions,
        middleware=product_middleware,
        network_policy=network_policy,
    )
    app.state.operator_sources = sources
    app.state.operator_feed = feed
    app.state.operator_api = operator
    app.state.operator_sse = relay
    app.state.state_broker = state_broker
    app.state.daemon_telemetry = telemetry
    if activity_store is not None and activity_publication is not None:
        app.state.activity_store = activity_store
        app.state.activity_publication = activity_publication
    if network_policy is not None:
        app.state.network_admission = network_policy
        app.state.auth_authority = authority
        app.state.credential_sessions = credential_sessions
        if mcp_sessions is not None:
            app.state.mcp_sessions = mcp_sessions
    return app


def validate_listener(listener_host: str, listener_port: int) -> None:
    """Phase one permits only literal loopback addresses and a concrete TCP port."""
    try:
        address = ipaddress.ip_address(listener_host)
    except ValueError as exc:
        raise ListenerConfigurationError(
            "phase-one host daemon requires a literal loopback address"
        ) from exc
    if not address.is_loopback:
        raise ListenerConfigurationError(
            "phase-one host daemon refuses non-loopback listeners; authentication is not enabled"
        )
    if not 1 <= listener_port <= 65535:
        raise ListenerConfigurationError("listener port must be between 1 and 65535")


def _failover_loop(settings: HostDaemonConfig, cfg: dict | None = None) -> Any:
    """The director failover loop when ``host.daemon.failover.enabled`` (off by default).
    A refused configuration (git HQ, no director credential) refuses startup, before any
    socket is bound — the daemon never runs without the loop it was configured to run."""
    if not settings.failover.enabled:
        return None
    from .director_failover import FailoverRefused, build_loop, host_hq_mode

    try:
        hq_mode = host_hq_mode(cfg if cfg is not None else config.load())
        return build_loop(settings.failover, hq_mode=hq_mode)
    except FailoverRefused as exc:
        raise DaemonError(str(exc)) from None


def _release_catalog_loop(cfg: dict) -> Any:
    """The release catalog auto-import timer when ``hq.release_catalog.auto_import`` (off by
    default). A refused configuration refuses startup, like the failover loop."""
    if not (((cfg or {}).get("hq") or {}).get("release_catalog") or {}).get("auto_import"):
        return None
    from .director_failover import host_hq_mode
    from .release_catalog_auto_import import AutoImportRefused, build_loop

    try:
        return build_loop(cfg, hq_mode=host_hq_mode(cfg))
    except AutoImportRefused as exc:
        raise DaemonError(str(exc)) from None


def _intake_discovery_loop(cfg: dict) -> Any:
    """The external-issue discovery timer when ``intake.external.discovery.enabled`` (off by
    default). A refused configuration refuses startup, like the release catalog loop."""
    from .intake_discovery import DiscoveryRefused, build_loop

    try:
        return build_loop(cfg)
    except DiscoveryRefused as exc:
        raise DaemonError(str(exc)) from None


def _host_runtime_home() -> Path:
    """The release pointer's ``$BH_HOME`` (the daemon's own home)."""
    return Path(config.home()).expanduser()


def _switch_context(home: Path) -> Any:
    """The unconfirmed switch this daemon is the gate of, or ``None`` (never raises: a
    daemon outside the release-pointer layout, or one whose state cannot be read, runs as
    before)."""
    from . import host_runtime_gate

    try:
        return host_runtime_gate.detect(home)
    except Exception:  # noqa: BLE001 - the gate is additive; the daemon still starts
        _log().exception("cannot read the release switch record; no health gate")
        return None


def _log() -> Any:
    import logging

    return logging.getLogger(__name__)


def _host_layer_settings(host_document: dict | None) -> HostDaemonConfig:
    """``host.daemon`` from the HOST layer alone: what a ``load-inconclusive`` daemon runs with
    (no fleet layer, no HQ). A section that does not validate on its own refuses startup."""
    from .daemon_config import HostDaemonConfig

    section = ((host_document or {}).get("host") or {}).get("daemon") or {}
    return HostDaemonConfig.model_validate(dict(section))


class _Restart:
    """The gate's request to end the daemon after its own rollback.

    It stops the running server gracefully (``should_exit``, no signal), and :func:`serve`
    then exits with :data:`~beadhive.host_runtime_gate.EXIT_RESTART` (75): a real non-zero
    exit, never death by a signal. The launcher, as the attempt's parent, does not count it
    (the record is ``rolled-back`` by then) and ends with that same status. Restarting onto
    ``from`` is the supervisor's job: the adopted unit must use ``Restart=always`` (systemd)
    or ``KeepAlive: true`` (launchd), host runtime ADR Decision 4.
    """

    def __init__(self) -> None:
        self.requested = False
        self.server: Any = None

    def __call__(self) -> None:
        self.requested = True
        if self.server is not None:
            self.server.should_exit = True


def _is_frame(cfg: dict | None) -> bool:
    return bool(((cfg or {}).get("host") or {}).get("frame_id"))


def _watch_runtime(
    singleton: DaemonSingleton,
    alerts: Any,
    *,
    home: Path,
    wall: Callable[[], float] = time.time,
) -> Callable[[], None]:
    """Show *alerts* in the control record from now on, and read the crash loop once.

    Returns the periodic look: read the launcher's start history (read only) and refresh the
    control record, which then carries the alerts as they are.
    """
    from . import host_runtime_alerts

    alerts.add_listener(lambda: singleton.set_runtime(alerts.payload()))

    def look() -> None:
        alerts.observe_crash_loop(host_runtime_alerts.read_crash_loop(home, now=wall()))

    look()
    singleton.set_runtime(alerts.payload())

    def step() -> None:
        try:
            look()
        finally:
            singleton.refresh()

    return step


def _runtime_components(
    singleton: DaemonSingleton,
    *,
    home: Path,
    gate: Any = None,
    step: Callable[[], None] | None = None,
) -> list[LifespanComponent]:
    """The control-record refresh (always; *step*, from :func:`_watch_runtime`, also reads the
    crash loop) and the health gate (during a switch)."""
    from . import host_runtime_gate, host_runtime_reader

    # The refresh starts first (the earliest startup phase, first in its phase), so no other
    # component's startup delays it.
    components = [
        host_runtime_gate.periodic_component(
            "control-record-refresh",
            step or singleton.refresh,
            lambda: host_runtime_gate.refresh_period(
                host_runtime_reader.read_runtime(home).ready_timeout_s
            ),
            startup_phase=StartupPhase.TELEMETRY,
        )
    ]
    if gate is not None:
        components.append(gate.component())
    return components


def _gate(
    context: Any,
    *,
    is_ready: Callable[[], bool],
    load_inconclusive: Callable[[], bool],
    frame: bool,
    restart: _Restart,
    attempt: tuple[str, int] | None = None,
    alerts: Any = None,
) -> Any:
    from . import host_runtime_gate

    if context is None:
        return None
    return host_runtime_gate.GateRunner(
        context,
        launch=host_runtime_gate.Launch(context.home),
        is_ready=is_ready,
        load_inconclusive=load_inconclusive,
        beat=host_runtime_gate.no_in_daemon_beat if frame else None,
        request_exit=restart,
        attempt=attempt,
        alerts=alerts,
    )


#: uvicorn's exit status when its application did not start (``uvicorn.main.STARTUP_FAILURE``).
EXIT_STARTUP_FAILURE = 3


def _run_server(server: Any) -> None:
    """Run a ``uvicorn.Server`` the daemon holds itself and end the way ``uvicorn.run`` does:
    Ctrl-C ends it without a traceback, and a server whose startup failed (``started`` false,
    a lifespan startup error) exits :data:`EXIT_STARTUP_FAILURE`, never 0."""
    try:
        server.run()
    except KeyboardInterrupt:
        pass


def _exit_unless_started(server: Any) -> None:
    if not server.started:
        raise SystemExit(EXIT_STARTUP_FAILURE)


def _uvicorn_options(
    settings: HostDaemonConfig, listener_host: str, listener_port: int, shutdown_budget: float
) -> dict[str, Any]:
    options: dict[str, Any] = {
        "host": listener_host,
        "port": listener_port,
        "log_level": "info",
        "limit_concurrency": settings.http.max_connections,
        "timeout_graceful_shutdown": shutdown_budget,
        # The shared ASGI boundary must see the socket peer before any forwarded identity
        # rewrite.  It validates trusted proxy source + scheme itself.
        "proxy_headers": False,
        "timeout_keep_alive": min(5.0, settings.http.request_timeout_seconds),
        "backlog": min(settings.http.max_connections, 2_048),
        "ws_max_size": settings.terminal.client_queue_bytes,
        "ws_max_queue": min(settings.terminal.max_sessions, 32),
    }
    if settings.tls.enabled:
        options["ssl_certfile"] = str(settings.tls.certificate_file)
        options["ssl_keyfile"] = str(settings.tls.private_key_file)
        options["ssl_context_factory"] = partial(
            _secure_ssl_context, minimum_version=settings.tls.minimum_version
        )
    return options


def build_load_inconclusive_application(
    *,
    runtime: DaemonRuntime,
    components: Sequence[LifespanComponent],
    retry_load: Callable[[], dict],
    on_done: Callable[[dict | None, BaseException | None], None],
    retry_seconds: float | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    network_policy: NetworkAdmissionPolicy | None = None,
) -> Starlette:
    """The ``load-inconclusive`` daemon (host runtime ADR Decision 5, D6).

    During an unconfirmed switch a config **load** failure (HQ or SQL unreachable, transport,
    file I/O; not a schema refusal) does not end the daemon. It runs on the HOST layer only: no
    fleet layer, no HQ, no product routes, no loops. ``/health`` answers ``ready: false`` and
    everything else is refused (503). The control-record refresh and the health gate run as
    *components*. Every *retry_seconds* it retries the full load: success calls
    ``on_done(config, None)``; a failure that is not a load failure (a schema refusal) calls
    ``on_done(None, exc)``; a load failure is retried.
    """
    from . import host_runtime_gate

    retry_s = host_runtime_gate.LOAD_RETRY_S if retry_seconds is None else retry_seconds

    async def retry() -> None:
        while True:
            await sleep(retry_s)
            try:
                loaded = await asyncio.to_thread(retry_load)
            except Exception as exc:  # noqa: BLE001 - classified below
                if host_runtime_gate.is_load_failure(exc):
                    _log().warning(
                        "config still cannot be loaded (%s); load-inconclusive",
                        type(exc).__name__,
                    )
                    continue
                on_done(None, exc)
                return
            on_done(loaded, None)
            return

    @asynccontextmanager
    async def retry_lifespan(_app: Starlette):
        task = asyncio.create_task(retry(), name="config-load-retry")
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    return build_application(
        runtime=runtime,
        components=[
            *components,
            LifespanComponent(
                name="config-load-retry",
                lifespan=retry_lifespan,
                shutdown_phase=ShutdownPhase.CANCEL_PROCESSES,
            ),
        ],
        network_policy=network_policy,
        publish_ready=False,
    )


def _serve_load_inconclusive(
    *,
    singleton: DaemonSingleton,
    settings: HostDaemonConfig,
    home: Path,
    context: Any,
    frame: bool,
    shutdown_budget: float,
    retry_load: Callable[[], dict],
    restart: _Restart | None = None,
    server_factory: Callable[[Starlette, dict[str, Any]], Any] | None = None,
    attempt: tuple[str, int] | None = None,
    alerts: Any = None,
    step: Callable[[], None] | None = None,
) -> dict | None:
    """Run the ``load-inconclusive`` daemon until the config loads (its result) or the daemon
    is stopped or rolled back (``None``; *restart* says which). A schema refusal on a retry is
    raised."""
    from .daemon_network import SecureNetworkAdmissionPolicy

    restart = restart if restart is not None else _Restart()
    runtime = DaemonRuntime(shutdown_budget=shutdown_budget)
    runtime.not_ready_reason = "load-inconclusive: its config could not be loaded"
    runtime.alerts = alerts
    outcome: dict[str, Any] = {}
    server: dict[str, Any] = {}

    def on_done(loaded: dict | None, error: BaseException | None) -> None:
        outcome.update(config=loaded, error=error)
        if "server" in server:
            server["server"].should_exit = True

    gate = _gate(
        context,
        is_ready=lambda: False,
        load_inconclusive=lambda: True,
        frame=frame,
        restart=restart,
        attempt=attempt,
        alerts=alerts,
    )
    application = build_load_inconclusive_application(
        runtime=runtime,
        components=_runtime_components(singleton, home=home, gate=gate, step=step),
        retry_load=retry_load,
        on_done=on_done,
        network_policy=SecureNetworkAdmissionPolicy(settings),
    )
    options = _uvicorn_options(settings, settings.bind, settings.port, shutdown_budget)
    if server_factory is None:
        import uvicorn

        def server_factory(app: Starlette, kwargs: dict[str, Any]) -> Any:
            return uvicorn.Server(uvicorn.Config(app, **kwargs))

    server["server"] = server_factory(application, options)
    restart.server = server["server"]
    _run_server(server["server"])
    restart.server = None
    if outcome.get("error") is not None:
        raise outcome["error"]
    if restart.requested:
        return None
    _exit_unless_started(server["server"])
    return outcome.get("config")


def _loop_unavailable(
    alerts: Any, code: str, what: str, exc: BaseException, configured: bool | None
) -> None:
    """A loop that could not be built: logged always; alerted unless it was not configured."""
    _log().warning(
        "%s could not be built (%s: %s); the daemon runs without it", what, type(exc).__name__, exc
    )
    if alerts is None or configured is False:
        return
    from .host_runtime_alerts import WARNING, Alert

    known = "" if configured else " (whether it is configured could not be read either)"
    alerts.raise_alert(
        Alert(
            code=code,
            severity=WARNING,
            message=f"{what} is configured but could not be built ({type(exc).__name__}){known}; "
            "the daemon runs without it until it restarts",
        )
    )


def _tenure_configured(cfg: dict | None) -> bool | None:
    """Whether *cfg* turns the elected-tenure cache on for a SQL-HQ host (``None``: unknown)."""
    try:
        from .hq_tenure_cache import enabled

        hq = (cfg or {}).get("hq") or {}
        return bool((hq.get("sql") or {}).get("enabled") is True and enabled(cfg or {}))
    except Exception:  # noqa: BLE001 - unknown, alerted as if configured
        return None


def _tenure_loop(cfg: dict | None = None, alerts: Any = None) -> Any:
    """The elected-tenure cache refresher (trust-profiles ADR section 3, bh-ofszz) when this
    host reads SQL HQ with ``hq.tenure_cache`` on; ``None`` otherwise. Never refuses startup:
    without it commands fall back to one HQ read each. A refresher that is configured (by the
    loaded *cfg*) but cannot be built is logged and raises ``tenure-loop-unavailable``."""
    from .host_runtime_alerts import TENURE_LOOP_UNAVAILABLE
    from .hq_tenure_refresh import TenureLoop, build_refresher

    try:
        refresher = build_refresher()
    except Exception as exc:  # noqa: BLE001 - the cache is an optimisation, never a startup gate
        _loop_unavailable(
            alerts,
            TENURE_LOOP_UNAVAILABLE,
            "the elected-tenure cache refresher",
            exc,
            _tenure_configured(cfg),
        )
        return None
    return None if refresher is None else TenureLoop(refresher)


def _sync_loop(cfg: dict | None = None, alerts: Any = None) -> Any:
    """The ``hive.sync`` loop (trust-profiles ADR section 5, bh-midl0) when any registered hive
    has auto-push or auto-pull on; ``None`` otherwise. Never refuses startup: without it state
    moves only inside verbs, as before. It is decided from the already-loaded *cfg* (no second
    load); a loop that is configured but cannot be built is logged and raises
    ``sync-loop-unavailable``."""
    from .hive_sync_loop import SyncLoopComponent, build_loop, configured
    from .host_runtime_alerts import SYNC_LOOP_UNAVAILABLE

    try:
        loop = build_loop(cfg=cfg)
    except Exception as exc:  # noqa: BLE001 - background sync is never a startup gate
        try:
            known: bool | None = configured(cfg)
        except Exception:  # noqa: BLE001 - unknown, alerted as if configured
            known = None
        _loop_unavailable(alerts, SYNC_LOOP_UNAVAILABLE, "the hive.sync loop", exc, known)
        return None
    return None if loop is None else SyncLoopComponent(loop)


def serve(
    *,
    state_broker_factory: Callable[..., Any],
    settings: HostDaemonConfig | None = None,
    listener_host: str | None = None,
    listener_port: int | None = None,
    shutdown_budget: float | None = None,
) -> None:
    """Run the configured daemon, acquiring its singleton before Uvicorn can bind.

    During an unconfirmed release switch whose ``to`` this daemon runs (host runtime ADR
    Decision 5), a config load failure keeps the daemon up but not ready (``load-inconclusive``,
    :func:`build_load_inconclusive_application`) until the config loads, and the health gate
    (:mod:`beadhive.host_runtime_gate`) judges the release. The control record is refreshed
    periodically in every mode, for the launcher's liveness rule.
    """
    from . import host_runtime_gate
    from .config_schema import BeadhiveConfig
    from .daemon_config import HostDaemonConfig, validate_for_listener_startup
    from .host_runtime_alerts import RuntimeAlerts

    # Read once and removed, so no subprocess inherits the launcher's attempt; kept for the
    # gate of the full daemon after a load-inconclusive hold too.
    attempt = host_runtime_gate.take_launched_attempt()
    alerts = RuntimeAlerts()
    raw_config: dict[str, Any] | None = None
    load_failure: BaseException | None = None
    home = _host_runtime_home()
    context = None
    if settings is None:
        context = _switch_context(home)
        try:
            raw_config = config.load()
        except Exception as exc:
            if context is None or not host_runtime_gate.is_load_failure(exc):
                raise
            load_failure = exc
            # The HOST layer only (D6). If even it cannot be read, the daemon fails as before.
            raw_config = config.load_host()
            settings = _host_layer_settings(raw_config)
        else:
            settings = BeadhiveConfig.model_validate(raw_config).host.daemon
    if not isinstance(settings, HostDaemonConfig):
        raise TypeError("settings must be a HostDaemonConfig")

    def effective(base: HostDaemonConfig) -> HostDaemonConfig:
        if listener_host is None and listener_port is None:
            return base
        values = base.model_dump()
        if listener_host is not None:
            values["bind"] = listener_host
        if listener_port is not None:
            values["port"] = listener_port
        return HostDaemonConfig.model_validate(values)

    settings = effective(settings)
    validate_for_listener_startup(settings)
    budget = settings.shutdown.graceful_seconds if shutdown_budget is None else shutdown_budget
    if not 0 < budget < float("inf"):
        raise ListenerConfigurationError("shutdown budget must be finite and greater than zero")
    loops: tuple[Any, Any, Any, Any, Any] = (None, None, None, None, None)
    if load_failure is None:
        loops = _loops(settings, raw_config, alerts)
    key = DaemonKey.current()
    singleton = DaemonSingleton.acquire(
        key, listener_host=settings.bind, listener_port=settings.port
    )
    from . import process_versions

    # The release this daemon actually runs, for `bh doctor` / `bh host eligible` (bh-3n5p1h).
    process_versions.record("host-daemon", home=Path(key.bh_home))
    restart = _Restart()
    try:
        step = _watch_runtime(singleton, alerts, home=home)
        if load_failure is not None:
            _log().warning(
                "config could not be loaded during an unconfirmed release switch (%s): "
                "running on the HOST layer only, not ready (load-inconclusive)",
                type(load_failure).__name__,
            )
            loaded = _serve_load_inconclusive(
                singleton=singleton,
                settings=settings,
                home=home,
                context=context,
                frame=_is_frame(raw_config),
                shutdown_budget=budget,
                retry_load=config.load,
                restart=restart,
                attempt=attempt,
                alerts=alerts,
                step=step,
            )
            if loaded is None:  # stopped, or rolled back by the gate
                _exit_if_restart(restart)
                return
            raw_config = loaded
            settings = effective(BeadhiveConfig.model_validate(raw_config).host.daemon)
            validate_for_listener_startup(settings)
            budget = (
                settings.shutdown.graceful_seconds if shutdown_budget is None else shutdown_budget
            )
            # No refresh gap while the full daemon starts: refresh now, and the refresh
            # component is the first to start in the full daemon too.
            singleton.relisten(settings.bind, settings.port)
            singleton.refresh()
            loops = _loops(settings, raw_config, alerts)
            context = _switch_context(home)
        failover_loop, release_catalog_loop, intake_discovery_loop, tenure_loop, sync_loop = loops
        # Lazy so importing/running ordinary CLI and stdio paths remains daemon-independent.
        import uvicorn

        runtime = DaemonRuntime(shutdown_budget=budget)
        runtime.alerts = alerts
        gate = _gate(
            context,
            is_ready=lambda: runtime.ready,
            load_inconclusive=lambda: False,
            frame=_is_frame(raw_config),
            restart=restart,
            attempt=attempt,
            alerts=alerts,
        )
        if gate is None:
            # No unconfirmed switch for this daemon to judge (for example confirmed while the
            # load-inconclusive hold ran, whose gate was cancelled before it could see that):
            # a held-max alert from the hold is over.
            from .host_runtime_alerts import HELD_MAX

            alerts.clear(HELD_MAX)
        if gate is not None:
            # Report `ready` the moment it is published, not at the gate's next look.
            runtime.add_ready_listener(gate.on_ready)
        application = build_product_application(
            runtime=runtime,
            control_record=singleton.record,
            listener_host=settings.bind,
            listener_port=settings.port,
            allowed_origin=os.environ.get("BH_OPERATOR_UI_ORIGIN") or None,
            cfg=raw_config,
            settings=settings,
            state_broker_factory=state_broker_factory,
            failover_loop=failover_loop,
            release_catalog_loop=release_catalog_loop,
            intake_discovery_loop=intake_discovery_loop,
            host_runtime_components=_runtime_components(singleton, home=home, gate=gate, step=step),
            tenure_loop=tenure_loop,
            sync_loop=sync_loop,
        )
        if failover_loop is not None:
            application.state.director_failover = failover_loop
        options = _uvicorn_options(settings, settings.bind, settings.port, budget)
        if gate is None:
            uvicorn.run(application, **options)
        else:
            # A handle on the server, so the gate's restart request can stop it.
            server = uvicorn.Server(uvicorn.Config(application, **options))
            restart.server = server
            _run_server(server)
            _exit_if_restart(restart)
            _exit_unless_started(server)
    finally:
        # Outer lifespan normally completes first.  This idempotent fallback also covers bind,
        # import, startup, and signal failures before/around lifespan entry.
        singleton.release()
        process_versions.forget("host-daemon", home=Path(key.bh_home))


def _exit_if_restart(restart: _Restart) -> None:
    """End with :data:`~beadhive.host_runtime_gate.EXIT_RESTART` (75) after the gate's own
    rollback; ``serve``'s ``finally`` still releases the singleton first."""
    if restart.requested:
        from .host_runtime_gate import EXIT_RESTART

        raise SystemExit(EXIT_RESTART)


def _loops(
    settings: HostDaemonConfig, raw_config: dict | None, alerts: Any = None
) -> tuple[Any, Any, Any, Any, Any]:
    """The opt-in product loops. Built only once the full config has loaded: a
    ``load-inconclusive`` daemon runs none of them."""
    failover_loop = _failover_loop(settings, raw_config)
    # Programmatic callers that pass typed settings carry no HQ config section: nothing to run.
    release_catalog_loop = _release_catalog_loop(raw_config or {})
    intake_discovery_loop = _intake_discovery_loop(raw_config or {})
    tenure_loop = _tenure_loop(raw_config, alerts)
    sync_loop = _sync_loop(raw_config, alerts)
    return failover_loop, release_catalog_loop, intake_discovery_loop, tenure_loop, sync_loop
