"""The plugin side of bh-plugin/1: serve existing Python provider objects over a channel.

Stdlib only. A plugin author hands :class:`PluginServer` the provider objects they already have
(a ``worktree.manager@1`` implementation, a ``beadlog.readers`` reader, a lifecycle subscriber),
unchanged, and calls :func:`serve_stdio`. The rules it keeps are those of
``docs/schemas/wire/README.md`` under "bh-plugin/1":

* **Full duplex.** Input is read by a thread (:class:`~beadhive_plugin_sdk.wire.ReadAhead`), so a
  pending write never stops it reading; credit and ``$/cancel`` apply as they arrive.
* **Shutdown.** ``shutdown`` is answered and the server then waits for EOF and returns 0; EOF at
  any other time also ends it quietly with 0.
* **Valid Unicode only.** A reply that cannot be encoded (a string with a lone surrogate) is
  replaced by a -32603 error and never reaches the wire. A path travels by the canonical
  escape of :func:`~beadhive_plugin_sdk.wire.path_to_wire`.
* **Refusals name the field.** An argument the port does not accept is -32602, raised before
  the provider runs, with the failing member in the message (``spec.identity: required``).
* **stdout is protocol only.** :func:`serve_stdio` points file descriptor 1 at stderr for the
  provider's own output and keeps the real stdout for the protocol.
"""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import itertools
import os
import sys
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from beadhive_plugin_sdk.ports import PortSpec, check_refinements, refine
from beadhive_plugin_sdk.wire import (
    CANCELLED,
    DEFAULT_BATCH,
    DEFAULT_WINDOW,
    INCOMPATIBLE,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MAX_BATCH,
    MAX_WINDOW,
    METHOD_NOT_FOUND,
    NOT_INITIALIZED,
    NOTHING,
    PORT_ERROR,
    PROTOCOL,
    UNKNOWN_TARGET,
    Channel,
    ProtocolError,
    ReadAhead,
    StdioChannel,
    WireValueError,
    bounded,
    fail,
    from_wire,
    note,
    ok,
    path_from_wire,
    protocol_attributes,
    protocol_methods,
    signature_members,
    to_wire,
)

__all__ = [
    "HostCallError",
    "PluginServer",
    "ReadRequest",
    "ReplyEncodeError",
    "ServedMethods",
    "ServedPort",
    "serve_stdio",
]


@dataclass(frozen=True)
class ReadRequest:
    """One ``reader/read`` as a reader sees it: ``root``, ``options`` and the previous ``cursor``.

    The same three members as ``beadlog_sources.readers.ReadRequest``. Pass
    ``request_factory=`` to :class:`PluginServer` to hand a reader that class instead.
    """

    root: Path
    options: Mapping[str, Any] = field(default_factory=dict)
    cursor: Any = None


class ReplyEncodeError(Exception):
    """A provider's result (or a reader item) has no wire form.

    Distinct from :class:`WireValueError` on purpose: it arises after the provider has run, so
    it crosses as -32603 (it may follow an effect), never as -32602 (a refusal before any).
    """


class ArgumentRefused(WireValueError):
    """The port refused a call's arguments before the provider ran (-32602).

    Only this subclass crosses as -32602. A plain :class:`WireValueError` raised by the provider
    itself (a ``reverse()`` parameter with no wire form, say) happens after effects may have run,
    so it is a typed port error, never an invalid-params refusal.
    """


class _Cancelled(BaseException):
    """The current host request was cancelled. A BaseException, so a provider's
    ``except Exception`` cannot swallow it."""


class _HostGone(BaseException):
    """The host closed the plugin's stdin."""


class HostCallError(RuntimeError):
    """The host answered a reverse request with an error; ``code`` and ``kind`` survive."""

    def __init__(self, code: int, message: str, kind: str | None) -> None:
        super().__init__(message)
        self.code = code
        self.kind = kind


@dataclass
class _Stream:
    credit: int


@dataclass
class ServedPort:
    """A capability port (a :class:`PortSpec`) served by an unchanged Python provider."""

    port: PortSpec
    provider: Any

    def __post_init__(self) -> None:
        check_refinements(self.port)
        self._checks: dict[str, Callable[[Any, str], None]] = {
            name: _refinement(name, keywords) for name, keywords in self.port.refinements.items()
        }

    @property
    def ref(self) -> str:
        return self.port.ref

    def methods(self) -> list[str]:
        return protocol_methods(self.port.protocol)

    def attributes(self) -> dict[str, Any]:
        names = protocol_attributes(self.port.protocol)
        fields = [item.name for item in dataclasses.fields(self.port.attributes)]
        if sorted(names) != sorted(fields):
            raise TypeError(
                f"{self.ref}: the Protocol's properties {names} differ from the fields of "
                f"{self.port.attributes.__qualname__} {fields}"
            )
        return {name: to_wire(getattr(self.provider, name)) for name in fields}

    def decode(self, method: str, args: Mapping[str, Any]) -> list[Any]:
        """The positional values of one call, or a :class:`WireValueError` naming the member.

        Nothing here runs the provider: an effect must never precede a refusal.
        """
        members = signature_members(vars(self.port.protocol)[method])
        unknown = sorted(set(args) - {name for name, _, _ in members})
        if unknown:
            raise WireValueError(f"{method}: unknown arguments {unknown}")
        values: list[Any] = []
        for name, annotation, default in members:
            if name in args:
                value = from_wire(args[name], annotation, self.port.bindings, name, self._checks)
                values.append(value)
            elif default is not inspect.Parameter.empty:
                values.append(default)
            else:
                raise WireValueError(f"{method}: {name}: required")
        return values

    def call(self, method: str, args: Mapping[str, Any]) -> Any:
        try:
            values = self.decode(method, args)  # a refusal here is -32602, before any effect
        except ArgumentRefused:
            raise
        except WireValueError as exc:
            raise ArgumentRefused(str(exc)) from exc
        result = getattr(self.provider, method)(*values)
        try:
            return to_wire(result)
        except WireValueError as exc:  # the provider already ran: -32603, not -32602
            raise ReplyEncodeError(f"{method}: the result has no wire form: {exc}") from exc

    def error(self, exc: BaseException) -> dict[str, Any] | None:
        """The ``data`` of a typed port error, ``None`` for an exception the port does not type."""
        for declared in self.port.errors:
            if isinstance(exc, declared):
                members = signature_members(declared.__init__)
                try:
                    fields = {name: to_wire(getattr(exc, name)) for name, _, _ in members}
                except Exception as problem:  # noqa: BLE001 - whatever the fields do
                    raise ReplyEncodeError(
                        f"the {declared.__name__} error has fields with no wire form: {problem}"
                    ) from problem
                return {"kind": declared.__name__, "fields": fields}
        return None


def _refinement(name: str, keywords: Mapping[str, Any]) -> Callable[[Any, str], None]:
    def check(raw: Any, where: str) -> None:
        refine(raw, keywords, where, name)

    return check


@dataclass
class ServedMethods:
    """A capability served from plain functions of the JSON ``args`` (no port description)."""

    ref: str
    functions: Mapping[str, Callable[[Mapping[str, Any]], Any]]
    attribute_values: Mapping[str, Any] = field(default_factory=dict)

    def methods(self) -> list[str]:
        return list(self.functions)

    def attributes(self) -> dict[str, Any]:
        return dict(self.attribute_values)

    def call(self, method: str, args: Mapping[str, Any]) -> Any:
        return self.functions[method](args)

    def error(self, exc: BaseException) -> dict[str, Any] | None:
        return None


def _member(params: Mapping[str, Any], name: str, kind: type | tuple[type, ...] = object) -> Any:
    """``params[name]``, refused naming the member when it is absent or of the wrong type."""
    if name not in params:
        raise WireValueError(f"{name}: required")
    value = params[name]
    if not isinstance(value, kind):
        raise WireValueError(f"{name}: wrong type")
    return value


def _items(artifact: Any) -> Any:
    """The JSON form of one reader item: its ``to_json()``, or the mapping itself."""
    to_json = getattr(artifact, "to_json", None)
    return to_json() if callable(to_json) else artifact


class PluginServer:
    """The plugin side of bh-plugin/1, serving Python objects over one channel.

    It answers host requests in arrival order. Its input is read by a thread
    (:class:`ReadAhead`), so a pending write never stops it reading: before each batch it
    applies whatever credit and ``$/cancel`` have arrived, and it blocks only when its window
    is spent or it waits for its own reverse request. A host request that arrives meanwhile is
    queued until the current one is answered. ``serve(..., read_ahead=False)`` reads only when
    it blocks; tests use it to drive the server synchronously.

    ``manifest`` is the exact bytes of the installed ``manifest.json`` (or its path): their
    sha256 answers ``initialize``, and the host refuses a plugin whose digest differs.
    ``capabilities`` maps a ``name@major`` reference to a :class:`ServedPort` or
    :class:`ServedMethods`; ``readers`` maps a reader name to an object with ``version``,
    ``categories`` and ``read(request)``; ``subscriptions`` maps a subscription id to a
    ``handler(event, context)``.
    """

    def __init__(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        manifest: bytes | os.PathLike[str],
        capabilities: Mapping[str, ServedPort | ServedMethods] | None = None,
        readers: Mapping[str, Any] | None = None,
        subscriptions: Mapping[str, Callable[[str, dict[str, Any]], None]] | None = None,
        plugin_kernel_major: int = 1,
        request_factory: Callable[[Path, Mapping[str, Any], Any], Any] = ReadRequest,
    ) -> None:
        self.plugin_id = plugin_id
        self.plugin_version = plugin_version
        self.manifest = manifest if isinstance(manifest, bytes) else Path(manifest).read_bytes()
        self.capabilities = dict(capabilities or {})
        self.readers = dict(readers or {})
        self.subscriptions = dict(subscriptions or {})
        self.plugin_kernel_major = plugin_kernel_major
        self.request_factory = request_factory
        #: The reverse methods the host offered in ``initialize`` (today only ``host/judge``).
        self.host_methods: frozenset[str] = frozenset()
        #: The ``config`` object the host sent in ``initialize``.
        self.config: dict[str, Any] = {}
        self._initialized = False
        self._channel: Channel | None = None
        self._inbox: deque[dict[str, Any]] = deque()
        self._streams: dict[int, _Stream] = {}
        self._cancelled: set[int] = set()
        self._responses: dict[int, dict[str, Any]] = {}
        self._reverse_ids = itertools.count(1)
        self._current: int | None = None

    # -- the loop ------------------------------------------------------------------------------

    def serve(self, channel: Channel, *, read_ahead: bool = True) -> int:
        """Answer requests until ``shutdown`` or EOF; returns the process exit status (0)."""
        if read_ahead and not isinstance(channel, ReadAhead):
            channel = ReadAhead(channel)
        self._channel = channel
        while True:
            message = self._inbox.popleft() if self._inbox else channel.recv()
            if message is None:
                return 0  # EOF: the host went away
            if "method" not in message or "id" not in message:
                continue  # a stale credit, cancel or response, or a $/log: nothing waits on it
            rid = message["id"]
            if message.get("method") == "shutdown":
                channel.send(ok(rid, None))
                # shutdown is followed by EOF: wait for it, so the input thread ends first.
                while channel.recv() is not None:
                    pass
                return 0
            self._current = rid
            try:
                reply = self._dispatch(message)
            except _HostGone:
                return 0
            finally:
                self._current = None
                self._cancelled.discard(rid)
            try:
                channel.send(reply)
            except WireValueError as exc:
                # A reply with no wire form (a non-path string that is not valid Unicode, such
                # as a name derived from a non-UTF-8 path) fails closed, never as a surrogate.
                channel.send(fail(rid, INTERNAL_ERROR, f"the reply has no wire form: {exc}"))

    def _pump(self) -> None:
        """Read one message while busy (blocking), applying it."""
        assert self._channel is not None
        self._apply(self._channel.recv())

    def _drain(self) -> None:
        """Apply every message that has already arrived, without blocking."""
        poll = getattr(self._channel, "poll", None)
        if poll is None:
            return
        while (message := poll()) is not NOTHING:
            self._apply(message)

    def _apply(self, message: dict[str, Any] | None) -> None:
        """Apply one message read while busy: notifications at once, new requests held."""
        if message is None:
            raise _HostGone
        method = message.get("method")
        params = message.get("params") or {}
        if method is None:
            if isinstance(message.get("id"), int):
                self._responses[message["id"]] = message
        elif "id" in message:
            self._inbox.append(message)
        elif method == "reader/credit":
            stream = self._streams.get(params.get("request"))
            batches = params.get("batches")
            if stream is not None and isinstance(batches, int) and batches >= 1:
                stream.credit += batches
        elif method == "$/cancel":
            if isinstance(params.get("id"), int):
                self._cancelled.add(params["id"])

    def _check_cancelled(self) -> None:
        if self._current is not None and self._current in self._cancelled:
            raise _Cancelled

    # -- reverse calls -------------------------------------------------------------------------

    def reverse(self, method: str, params: dict[str, Any]) -> Any:
        """Send one plugin-to-host request scoped to the current host request; wait for it.

        Only methods the host offered in ``initialize`` may be called (:class:`HostCallError`
        -32601 otherwise), and only while serving a host request. A cancel of the carrying
        request ends the wait.
        """
        assert self._channel is not None
        if self._current is None:
            raise ProtocolError("a reverse request needs an outstanding host request")
        if method not in self.host_methods:
            raise HostCallError(METHOD_NOT_FOUND, f"the host does not serve {method}", None)
        rid = next(self._reverse_ids)
        message = {"jsonrpc": "2.0", "id": rid, "method": method}
        message["params"] = {"request": self._current, **params}
        self._channel.send(message)
        while rid not in self._responses:
            self._check_cancelled()
            self._pump()
        reply = self._responses.pop(rid)
        if "error" in reply:
            error = reply["error"]
            kind = (error.get("data") or {}).get("kind")
            raise HostCallError(error.get("code", 0), error.get("message", ""), kind)
        return reply.get("result")

    # -- dispatch ------------------------------------------------------------------------------

    def _dispatch(self, message: dict[str, Any]) -> dict[str, Any]:
        rid, method = message["id"], message.get("method")
        params = message.get("params") or {}
        if message.get("jsonrpc") != "2.0" or not isinstance(params, dict):
            return fail(rid, INVALID_REQUEST, "not a JSON-RPC 2.0 request")
        if method == "initialize":
            return self._initialize(rid, params)
        if method == "ping":
            return ok(rid, params)
        if not self._initialized:
            return fail(rid, NOT_INITIALIZED, "initialize first")
        try:
            if method == "capability/call":
                return self._call(rid, params)
            if method == "reader/read":
                return self._read(rid, params)
            if method == "reader/header-options":
                return self._header_options(rid, params)
            if method == "lifecycle/deliver":
                return self._deliver(rid, params)
        except _Cancelled:
            return fail(rid, CANCELLED, "cancelled")
        except WireValueError as exc:
            return fail(rid, INVALID_PARAMS, f"invalid params: {exc}")
        return fail(rid, METHOD_NOT_FOUND, f"unknown method {method!r}")

    def _initialize(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("protocol") != PROTOCOL:
            return fail(rid, INCOMPATIBLE, f"protocol {params.get('protocol')!r} != {PROTOCOL}")
        host = params.get("host")
        kernel = str((host if isinstance(host, dict) else {}).get("plugin_kernel", ""))
        if kernel.split(".", 1)[0] != str(self.plugin_kernel_major):
            return fail(rid, INCOMPATIBLE, f"plugin kernel major {kernel!r} is not supported")
        self.host_methods = frozenset(params.get("host_methods") or ())
        self.config = dict(params.get("config") or {})
        self._initialized = True
        serves: dict[str, Any] = {
            "capabilities": [
                {
                    "capability": ref,
                    "methods": sorted(served.methods()),
                    "attributes": served.attributes(),
                }
                for ref, served in sorted(self.capabilities.items())
            ],
            "readers": [
                {
                    "name": name,
                    "version": str(reader.version),
                    "categories": [str(category) for category in reader.categories],
                    "header_options": hasattr(reader, "header_options"),
                }
                for name, reader in sorted(self.readers.items())
            ],
            "subscriptions": sorted(self.subscriptions),
        }
        return ok(
            rid,
            {
                "protocol": PROTOCOL,
                "plugin_id": self.plugin_id,
                "plugin_version": self.plugin_version,
                "manifest_sha256": hashlib.sha256(self.manifest).hexdigest(),
                "serves": serves,
            },
        )

    def _call(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        ref = _member(params, "capability", str)
        method = _member(params, "method", str)
        args = _member(params, "args", dict)
        served = self.capabilities.get(ref)
        if served is None or method not in served.methods():
            return fail(rid, UNKNOWN_TARGET, f"{ref} does not serve {method!r}")
        try:
            value = served.call(method, args)
        except ArgumentRefused:
            raise
        except ReplyEncodeError as exc:
            return fail(rid, INTERNAL_ERROR, str(exc))
        except Exception as exc:  # noqa: BLE001 - every port failure crosses as a typed error
            try:
                data = served.error(exc) or {"kind": type(exc).__name__}
            except ReplyEncodeError as encode:
                return fail(rid, INTERNAL_ERROR, str(encode))
            return fail(rid, PORT_ERROR, str(exc), data)
        return ok(rid, {"value": value})

    def _read(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        name = _member(params, "reader", str)
        reader = self.readers.get(name)
        if reader is None:
            return fail(rid, UNKNOWN_TARGET, f"no reader {name!r}")
        batch_size = bounded(params, "batch", DEFAULT_BATCH, MAX_BATCH)
        window = bounded(params, "window", DEFAULT_WINDOW, MAX_WINDOW)
        options = _member(params, "options", dict)
        try:
            root = path_from_wire(_member(params, "root"))
        except WireValueError as exc:
            raise WireValueError(f"root: {exc}") from exc
        request = self.request_factory(Path(root), options, params.get("cursor"))
        stream = self._streams[rid] = _Stream(credit=window)
        count = 0
        batch: list[Any] = []
        try:
            for artifact in reader.read(request):
                batch.append(_items(artifact))
                count += 1
                if len(batch) == batch_size:
                    self._emit(rid, stream, batch)
                    batch = []
            if batch:
                self._emit(rid, stream, batch)
        except ReplyEncodeError as exc:  # an item with no wire form: -32603, not a typed error
            return fail(rid, INTERNAL_ERROR, str(exc))
        except Exception as exc:  # noqa: BLE001 - a reader failure ends the stream, typed
            return fail(rid, PORT_ERROR, str(exc), {"kind": type(exc).__name__})
        finally:
            del self._streams[rid]
        return ok(rid, {"count": count})

    def _emit(self, rid: int, stream: _Stream, items: list[Any]) -> None:
        """Send one batch, spending one credit; with none left, wait for ``reader/credit``."""
        assert self._channel is not None
        self._drain()
        self._check_cancelled()
        while stream.credit == 0:
            self._pump()
            self._check_cancelled()
        stream.credit -= 1
        try:
            self._channel.send(note("reader/items", {"request": rid, "items": items}))
        except WireValueError as exc:
            raise ReplyEncodeError(f"a reader item has no wire form: {exc}") from exc

    def _header_options(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        name = _member(params, "reader", str)
        reader = self.readers.get(name)
        if reader is None:
            return fail(rid, UNKNOWN_TARGET, f"no reader {name!r}")
        options = _member(params, "options", dict)
        function = getattr(reader, "header_options", None)
        try:
            return ok(rid, dict(function(options)) if function else dict(options))
        except Exception as exc:  # noqa: BLE001 - a failing reader must not end the plugin
            return fail(rid, PORT_ERROR, str(exc), {"kind": type(exc).__name__})

    def _deliver(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        subscription = _member(params, "subscription_id", str)
        handler = self.subscriptions.get(subscription)
        if handler is None:
            return fail(rid, UNKNOWN_TARGET, f"no subscription {subscription!r}")
        event = _member(params, "event", str)
        context = _member(params, "context", dict)
        try:
            handler(event, context)
        except Exception as exc:  # noqa: BLE001 - a failing subscriber must not end the plugin
            return fail(rid, PORT_ERROR, str(exc), {"kind": type(exc).__name__})
        return ok(rid, {})


# -- the process entry point ---------------------------------------------------------------------


def serve_stdio(server: PluginServer) -> int:
    """Serve ``server`` on this process's stdin and stdout; the value to ``sys.exit``.

    stdout carries only protocol messages: the protocol keeps a private copy of the original
    stdout, and file descriptor 1 (and ``sys.stdout``) then point at stderr, so a provider's
    ``print`` or a child process it starts can never corrupt the stream. Symmetrically the
    protocol keeps a private copy of stdin, and file descriptor 0 (and ``sys.stdin``) point at
    ``os.devnull``, so a child process the provider starts cannot steal protocol bytes. A
    malformed line from the host ends the server with status 1 and a line on stderr (the host
    never sends one).
    """
    wire_in = os.fdopen(os.dup(0), "rb")
    wire_out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    sys.stdin = open(os.devnull, encoding="utf-8")  # noqa: SIM115 - lives for the process
    try:
        return server.serve(StdioChannel(wire_in, wire_out))
    except (WireValueError, ProtocolError) as exc:
        print(f"bh-plugin: {server.plugin_id}: {exc}", file=sys.stderr)
        return 1
