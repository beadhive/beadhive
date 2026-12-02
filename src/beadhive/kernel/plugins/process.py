"""The host side of bh-plugin/1: out-of-process plugins behind the plugin kernel (bh-icjn2i).

The plugin boundary is published in wire release 2.39.0 (``docs/schemas/wire/README.md``,
"bh-plugin/1"). This module is the product host. Nothing here runs by default: a composition
root reaches it only when ``plugin_kernel.allow_external_entry_points`` is on and the plugin is
named in ``plugin_kernel.enabled`` (see :mod:`beadhive.kernel.plugins.process_policy`).

* :class:`Connection` is the protocol engine over any channel: requests, the full-duplex input
  thread, reverse requests served while a host request waits, and the coalesced credit window.
  The conformance recorder's reference host (``scripts/record_plugin_conformance.py``) is built
  on it, so the two cannot diverge.
* :class:`ProcessPlugin` is one plugin process: spawn, handshake, shutdown.
* :class:`ProcessManifestSource` is a ``ManifestSource`` that reads installed manifest files and
  never starts a plugin.
* :func:`port_proxy` builds a typed proxy for a port from its ``Protocol`` and payload types, so
  application code cannot tell a plugin process from an in-process provider.
"""

from __future__ import annotations

import hashlib
import inspect
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from beadhive_plugins.contracts import (
    DiagnosticCode,
    DiagnosticSeverity,
    ManifestDocument,
    ManifestProvenance,
    PluginDiagnostic,
    SourceRead,
)
from beadhive_plugins.wire import (
    DEFAULT_WINDOW,
    HOST_METHODS,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
    PORT_ERROR,
    PROTOCOL,
    Channel,
    ProtocolError,
    ReadAhead,
    StdioChannel,
    WireValueError,
    fail,
    from_wire,
    note,
    ok,
    protocol_attributes,
    protocol_methods,
    return_annotation,
    signature_members,
    to_wire,
)

__all__ = [
    "Connection",
    "HostIdentity",
    "InstalledPlugin",
    "PluginCallError",
    "PluginPortError",
    "PluginProcessError",
    "PortSpec",
    "ProcessManifestSource",
    "ProcessPlugin",
    "ProcessPluginPool",
    "ReverseRefused",
    "port_proxy",
    "probe_executable_versions",
]

#: The environment variables a plugin process inherits unless the caller passes its own ``env``.
#: The host hands a plugin only its own config and the credentials the operator granted, so an
#: ambient token (``GH_TOKEN`` and the like) is not inherited by default.
INHERITED_ENVIRONMENT = (
    "PATH",
    "HOME",
    "USER",
    "LOGNAME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
    "TZ",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "USERPROFILE",
)


def _is_id(value: Any) -> bool:
    """A JSON-RPC id as bh-plugin/1 types it: an integer, never a bool or a float."""
    return type(value) is int


def _error_problem(error: Any) -> str:
    """Why a JSON-RPC ``error`` member is malformed, ``""`` if it is well formed."""
    if not isinstance(error, dict):
        return "error is not an object"
    if type(error.get("code")) is not int:
        return "error.code is not an integer"
    if not isinstance(error.get("message"), str):
        return "error.message is not a string"
    if error.get("data") is not None and not isinstance(error["data"], dict):
        return "error.data is not an object"
    return ""


class PluginCallError(RuntimeError):
    """The plugin answered a request with a JSON-RPC error: ``code`` and ``kind`` survive."""

    def __init__(self, error: Mapping[str, Any]) -> None:
        super().__init__(str(error.get("message", "")))
        self.code = int(error.get("code", 0))
        self.data: Mapping[str, Any] = error.get("data") or {}
        kind = self.data.get("kind")
        self.kind: str | None = kind if isinstance(kind, str) else None


class PluginProcessError(ProtocolError):
    """The plugin process failed or broke the protocol; the message names the plugin."""

    def __init__(self, plugin_id: str, problem: str) -> None:
        super().__init__(f"plugin {plugin_id!r} failed: {problem}")
        self.plugin_id = plugin_id
        self.problem = problem


class PluginPortError(PluginCallError):
    """A typed port error whose kind the host has no local class for; ``kind`` is its identity."""


class ReverseRefused(Exception):
    """A reverse-request handler refuses its params: the host answers -32602 with this text."""


@dataclass(frozen=True)
class HostIdentity:
    """The host's lockstep identity in ``initialize`` (ADR Decision 6)."""

    beadhive: str
    plugin_kernel: str
    wire_release: str

    def wire(self) -> dict[str, str]:
        return {
            "beadhive": self.beadhive,
            "plugin_kernel": self.plugin_kernel,
            "wire_release": self.wire_release,
        }


ReverseHandler = Callable[[dict[str, Any]], Any]


class Connection:
    """The host end of one bh-plugin/1 connection over ``channel``.

    Its input is read by a thread (:class:`~beadhive_plugins.wire.ReadAhead`), the full-duplex
    rule: a pending write never stops it reading. While a request of its own is outstanding it

    * serves reverse requests through ``reverse`` (a method name to a handler of the params; it
      refuses one it did not offer with -32601, and one that does not name the outstanding
      request, or that its handler refuses, with -32602), and never sends a new request while
      it is serving one;
    * consumes ``reader/items`` and returns credit coalesced: one ``reader/credit`` once it has
      consumed ``ceil(window / 2)`` batches since the last one, so a plugin can never starve.

    One request is outstanding at a time. ``on_send`` and ``on_receive`` observe every message
    in the order this side sent and received it (the recorder logs with them).
    """

    def __init__(
        self,
        channel: Channel,
        *,
        reverse: Mapping[str, ReverseHandler] | None = None,
        timeout: float | None = None,
        on_send: Callable[[dict[str, Any]], None] | None = None,
        on_receive: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.channel = channel
        self.reverse = dict(reverse or {})
        self.timeout = timeout
        self._on_send = on_send
        self._on_receive = on_receive
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._input: ReadAhead | None = None
        self._broken: str | None = None

    @property
    def broken(self) -> str | None:
        """Why this connection can carry no further request, once it cannot."""
        return self._broken

    def _send(self, message: dict[str, Any]) -> None:
        if self._on_send is not None:
            self._on_send(message)
        try:
            self.channel.send(message)
        except (OSError, ValueError) as exc:
            self._broken = f"the plugin's input is closed: {exc}"
            raise ProtocolError(self._broken) from exc

    def _recv(self, timeout: float | None) -> dict[str, Any]:
        if self._input is None:
            self._input = ReadAhead(self.channel, timeout=self.timeout)
        try:
            message = self._input.recv(timeout)
        except ProtocolError as exc:
            self._broken = str(exc)
            raise
        except Exception as exc:  # noqa: BLE001 - garbage or a dead pipe ends the connection
            self._broken = f"the plugin sent an unusable message: {exc}"
            raise ProtocolError(self._broken) from exc
        if message is None:
            self._broken = "the plugin closed its stdout"
            raise ProtocolError(self._broken)
        if self._on_receive is not None:
            self._on_receive(message)
        return message

    def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        on_items: Callable[[list[dict[str, Any]]], None] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one request; serve the plugin until its response arrives, and return it raw."""
        with self._lock:
            if self._broken is not None:
                raise ProtocolError(f"the connection is unusable: {self._broken}")
            rid = next(self._ids)
            message: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
            if params is not None:
                message["params"] = dict(params)
            window = DEFAULT_WINDOW
            if method == "reader/read" and params is not None:
                window = int(params.get("window", DEFAULT_WINDOW))
            threshold = (window + 1) // 2  # ceil(window / 2): the plugin can never starve
            consumed = 0
            self._send(message)
            while True:
                reply = self._recv(timeout)
                kind = reply.get("method")
                if kind is None:
                    if not _is_id(reply.get("id")) or reply.get("id") != rid:
                        self._broken = f"a response to unknown request {reply.get('id')!r}"
                        raise ProtocolError(self._broken)
                    return reply
                if kind == "reader/items":
                    body = reply.get("params")
                    if method != "reader/read" or not isinstance(body, dict):
                        self._broken = "reader/items for a request that is not reading"
                        raise ProtocolError(self._broken)
                    if body.get("request") != rid or not isinstance(body.get("items"), list):
                        self._broken = "reader/items params are malformed (request, items)"
                        raise ProtocolError(self._broken)
                    if on_items is not None:
                        on_items(body["items"])
                    consumed += 1
                    if consumed >= threshold:
                        self._send(note("reader/credit", {"request": rid, "batches": consumed}))
                        consumed = 0
                elif "id" in reply:
                    if not _is_id(reply["id"]):
                        self._broken = "a reverse request has an id that is not an integer"
                        raise ProtocolError(self._broken)
                    self._send(self._serve(reply, rid))

    def call(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        on_items: Callable[[list[dict[str, Any]]], None] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """:meth:`request`, returning the result or raising :class:`PluginCallError`."""
        reply = self.request(method, params, on_items=on_items, timeout=timeout)
        if "error" in reply:
            problem = _error_problem(reply["error"])
            if problem:
                self._broken = f"the plugin sent a malformed error member: {problem}"
                raise ProtocolError(self._broken)
            raise PluginCallError(reply["error"])
        return reply.get("result")

    def _serve(self, request: dict[str, Any], outstanding: int) -> dict[str, Any]:
        rid, method = request["id"], request.get("method")
        handler = self.reverse.get(method) if isinstance(method, str) else None
        if handler is None:
            return fail(rid, METHOD_NOT_FOUND, f"the host does not serve {method}")
        params = request.get("params")
        if not isinstance(params, dict) or params.get("request") != outstanding:
            return fail(rid, INVALID_PARAMS, "params.request must name the outstanding request")
        try:
            return ok(rid, handler(params))
        except ReverseRefused as exc:
            return fail(rid, INVALID_PARAMS, str(exc))

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the input thread, which ends at the peer's EOF; ``True`` once it has."""
        return True if self._input is None else self._input.join(timeout)


# -- installed plugins ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstalledPlugin:
    """One installed out-of-process plugin: its directory, manifest bytes and executable.

    The manifest bytes are those discovery validated, so the digest the plugin reports in
    ``initialize`` is checked against exactly them. ``executable`` is a basename resolved inside
    ``directory`` (``plugin-manifest-v1`` ``runtime.executable``), never an argv.
    """

    plugin_id: str
    directory: Path
    manifest: bytes
    executable: Path

    @property
    def manifest_sha256(self) -> str:
        return hashlib.sha256(self.manifest).hexdigest()


def untrusted_reason(path: Path, *, ancestor: bool = False) -> str:
    """Why ``path`` may not be trusted to hold a plugin, StrictModes-style; ``""`` if it may.

    On POSIX it must be owned by the current user or root and writable by neither group nor
    others: whoever can edit it can make bh run anything. An ``ancestor`` directory above the
    plugin may also be group- or world-writable when it is sticky and not your own (``/tmp``;
    root, or root as a sandbox shows it, owns it).
    Not checked where there is no POSIX ownership model (Windows).
    """
    if os.name != "posix":
        return ""
    info = path.stat()
    trusted_owners = {os.geteuid(), 0}
    if ancestor and _overflow_trusted():
        # An owner the sandbox cannot map shows as the overflow uid: root outside it. On a real
        # host that uid is an ordinary account, so it is trusted only inside a user namespace.
        trusted_owners.add(_overflow_uid())
    if info.st_uid not in trusted_owners:
        return f"{path} is owned by another user"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        if ancestor and info.st_mode & stat.S_ISVTX and info.st_uid != os.geteuid():
            return ""
        return f"{path} is writable by group or others (fix: chmod g-w,o-w {path})"
    return ""


def _overflow_trusted_for(uid_map: str, overflow: int) -> bool:
    """Whether the overflow uid means "root outside this user namespace" for ``uid_map``.

    Only in a non-initial user namespace, and only when no mapped range contains the uid: if a
    range does, a file shown with that uid belongs to a real mapped account.
    """
    rows = [line.split() for line in uid_map.splitlines() if line.strip()]
    if not rows or rows == [["0", "0", "4294967295"]]:
        return False
    try:
        return not any(int(i) <= overflow < int(i) + int(n) for i, _outside, n in rows)
    except ValueError:
        return False


def _overflow_trusted() -> bool:
    try:
        with open("/proc/self/uid_map", encoding="ascii") as handle:
            return _overflow_trusted_for(handle.read(), _overflow_uid())
    except OSError:
        return False


def _overflow_uid() -> int:
    """The uid the kernel shows for an owner it cannot map (``nobody``; root in a sandbox)."""
    try:
        with open("/proc/sys/kernel/overflowuid", encoding="ascii") as handle:
            return int(handle.read())
    except (OSError, ValueError):
        return 65534


def _holders(path: Path) -> list[Path]:
    """Every real directory that holds a component of ``path``, secure-path style.

    ``path`` is walked component by component from ``/`` without resolving it first. The
    directory holding each component is recorded whether or not the component is a link, and
    each link's target is followed the same way, so the holders along every link chain are
    recorded too. A ``..`` is applied to the real directory reached so far.
    """
    holders: list[Path] = []
    followed = 0

    def walk(parts: Sequence[str], current: Path, depth: int) -> Path:
        nonlocal followed
        for part in parts:
            if part in {"", "."}:
                continue
            holders.append(current)
            if part == "..":
                current = current.parent
                continue
            entry = current / part
            if entry.is_symlink():
                followed += 1  # every link followed counts, however it is nested
                if followed > 40:
                    raise OSError("too many levels of symbolic links")
                target = Path(os.readlink(entry))
                base, rest = (
                    (Path(target.anchor), target.parts[1:])
                    if target.is_absolute()
                    else (current, target.parts)
                )
                current = walk(rest, base, depth + 1)
            else:
                current = entry
        return current

    absolute = path if path.is_absolute() else Path.cwd() / path
    walk(absolute.parts[1:], Path(absolute.anchor), 0)
    return holders


def trust_problem(directory: Path, executable: Path) -> str:
    """Why a plugin directory and its executable may not be executed; ``""`` if they may.

    The executable and the manifest must resolve inside the plugin directory, and every
    directory from each of them up to the plugin directory must be trusted. The plugin
    directory's own path is then walked unresolved (:func:`_holders`): the directory holding
    every component and every link target must be trusted, down from your home directory (or
    from ``/`` when the path is outside it). A directory is trusted when it is owned by you or
    root and writable by neither group nor others.
    """
    if os.name != "posix":
        return ""
    real = directory.resolve()
    manifest = (real / "manifest.json").resolve()
    program = executable.resolve()
    for name, path in (("runtime.executable", program), ("manifest.json", manifest)):
        if not path.is_relative_to(real):
            return f"{name} resolves outside the plugin directory"
    checks: list[tuple[Path, bool]] = [(program, False), (manifest, False)]
    for leaf in (program, manifest):
        parent = leaf.parent
        while True:
            checks.append((parent, False))
            if parent == real:
                break
            parent = parent.parent
    try:
        home: Path | None = Path.home().resolve()
    except (RuntimeError, OSError):
        home = None
    try:
        holders = _holders(directory)
    except OSError as exc:
        return f"{directory} cannot be walked: {exc}"
    # Ancestors of $HOME are out of scope only for a plugin that lives inside it.
    inside_home = home is not None and real.is_relative_to(home)
    above_home = set(home.parents) if home is not None and inside_home else set()
    for holder in holders:
        if holder not in above_home:
            checks.append((holder, True))
    for path, ancestor in checks:
        reason = untrusted_reason(path, ancestor=ancestor)
        if reason:
            return reason
    return ""


def installed_problem(installed: InstalledPlugin) -> str:
    """Re-check an installed plugin immediately before it is spawned (the swap defence)."""
    executable = installed.executable
    if executable.resolve() != executable:
        return f"{executable} is now reached through a link"
    problem = trust_problem(installed.directory, executable)
    if problem:
        return problem
    try:
        if (installed.directory / "manifest.json").read_bytes() != installed.manifest:
            return "the manifest changed after discovery validated it"
    except OSError as exc:
        return f"the manifest cannot be read: {exc.strerror or exc}"
    return ""


def _executable_problem(directory: Path, runtime: Any) -> tuple[Path | None, str]:
    if not isinstance(runtime, dict):
        return None, "the manifest declares no runtime"
    if runtime.get("protocol") != PROTOCOL:
        return None, f"runtime.protocol must be {PROTOCOL!r}"
    name = runtime.get("executable")
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or any(sep in name for sep in ("/", "\\", os.sep, os.altsep or "/"))
    ):
        return None, "runtime.executable must be a basename inside the plugin's directory"
    path = directory / name
    if not path.is_file() or not os.access(path, os.X_OK):
        return None, f"runtime.executable {name!r} is not an executable file in {directory}"
    resolved = path.resolve()
    reason = trust_problem(directory, resolved)
    if reason:
        return None, reason
    return resolved, ""


@dataclass
class ProcessManifestSource:
    """A ``ManifestSource`` for out-of-process plugins: reads manifest files, starts nothing.

    Each root holds one directory per plugin, named for the plugin id: ``<root>/<id>/manifest.json``
    beside the executable ``runtime.executable`` names. The source yields a plugin only when the
    host is allowed to load external plugins and ``opted_in`` names it (the per-plugin opt-in).
    With the gate off it touches no file.
    """

    roots: Sequence[Path]
    opted_in: frozenset[str] = frozenset()
    installed: dict[str, InstalledPlugin] = field(default_factory=dict, init=False)

    def _diagnostic(
        self, code: DiagnosticCode, severity: DiagnosticSeverity, detail: str, name: str
    ) -> PluginDiagnostic:
        return PluginDiagnostic(
            code, severity, detail, provenance=ManifestProvenance("process", name)
        )

    def read(self, *, allow_external: bool) -> SourceRead:
        if not allow_external:
            return SourceRead(
                diagnostics=tuple(
                    self._diagnostic(
                        DiagnosticCode.EXTERNAL_LOADING_DISABLED,
                        DiagnosticSeverity.INFO,
                        "out-of-process plugins were not loaded because "
                        "plugin_kernel.allow_external_entry_points is off",
                        str(root),
                    )
                    for root in self.roots
                )
            )
        documents: list[ManifestDocument] = []
        diagnostics: list[PluginDiagnostic] = []
        self.installed.clear()
        for root in sorted(self.roots):
            try:
                children = sorted(path for path in root.iterdir() if path.is_dir())
            except FileNotFoundError:
                continue
            except OSError as exc:
                diagnostics.append(
                    self._diagnostic(
                        DiagnosticCode.SOURCE_FAILURE,
                        DiagnosticSeverity.ERROR,
                        f"cannot list {root}: {exc.strerror or exc}",
                        str(root),
                    )
                )
                continue
            for directory in children:
                manifest_path = directory / "manifest.json"
                if not manifest_path.is_file():
                    continue
                name = directory.name
                if name not in self.opted_in:
                    diagnostics.append(
                        self._diagnostic(
                            DiagnosticCode.EXTERNAL_LOADING_DISABLED,
                            DiagnosticSeverity.INFO,
                            f"plugin {name!r} was not loaded: set "
                            f"plugin_kernel.enabled.{name} to true to opt it in",
                            name,
                        )
                    )
                    continue
                payload = manifest_path.read_bytes()
                try:
                    declared = json.loads(payload)
                    plugin_id = declared["plugin_id"]
                    runtime = declared.get("runtime")
                except (ValueError, KeyError, TypeError, AttributeError):
                    plugin_id, runtime = None, None
                executable, problem = (
                    _executable_problem(directory, runtime)
                    if plugin_id == name
                    else (None, f"manifest plugin_id must equal the directory name {name!r}")
                )
                if executable is None:
                    diagnostics.append(
                        self._diagnostic(
                            DiagnosticCode.SOURCE_FAILURE,
                            DiagnosticSeverity.ERROR,
                            f"plugin {name!r}: {problem}",
                            name,
                        )
                    )
                    continue
                self.installed[name] = InstalledPlugin(name, directory, payload, executable)
                documents.append(ManifestDocument(ManifestProvenance("process", name), payload))
        return SourceRead(tuple(documents), tuple(diagnostics))


_EXECUTABLE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def probe_executable_versions(names: Iterable[str]) -> dict[str, str]:
    """``name -> x.y.z`` for each executable on PATH whose ``--version`` prints one.

    Call it only with names a validated manifest declared. It still refuses anything that is
    not a plain basename (never a path), looks it up on the scrubbed ``PATH`` and runs it with
    the scrubbed environment, so a probe child sees no ambient secret. An absent or unparsable
    executable is simply missing, which discovery reports as its own diagnostic.
    """
    env = _scrubbed_environment()
    found: dict[str, str] = {}
    for name in sorted(set(names)):
        if _EXECUTABLE_NAME.fullmatch(name) is None:
            continue
        located = shutil.which(name, path=env.get("PATH"))
        if located is None:
            continue
        try:
            out = subprocess.run(  # noqa: S603 - a validated basename, no shell
                [located, "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
                env=env,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", out)
        if match:
            found[name] = f"{match.group(1)}.{match.group(2)}.{match.group(3) or 0}"
    return found


# -- one plugin process --------------------------------------------------------------------------


def _scrubbed_environment() -> dict[str, str]:
    return {key: os.environ[key] for key in INHERITED_ENVIRONMENT if key in os.environ}


class ProcessPlugin:
    """One plugin process: spawned on first use, handshaken, and shut down by :meth:`close`.

    The handshake refuses a plugin that answers a different protocol or plugin id, or whose
    manifest digest differs from the manifest discovery validated. :meth:`close` sends
    ``shutdown``, closes the plugin's stdin, waits for it to exit (killing only the process this
    host started if it does not), and joins the input thread.
    """

    def __init__(
        self,
        installed: InstalledPlugin,
        *,
        host: HostIdentity,
        config: Mapping[str, Any] | None = None,
        credentials: Mapping[str, str] | None = None,
        reverse: Mapping[str, ReverseHandler] | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
        handshake_timeout: float | None = 30.0,
        shutdown_timeout: float = 10.0,
    ) -> None:
        self.installed = installed
        self.host = host
        self.config = dict(config or {})
        self.credentials = dict(credentials or {})
        self.reverse = dict(reverse or {})
        self.env = dict(env) if env is not None else _scrubbed_environment()
        self.timeout = timeout
        self.handshake_timeout = handshake_timeout
        self.shutdown_timeout = shutdown_timeout
        self.serves: dict[str, Any] = {}
        self._failure: PluginProcessError | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._connection: Connection | None = None
        self._lock = threading.Lock()

    @property
    def started(self) -> bool:
        return self._connection is not None

    def _fail_with(self, problem: str) -> PluginProcessError:
        """Record the plugin as failed for the rest of this process's life; tear it down."""
        failure = PluginProcessError(self.installed.plugin_id, problem)
        self._failure = failure
        self._shutdown(polite=False)
        return failure

    def _again(self) -> PluginProcessError:
        """A fresh error for a plugin that already failed, caused by the stored one.

        Raising the stored object again would grow its traceback on every re-raise.
        """
        assert self._failure is not None
        error = PluginProcessError(self._failure.plugin_id, self._failure.problem)
        error.__cause__ = self._failure
        return error

    @property
    def failure(self) -> PluginProcessError | None:
        """The error that ended this plugin, re-raised by every later use (no respawn)."""
        return self._failure

    def start(self) -> dict[str, Any]:
        """Spawn and handshake once; later calls return the same ``initialize`` result.

        A plugin that has failed stays failed: its error is raised again and it is never
        respawned, so a replaced executable cannot be picked up by a retry.
        """
        with self._lock:
            if self._failure is not None:
                raise self._again()
            if self._connection is not None:
                return self.serves
            problem = installed_problem(self.installed)
            if problem:
                raise self._fail_with(f"refusing to start: {problem}")
            try:
                process = subprocess.Popen(  # noqa: S603 - the executable is a manifest basename
                    [str(self.installed.executable)],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    cwd=self.installed.directory.resolve(),
                    env=self.env,
                )
            except OSError as exc:
                raise self._fail_with(f"cannot start: {exc}") from exc
            assert process.stdin is not None and process.stdout is not None
            connection = Connection(
                StdioChannel(process.stdout, process.stdin),
                reverse=self.reverse,
                timeout=self.timeout,
            )
            self._process, self._connection = process, connection
            try:
                self._handshake(connection)
            except ProtocolError as exc:
                raise self._fail_with(str(exc)) from exc
            except BaseException:
                self._shutdown(polite=False)
                raise
            return self.serves

    def initialize_params(self) -> dict[str, Any]:
        """The ``initialize`` request params this host sends (``InitializeParams``)."""
        params: dict[str, Any] = {
            "protocol": PROTOCOL,
            "host": self.host.wire(),
            "plugin_id": self.installed.plugin_id,
            "config": self.config,
        }
        if self.reverse:
            params["host_methods"] = sorted(set(self.reverse) & set(HOST_METHODS))
        if self.credentials:
            params["credentials"] = self.credentials
        return params

    def _handshake(self, connection: Connection) -> None:
        params = self.initialize_params()
        result = connection.call("initialize", params, timeout=self.handshake_timeout)
        if not isinstance(result, dict) or not isinstance(result.get("serves"), dict):
            raise ProtocolError("the initialize result is malformed (not an object with serves)")
        if result.get("protocol") != PROTOCOL:
            raise ProtocolError(f"the plugin answered protocol {result.get('protocol')!r}")
        if result.get("plugin_id") != self.installed.plugin_id:
            raise ProtocolError(
                f"the plugin identifies as {result.get('plugin_id')!r}, "
                f"not {self.installed.plugin_id!r}"
            )
        if result.get("manifest_sha256") != self.installed.manifest_sha256:
            raise ProtocolError("the plugin's manifest digest differs from the discovered manifest")
        self.serves = dict(result["serves"])

    @property
    def connection(self) -> Connection:
        self.start()
        assert self._connection is not None
        return self._connection

    def call(self, method: str, params: Mapping[str, Any] | None = None, **kwargs: Any) -> Any:
        """Call the plugin; a failed or protocol-breaking process raises ``PluginProcessError``.

        The broken process is torn down at once, without the polite shutdown wait.
        """
        connection = self.connection
        if self._failure is not None:
            raise self._again()
        try:
            return connection.call(method, params, **kwargs)
        except PluginProcessError:
            raise
        except ProtocolError as exc:
            with self._lock:
                raise self._fail_with(str(exc)) from exc

    def fail(self, problem: str) -> PluginProcessError:
        """Mark the plugin failed (it broke the protocol); returns the error to raise."""
        with self._lock:
            return self._fail_with(problem)

    def close(self) -> int | None:
        """Shut the plugin down; the exit status of the process, ``None`` if never started."""
        with self._lock:
            return self._shutdown(polite=True)

    def _shutdown(self, *, polite: bool) -> int | None:
        process, connection = self._process, self._connection
        self._process = self._connection = None
        if process is None:
            return None
        assert process.stdin is not None and process.stdout is not None
        if polite and connection is not None and connection.broken is None:
            try:
                connection.call("shutdown", {}, timeout=self.shutdown_timeout)
            except (ProtocolError, PluginCallError, OSError):
                pass
        if not polite:
            process.kill()  # a broken or refused plugin: the one process this host started
        try:
            process.stdin.close()  # EOF: the plugin's cue to exit, whether or not it replied
        except OSError:
            pass
        try:
            status = process.wait(timeout=self.shutdown_timeout)
        except subprocess.TimeoutExpired:
            process.kill()  # the one process this host started
            status = process.wait()
        if connection is not None:
            connection.join(self.shutdown_timeout)
        process.stdout.close()
        return status


class ProcessPluginPool:
    """The plugin processes one bh invocation has started, closed together."""

    def __init__(self) -> None:
        self._plugins: dict[str, ProcessPlugin] = {}
        self._lock = threading.Lock()

    def get(self, installed: InstalledPlugin, make: Callable[[], ProcessPlugin]) -> ProcessPlugin:
        with self._lock:
            plugin = self._plugins.get(installed.plugin_id)
            if plugin is None or plugin.installed != installed:
                plugin = self._plugins[installed.plugin_id] = make()
            return plugin

    def close_all(self) -> None:
        with self._lock:
            plugins, self._plugins = list(self._plugins.values()), {}
        for plugin in plugins:
            plugin.close()


# -- typed proxies -------------------------------------------------------------------------------


@dataclass(frozen=True)
class PortSpec:
    """One capability port major that crosses bh-plugin/1 ``capability/call``.

    ``protocol`` is the runtime-checkable port ``Protocol``; ``bindings`` binds its type
    variables to the concrete frozen dataclasses; ``attributes`` is the dataclass of the
    constant port attributes reported by ``initialize``; ``errors`` the typed port errors.
    ``refinements`` adds JSON Schema keywords to a named payload definition, for a wire rule the
    dataclass cannot carry. The payload artifact is generated from this by
    ``scripts/generate_plugin_wire_schemas.py`` and the proxy is built from it by
    :func:`port_proxy`, so the published schema and the host cannot disagree.
    """

    capability: str
    api_version: int
    protocol: type
    bindings: Mapping[Any, type]
    attributes: type
    errors: tuple[type[BaseException], ...]
    refinements: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"{self.capability}@{self.api_version}"


def _decode_error(spec: PortSpec, error: PluginCallError) -> BaseException:
    """The typed port error a ``-32001`` reply carries, or :class:`PluginPortError`."""
    for declared in spec.errors:
        if error.kind == declared.__name__:
            fields = error.data.get("fields") or {}
            try:
                values = {
                    name: from_wire(fields[name], annotation, spec.bindings, name)
                    for name, annotation, _ in signature_members(declared.__init__)
                    if name in fields
                }
                return declared(**values)
            except (TypeError, ValueError):
                break
    return PluginPortError({"code": error.code, "message": str(error), "data": error.data})


def port_proxy(spec: PortSpec, plugin: ProcessPlugin) -> Any:
    """An object satisfying ``spec.protocol`` whose methods call ``plugin`` over bh-plugin/1.

    Starting the plugin is part of building the proxy: the port's constant attributes come from
    ``initialize``. A plugin that does not serve the capability or one of its methods is refused.
    Arguments and results cross as the port's published payload types; a typed port error
    comes back as the same exception class the in-process provider raises.
    """
    serves = plugin.start()
    try:
        entry = next(
            (c for c in serves.get("capabilities", []) if c["capability"] == spec.ref), None
        )
        if entry is None:
            raise plugin.fail(f"the plugin does not serve {spec.ref}")
        wanted = protocol_methods(spec.protocol)
        missing = sorted(set(wanted) - set(entry["methods"]))
        if missing:
            raise plugin.fail(f"the plugin does not serve {spec.ref} methods {missing}")
        constants = from_wire(
            entry.get("attributes", {}), spec.attributes, spec.bindings, "attributes"
        )
    except (KeyError, TypeError, AttributeError, WireValueError) as exc:
        raise plugin.fail(f"the initialize result is malformed: {exc!r}") from exc

    namespace: dict[str, Any] = {}
    for name in protocol_attributes(spec.protocol):
        namespace[name] = property(lambda _self, _name=name: getattr(constants, _name))
    for name in wanted:
        namespace[name] = _method(spec, plugin, name)
    return type(f"Process{spec.protocol.__name__}", (), namespace)()


def _method(spec: PortSpec, plugin: ProcessPlugin, name: str) -> Callable[..., Any]:
    function = vars(spec.protocol)[name]
    signature = inspect.signature(function)
    result_type = return_annotation(function)

    def call(self: object, *args: Any, **kwargs: Any) -> Any:
        bound = signature.bind(self, *args, **kwargs)
        bound.apply_defaults()
        wire = {key: to_wire(value) for key, value in bound.arguments.items() if key != "self"}
        params = {"capability": spec.ref, "method": name, "args": wire}
        try:
            reply = plugin.call("capability/call", params)
        except PluginCallError as exc:
            if exc.code == PORT_ERROR:
                raise _decode_error(spec, exc) from None
            raise
        try:
            return from_wire(reply["value"], result_type, spec.bindings, "result")
        except (KeyError, TypeError, WireValueError) as exc:
            raise plugin.fail(f"{name} returned an invalid result: {exc!r}") from exc

    call.__name__ = name
    call.__qualname__ = f"{spec.protocol.__name__}.{name}"
    return call
