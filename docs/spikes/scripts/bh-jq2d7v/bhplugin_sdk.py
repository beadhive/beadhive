"""Plugin side of the bh-plugin/1 prototype (bh-jq2d7v): a stdio JSON-RPC loop that serves
Python objects implementing today's ports.

A third-party Python plugin would import a published version of this module (a few hundred
lines, stdlib only), point it at its manifest and hand it its port objects. Nothing here imports
``beadhive``: a plugin depends on the protocol and its port codecs, never on bh's internals.

Framing: one JSON object per line on stdin/stdout (NDJSON, as MCP stdio). stdout carries only
protocol messages; anything a plugin prints for humans goes to stderr.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

PROTOCOL = "bh-plugin/1"
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
PORT_ERROR = -32001
INCOMPATIBLE = -32002
NOT_INITIALIZED = -32003
UNKNOWN_TARGET = -32005


@dataclass
class ServedCapability:
    """One capability port: the object plus a method table of (decode args, encode result)."""

    ref: str
    port: Any
    methods: Mapping[str, tuple[Callable[[dict[str, Any]], tuple[Any, ...]], Callable[[Any], Any]]]
    attributes: Mapping[str, Any] = field(default_factory=dict)
    error_to_json: Callable[[BaseException], dict[str, Any]] | None = None


@dataclass
class ServedReader:
    """One beadlog reader (any object satisfying beadlog_sources.readers.SourceReader)."""

    reader: Any
    make_request: Callable[[Path, Mapping[str, Any], Any], Any]


@dataclass
class PluginServer:
    plugin_id: str
    plugin_version: str
    manifest_path: Path
    capabilities: dict[str, ServedCapability] = field(default_factory=dict)
    readers: dict[str, ServedReader] = field(default_factory=dict)
    subscriptions: dict[str, Callable[[str, dict[str, Any]], None]] = field(default_factory=dict)
    # Host majors this plugin accepts; the host checks the plugin the same way from the manifest.
    plugin_kernel_major: int = 1
    _initialized: bool = False
    _config: dict[str, Any] = field(default_factory=dict)

    # -- framing -----------------------------------------------------------------------------

    def serve(self, rx: BinaryIO | None = None, tx: BinaryIO | None = None) -> int:
        rx = rx or sys.stdin.buffer
        tx = tx or sys.stdout.buffer
        self._tx = tx
        for line in rx:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError as exc:
                self._send({"jsonrpc": "2.0", "id": None, "error": _err(PARSE_ERROR, str(exc))})
                continue
            if "id" not in msg:  # a notification ($/cancel, $/log): nothing to do in the spike
                continue
            if msg.get("method") == "shutdown":
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": None})
                return 0
            self._send(self._dispatch(msg))
        return 0  # EOF: the host went away; exit quietly

    def _send(self, msg: dict[str, Any]) -> None:
        self._tx.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
        self._tx.flush()

    # -- dispatch ----------------------------------------------------------------------------

    def _dispatch(self, msg: dict[str, Any]) -> dict[str, Any]:
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        try:
            if method == "initialize":
                return _ok(rid, self._initialize(params))
            if method == "ping":
                return _ok(rid, params)
            if not self._initialized:
                return _fail(rid, _err(NOT_INITIALIZED, "initialize first"))
            if method == "capability/call":
                return self._call(rid, params)
            if method == "reader/read":
                return self._read(rid, params)
            if method == "reader/header-options":
                served = self.readers[params["reader"]]
                fn = getattr(served.reader, "header_options", None)
                return _ok(rid, dict(fn(params["options"])) if fn else dict(params["options"]))
            if method == "lifecycle/deliver":
                handler = self.subscriptions.get(params["subscription_id"])
                if handler is None:
                    return _fail(rid, _err(UNKNOWN_TARGET, params["subscription_id"]))
                handler(params["event"], params["context"])
                return _ok(rid, {})
            return _fail(rid, _err(METHOD_NOT_FOUND, str(method)))
        except _Refusal as exc:
            return _fail(rid, _err(exc.code, str(exc)))
        except Exception as exc:  # noqa: BLE001 - every failure crosses as a typed error
            return _fail(rid, _err(PORT_ERROR, str(exc), {"kind": type(exc).__name__}))

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("protocol") != PROTOCOL:
            raise _Refusal(INCOMPATIBLE, f"protocol {params.get('protocol')!r} != {PROTOCOL}")
        kernel = str(params["host"]["plugin_kernel"]).split(".", 1)[0]
        if int(kernel) != self.plugin_kernel_major:
            raise _Refusal(INCOMPATIBLE, f"plugin kernel major {kernel} unsupported")
        self._config = dict(params.get("config") or {})
        self._initialized = True
        return {
            "protocol": PROTOCOL,
            "plugin_id": self.plugin_id,
            "plugin_version": self.plugin_version,
            "manifest_sha256": hashlib.sha256(self.manifest_path.read_bytes()).hexdigest(),
            "serves": {
                "capabilities": [
                    {"capability": c.ref, "methods": sorted(c.methods), "attributes": c.attributes}
                    for c in self.capabilities.values()
                ],
                "readers": [
                    {
                        "name": name,
                        "version": str(r.reader.version),
                        "categories": [str(c) for c in r.reader.categories],
                        "header_options": hasattr(r.reader, "header_options"),
                    }
                    for name, r in self.readers.items()
                ],
                "subscriptions": sorted(self.subscriptions),
            },
        }

    def _call(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        served = self.capabilities.get(params["capability"])
        if served is None or params["method"] not in served.methods:
            target = f"{params['capability']}.{params['method']}"
            return _fail(rid, _err(UNKNOWN_TARGET, target))
        decode, encode = served.methods[params["method"]]
        try:
            value = getattr(served.port, params["method"])(*decode(params["args"]))
        except Exception as exc:  # noqa: BLE001 - a port error, typed by the slot's codec
            mapper = served.error_to_json
            error = (
                mapper(exc) if mapper else _err(PORT_ERROR, str(exc), {"kind": type(exc).__name__})
            )
            return _fail(rid, error)
        return _ok(rid, {"value": encode(value)})

    def _read(self, rid: int, params: dict[str, Any]) -> dict[str, Any]:
        served = self.readers.get(params["reader"])
        if served is None:
            return _fail(rid, _err(UNKNOWN_TARGET, params["reader"]))
        batch_size = int(params.get("batch", 256))
        request = served.make_request(Path(params["root"]), params["options"], params.get("cursor"))
        batch: list[dict[str, Any]] = []
        count = 0
        for artifact in served.reader.read(request):
            batch.append(artifact.to_json())
            count += 1
            if len(batch) >= batch_size:
                self._send(_note("reader/items", {"request": rid, "items": batch}))
                batch = []
        if batch:
            self._send(_note("reader/items", {"request": rid, "items": batch}))
        return _ok(rid, {"count": count})


class _Refusal(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _err(code: int, message: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "message": message}
    if data:
        out["data"] = data
    return out


def _ok(rid: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _fail(rid: Any, error: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": error}


def _note(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}
