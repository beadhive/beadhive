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

This module is also the reference the rules are tested against, and it records through the
product on both sides. The plugin side is the plugin SDK, ``beadhive_plugin_sdk.PluginServer``
(bh-yogyfo): this script adds only the ``beadlog_sources`` request class and a check of every
call against the published payload artifact, which the stdlib-only SDK cannot run. The wire
layer (framing, the path codec, the full-duplex reader, the payload codec) is
``beadhive_plugin_sdk.wire`` and the host is the product's own
``beadhive.kernel.plugins.process.Connection`` (bh-icjn2i): ``HostSession`` here only logs it.
The recorded fixtures are therefore a test of the SDK through the real host.

Usage::

    uv run python scripts/record_plugin_conformance.py          # rewrite the fixture file
    uv run python scripts/record_plugin_conformance.py --check  # record twice, refuse drift
    uv run python scripts/record_plugin_conformance.py --serve NAME   # one plugin on stdio

Rewrite the file only while the latest wire release is unpublished on your branch.
"""

from __future__ import annotations

import argparse
import importlib.util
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
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from beadhive.kernel.plugins.process import Connection, ReverseRefused  # noqa: E402
from beadhive_plugin_sdk import (  # noqa: E402,F401 - the plugin side this script records
    HostCallError,
    ServedMethods,
    ServedPort,
)
from beadhive_plugin_sdk import PluginServer as SdkPluginServer  # noqa: E402
from beadhive_plugin_sdk.wire import (  # noqa: E402,F401 - the codec this script records against  # noqa: E402,F401
    CANCELLED,
    DEFAULT_BATCH,
    DEFAULT_WINDOW,
    HOST_METHODS,
    INCOMPATIBLE,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    MAX_BATCH,
    MAX_WINDOW,
    METHOD_NOT_FOUND,
    NOT_INITIALIZED,
    NOTHING,
    PARSE_ERROR,
    PORT_ERROR,
    PROTOCOL,
    UNKNOWN_TARGET,
    Channel,
    ProtocolError,
    ReadAhead,
    StdioChannel,
    WirePathError,
    WireValueError,
    bounded,
    decode_message,
    encode_message,
    fail,
    from_wire,
    note,
    ok,
    path_from_wire,
    path_to_wire,
    to_wire,
)

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "docs" / "schemas" / "wire"
ARTIFACT_ID = "urn:beadhive:wire-fixtures:plugin-conformance:1"
FILENAME = "plugin-conformance-v1.json"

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


class SchemaServedPort(ServedPort):
    """The SDK's :class:`ServedPort`, checked first against the published payload artifact.

    The SDK decodes with the port's own types, with no JSON Schema library (it is stdlib only).
    The recorder additionally refuses any call the generated artifact refuses, so a recorded
    refusal is one the published schema also makes. It does not detect a call the SDK refuses
    and the artifact accepts: the SDK's own tests and the replay of the fixtures hold that side.
    """

    _validator: Any = None

    def decode(self, method: str, args: Mapping[str, Any]) -> list[Any]:
        if self._validator is None:
            from jsonschema import Draft202012Validator

            self._validator = Draft202012Validator(_generator().render_port(self.port))
        call = {"capability": self.ref, "method": method, "args": dict(args)}
        problem = next(iter(self._validator.iter_errors(call)), None)
        if problem is not None:
            raise WireValueError(f"{method}: args do not match {self.ref}: {problem.message}")
        return super().decode(method, args)


class PluginServer(SdkPluginServer):
    """The SDK's plugin server, reading with ``beadlog_sources``' own ``ReadRequest``."""

    def __init__(self, **kwargs: Any) -> None:
        from beadlog_sources.readers import ReadRequest

        kwargs.setdefault("request_factory", ReadRequest)
        super().__init__(**kwargs)


# -- the host side -------------------------------------------------------------------------------


class HostSession(Connection):
    """The product host's connection (:class:`~beadhive.kernel.plugins.process.Connection`),
    logged as the host sees it.

    The host engine is the product's, not a copy: the full-duplex input thread, reverse requests
    served while a request of its own is outstanding (``host/judge`` when it has a judge, offered
    in ``initialize`` by the script) and credit returned coalesced, one ``reader/credit`` once
    ``ceil(window / 2)`` batches have been consumed. The log interleaves both directions in the
    order the host sent and received them, which is deterministic for a conforming plugin.
    """

    def __init__(self, channel: Channel, *, judge: Any = None) -> None:
        self.log: list[dict[str, Any]] = []
        self.judge = judge
        super().__init__(
            channel,
            reverse={"host/judge": self._judge} if judge is not None else {},
            timeout=CHANNEL_TIMEOUT_SECONDS,
            on_send=lambda message: self.log.append({"from": "host", "message": message}),
            on_receive=lambda message: self.log.append({"from": "plugin", "message": message}),
        )

    def _judge(self, params: dict[str, Any]) -> dict[str, Any]:
        from beadlog_sources.contracts import ChoiceQuery
        from beadlog_sources.judges import JudgeProtocolError, judgment_response, parse_request

        try:
            query, _model = parse_request(params.get("query"))
        except JudgeProtocolError as exc:
            raise ReverseRefused(f"params.query: {exc}") from None
        if isinstance(query, ChoiceQuery):
            judgment = self.judge.choose(query)
        else:
            judgment = self.judge.score(query)
        return judgment_response(judgment)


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
        capabilities={port.ref: SchemaServedPort(port, NativeGitWorktreeManager(run_git))},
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
