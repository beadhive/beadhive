"""The bh-plugin/1 wire layer: framing, the path escape, the payload codec and full-duplex reads.

Stdlib only. Both sides of the protocol use it: the host (``beadhive.kernel.plugins.process``)
and the plugin SDK's server (:mod:`beadhive_plugin_sdk.server`). It was factored out of the
conformance recorder (bh-icjn2i) and now lives in the SDK (bh-yogyfo), the one distribution a
plugin author installs, so the host, the SDK and the conformance reference cannot diverge.
The rules are in ``docs/schemas/wire/README.md`` under "bh-plugin/1".
"""

from __future__ import annotations

import base64
import binascii
import collections.abc
import dataclasses
import inspect
import json
import os
import queue
import threading
import types
import typing
from collections.abc import Callable, Mapping
from pathlib import PurePath
from typing import Any, BinaryIO

__all__ = [
    "CANCELLED",
    "Channel",
    "DEFAULT_BATCH",
    "DEFAULT_WINDOW",
    "HOST_METHODS",
    "INCOMPATIBLE",
    "INTERNAL_ERROR",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "MAX_BATCH",
    "MAX_WINDOW",
    "METHOD_NOT_FOUND",
    "NOTHING",
    "NOT_INITIALIZED",
    "PARSE_ERROR",
    "PORT_ERROR",
    "PROTOCOL",
    "ProtocolError",
    "ReadAhead",
    "StdioChannel",
    "UNKNOWN_TARGET",
    "WirePathError",
    "WireValueError",
    "bounded",
    "decode_message",
    "encode_message",
    "fail",
    "from_wire",
    "note",
    "ok",
    "path_from_wire",
    "path_to_wire",
    "protocol_attributes",
    "protocol_methods",
    "return_annotation",
    "signature_members",
    "to_wire",
]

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


def bounded(params: Mapping[str, Any], name: str, default: int, maximum: int) -> int:
    """An integer parameter as plugin-protocol:1 types it: 1..maximum, never a bool."""
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise WireValueError(f"{name} must be an integer from 1 to {maximum}")
    return value


def ok(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def fail(rid: Any, code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def note(method: str, params: dict[str, Any]) -> dict[str, Any]:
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


class ProtocolError(RuntimeError):
    """The peer broke bh-plugin/1."""


NOTHING: Any = object()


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
        self._thread = threading.Thread(target=self._run, name="bh-plugin-read-ahead", daemon=True)
        self._thread.start()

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

    def recv(self, timeout: float | None = None) -> dict[str, Any] | None:
        """The next message, ``None`` at EOF. ``timeout`` overrides the constructor's."""
        if self._eof:
            return None
        try:
            return self._take(
                self._queue.get(timeout=self._timeout if timeout is None else timeout)
            )
        except queue.Empty:
            raise ProtocolError("the peer sent nothing: a deadlock or a hung peer") from None

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the reading thread to end (it ends at the peer's EOF); ``True`` once it has."""
        self._thread.join(timeout)
        return not self._thread.is_alive()

    def poll(self) -> Any:
        """The next message already received, or ``NOTHING`` without waiting."""
        if self._eof:
            return None
        try:
            return self._take(self._queue.get_nowait())
        except queue.Empty:
            return NOTHING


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


def _wrong(where: str, problem: str) -> WireValueError:
    return WireValueError(f"{where}: {problem}" if where else problem)


def from_wire(
    raw: Any,
    annotation: Any,
    bindings: Mapping[Any, type],
    where: str = "",
    refinements: Mapping[str, Callable[[Any, str], None]] | None = None,
) -> Any:
    """Decode ``raw`` as ``annotation`` (type variables resolved through ``bindings``).

    ``where`` names the member being decoded, so a refusal (-32602) names the failing field.
    ``refinements`` maps a dataclass name to a check run on its wire value before it is decoded
    (a rule the dataclass cannot carry); a check raises :class:`WireValueError` to refuse.
    """
    annotation = bindings.get(annotation, annotation)
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if annotation is Any:
        return raw
    if isinstance(annotation, type) and issubclass(annotation, PurePath):
        try:
            return annotation(path_from_wire(raw))
        except WireValueError as exc:
            raise _wrong(where, str(exc)) from exc
    if origin in (typing.Union, types.UnionType):
        if raw is None and type(None) in args:
            return None
        others = [arg for arg in args if arg is not type(None)]
        if len(others) != 1:
            raise _wrong(where, f"{annotation!r}: an ambiguous union has no wire decoding")
        return from_wire(raw, others[0], bindings, where, refinements)
    if dataclasses.is_dataclass(annotation) and isinstance(annotation, type):
        if not isinstance(raw, Mapping):
            raise _wrong(where, f"{annotation.__name__} must be an object")
        check = (refinements or {}).get(annotation.__name__)
        if check is not None:
            check(raw, where)
        hints = typing.get_type_hints(annotation)
        names = [item.name for item in dataclasses.fields(annotation)]
        unknown = sorted(set(raw) - set(names))
        if unknown:
            raise _wrong(where, f"{annotation.__name__}: unknown members {unknown}")
        for item in dataclasses.fields(annotation):
            if (
                item.name not in raw
                and item.init
                and item.default is dataclasses.MISSING
                and item.default_factory is dataclasses.MISSING
            ):
                raise _wrong(f"{where}.{item.name}" if where else item.name, "required")
        values = {
            name: from_wire(
                raw[name],
                hints[name],
                bindings,
                f"{where}.{name}" if where else name,
                refinements,
            )
            for name in names
            if name in raw
        }
        try:
            return annotation(**values)
        except TypeError as exc:
            raise _wrong(where, f"{annotation.__name__}: {exc}") from exc
    if origin is tuple and len(args) == 2 and args[1] is Ellipsis:
        if not isinstance(raw, list):
            raise _wrong(where, f"{annotation!r} must be an array")
        return tuple(
            from_wire(item, args[0], bindings, f"{where}[{index}]", refinements)
            for index, item in enumerate(raw)
        )
    if origin in (dict, collections.abc.Mapping) and len(args) == 2:
        if not isinstance(raw, Mapping):
            raise _wrong(where, f"{annotation!r} must be an object")
        return {
            str(key): from_wire(
                item, args[1], bindings, f"{where}.{key}" if where else str(key), refinements
            )
            for key, item in raw.items()
        }
    if annotation is bool:
        if not isinstance(raw, bool):
            raise _wrong(where, "expected a boolean")
        return raw
    if annotation in (int, float, str):
        accepted = (int, float) if annotation is float else annotation
        if isinstance(raw, bool) or not isinstance(raw, accepted):
            raise _wrong(where, f"expected {annotation.__name__}")
        return raw
    raise _wrong(where, f"no wire decoding for {annotation!r}")


# -- port signatures: what a port's Protocol and errors say about their wire form --------------


def signature_members(function: Callable[..., Any]) -> list[tuple[str, Any, Any]]:
    """``(name, annotation, default)`` of every named parameter; refuses what has no wire form."""
    hints = typing.get_type_hints(function)
    members: list[tuple[str, Any, Any]] = []
    for name, parameter in inspect.signature(function).parameters.items():
        if name == "self":
            continue
        if parameter.kind in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD):
            raise TypeError(
                f"{function.__qualname__}: variadic parameter {name!r} has no wire form"
            )
        if name not in hints:
            raise TypeError(f"{function.__qualname__}: parameter {name!r} is unannotated")
        members.append((name, hints[name], parameter.default))
    return members


def return_annotation(function: Callable[..., Any]) -> Any:
    hints = typing.get_type_hints(function)
    if "return" not in hints:
        raise TypeError(f"{function.__qualname__}: the return type is unannotated")
    return hints["return"]


def protocol_methods(protocol: type) -> list[str]:
    """A port's call methods, in declaration order: its Protocol's plain functions."""
    return [
        name
        for name, member in vars(protocol).items()
        if not name.startswith("_") and inspect.isfunction(member)
    ]


def protocol_attributes(protocol: type) -> list[str]:
    """A port's constant attributes: its Protocol's properties."""
    return [name for name, member in vars(protocol).items() if isinstance(member, property)]
