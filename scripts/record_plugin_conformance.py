#!/usr/bin/env python3
"""Record or check the bh-plugin/1 conformance fixtures of the latest wire release (bh-352g4t).

``plugin-conformance-v1.json`` (``urn:beadhive:wire-fixtures:plugin-conformance:1``) holds
recorded bh-plugin/1 sessions with today's in-process Python providers on the plugin side:

* ``worktree-manager-native``: the built-in ``worktree.manager@1`` provider,
  ``beadhive_worktrees.NativeGitWorktreeManager``, against a real repository;
* ``beadlog-reader-docs`` and ``beadlog-reader-git``: the ``docs`` and ``git`` entries of the
  ``beadlog.readers`` group, read from a repository built from the fixture's own recipe;
* ``host-judge-deterministic``: the reverse ``host/judge`` call, answered on the host side by
  today's ``beadlog_sources.judges.DeterministicJudge`` (the plugin side is a probe).

It also holds the path cases of the non-UTF-8 escape rule. The rules these fixtures pin
(reverse calls, the ``reader/read`` credit window, the path escape) are in
``docs/schemas/wire/README.md`` under "bh-plugin/1".

This module is also the reference implementation those rules are tested against: a plugin
server that serves Python port objects, a host session that serves reverse requests while it
waits, the path codec and a payload codec driven by the same port ``Protocol`` that
``scripts/generate_plugin_wire_schemas.py`` publishes. It is test and recording code: the
product host (P2) and the plugin SDK are separate beads and do not import it.

Usage::

    uv run python scripts/record_plugin_conformance.py          # rewrite the fixture file
    uv run python scripts/record_plugin_conformance.py --check  # record twice, refuse drift
    python scripts/record_plugin_conformance.py --serve NAME    # one reference plugin on stdio

Rewrite the file only while the latest wire release is unpublished on your branch.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import collections.abc
import dataclasses
import hashlib
import importlib.util
import inspect
import itertools
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import typing
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import Any, BinaryIO

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "docs" / "schemas" / "wire"
ARTIFACT_ID = "urn:beadhive:wire-fixtures:plugin-conformance:1"
FILENAME = "plugin-conformance-v1.json"
PROTOCOL = "bh-plugin/1"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
PORT_ERROR = -32001
INCOMPATIBLE = -32002
NOT_INITIALIZED = -32003
CANCELLED = -32004
UNKNOWN_TARGET = -32005

#: ``reader/read`` defaults when the host omits ``batch`` / ``window``, and their schema bounds.
DEFAULT_BATCH = 256
DEFAULT_WINDOW = 8
MAX_BATCH = 10000
MAX_WINDOW = 1024

#: Reverse (plugin-to-host) request methods a host may offer in ``initialize``.
HOST_METHODS = ("host/judge",)

#: The scripted host's identity in every recorded ``initialize`` (fixture constants).
FIXTURE_HOST = {"beadhive": "0.42.6", "plugin_kernel": "1.0.0", "wire_release": "2.39.0"}
ROOT_TOKEN = "${ROOT}"
TEXT_TOKEN = "<text>"
#: How long one in-process channel waits before declaring the peer hung (a deadlock guard).
CHANNEL_TIMEOUT_SECONDS = 120.0


def _generator() -> types.ModuleType:
    """``scripts/generate_plugin_wire_schemas.py``: the ports and their Protocol walkers."""
    name = "generate_plugin_wire_schemas"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# -- paths: the non-UTF-8 escape ---------------------------------------------------------------


class WireValueError(ValueError):
    """A value that has no wire form, or a wire value the receiver refuses (-32602)."""


class WirePathError(WireValueError):
    """A path the escape rule refuses."""


def path_to_wire(path: str | bytes | os.PathLike[Any]) -> str | dict[str, str]:
    """A filesystem path as its bh-plugin/1 wire value.

    The path's OS bytes (``os.fsencode``: the raw bytes on POSIX, the WTF-8 form of the UTF-16
    path on Windows) travel as a JSON string when they are valid UTF-8, and only otherwise as
    ``{"bytes": <padded RFC 4648 base64 of those bytes>}``. The form is canonical: a sender
    never escapes a path that a string can carry.
    """
    raw = os.fsencode(path)
    if b"\0" in raw:
        raise WirePathError("a path cannot contain NUL")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return {"bytes": base64.b64encode(raw).decode("ascii")}


def path_from_wire(value: Any) -> str:
    """The OS path (``os.fsdecode`` of its bytes) of a wire value; refuses a non-canonical one."""
    if isinstance(value, str):
        try:
            raw = value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise WirePathError(
                "a path string must be valid Unicode; escape a non-UTF-8 path as {'bytes': ...}"
            ) from exc
    elif isinstance(value, Mapping) and set(value) == {"bytes"} and isinstance(value["bytes"], str):
        try:
            raw = base64.b64decode(value["bytes"], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise WirePathError("bytes must be padded RFC 4648 base64") from exc
        if base64.b64encode(raw).decode("ascii") != value["bytes"]:
            raise WirePathError("bytes must be canonical padded RFC 4648 base64")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            raise WirePathError("a valid UTF-8 path travels as a string, never escaped")
    else:
        raise WirePathError("a path is a string or {'bytes': <base64>}")
    if not raw:
        raise WirePathError("a path cannot be empty")
    if b"\0" in raw:
        raise WirePathError("a path cannot contain NUL")
    return os.fsdecode(raw)


# -- framing -----------------------------------------------------------------------------------


def encode_message(message: Mapping[str, Any]) -> bytes:
    """One NDJSON line. Refuses a lone surrogate: every string on the wire is valid Unicode."""
    try:
        text = json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8") + b"\n"
    except UnicodeEncodeError as exc:
        raise WireValueError("a string in a message is not valid Unicode") from exc


def _refuse_surrogates(value: Any) -> None:
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise WireValueError("a string in a message is not valid Unicode") from exc
    elif isinstance(value, dict):
        for key, item in value.items():
            _refuse_surrogates(key)
            _refuse_surrogates(item)
    elif isinstance(value, list):
        for item in value:
            _refuse_surrogates(item)


def decode_message(line: bytes) -> dict[str, Any]:
    """Parse one NDJSON line; refuses non-UTF-8 bytes and lone-surrogate escapes."""
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireValueError(f"not a UTF-8 JSON line: {exc}") from exc
    _refuse_surrogates(message)
    if not isinstance(message, dict):
        raise WireValueError("a message is a JSON object")
    return message


def _bounded(params: Mapping[str, Any], name: str, default: int, maximum: int) -> int:
    """An integer parameter as plugin-protocol:1 types it: 1..maximum, never a bool."""
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise WireValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


def _ok(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _fail(rid: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def _note(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


class Channel(typing.Protocol):
    def send(self, message: dict[str, Any]) -> None: ...

    def recv(self) -> dict[str, Any] | None: ...


class StdioChannel:
    """NDJSON over a byte stream pair (a plugin's stdin/stdout, or a host's pipes)."""

    def __init__(self, rx: BinaryIO, tx: BinaryIO) -> None:
        self._rx = rx
        self._tx = tx

    def send(self, message: dict[str, Any]) -> None:
        self._tx.write(encode_message(message))
        self._tx.flush()

    def recv(self) -> dict[str, Any] | None:
        while True:
            line = self._rx.readline()
            if not line:
                return None
            if line.strip():
                return decode_message(line)


class QueueChannel:
    """One end of an in-process channel. Every message crosses the real framing both ways."""

    def __init__(self, inbound: queue.Queue[bytes | None], outbound: queue.Queue[bytes | None]):
        self._inbound = inbound
        self._outbound = outbound

    def send(self, message: dict[str, Any]) -> None:
        self._outbound.put(encode_message(message))

    def recv(self) -> dict[str, Any] | None:
        try:
            line = self._inbound.get(timeout=CHANNEL_TIMEOUT_SECONDS)
        except queue.Empty:
            raise ProtocolError("the peer sent nothing: a deadlock or a hung peer") from None
        return None if line is None else decode_message(line)

    def close(self) -> None:
        self._outbound.put(None)


def channel_pair() -> tuple[QueueChannel, QueueChannel]:
    """``(host end, plugin end)`` of one in-process bh-plugin/1 connection."""
    to_plugin: queue.Queue[bytes | None] = queue.Queue()
    to_host: queue.Queue[bytes | None] = queue.Queue()
    return QueueChannel(to_host, to_plugin), QueueChannel(to_plugin, to_host)


class ProtocolError(RuntimeError):
    """The peer broke bh-plugin/1."""


_NOTHING: Any = object()


class ReadAhead:
    """The full-duplex rule: a thread reads the peer's messages whatever this side is writing.

    A side that reads only between its own writes can deadlock over real pipes: both block
    writing into full pipe buffers and neither reads. Wrapping a channel in ``ReadAhead`` keeps
    its input drained into a queue, so a pending write never stops reading, and ``poll`` lets
    the owner apply what has arrived (credit, ``$/cancel``) without blocking.
    """

    def __init__(
        self,
        channel: Channel,
        *,
        timeout: float | None = None,
        on_receive: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._channel = channel
        self._timeout = timeout
        self._on_receive = on_receive
        self._queue: queue.Queue[Any] = queue.Queue()
        self._eof = False
        thread = threading.Thread(target=self._run, name="bh-plugin-read-ahead", daemon=True)
        thread.start()

    def _run(self) -> None:
        try:
            while True:
                message = self._channel.recv()
                self._queue.put(message)
                if message is None:
                    return
                if self._on_receive is not None:
                    self._on_receive(message)
        except BaseException as exc:  # noqa: BLE001 - handed to the reading side
            self._queue.put(exc)

    def _take(self, item: Any) -> dict[str, Any] | None:
        if isinstance(item, BaseException):
            self._eof = True
            raise item
        if item is None:
            self._eof = True
        return typing.cast("dict[str, Any] | None", item)

    def send(self, message: dict[str, Any]) -> None:
        self._channel.send(message)

    def recv(self) -> dict[str, Any] | None:
        if self._eof:
            return None
        try:
            return self._take(self._queue.get(timeout=self._timeout))
        except queue.Empty:
            raise ProtocolError("the peer sent nothing: a deadlock or a hung peer") from None

    def poll(self) -> Any:
        """The next message already received, or ``_NOTHING`` without waiting."""
        if self._eof:
            return None
        try:
            return self._take(self._queue.get_nowait())
        except queue.Empty:
            return _NOTHING


# -- payloads: the codec of a generated port ---------------------------------------------------


def to_wire(value: Any) -> Any:
    """The wire form of a port payload: dataclasses by field, paths by the escape rule."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {item.name: to_wire(getattr(value, item.name)) for item in dataclasses.fields(value)}
    if isinstance(value, PurePath):
        return path_to_wire(value)
    if isinstance(value, Mapping):
        return {str(key): to_wire(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_wire(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise WireValueError(f"{type(value).__name__} has no wire form")


def from_wire(raw: Any, annotation: Any, bindings: Mapping[Any, type]) -> Any:
    """Decode ``raw`` as ``annotation`` (type variables resolved through ``bindings``)."""
    annotation = bindings.get(annotation, annotation)
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if annotation is Any:
        return raw
    if isinstance(annotation, type) and issubclass(annotation, PurePath):
        return annotation(path_from_wire(raw))
    if origin in (typing.Union, types.UnionType):
        if raw is None and type(None) in args:
            return None
        others = [arg for arg in args if arg is not type(None)]
        if len(others) != 1:
            raise WireValueError(f"{annotation!r}: an ambiguous union has no wire decoding")
        return from_wire(raw, others[0], bindings)
    if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
        if not isinstance(raw, Mapping):
            raise WireValueError(f"{annotation.__name__} must be an object")
        hints = typing.get_type_hints(annotation)
        names = [item.name for item in dataclasses.fields(annotation)]
        unknown = sorted(set(raw) - set(names))
        if unknown:
            raise WireValueError(f"{annotation.__name__}: unknown members {unknown}")
        values = {
            name: from_wire(raw[name], hints[name], bindings) for name in names if name in raw
        }
        try:
            return annotation(**values)
        except TypeError as exc:
            raise WireValueError(f"{annotation.__name__}: {exc}") from exc
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        if not isinstance(raw, list):
            raise WireValueError(f"{annotation!r} must be an array")
        return tuple(from_wire(item, args[0], bindings) for item in raw)
    if origin in (dict, collections.abc.Mapping) and len(args) == 2:
        if not isinstance(raw, Mapping):
            raise WireValueError(f"{annotation!r} must be an object")
        return {str(key): from_wire(item, args[1], bindings) for key, item in raw.items()}
    if annotation is bool:
        if not isinstance(raw, bool):
            raise WireValueError("expected a boolean")
        return raw
    if annotation in (int, float, str):
        accepted = (int, float) if annotation is float else annotation
        if isinstance(raw, bool) or not isinstance(raw, accepted):
            raise WireValueError(f"expected {annotation.__name__}")
        return raw
    raise WireValueError(f"no wire decoding for {annotation!r}")


@dataclass
class ServedPort:
    """A generated port (``generate_plugin_wire_schemas.ports()``) served by a Python provider."""

    port: Any
    provider: Any
    _validator: Any = field(default=None, init=False, repr=False)

    @property
    def ref(self) -> str:
        return str(self.port.ref)

    def methods(self) -> list[str]:
        return list(_generator().port_methods(self.port))

    def attributes(self) -> dict[str, Any]:
        return {
            item.name: to_wire(getattr(self.provider, item.name))
            for item in dataclasses.fields(self.port.attributes)
        }

    def call(self, method: str, args: Mapping[str, Any]) -> Any:
        # Refuse what the port artifact refuses (-32602) before the provider runs: an effect
        # must never precede a refusal (a spec with a bytes-form path and no identity).
        if self._validator is None:
            from jsonschema import Draft202012Validator

            self._validator = Draft202012Validator(_generator().render_port(self.port))
        call = {"capability": self.ref, "method": method, "args": dict(args)}
        problem = next(iter(self._validator.iter_errors(call)), None)
        if problem is not None:
            raise WireValueError(f"{method}: args do not match {self.ref}: {problem.message}")
        members = _generator()._signature_members(vars(self.port.protocol)[method])
        unknown = sorted(set(args) - {name for name, _, _ in members})
        if unknown:
            raise WireValueError(f"{method}: unknown arguments {unknown}")
        values: list[Any] = []
        for name, annotation, default in members:
            if name in args:
                values.append(from_wire(args[name], annotation, self.port.bindings))
            elif default is not inspect.Parameter.empty:
                values.append(default)
            else:
                raise WireValueError(f"{method}: missing argument {name!r}")
        return to_wire(getattr(self.provider, method)(*values))

    def error(self, exc: BaseException) -> dict[str, Any] | None:
        """The ``data`` of a typed port error, ``None`` for an exception the port does not type."""
        for declared in self.port.errors:
            if isinstance(exc, declared):
                members = _generator()._signature_members(declared.__init__)
                fields = {name: to_wire(getattr(exc, name)) for name, _, _ in members}
                return {"kind": declared.__name__, "fields": fields}
        return None


@dataclass
class ServedMethods:
    """A capability served from plain functions of the JSON ``args`` (conformance probes)."""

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


# -- the plugin side -----------------------------------------------------------------------------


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


class PluginServer:
    """The plugin side of bh-plugin/1, serving Python objects over one channel.

    It answers host requests in arrival order. Its input is read by a thread
    (:class:`ReadAhead`), so a pending write never stops it reading: before each batch it
    applies whatever credit and ``$/cancel`` have arrived, and it blocks only when its window
    is spent or it waits for its own reverse request. A host request that arrives meanwhile is
    queued until the current one is answered. ``serve(..., read_ahead=False)`` reads only when
    it blocks; tests use it to drive the server synchronously.
    """

    def __init__(
        self,
        *,
        plugin_id: str,
        plugin_version: str,
        manifest: bytes,
        capabilities: Mapping[str, ServedPort | ServedMethods] | None = None,
        readers: Mapping[str, Any] | None = None,
        subscriptions: Mapping[str, Callable[[str, dict[str, Any]], None]] | None = None,
        plugin_kernel_major: int = 1,
    ) -> None:
        self.plugin_id = plugin_id
        self.plugin_version = plugin_version
        self.manifest = manifest
        self.capabilities = dict(capabilities or {})
        self.readers = dict(readers or {})
        self.subscriptions = dict(subscriptions or {})
        self.plugin_kernel_major = plugin_kernel_major
        self.host_methods: frozenset[str] = frozenset()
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
                channel.send(_ok(rid, None))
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
                channel.send(_fail(rid, INTERNAL_ERROR, f"the reply has no wire form: {exc}"))

    def _pump(self) -> None:
        """Read one message while busy (blocking), applying it."""
        assert self._channel is not None
        self._apply(self._channel.recv())

    def _drain(self) -> None:
        """Apply every message that has already arrived, without blocking."""
        poll = getattr(self._channel, "poll", None)
        if poll is None:
            return
        while (message := poll()) is not _NOTHING:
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

    # -- reverse calls ---------------------------------------------------------------------------

    def reverse(self, method: str, params: dict[str, Any]) -> Any:
        """Send one plugin-to-host request scoped to the current host request; wait for it."""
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

    # -- dispatch --------------------------------------------------------------------------------

    def _dispatch(self, message: dict[str, Any]) -> dict[str, Any]:
        rid, method = message["id"], message.get("method")
        params = message.get("params") or {}
        if message.get("jsonrpc") != "2.0" or not isinstance(params, dict):
            return _fail(rid, INVALID_REQUEST, "not a JSON-RPC 2.0 request")
        if method == "initialize":
            return self._initialize(rid, params)
        if method == "ping":
            return _ok(rid, params)
        if not self._initialized:
            return _fail(rid, NOT_INITIALIZED, "initialize first")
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
            return _fail(rid, CANCELLED, "cancelled")
        except (WireValueError, KeyError, TypeError) as exc:
            return _fail(rid, INVALID_PARAMS, f"invalid params: {exc}")
        return _fail(rid, METHOD_NOT_FOUND, f"unknown method {method!r}")

    def _initialize(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("protocol") != PROTOCOL:
            return _fail(rid, INCOMPATIBLE, f"protocol {params.get('protocol')!r} != {PROTOCOL}")
        kernel = str((params.get("host") or {}).get("plugin_kernel", "")).split(".", 1)[0]
        if kernel != str(self.plugin_kernel_major):
            return _fail(rid, INCOMPATIBLE, f"plugin kernel major {kernel!r} is not supported")
        self.host_methods = frozenset(params.get("host_methods") or ())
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
        return _ok(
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
        ref, method, args = params["capability"], params["method"], params["args"]
        served = self.capabilities.get(ref)
        if served is None or method not in served.methods():
            return _fail(rid, UNKNOWN_TARGET, f"{ref} does not serve {method!r}")
        if not isinstance(args, dict):
            raise WireValueError("args must be an object")
        try:
            value = served.call(method, args)
        except WireValueError:
            raise
        except Exception as exc:  # noqa: BLE001 - every port failure crosses as a typed error
            data = served.error(exc) or {"kind": type(exc).__name__}
            return _fail(rid, PORT_ERROR, str(exc), data)
        return _ok(rid, {"value": value})

    def _read(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        from beadlog_sources.readers import ReadRequest

        reader = self.readers.get(params["reader"])
        if reader is None:
            return _fail(rid, UNKNOWN_TARGET, f"no reader {params['reader']!r}")
        batch_size = _bounded(params, "batch", DEFAULT_BATCH, MAX_BATCH)
        window = _bounded(params, "window", DEFAULT_WINDOW, MAX_WINDOW)
        request = ReadRequest(
            Path(path_from_wire(params["root"])), params["options"], params.get("cursor")
        )
        stream = self._streams[rid] = _Stream(credit=window)
        count = 0
        batch: list[dict[str, Any]] = []
        try:
            for artifact in reader.read(request):
                batch.append(artifact.to_json())
                count += 1
                if len(batch) == batch_size:
                    self._emit(rid, stream, batch)
                    batch = []
            if batch:
                self._emit(rid, stream, batch)
        except Exception as exc:  # noqa: BLE001 - a reader failure ends the stream, typed
            return _fail(rid, PORT_ERROR, str(exc), {"kind": type(exc).__name__})
        finally:
            del self._streams[rid]
        return _ok(rid, {"count": count})

    def _emit(self, rid: int, stream: _Stream, items: list[dict[str, Any]]) -> None:
        """Send one batch, spending one credit; with none left, wait for ``reader/credit``."""
        assert self._channel is not None
        self._drain()
        self._check_cancelled()
        while stream.credit == 0:
            self._pump()
            self._check_cancelled()
        stream.credit -= 1
        self._channel.send(_note("reader/items", {"request": rid, "items": items}))

    def _header_options(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        reader = self.readers.get(params["reader"])
        if reader is None:
            return _fail(rid, UNKNOWN_TARGET, f"no reader {params['reader']!r}")
        options = params["options"]
        function = getattr(reader, "header_options", None)
        return _ok(rid, dict(function(options)) if function else dict(options))

    def _deliver(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        handler = self.subscriptions.get(params["subscription_id"])
        if handler is None:
            return _fail(rid, UNKNOWN_TARGET, f"no subscription {params['subscription_id']!r}")
        handler(params["event"], params["context"])
        return _ok(rid, {})


# -- the host side -------------------------------------------------------------------------------


class HostSession:
    """The host side of one connection, logged as the host sees it.

    Its input is read by a thread (:class:`ReadAhead`, the full-duplex rule). While a request
    of its own is outstanding it serves reverse requests (``host/judge`` when it has a judge and
    offered it in ``initialize``), consumes ``reader/items`` and returns credit coalesced: one
    ``reader/credit`` once it has consumed ``ceil(window / 2)`` batches since the last one. The
    log interleaves both directions in the order the host received and sent them, which is
    deterministic for a conforming plugin.
    """

    def __init__(self, channel: Channel, *, judge: Any = None) -> None:
        self.channel = channel
        self.judge = judge
        self.log: list[dict[str, Any]] = []
        self._ids = itertools.count(1)
        self._input: ReadAhead | None = None

    def _send(self, message: dict[str, Any]) -> None:
        self.log.append({"from": "host", "message": message})
        self.channel.send(message)

    def _recv(self) -> dict[str, Any]:
        if self._input is None:
            self._input = ReadAhead(self.channel, timeout=CHANNEL_TIMEOUT_SECONDS)
        message = self._input.recv()
        if message is None:
            raise ProtocolError("the plugin closed its stdout")
        self.log.append({"from": "plugin", "message": message})
        return message

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        on_items: Callable[[list[dict[str, Any]]], None] | None = None,
    ) -> dict[str, Any]:
        """Send one request; serve the plugin until its response arrives, and return it."""
        rid = next(self._ids)
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            message["params"] = params
        self._send(message)
        window = DEFAULT_WINDOW
        if method == "reader/read" and params is not None:
            window = int(params.get("window", DEFAULT_WINDOW))
        threshold = (window + 1) // 2  # ceil(window / 2): the plugin can never starve
        consumed = 0
        while True:
            reply = self._recv()
            kind = reply.get("method")
            if kind is None:
                if reply.get("id") != rid:
                    raise ProtocolError(f"a response to unknown request {reply.get('id')!r}")
                return reply
            if kind == "reader/items":
                if reply["params"]["request"] != rid:
                    raise ProtocolError("reader/items for a request that is not reading")
                if on_items is not None:
                    on_items(reply["params"]["items"])
                consumed += 1
                if consumed >= threshold:
                    self._send(_note("reader/credit", {"request": rid, "batches": consumed}))
                    consumed = 0
            elif "id" in reply:
                self._send(self._serve(reply, rid))

    def _serve(self, request: dict[str, Any], outstanding: int) -> dict[str, Any]:
        from beadlog_sources.contracts import ChoiceQuery
        from beadlog_sources.judges import JudgeProtocolError, judgment_response, parse_request

        rid, params = request["id"], request.get("params") or {}
        if request.get("method") != "host/judge" or self.judge is None:
            return _fail(rid, METHOD_NOT_FOUND, f"the host does not serve {request.get('method')}")
        if params.get("request") != outstanding:
            return _fail(rid, INVALID_PARAMS, "host/judge must name the outstanding host request")
        try:
            query, _model = parse_request(params.get("query"))
        except JudgeProtocolError as exc:
            return _fail(rid, INVALID_PARAMS, str(exc))
        if isinstance(query, ChoiceQuery):
            judgment = self.judge.choose(query)
        else:
            judgment = self.judge.score(query)
        return _ok(rid, judgment_response(judgment))


def run_in_process(
    plugin: PluginServer, script: Callable[[HostSession], None], *, judge: Any = None
) -> list[dict[str, Any]]:
    """Run ``script`` against ``plugin`` on a thread; return the host-side log."""
    host_end, plugin_end = channel_pair()
    failures: list[BaseException] = []

    def serve() -> None:
        try:
            plugin.serve(plugin_end)
        except BaseException as exc:  # noqa: BLE001 - re-raised on the host thread
            failures.append(exc)
        finally:
            plugin_end.close()

    thread = threading.Thread(target=serve, name=f"plugin-{plugin.plugin_id}", daemon=True)
    thread.start()
    host = HostSession(host_end, judge=judge)
    try:
        script(host)
    finally:
        host_end.close()
        thread.join(CHANNEL_TIMEOUT_SECONDS)
    if failures:
        raise failures[0]
    if thread.is_alive():
        raise ProtocolError(f"plugin {plugin.plugin_id} did not exit after EOF")
    return host.log


# -- normalizers ---------------------------------------------------------------------------------


def _replace_strings(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, dict):
        return {key: _replace_strings(item, old, new) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace_strings(item, old, new) for item in value]
    return value


def _error_text(message: dict[str, Any]) -> dict[str, Any]:
    if "error" not in message or "method" in message:
        return message
    error = dict(message["error"])
    error["message"] = TEXT_TOKEN
    data = error.get("data")
    if isinstance(data, dict) and isinstance(data.get("fields"), dict):
        fields = dict(data["fields"])
        if isinstance(fields.get("error"), str):
            fields["error"] = TEXT_TOKEN
        error["data"] = {**data, "fields": fields}
    return {**message, "error": error}


NORMALIZERS: dict[str, str] = {
    "root": (
        f"Every occurrence of the case's scratch directory in a string is {ROOT_TOKEN}. A "
        f"replayer substitutes its own scratch directory for {ROOT_TOKEN} in host messages and "
        "applies the same replacement to what it receives."
    ),
    "error-text": (
        f"An error response's `error.message`, and its `error.data.fields.error` when that is a "
        f"string, are {TEXT_TOKEN}: errors match by `code` and `data.kind`, never by text "
        "(ADR Decision 9 rule 2), and the text is whatever git or the provider printed."
    ),
}


def normalize(message: dict[str, Any], names: list[str], root: Path) -> dict[str, Any]:
    out = message
    if "root" in names:
        out = _replace_strings(out, str(root), ROOT_TOKEN)
    if "error-text" in names:
        out = _error_text(out)
    return out


def substitute(message: dict[str, Any], root: Path) -> dict[str, Any]:
    """A recorded host message with the replayer's scratch directory in place of the token."""
    return typing.cast(dict[str, Any], _replace_strings(message, ROOT_TOKEN, str(root)))


def replay(case: dict[str, Any], channel: Channel, root: Path) -> list[str]:
    """Drive a plugin under test through a recorded session; return the differences.

    Host messages are sent in order, each once every plugin message recorded before it has been
    received; each received plugin message must equal the recorded one after normalization.
    """
    names = list(case["normalizers"])
    problems: list[str] = []
    for index, entry in enumerate(case["exchange"]):
        if entry["from"] == "host":
            channel.send(substitute(entry["message"], root))
            continue
        received = channel.recv()
        if received is None:
            problems.append(f"#{index}: the plugin closed stdout")
            break
        got = normalize(received, names, root)
        if got != entry["message"]:
            problems.append(f"#{index}: expected {entry['message']!r}, got {got!r}")
    return problems


# -- fixture repositories ------------------------------------------------------------------------


def git_env() -> dict[str, str]:
    """git's environment for recording: no user or system config, no inherited GIT_* state."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", TZ="UTC")
    return env


@contextmanager
def isolated_git() -> Iterator[None]:
    """Readers spawn git with the process environment: isolate it while recording."""
    saved = dict(os.environ)
    os.environ.clear()
    os.environ.update(git_env())
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def run_git(argv: list[str], *, check: bool = False, capture: bool = True) -> Any:
    """The shape the native manager expects (``beadhive.worktree._run_git``), isolated."""
    del capture
    return subprocess.run(argv, check=check, capture_output=True, text=True, env=git_env())


def build_repository(recipe: Mapping[str, Any], path: Path) -> None:
    """Build the repository a session reads from its recipe (dates and author fixed)."""
    path.mkdir(parents=True)
    author = recipe["author"]

    def git(*args: str, when: str | None = None) -> None:
        env = git_env()
        env.update(
            GIT_AUTHOR_NAME=author["name"],
            GIT_AUTHOR_EMAIL=author["email"],
            GIT_COMMITTER_NAME=author["name"],
            GIT_COMMITTER_EMAIL=author["email"],
        )
        if when is not None:
            env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, env=env)

    git("init", "-q", "-b", recipe["branch"])
    for commit in recipe["commits"]:
        for name, text in commit["files"].items():
            target = path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        git("add", "-A")
        git("-c", "commit.gpgsign=false", "commit", "-q", "-m", commit["message"],
            when=commit["date"])  # fmt: skip
        if commit.get("tag"):
            git("tag", commit["tag"])


REPOSITORY: dict[str, Any] = {
    "branch": "main",
    "author": {"name": "Ada", "email": "ada@example.invalid"},
    "commits": [
        {
            "date": "2026-03-01T10:00:00+00:00",
            "message": "chore: start the store",
            "files": {"README.md": "# store\n\nAn append-only store.\n"},
        },
        {
            "date": "2026-03-02T10:00:00+00:00",
            "message": "docs(design): propose the log layout (bh-a1b2c)",
            "files": {
                "docs/design/log-layout.md": (
                    "---\nstatus: accepted\ndate: 2026-03-02\nowner: ada\n---\n"
                    "# Log layout\n\nThe store keeps one segment per day. Tracked by bh-a1b2c.\n"
                ),
            },
            "tag": "v0.1.0",
        },
        {
            "date": "2026-03-03T10:00:00+00:00",
            "message": (
                "feat(store)!: switch to append-only segments\n\nSee docs/design/log-layout.md."
                "\n\nCloses: bh-a1b2c\nRefs: bh-d3e4f\nBREAKING CHANGE: the old file format is "
                "gone"
            ),
            "files": {"src/store.py": "SEGMENT_DAYS = 1\n"},
        },
        {
            "date": "2026-03-04T10:00:00+00:00",
            "message": "docs(decisions): record the retention decision (bh-d3e4f)",
            "files": {
                "docs/decisions/0002-retention.md": (
                    "# 0002 Retention\n\nStatus: proposed\n\nSegments older than a year are "
                    "archived (bh-d3e4f). Supersedes nothing.\n"
                ),
            },
        },
    ],
}


def _manifest(plugin_id: str, provides: list[str], permission: str, purpose: str) -> str:
    """The manifest text a session's plugin was built with (its sha256 is in ``initialize``)."""
    document = {
        "capabilities": {"provides": [{"api_version": 1, "id": item} for item in provides]},
        "compatibility": {
            "beadhive": {"maximum_exclusive": "1.0.0", "minimum_inclusive": "0.42.0"},
            "plugin_kernel": {"maximum_exclusive": "2.0.0", "minimum_inclusive": "1.0.0"},
        },
        "configuration": {
            "legacy_namespaces": [],
            "namespace": f"plugins.{plugin_id}",
            "schema_artifact": None,
        },
        "lifecycle": {"subscriptions": []},
        "manifest_version": 1,
        "plugin_id": plugin_id,
        "plugin_version": "1.0.0",
        "presentation": {"cli": []},
        "runtime": {"executable": plugin_id, "protocol": PROTOCOL},
        "security": {
            "credentials": [],
            "executables": [
                {
                    "name": "git",
                    "required": True,
                    "version": {"maximum_exclusive": "999.0.0", "minimum_inclusive": "2.0.0"},
                }
            ],
            "permissions": [{"id": permission, "purpose": purpose, "required": True}],
        },
    }
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


# -- sessions ------------------------------------------------------------------------------------


def _initialize(host: HostSession, plugin_id: str, *, host_methods: tuple[str, ...] = ()) -> None:
    params: dict[str, Any] = {
        "protocol": PROTOCOL,
        "host": dict(FIXTURE_HOST),
        "plugin_id": plugin_id,
        "config": {},
    }
    if host_methods:
        params["host_methods"] = list(host_methods)
    host.request("initialize", params)


def _worktree_plugin(manifest: bytes) -> PluginServer:
    from beadhive_worktrees import NativeGitWorktreeManager

    port = next(p for p in _generator().ports() if p.ref == "worktree.manager@1")
    return PluginServer(
        plugin_id="conformance-worktree-native",
        plugin_version="1.0.0",
        manifest=manifest,
        capabilities={port.ref: ServedPort(port, NativeGitWorktreeManager(run_git))},
    )


def _worktree_script(root: Path) -> Callable[[HostSession], None]:
    repo, worktrees = root / "repo", root / "worktrees"

    def spec(branch: str, name: str, base: str = "main") -> dict[str, Any]:
        return {
            "main": str(repo),
            "branch": branch,
            "path": str(worktrees / name),
            "base": base,
            "identity": name,
        }

    def call(host: HostSession, method: str, args: dict[str, Any]) -> dict[str, Any]:
        params = {"capability": "worktree.manager@1", "method": method, "args": args}
        return host.request("capability/call", params)

    def script(host: HostSession) -> None:
        _initialize(host, "conformance-worktree-native")
        created = call(host, "create", {"spec": spec("wt/demo", "demo")})
        call(host, "create", {"spec": spec("wt/demo", "demo-twice")})  # branch exists: typed
        call(host, "remove", {"handle": created["result"]["value"], "force": False})
        call(host, "attach", {"spec": spec("wt/demo", "demo-again", base="")})
        call(host, "create", {"spec": {"branch": "wt/no-main"}})  # -32602 invalid params
        call(host, "rename", {})  # -32005 unknown method
        host.request("shutdown")

    return script


def _worktree_effects(root: Path) -> Any:
    listing = subprocess.run(
        ["git", "-C", str(root / "repo"), "worktree", "list", "--porcelain"],
        check=True,
        capture_output=True,
        text=True,
        env=git_env(),
    ).stdout
    rows: list[dict[str, str]] = []
    for block in listing.strip().split("\n\n"):
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        rows.append({"path": fields["worktree"], "branch": fields.get("branch", "")})
    branches = subprocess.run(
        ["git", "-C", str(root / "repo"), "branch", "--format=%(refname)"],
        check=True,
        capture_output=True,
        text=True,
        env=git_env(),
    ).stdout.split()
    return {"worktrees": sorted(rows, key=lambda row: row["path"]), "branches": sorted(branches)}


def _reader_plugin(name: str) -> Callable[[bytes], PluginServer]:
    def build(manifest: bytes) -> PluginServer:
        from beadlog_sources.readers import discover_readers, load_reader

        return PluginServer(
            plugin_id=f"conformance-beadlog-{name}",
            plugin_version="1.0.0",
            manifest=manifest,
            readers={name: load_reader(discover_readers()[name])},
        )

    return build


def _reader_script(
    name: str, options: dict[str, Any], *, batch: int, window: int
) -> Callable[[Path], Callable[[HostSession], None]]:
    def bind(root: Path) -> Callable[[HostSession], None]:
        def script(host: HostSession) -> None:
            from beadlog_sources.evidence import Artifact

            def verify(items: list[dict[str, Any]]) -> None:
                for item in items:  # a host re-verifies every id on arrival
                    Artifact.from_json(item)

            _initialize(host, f"conformance-beadlog-{name}")
            host.request("reader/header-options", {"reader": name, "options": options})
            read = {
                "reader": name,
                "root": str(root / "repo"),
                "options": options,
                "batch": batch,
                "window": window,
            }
            host.request("reader/read", read, on_items=verify)
            host.request("reader/read", {**read, "reader": "planning"})  # -32005: not served
            host.request("shutdown")

        return script

    return bind


def _probe_plugin(manifest: bytes) -> PluginServer:
    """The plugin side of the reverse-call session: forwards one query to ``host/judge``."""
    server = PluginServer(
        plugin_id="conformance-judge-probe",
        plugin_version="1.0.0",
        manifest=manifest,
    )

    def ask(args: Mapping[str, Any]) -> Any:
        return server.reverse("host/judge", {"query": args["query"]})

    server.capabilities["conformance.judge-probe@1"] = ServedMethods(
        "conformance.judge-probe@1", {"ask": ask}
    )
    return server


def _probe_script(root: Path) -> Callable[[HostSession], None]:
    del root

    def script(host: HostSession) -> None:
        from beadlog_sources.contracts import ChoiceQuery, ScoreQuery
        from beadlog_sources.judges import choice_request, score_request

        def ask(query: dict[str, Any]) -> None:
            params = {"capability": "conformance.judge-probe@1", "method": "ask", "args": {}}
            params["args"] = {"query": query}
            host.request("capability/call", params)

        _initialize(host, "conformance-judge-probe", host_methods=HOST_METHODS)
        ask(
            choice_request(
                ChoiceQuery(
                    "Which bead does this commit close?",
                    {"bh-a1b2c": "log layout segments", "bh-d3e4f": "retention archive"},
                    "log layout segments\nThe commit switches the store to day segments.",
                    "doc-match",
                ),
                model=None,
            )
        )
        ask(
            score_request(
                ScoreQuery(
                    "How far along is the decision?",
                    ("accepted", "proposed", "draft"),
                    "Status: proposed. Segments older than a year are archived.",
                    "status",
                ),
                model=None,
            )
        )
        ask({"schema": "bh-judge/1", "type": "request", "kind": "guess"})  # host refuses
        host.request("shutdown")

    return script


@dataclass(frozen=True)
class Session:
    name: str
    description: str
    provider: str
    manifest_text: str
    plugin: Callable[[bytes], PluginServer]
    script: Callable[[Path], Callable[[HostSession], None]]
    repository: Mapping[str, Any] | None = None
    effects: Callable[[Path], Any] | None = None
    judge: Callable[[], Any] | None = None
    normalizers: tuple[str, ...] = ("root", "error-text")


def _deterministic_judge() -> Any:
    from beadlog_sources.judges import DeterministicJudge

    return DeterministicJudge()


READER_OPTIONS = {"namespaces": "bh"}

SESSIONS: tuple[Session, ...] = (
    Session(
        name="worktree-manager-native",
        description=(
            "worktree.manager@1 served by beadhive_worktrees.NativeGitWorktreeManager: create, "
            "a typed WorktreeManagerError (the branch exists), remove, attach of the existing "
            "branch, invalid params (-32602), an unknown method (-32005), shutdown. The "
            "repository is the recipe's; `effects` is `git worktree list` and the branches "
            "afterwards."
        ),
        provider="beadhive_worktrees.adapters.native_git:NativeGitWorktreeManager",
        manifest_text=_manifest(
            "conformance-worktree-native",
            ["worktree.manager"],
            "filesystem.workspace.write",
            "create and remove linked worktrees at the exact paths Beadhive computes",
        ),
        plugin=_worktree_plugin,
        script=_worktree_script,
        repository=REPOSITORY,
        effects=_worktree_effects,
    ),
    Session(
        name="beadlog-reader-docs",
        description=(
            "The `docs` beadlog reader: header options, then one read in batches of 1 with a "
            "credit window of 2 (the host returns credit after every ceil(2 / 2) = 1 batch), "
            "then a read of a reader the plugin does not serve (-32005), shutdown."
        ),
        provider="beadlog_sources.docs_reader:DocsReader",
        manifest_text=_manifest(
            "conformance-beadlog-docs",
            ["beadlog.reader.docs"],
            "filesystem.workspace.read",
            "read the design documents and their first-add commits",
        ),
        plugin=_reader_plugin("docs"),
        script=_reader_script("docs", READER_OPTIONS, batch=1, window=2),
        repository=REPOSITORY,
    ),
    Session(
        name="beadlog-reader-git",
        description=(
            "The `git` beadlog reader: header options, then one read in batches of 1 with a "
            "credit window of 4 (the host returns credit coalesced, 2 batches at a time), then "
            "a read of a reader the plugin does not serve (-32005), shutdown."
        ),
        provider="beadlog_sources.git_reader:GitReader",
        manifest_text=_manifest(
            "conformance-beadlog-git",
            ["beadlog.reader.git"],
            "filesystem.workspace.read",
            "read the commit history and tags",
        ),
        plugin=_reader_plugin("git"),
        script=_reader_script("git", READER_OPTIONS, batch=1, window=4),
        repository=REPOSITORY,
    ),
    Session(
        name="host-judge-deterministic",
        description=(
            "The reverse host/judge call. The host offers it in initialize; a conformance probe "
            "capability forwards each call's query to host/judge while the host's "
            "capability/call is outstanding, and the host, still waiting for that response, "
            "answers from beadlog_sources.judges.DeterministicJudge: a choice, a score, and a "
            "malformed query it refuses (-32602), which the probe reports as a port error of "
            "kind HostCallError. The probe's capability is conformance.judge-probe@1 with one "
            "method, `ask`, whose args are {query} and whose value is the host's result."
        ),
        provider="beadlog_sources.judges:DeterministicJudge (host side)",
        manifest_text=_manifest(
            "conformance-judge-probe",
            ["conformance.judge-probe"],
            "filesystem.workspace.read",
            "none: the probe only forwards judge queries to the host",
        ),
        plugin=_probe_plugin,
        script=_probe_script,
        judge=_deterministic_judge,
    ),
)


# -- path cases ----------------------------------------------------------------------------------

PATH_CASES: tuple[tuple[str, bytes | None, str, str | None], ...] = (
    # (name, OS bytes or None when the wire value is refused, wire JSON text, refusal reason)
    ("ascii", b"/repo/docs/a.md", '"/repo/docs/a.md"', None),
    ("utf-8-non-ascii", "/repo/café/ü.md".encode(), '"/repo/café/ü.md"', None),
    ("latin-1-byte", b"/repo/caf\xe9.md", '{"bytes":"L3JlcG8vY2Fm6S5tZA=="}', None),
    ("truncated-utf-8", b"/repo/\xe2\x82", '{"bytes":"L3JlcG8v4oI="}', None),
    ("wtf-8-lone-surrogate", b"C:/repo/\xed\xa0\x80", '{"bytes":"QzovcmVwby/toIA="}', None),
    ("refused-lone-surrogate-escape", None, '"/repo/caf\\udce9.md"', "not-unicode"),
    ("refused-escaped-utf-8", None, '{"bytes":"L3JlcG8vYS5tZA=="}', "not-canonical"),
    ("refused-unpadded-base64", None, '{"bytes":"L3JlcG8vY2Fm6S5tZA"}', "not-base64"),
    ("refused-nul", None, '"/repo/a\\u0000b"', "nul"),
    ("refused-empty", None, '""', "empty"),
    ("refused-extra-member", None, '{"bytes":"L3JlcG8vY2Fm6S5tZA==","x":1}', "not-a-path"),
)


def path_cases() -> list[dict[str, Any]]:
    """The published path cases, each checked against the codec as it is rendered."""
    rows: list[dict[str, Any]] = []
    for name, raw, wire_json, refused in PATH_CASES:
        row: dict[str, Any] = {"name": name, "wire_json": wire_json}
        wire = json.loads(wire_json)
        if raw is None:
            try:
                path_from_wire(wire)
            except WirePathError:
                row["refused"] = refused
            else:
                raise ValueError(f"path case {name}: the codec accepts {wire_json}")
        else:
            if path_to_wire(raw) != wire or os.fsencode(path_from_wire(wire)) != raw:
                raise ValueError(f"path case {name}: the codec does not map {raw!r} to {wire_json}")
            row["os_bytes_hex"] = raw.hex()
        rows.append(row)
    return rows


# -- recording -----------------------------------------------------------------------------------


def record_session(session: Session) -> dict[str, Any]:
    """Record one session in a fresh scratch directory."""
    scratch = Path(tempfile.mkdtemp(prefix="bh-plugin-conformance-")).resolve()
    try:
        if session.repository is not None:
            build_repository(session.repository, scratch / "repo")
            (scratch / "worktrees").mkdir()
        manifest = session.manifest_text.encode("utf-8")
        with isolated_git():
            log = run_in_process(
                session.plugin(manifest),
                session.script(scratch),
                judge=session.judge() if session.judge else None,
            )
            effects = session.effects(scratch) if session.effects else None
        names = list(session.normalizers)
        exchange = [
            {"from": entry["from"], "message": normalize(entry["message"], names, scratch)}
            for entry in log
        ]
        case: dict[str, Any] = {
            "name": session.name,
            "description": session.description,
            "provider": session.provider,
            "setup": {"manifest_text": session.manifest_text},
            "normalizers": names,
            "exchange": exchange,
        }
        if session.repository is not None:
            case["setup"]["repository"] = session.repository
        if effects is not None:
            case["effects"] = _replace_strings(effects, str(scratch), ROOT_TOKEN)
        return case
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def render() -> dict[str, Any]:
    return {
        "$id": ARTIFACT_ID,
        "format_version": 1,
        "protocol": PROTOCOL,
        "description": (
            "bh-plugin/1 conformance fixtures recorded from today's Python providers by "
            "scripts/record_plugin_conformance.py; do not edit. `sessions` are exchanges in the "
            "order the host sent and received them; a replayer sends each host message once it "
            "has received every plugin message recorded before it, and compares what it "
            "receives after the case's named normalizers. `setup` rebuilds the case: the exact "
            "manifest bytes the plugin was built with (their sha256 is in initialize) and the "
            "git repository recipe (fixed author and dates). `path_cases` pin the non-UTF-8 "
            "path escape. The rules are in docs/schemas/wire/README.md."
        ),
        "recorded_with": {"python": f"{sys.version_info.major}.{sys.version_info.minor}"},
        "host": dict(FIXTURE_HOST),
        "normalizers": dict(NORMALIZERS),
        "path_cases": path_cases(),
        "sessions": [record_session(session) for session in SESSIONS],
    }


def dumps(document: Mapping[str, Any]) -> bytes:
    return (json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def latest_release_dir(wire: Path = WIRE) -> Path:
    return Path(_generator().latest_release_dir(wire))


def problems(wire: Path = WIRE) -> list[str]:
    """Drift: two recordings must agree with each other and with the published fixture."""
    release = latest_release_dir(wire)
    first, second = dumps(render()), dumps(render())
    found: list[str] = []
    if first != second:
        found.append("two recordings differ: a session is not deterministic")
    target = release / FILENAME
    if not target.is_file() or target.read_bytes() != first:
        current = f"{sys.version_info.major}.{sys.version_info.minor}"
        recorded = None
        if target.is_file():
            recorded = json.loads(target.read_bytes()).get("recorded_with", {}).get("python")
        if recorded is not None and recorded != current:
            found.append(
                f"{target.relative_to(wire.parents[2])} was recorded with Python {recorded} and "
                f"this is Python {current}: check or re-record under Python {recorded}"
            )
        else:
            found.append(f"{target.relative_to(wire.parents[2])} is stale")
    manifest = json.loads((release / "release.json").read_text(encoding="utf-8"))
    major = int(str(manifest["release_version"]).split(".", 1)[0])
    entry = {"id": ARTIFACT_ID, "contract_version": major, "path": FILENAME}
    if entry not in manifest["artifacts"]:
        found.append(f"{release.name}/release.json does not register {entry}")
    return found


def write(wire: Path = WIRE) -> list[Path]:
    release = latest_release_dir(wire)
    written: list[Path] = []
    target = release / FILENAME
    payload = dumps(render())
    if not target.is_file() or target.read_bytes() != payload:
        target.write_bytes(payload)
        written.append(target)
    manifest_path = release / "release.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    major = int(str(manifest["release_version"]).split(".", 1)[0])
    entry = {"id": ARTIFACT_ID, "contract_version": major, "path": FILENAME}
    ids = [item.get("id") for item in manifest["artifacts"]]
    if ARTIFACT_ID in ids:
        manifest["artifacts"][ids.index(ARTIFACT_ID)] = entry
    else:
        manifest["artifacts"].append(entry)
    rendered = json.dumps(manifest, indent=2) + "\n"
    if manifest_path.read_text(encoding="utf-8") != rendered:
        manifest_path.write_text(rendered, encoding="utf-8")
        written.append(manifest_path)
    return written


def serve_stdio(name: str) -> int:
    """Serve one session's reference plugin on this process's stdin and stdout."""
    session = next((item for item in SESSIONS if item.name == name), None)
    if session is None:
        print(f"unknown session {name!r}", file=sys.stderr)
        return 2
    plugin = session.plugin(session.manifest_text.encode("utf-8"))
    return plugin.serve(StdioChannel(sys.stdin.buffer, sys.stdout.buffer))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="refuse drift instead of writing")
    parser.add_argument("--serve", metavar="SESSION", help="serve a reference plugin on stdio")
    args = parser.parse_args(argv)
    if args.serve:
        return serve_stdio(args.serve)
    if args.check:
        found = problems()
        for problem in found:
            print(f"plugin-conformance: {problem}", file=sys.stderr)
        if found:
            print(
                "plugin-conformance: run `uv run python scripts/record_plugin_conformance.py` in "
                "an unpublished release (see docs/schemas/wire/README.md)",
                file=sys.stderr,
            )
            return 1
        return 0
    for path in write():
        print(f"plugin-conformance: wrote {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
