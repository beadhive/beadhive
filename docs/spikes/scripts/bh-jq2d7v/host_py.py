"""Host side of the bh-plugin/1 prototype in today's Python bh (bh-jq2d7v).

This is the M1–M4 shape: the Python payload still composes ports, but a provider can live in
another process. Discovery stays the real ``beadhive.kernel.plugins.discover_plugins``, fed by
a manifest source that reads an installed plugin's manifest file (it never starts the plugin);
binding stays the real ``beadhive_plugins.bind_application_port``, handed a proxy object that
satisfies the port's runtime-checkable Protocol. Application code cannot tell the difference.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from slots import (  # noqa: E402
    WORKTREE_MANAGER_REF,
    error_from_json,
    handle_from_json,
    handle_to_json,
    removed_from_json,
    spec_to_json,
)

from beadhive_plugins.contracts import (  # noqa: E402
    DiagnosticCode,
    DiagnosticSeverity,
    ManifestDocument,
    ManifestProvenance,
    PluginDiagnostic,
    ProviderBinding,
    ProviderKey,
    SourceRead,
)
from beadlog_sources.evidence import Artifact, Category  # noqa: E402
from beadlog_sources.readers import ReadRequest  # noqa: E402

PROTOCOL = "bh-plugin/1"
HOST = {"beadhive": "0.42.5", "plugin_kernel": "1.0.0", "wire_release": "2.38.0"}


class ProtocolError(RuntimeError):
    pass


# -- discovery: an installed plugin is a manifest file plus a launch record --------------------


@dataclass(frozen=True)
class InstalledPlugin:
    """What an install step records. ``argv`` lives here, never in the manifest (the manifest
    schema refuses argv); the proposal derives it from a basename in the plugin's own dir."""

    manifest: Path
    argv: tuple[str, ...]


@dataclass(frozen=True)
class ProcessManifestSource:
    """A ``ManifestSource`` for out-of-process plugins: reads manifest bytes, starts nothing."""

    installed: Sequence[InstalledPlugin]

    def read(self, *, allow_external: bool) -> SourceRead:
        if not allow_external:
            return SourceRead(
                diagnostics=tuple(
                    PluginDiagnostic(
                        DiagnosticCode.EXTERNAL_LOADING_DISABLED,
                        DiagnosticSeverity.INFO,
                        "out-of-process plugin manifest was not loaded because policy is disabled",
                        provenance=ManifestProvenance("process", plugin.manifest.stem),
                    )
                    for plugin in self.installed
                )
            )
        return SourceRead(
            tuple(
                ManifestDocument(
                    ManifestProvenance("process", plugin.manifest.stem),
                    plugin.manifest.read_bytes(),
                )
                for plugin in self.installed
            )
        )


# -- the connection ----------------------------------------------------------------------------


@dataclass
class PluginProcess:
    """One running plugin: spawn, handshake, synchronous calls, notifications for streams."""

    installed: InstalledPlugin
    config: Mapping[str, Any] = field(default_factory=dict)
    _next: int = 0

    def start(self) -> dict[str, Any]:
        self.proc = subprocess.Popen(  # noqa: S603 - argv from the install record
            list(self.installed.argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=-1,  # buffered: an unbuffered pipe makes readline() read byte by byte
        )
        manifest = json.loads(self.installed.manifest.read_bytes())
        result = self.request(
            "initialize",
            {
                "protocol": PROTOCOL,
                "host": HOST,
                "plugin_id": manifest["plugin_id"],
                "config": dict(self.config),
            },
        )
        digest = hashlib.sha256(self.installed.manifest.read_bytes()).hexdigest()
        if result["manifest_sha256"] != digest:
            self.close()
            raise ProtocolError("plugin manifest digest differs from the discovered manifest")
        self.served = result["serves"]
        return result

    def request(
        self,
        method: str,
        params: Mapping[str, Any],
        on_items: Any = None,
    ) -> Any:
        self._next += 1
        rid = self._next
        msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        self.proc.stdin.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
        self.proc.stdin.flush()
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise ProtocolError(f"plugin exited (rc={self.proc.poll()}) during {method}")
            reply = json.loads(line)
            if "id" not in reply:  # a notification
                if reply["method"] == "reader/items" and on_items is not None:
                    on_items(reply["params"]["items"])
                continue
            if reply["id"] != rid:
                raise ProtocolError(f"out-of-order reply {reply['id']} for {rid}")
            if "error" in reply:
                raise PluginCallError(reply["error"])
            return reply["result"]

    def close(self) -> int:
        if self.proc.poll() is None:
            try:
                self.request("shutdown", {})
            except (ProtocolError, BrokenPipeError):
                pass
            self.proc.stdin.close()
        return self.proc.wait(timeout=10)


class PluginCallError(Exception):
    def __init__(self, error: dict[str, Any]) -> None:
        super().__init__(error.get("message", ""))
        self.error = error


# -- port proxies --------------------------------------------------------------------------------


class RemoteWorktreeManager:
    """Satisfies ``beadhive_plugins.worktree_slots.WorktreeManager`` (runtime-checkable)."""

    def __init__(self, plugin: PluginProcess) -> None:
        self._plugin = plugin
        served = {c["capability"]: c for c in plugin.served["capabilities"]}
        attrs = served[WORKTREE_MANAGER_REF]["attributes"]
        self._binds = tuple(attrs["binds"])
        self._remove_releases = bool(attrs["remove_releases_bindings"])

    @property
    def binds(self) -> tuple[str, ...]:
        return self._binds

    @property
    def remove_releases_bindings(self) -> bool:
        return self._remove_releases

    def _call(self, method: str, args: dict[str, Any]) -> Any:
        params = {"capability": WORKTREE_MANAGER_REF, "method": method, "args": args}
        try:
            return self._plugin.request("capability/call", params)["value"]
        except PluginCallError as exc:
            raise error_from_json(exc.error) from None

    def create(self, spec):
        return handle_from_json(self._call("create", {"spec": spec_to_json(spec)}))

    def attach(self, spec):
        return handle_from_json(self._call("attach", {"spec": spec_to_json(spec)}))

    def remove(self, handle, force):
        return removed_from_json(
            self._call("remove", {"handle": handle_to_json(handle), "force": force})
        )


class RemoteSourceReader:
    """Satisfies ``beadlog_sources.readers.SourceReader``: artifacts are re-verified on arrival
    (``Artifact.from_json`` recomputes and checks each record's id)."""

    def __init__(self, plugin: PluginProcess, name: str) -> None:
        self._plugin = plugin
        meta = {r["name"]: r for r in plugin.served["readers"]}[name]
        self.name = name
        self.version = meta["version"]
        self.categories = tuple(Category(c) for c in meta["categories"])
        self._has_header_options = meta.get("header_options", False)

    def read(self, request: ReadRequest) -> Iterable[Artifact]:
        out: list[Artifact] = []

        def on_items(items: list[dict[str, Any]]) -> None:
            out.extend(Artifact.from_json(item) for item in items)

        self._plugin.request(
            "reader/read",
            {
                "reader": self.name,
                "root": str(request.root),
                "options": dict(request.options),
                "cursor": request.cursor,
            },
            on_items,
        )
        return out

    def header_options(self, options: Mapping[str, Any]) -> dict[str, Any]:
        params = {"reader": self.name, "options": dict(options)}
        return self._plugin.request("reader/header-options", params)

    def iter_read(self, request: ReadRequest) -> Iterator[Artifact]:
        yield from self.read(request)


def remote_worktree_manager_binding(plugin_id: str, plugin: PluginProcess) -> ProviderBinding:
    from beadhive_plugins.worktree_slots import WORKTREE_MANAGER

    return ProviderBinding(ProviderKey(plugin_id, WORKTREE_MANAGER), RemoteWorktreeManager(plugin))


def python_plugin(script: str, manifest: str) -> InstalledPlugin:
    return InstalledPlugin(HERE / "manifests" / manifest, (sys.executable, str(HERE / script)))
