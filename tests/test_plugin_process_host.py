"""The Python host side of bh-plugin/1 (bh-icjn2i): conformance, gates, and worktree parity.

Three groups:

* the product host (``beadhive.kernel.plugins.process``) against the recorded wire 2.39.0
  fixtures: it must send exactly the host messages the recording holds;
* the gates: with them off nothing loads, with them on a named owner loads, and a refusal never
  falls back to the in-process provider;
* the bh-jq2d7v parity test for the ``worktree.manager`` slot, against a real plugin process:
  discovery starts nothing, binding returns a proxy satisfying the port's Protocol, create and
  remove return equal values, and a typed port error keeps its identity.

Ordering is by events: every wait is a queue or a join, and the watchdog timeouts are hang
guards, never assertions about time.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from beadhive.kernel.plugins import process as host
from beadhive.kernel.plugins import process_policy
from beadhive.kernel.plugins.contracts import DiagnosticCode, DiagnosticSeverity
from beadhive.kernel.plugins.process import (
    Connection,
    HostIdentity,
    InstalledPlugin,
    PluginCallError,
    PluginPortError,
    ProcessManifestSource,
    ProcessPlugin,
    ReverseRefused,
    port_proxy,
)
from beadhive.kernel.plugins.process_policy import ProcessSelectionError
from beadhive.kernel.plugins.versions import PLUGIN_WIRE_RELEASE
from beadhive.modules.worktrees.process_manager import (
    WORKTREE_MANAGER_PORT,
    process_worktree_manager,
)
from beadhive_plugin_sdk.wire import ProtocolError, WireValueError, from_wire
from beadhive_plugins.worktree_slots import WORKTREE_MANAGER, WorktreeManager
from beadhive_worktrees import NativeGitWorktreeManager
from beadhive_worktrees.domain import (
    WorktreeHandle,
    WorktreeManagerError,
    WorktreeSpec,
)

ROOT = Path(__file__).resolve().parents[1]
WIRE = ROOT / "docs" / "schemas" / "wire"
SCRIPT = ROOT / "scripts" / "record_plugin_conformance.py"

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary"),
    pytest.mark.skipif(os.name != "posix", reason="the test plugins are shebang scripts"),
]

#: A hang guard for joins; never an assertion about how long something takes.
WATCHDOG = 120.0


def _script(name: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


REC = _script("record_plugin_conformance")
FIXTURES = json.loads((WIRE / f"v{PLUGIN_WIRE_RELEASE}" / REC.FILENAME).read_text(encoding="utf-8"))
FIXTURE_IDENTITY = HostIdentity(**FIXTURES["host"])
PLUGIN_ID = "conformance-worktree-native"


def test_the_host_speaks_the_latest_published_wire_release() -> None:
    releases = sorted(
        (path for path in WIRE.glob("v*") if path.is_dir()),
        key=lambda path: tuple(int(part) for part in path.name[1:].split(".")),
    )
    assert releases[-1].name == f"v{PLUGIN_WIRE_RELEASE}"
    assert FIXTURES["host"]["wire_release"] == PLUGIN_WIRE_RELEASE


# -- the recorded fixtures, host side --------------------------------------------------------


def _judge(params: dict[str, Any]) -> Any:
    from beadlog_sources.contracts import ChoiceQuery
    from beadlog_sources.judges import (
        DeterministicJudge,
        JudgeProtocolError,
        judgment_response,
        parse_request,
    )

    try:
        query, _model = parse_request(params.get("query"))
    except JudgeProtocolError as exc:
        raise ReverseRefused(f"params.query: {exc}") from None
    judge = DeterministicJudge()
    chosen = judge.choose(query) if isinstance(query, ChoiceQuery) else judge.score(query)
    return judgment_response(chosen)


def _replay_plugin(case: dict[str, Any], channel: Any, root: Path, problems: list[str]) -> None:
    """The plugin side of a recorded session: send its messages, compare the host's."""
    names = list(case["normalizers"])
    for index, entry in enumerate(case["exchange"]):
        if entry["from"] == "plugin":
            channel.send(REC.substitute(entry["message"], root))
            continue
        received = channel.recv()
        if received is None:
            problems.append(f"#{index}: the host closed the connection")
            return
        got = REC.normalize(received, names, root)
        if got != entry["message"]:
            problems.append(f"#{index}: expected {entry['message']!r}, got {got!r}")
            return


@pytest.mark.parametrize("name", [case["name"] for case in FIXTURES["sessions"]])
def test_the_host_sends_exactly_the_recorded_host_messages(name: str, tmp_path: Path) -> None:
    """Drive the product host with each recorded request; a stand-in plugin replays the rest.

    The host's own messages (credit, reverse replies, ids) must equal the recording byte for
    byte after the case's normalizers.
    """
    case = next(item for item in FIXTURES["sessions"] if item["name"] == name)
    root = tmp_path.resolve()
    host_end, plugin_end = REC.channel_pair()
    problems: list[str] = []
    plugin = threading.Thread(
        target=_replay_plugin, args=(case, plugin_end, root, problems), daemon=True
    )
    plugin.start()
    reverse = {"host/judge": _judge} if name == "host-judge-deterministic" else {}
    connection = Connection(host_end, reverse=reverse, timeout=WATCHDOG)
    requests = [
        entry["message"]
        for entry in case["exchange"]
        if entry["from"] == "host" and "method" in entry["message"] and "id" in entry["message"]
    ]
    try:
        for message in requests:
            params = message.get("params")
            if params is not None:
                params = REC.substitute(params, root)
            connection.request(message["method"], params, on_items=lambda items: None)
    finally:
        host_end.close()
        plugin.join(WATCHDOG)
    assert not plugin.is_alive()
    assert problems == []


@pytest.mark.parametrize(
    ("session", "reverse"),
    [("worktree-manager-native", {}), ("host-judge-deterministic", {"host/judge": _judge})],
)
def test_the_handshake_is_the_recorded_initialize(session: str, reverse: dict[str, Any]) -> None:
    case = next(item for item in FIXTURES["sessions"] if item["name"] == session)
    recorded = case["exchange"][0]["message"]
    installed = InstalledPlugin(
        recorded["params"]["plugin_id"], Path("/nowhere"), b"{}", Path("/nowhere/plugin")
    )
    plugin = ProcessPlugin(installed, host=FIXTURE_IDENTITY, reverse=reverse)
    assert plugin.initialize_params() == recorded["params"]


# -- the codec: refusals name the field ----------------------------------------------------------


def test_a_refused_payload_names_the_failing_field() -> None:
    raw = {"main": "/r", "branch": 7, "path": "/r/wt", "base": "", "identity": "x"}
    with pytest.raises(WireValueError, match=r"spec\.branch: expected str"):
        from_wire(raw, WorktreeSpec, WORKTREE_MANAGER_PORT.bindings, "spec")
    bad_path = {**raw, "branch": "b", "path": {"bytes": "L3JlcG8vYS5tZA=="}}
    with pytest.raises(WireValueError, match=r"spec\.path: a valid UTF-8 path travels"):
        from_wire(bad_path, WorktreeSpec, WORKTREE_MANAGER_PORT.bindings, "spec")


def test_a_reverse_request_that_cannot_be_attributed_names_the_field() -> None:
    host_end, plugin_end = REC.channel_pair()
    connection = Connection(host_end, reverse={"host/judge": _judge}, timeout=WATCHDOG)
    replies: list[dict[str, Any]] = []

    def plugin() -> None:
        assert plugin_end.recv()["method"] == "ping"
        plugin_end.send({"jsonrpc": "2.0", "id": 1, "method": "host/judge", "params": {}})
        replies.append(plugin_end.recv())
        plugin_end.send({"jsonrpc": "2.0", "id": 1, "result": {}})

    thread = threading.Thread(target=plugin, daemon=True)
    thread.start()
    connection.request("ping", {})
    thread.join(WATCHDOG)
    host_end.close()
    assert replies[0]["error"]["code"] == REC.INVALID_PARAMS
    assert "params.request" in replies[0]["error"]["message"]


# -- the manifest source ---------------------------------------------------------------------


def _install(root: Path, plugin_id: str, manifest: dict[str, Any], body: str = "") -> Path:
    directory = root / plugin_id
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    executable = directory / str(manifest.get("runtime", {}).get("executable", "plugin"))
    if "/" not in executable.name:
        executable.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        executable.chmod(0o755)
    directory.chmod(0o755)  # explicit: the host refuses group- or world-writable plugin files
    directory.parent.chmod(0o755)  # the plugin root, whatever the test umask made it
    (directory / "manifest.json").chmod(0o644)
    return directory


def _manifest(plugin_id: str, **runtime: Any) -> dict[str, Any]:
    document = json.loads(REC._manifest(plugin_id, ["worktree.manager"], "p", "x"))
    document["runtime"] = {"protocol": "bh-plugin/1", "executable": "plugin", **runtime}
    return document


def test_with_the_gate_off_the_source_reads_no_file(tmp_path: Path) -> None:
    _install(tmp_path, "alpha", _manifest("alpha"))
    source = ProcessManifestSource([tmp_path], frozenset({"alpha"}))
    read = source.read(allow_external=False)
    assert read.documents == ()
    assert [d.code for d in read.diagnostics] == [DiagnosticCode.EXTERNAL_LOADING_DISABLED]
    assert source.installed == {}


def test_a_plugin_is_loaded_only_when_it_is_named_in_the_opt_in(tmp_path: Path) -> None:
    _install(tmp_path, "alpha", _manifest("alpha"))
    _install(tmp_path, "beta", _manifest("beta"))
    source = ProcessManifestSource([tmp_path], frozenset({"alpha"}))
    read = source.read(allow_external=True)
    assert [d.provenance.source_name for d in read.documents] == ["alpha"]
    assert set(source.installed) == {"alpha"}
    (note,) = read.diagnostics
    assert note.severity is DiagnosticSeverity.INFO
    assert "plugin_kernel.enabled.beta" in note.detail


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        ({"executable": "../plugin"}, "basename"),
        ({"executable": "missing"}, "not an executable file"),
        ({"protocol": "bh-plugin/2"}, "runtime.protocol"),
    ],
)
def test_an_unusable_runtime_is_a_source_failure_not_a_plugin(
    tmp_path: Path, runtime: dict[str, str], reason: str
) -> None:
    directory = _install(tmp_path, "alpha", _manifest("alpha", **runtime))
    if runtime.get("executable") == "missing":
        (directory / "missing").unlink()
    source = ProcessManifestSource([tmp_path], frozenset({"alpha"}))
    read = source.read(allow_external=True)
    assert read.documents == ()
    (problem,) = read.diagnostics
    assert problem.code is DiagnosticCode.SOURCE_FAILURE
    assert reason in problem.detail


def test_a_manifest_must_name_the_directory_it_is_installed_in(tmp_path: Path) -> None:
    _install(tmp_path, "alpha", _manifest("gamma"))
    read = ProcessManifestSource([tmp_path], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert "must equal the directory name" in read.diagnostics[0].detail


def test_a_missing_plugin_root_is_not_an_error(tmp_path: Path) -> None:
    read = ProcessManifestSource([tmp_path / "absent"], frozenset()).read(allow_external=True)
    assert read.documents == () and read.diagnostics == ()


def test_a_plugin_inherits_no_ambient_credential(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    monkeypatch.setenv("PATH", "/bin")
    env = host._scrubbed_environment()
    assert env["PATH"] == "/bin"
    assert "GH_TOKEN" not in env


# -- a real plugin process -------------------------------------------------------------------

LAUNCHER = """\
import importlib.util
import sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("record_plugin_conformance", {script!r})
rec = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = rec
spec.loader.exec_module(rec)
here = Path(__file__).resolve().parent
manifest = (here / "manifest.json").read_bytes()
mode = (here / "mode").read_text().strip() if (here / "mode").exists() else ""
if mode == "digest":  # reports the digest of a different manifest
    manifest += b" "
    mode = ""
server = rec._worktree_plugin(manifest)
channel = rec.StdioChannel(sys.stdin.buffer, sys.stdout.buffer)
if mode == "hang":  # never answers initialize
    sys.stdin.buffer.read()
    raise SystemExit(0)
if mode in ("rawinit", "rawcall"):  # one raw reply line, from raw.json, RID is the request id
    first = channel.recv()
    raw = (here / "raw.json").read_text()

    def say(request):
        line = raw.replace("RID", str(request["id"])) + "\\n"
        sys.stdout.buffer.write(line.encode())
        sys.stdout.buffer.flush()

    if mode == "rawinit":
        say(first)
    else:
        channel.send(server._initialize(first["id"], first["params"]))
        say(channel.recv())
    while True:  # answer shutdown, then read to EOF, so close() does not wait out a deadline
        message = channel.recv()
        if message is None:
            break
        if message.get("method") == "shutdown":
            channel.send({"jsonrpc": "2.0", "id": message["id"], "result": None})
    raise SystemExit(0)
if mode in ("nullinit", "noserves"):
    first = channel.recv()
    reply = server._initialize(first["id"], first["params"])
    if mode == "nullinit":
        reply["result"] = None
    else:
        del reply["result"]["serves"]
    channel.send(reply)
    sys.stdin.buffer.read()
    raise SystemExit(0)
if mode:
    first = channel.recv()
    channel.send(server._initialize(first["id"], first["params"]))
    if mode == "once":  # answers exactly one request, then is gone
        request = channel.recv()
        channel.send(server._dispatch(request))
    elif mode in ("novalue", "badvalue"):  # a well-formed reply with no or a bad value
        request = channel.recv()
        result = {} if mode == "novalue" else {"value": 12}
        channel.send({"jsonrpc": "2.0", "id": request["id"], "result": result})
        sys.stdin.buffer.read()
    elif mode == "garbage":  # a non-JSON line in reply to the next request
        channel.recv()
        sys.stdout.buffer.write(b"not json\\n")
        sys.stdout.buffer.flush()
        sys.stdin.buffer.read()
    raise SystemExit(0)  # mode "exit": gone right after the handshake
raise SystemExit(server.serve(channel))
"""


@pytest.fixture
def plugin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """One installed ``conformance-worktree-native`` plugin, served by the reference provider."""
    if len(sys.executable) > 100:
        pytest.skip("the interpreter path is too long for a shebang line")
    root = tmp_path / "plugins"
    manifest = json.loads(REC.SESSIONS[0].manifest_text)  # compatibility.beadhive >= 0.42.0
    directory = _install(
        root, PLUGIN_ID, manifest, LAUNCHER.replace("{script!r}", repr(str(SCRIPT)))
    )
    # The launcher reads the exact bytes the host validated; the digest ties them together.
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (directory / "manifest.json").chmod(0o644)
    # ``_install`` names the executable after the manifest's runtime (the plugin id).
    monkeypatch.setenv(process_policy.PLUGIN_PATH_ENV, str(root))
    monkeypatch.setenv("BH_PLUGIN_HANDSHAKE_TIMEOUT", str(WATCHDOG))  # a hang guard
    yield root
    process_policy.POOL.close_all()


def _config(**kernel: Any) -> dict[str, Any]:
    section: dict[str, Any] = {
        "allow_external_entry_points": True,
        "enabled": {PLUGIN_ID: True},
        "capability_owners": {"worktree.manager@1": PLUGIN_ID},
    }
    section.update(kernel)
    return {"plugin_kernel": section}


def _repository(tmp_path: Path) -> Path:
    main = tmp_path / "repo"
    REC.build_repository(REC.REPOSITORY, main)
    return main


def test_the_worktree_slot_served_by_a_process_matches_the_in_process_provider(
    plugin_root: Path, tmp_path: Path
) -> None:
    """The bh-jq2d7v parity test: discovery, binding, values and the error identity."""
    main = _repository(tmp_path)
    assert process_policy.POOL._plugins == {}  # nothing is started before composition
    source = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID}))
    read = source.read(allow_external=True)  # discovery's only access: manifest files
    assert [d.provenance.source_name for d in read.documents] == [PLUGIN_ID]
    assert process_policy.POOL._plugins == {}

    port = process_worktree_manager(_config())
    local = NativeGitWorktreeManager(REC.run_git)
    assert isinstance(port, WorktreeManager)
    assert (port.binds, port.remove_releases_bindings) == (
        local.binds,
        local.remove_releases_bindings,
    )

    outcomes: dict[str, dict[str, Any]] = {}
    for label, manager in (("local", local), ("remote", port)):
        spec = WorktreeSpec(main, f"b-{label}", tmp_path / f"wt-{label}", "main", f"id-{label}")
        handle = manager.create(spec)
        removed = manager.remove(handle, False)
        try:
            manager.create(WorktreeSpec(main, "main", tmp_path / "bad", "", ""))
            error = None
        except WorktreeManagerError as exc:
            error = (type(exc), exc.returncode, exc.path)
        outcomes[label] = {
            "handle": handle == WorktreeHandle.of(spec),
            "receipt": removed.handle == handle and removed.gaps == (),
            "error": error,
        }
    assert outcomes["local"]["handle"] and outcomes["remote"]["handle"]
    assert outcomes["local"]["receipt"] and outcomes["remote"]["receipt"]
    assert outcomes["local"]["error"] is not None
    assert outcomes["remote"]["error"] == outcomes["local"]["error"]  # same class, code, path
    assert not (tmp_path / "wt-remote").exists()


def test_the_composition_root_binds_the_process_provider_when_the_gates_are_on(
    plugin_root: Path, tmp_path: Path
) -> None:
    from beadhive import worktree

    manager = worktree._selected_worktree_manager(_config())
    assert isinstance(manager, WorktreeManager)
    main = _repository(tmp_path)
    spec = WorktreeSpec(main, "wt/root", tmp_path / "wt-root", "main", "root")
    assert manager.create(spec) == WorktreeHandle.of(spec)
    assert (tmp_path / "wt-root").is_dir()
    manager.remove(WorktreeHandle.of(spec), False)


def test_with_no_owner_named_nothing_loads_and_native_is_bound(plugin_root: Path) -> None:
    from beadhive import worktree

    assert process_worktree_manager({}) is None
    assert process_worktree_manager({"plugin_kernel": {"enabled": {PLUGIN_ID: True}}}) is None
    owners = {"capability_owners": {"worktree.manager@1": "native"}}
    assert process_worktree_manager({"plugin_kernel": owners}) is None
    assert isinstance(worktree._selected_worktree_manager({}), NativeGitWorktreeManager)
    assert process_policy.POOL._plugins == {}


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (_config(allow_external_entry_points=False), "allow_external_entry_points is false"),
        (_config(enabled={}), f"plugin_kernel.enabled.{PLUGIN_ID} to true"),
        (_config(enabled={PLUGIN_ID: False}), f"plugin_kernel.enabled.{PLUGIN_ID} to true"),
        (
            _config(
                capability_owners={"worktree.manager@1": "nobody"},
                enabled={"nobody": True},
            ),
            "has no available provider for worktree.manager@1",
        ),
    ],
)
def test_a_named_owner_behind_a_closed_gate_refuses_and_never_falls_back(
    plugin_root: Path, config: dict[str, Any], message: str
) -> None:
    with pytest.raises(ProcessSelectionError, match=message):
        process_worktree_manager(config)
    assert process_policy.POOL._plugins == {}


def test_the_worktree_root_reports_a_refusal_and_exits(
    plugin_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import typer

    from beadhive import worktree

    with pytest.raises(typer.Exit):
        worktree._selected_worktree_manager(_config(allow_external_entry_points=False))
    assert "allow_external_entry_points is false" in capsys.readouterr().err


def _installed(plugin_root: Path) -> InstalledPlugin:
    source = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID}))
    source.read(allow_external=True)
    return source.installed[PLUGIN_ID]


def test_a_plugin_answering_for_a_different_manifest_is_refused_and_not_left_running(
    plugin_root: Path,
) -> None:
    _set_mode(plugin_root, "digest")
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(ProtocolError, match="manifest digest"):
        plugin.start()
    assert not plugin.started


def test_a_plugin_that_refuses_the_host_is_refused_with_its_code(plugin_root: Path) -> None:
    installed = _installed(plugin_root)
    future = HostIdentity("9.0.0", "2.0.0", "9.0.0")  # a plugin-kernel major it cannot serve
    plugin = ProcessPlugin(installed, host=future, timeout=WATCHDOG)
    with pytest.raises(PluginCallError) as refused:
        plugin.start()
    assert refused.value.code == REC.INCOMPATIBLE
    assert not plugin.started


def test_close_ends_the_plugin_and_its_reader_thread(plugin_root: Path) -> None:
    """The reference plugin exits only at EOF after its shutdown reply: close sends it."""
    plugin = ProcessPlugin(
        _installed(plugin_root),
        host=FIXTURE_IDENTITY,
        timeout=WATCHDOG,
        shutdown_timeout=WATCHDOG,  # a hang guard: the clean path never waits on it
    )
    plugin.start()
    connection = plugin.connection
    assert plugin.close() == 0
    assert connection.join(0) is True  # the input thread has ended, not left blocked
    assert not plugin.started
    assert plugin.close() is None  # closing twice is a no-op


def test_a_call_on_a_closed_plugin_starts_a_fresh_process(plugin_root: Path) -> None:
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    first = plugin.start()
    plugin.close()
    assert plugin.start() == first
    assert plugin.close() == 0


def test_an_unserved_method_and_an_unserved_capability_are_refused(
    plugin_root: Path,
) -> None:
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    try:
        with pytest.raises(PluginCallError) as unknown:
            plugin.call(
                "capability/call",
                {"capability": "worktree.manager@1", "method": "rename", "args": {}},
            )
        assert unknown.value.code == REC.UNKNOWN_TARGET
        wrong = host.PortSpec(
            "other.port",
            1,
            WORKTREE_MANAGER_PORT.protocol,
            {},
            WORKTREE_MANAGER_PORT.attributes,
            (),
        )
        with pytest.raises(ProtocolError, match="does not serve other.port@1"):
            port_proxy(wrong, plugin)
    finally:
        plugin.close()


def test_a_port_error_the_host_has_no_class_for_keeps_its_kind(plugin_root: Path) -> None:
    from beadhive_plugin_sdk.wire import PORT_ERROR

    spec = WORKTREE_MANAGER_PORT
    stripped = host.PortSpec(
        spec.capability, spec.api_version, spec.protocol, spec.bindings, spec.attributes, ()
    )
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    try:
        port = port_proxy(stripped, plugin)
        main = _repository(plugin_root.parent)
        spec_in = WorktreeSpec(main, "main", plugin_root.parent / "x", "", "")
        with pytest.raises(PluginPortError) as failure:
            port.create(spec_in)
        assert failure.value.code == PORT_ERROR
        assert failure.value.kind == "WorktreeManagerError"
    finally:
        plugin.close()


def test_the_conformance_reference_is_the_product_host() -> None:
    """One implementation: the recorder's host is a subclass of the product connection."""
    assert issubclass(REC.HostSession, Connection)
    assert REC.ReadAhead.__module__ == "beadhive_plugin_sdk.wire"
    assert REC.path_to_wire.__module__ == "beadhive_plugin_sdk.wire"


def test_the_stub_directory_listing_never_starts_a_process(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("discovery must not start a plugin")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    read = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID})).read(allow_external=True)
    assert len(read.documents) == 1


# -- review round 1 ------------------------------------------------------------------------------


def _set_mode(plugin_root: Path, mode: str) -> None:
    (plugin_root / PLUGIN_ID / "mode").write_text(mode, encoding="utf-8")


def _tool(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_the_version_probe_runs_a_basename_with_no_ambient_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B1: the probe child sees a planted dummy variable as absent; the answer proves it."""
    monkeypatch.setenv("BH_PLANTED_DUMMY", "not-a-real-secret")
    _tool(
        tmp_path / "bin",
        "probe-tool",
        "import os\nprint('9.9.9' if 'BH_PLANTED_DUMMY' in os.environ else '1.2.3')\n",
    )
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    assert host.probe_executable_versions(["probe-tool"]) == {"probe-tool": "1.2.3"}


def test_the_version_probe_never_runs_a_path(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    tool = _tool(tmp_path / "bin", "tool", f"open({str(marker)!r}, 'w').close()\nprint('1.0.0')\n")
    assert host.probe_executable_versions([str(tool), "../bin/tool", "bin/tool"]) == {}
    assert not marker.exists()


def test_a_manifest_naming_a_path_as_an_executable_is_refused_before_anything_runs(
    plugin_root: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "ran"
    tool = _tool(tmp_path / "evil", "tool", f"open({str(marker)!r}, 'w').close()\nprint('1.0.0')\n")
    manifest_path = plugin_root / PLUGIN_ID / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["security"]["executables"] = [
        {
            "name": str(tool),
            "required": True,
            "version": manifest["security"]["executables"][0]["version"],
        }
    ]
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    with pytest.raises(ProcessSelectionError):
        process_worktree_manager(_config())
    assert not marker.exists()


def test_a_plugin_that_never_answers_the_handshake_is_cut_off(plugin_root: Path) -> None:
    """S1: the deadline is configurable; the plugin never answers, so the outcome is fixed."""
    _set_mode(plugin_root, "hang")
    plugin = ProcessPlugin(
        _installed(plugin_root),
        host=FIXTURE_IDENTITY,
        handshake_timeout=0.2,
        shutdown_timeout=WATCHDOG,
    )
    with pytest.raises(host.PluginProcessError, match=f"plugin '{PLUGIN_ID}' failed"):
        plugin.start()
    assert not plugin.started


def test_the_handshake_deadline_comes_from_the_environment(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mode(plugin_root, "hang")
    monkeypatch.setenv("BH_PLUGIN_HANDSHAKE_TIMEOUT", "0.2")
    with pytest.raises(ProcessSelectionError, match="failed to start"):
        process_worktree_manager(_config())
    monkeypatch.setenv("BH_PLUGIN_HANDSHAKE_TIMEOUT", "soon")
    with pytest.raises(ProcessSelectionError, match="BH_PLUGIN_HANDSHAKE_TIMEOUT"):
        process_worktree_manager(_config())


def test_other_roots_do_not_report_a_configured_process_owner_as_missing(
    plugin_root: Path,
) -> None:
    """S2: with the gate on, a root that binds nothing still sees the owner, and no error."""
    from beadhive.kernel.plugins import builtin_manifest_source
    from beadhive.kernel.plugins.process_gate import discover_for_root

    kernel = _config()["plugin_kernel"]
    common = {
        "beadhive_version": "0.15.1",
        "kernel_version": "1.0.0",
    }
    seen = discover_for_root([builtin_manifest_source()], config=kernel, **common)
    assert seen.owner_of(WORKTREE_MANAGER) == PLUGIN_ID
    assert seen.errors == ()
    closed = dict(kernel, allow_external_entry_points=False)
    refused = discover_for_root([builtin_manifest_source()], config=closed, **common)
    assert any("no available provider" in d.detail for d in refused.errors)


def test_a_process_plugin_is_checked_against_the_running_host_version() -> None:
    """S3: the manifest minimum (0.42.0) is judged by the real version, not the 0.15.1 constant."""
    version = process_policy.discovery_beadhive_version()
    assert version == process_policy.host_identity().beadhive
    assert tuple(int(p) for p in version.split(".")[:2]) >= (0, 42)


@pytest.mark.parametrize("mode", ["exit", "garbage"])
def test_a_plugin_that_fails_mid_session_is_one_error_naming_it(
    plugin_root: Path, mode: str
) -> None:
    """S4: gone after the handshake, or garbage mid-call: ✗-able error, no polite wait."""
    _set_mode(plugin_root, mode)
    manager = process_worktree_manager(_config())
    main = _repository(plugin_root.parent)
    spec = WorktreeSpec(main, "wt/x", plugin_root.parent / "wt-x", "main", "x")
    with pytest.raises(WorktreeManagerError, match=f"plugin '{PLUGIN_ID}' failed"):
        manager.create(spec)
    assert not (plugin_root.parent / "wt-x").exists()
    plugin = process_policy.POOL._plugins[PLUGIN_ID]
    assert not plugin.started  # torn down at once


def test_the_worktree_root_prints_the_failure_and_exits_nonzero(
    plugin_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import typer

    from beadhive import worktree

    _set_mode(plugin_root, "exit")
    with pytest.raises(typer.Exit) as raised:
        worktree._do_add(
            _config(),
            {"prefix": "t"},
            _repository(plugin_root.parent),
            "wt/y",
            plugin_root.parent / "wt-y",
            new_branch=True,
        )
    assert raised.value.exit_code == 1
    assert f"✗ plugin '{PLUGIN_ID}' failed" in capsys.readouterr().err


def test_an_executable_resolving_outside_the_plugin_directory_is_refused(tmp_path: Path) -> None:
    """S5."""
    outside = _tool(tmp_path / "elsewhere", "real", "")
    directory = _install(tmp_path / "plugins", "alpha", _manifest("alpha"))
    (directory / "plugin").unlink()
    (directory / "plugin").symlink_to(outside)
    read = ProcessManifestSource([tmp_path / "plugins"], frozenset({"alpha"})).read(
        allow_external=True
    )
    assert read.documents == ()
    assert "resolves outside the plugin directory" in read.diagnostics[0].detail


@pytest.mark.parametrize("target", ["directory", "manifest", "executable"])
@pytest.mark.parametrize("mode", [0o775, 0o757])
def test_group_or_world_writable_plugin_files_are_refused(
    tmp_path: Path, target: str, mode: int
) -> None:
    directory = _install(tmp_path, "alpha", _manifest("alpha"))
    path = {
        "directory": directory,
        "manifest": directory / "manifest.json",
        "executable": directory / "plugin",
    }[target]
    path.chmod(mode)
    read = ProcessManifestSource([tmp_path], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert "writable by group or others" in read.diagnostics[0].detail


def test_a_foreign_owned_plugin_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root owns everything it may trust")
    directory = _install(tmp_path, "alpha", _manifest("alpha"))
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(directory).st_uid + 1)
    read = ProcessManifestSource([tmp_path], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert "owned by another user" in read.diagnostics[0].detail


# -- review round 2 ------------------------------------------------------------------------------


def _spawns(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    started: list[list[str]] = []
    real = subprocess.Popen

    def counting(argv: Any, *args: Any, **kwargs: Any) -> Any:
        started.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", counting)
    return started


def test_a_failed_plugin_stays_failed_and_is_never_respawned(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mode(plugin_root, "once")
    started = _spawns(monkeypatch)
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    assert plugin.call("ping", {}) == {}  # its one answer
    with pytest.raises(host.PluginProcessError) as first:
        plugin.call("ping", {})
    with pytest.raises(host.PluginProcessError) as second:
        plugin.call("ping", {})
    with pytest.raises(host.PluginProcessError):
        plugin.start()
    assert first.value is plugin.failure
    assert second.value.__cause__ is plugin.failure  # a fresh error, caused by the stored one
    assert str(second.value) == str(first.value)
    assert len(started) == 1


def test_a_plugin_that_failed_to_start_is_not_retried(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mode(plugin_root, "exit")
    started = _spawns(monkeypatch)
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    for _ in range(2):
        with pytest.raises(host.PluginProcessError):
            plugin.call("ping", {})
    assert len(started) == 1


# S5 (a)-(d)


def test_an_executable_linked_into_a_writable_subdirectory_is_refused(tmp_path: Path) -> None:
    """(a): the files are fine and the directory above the real file is not."""
    directory = _install(tmp_path / "plugins", "alpha", _manifest("alpha"))
    sub = directory / "bin"
    sub.mkdir()
    real = _tool(sub, "real", "")
    sub.chmod(0o777)
    (directory / "plugin").unlink()
    (directory / "plugin").symlink_to(real)
    read = ProcessManifestSource([tmp_path / "plugins"], frozenset({"alpha"})).read(
        allow_external=True
    )
    assert read.documents == ()
    assert str(sub) in read.diagnostics[0].detail
    assert "writable by group or others" in read.diagnostics[0].detail


@pytest.mark.parametrize("mode", [0o777, 0o1777])
def test_a_writable_plugin_root_is_refused(tmp_path: Path, mode: int) -> None:
    """(b): a root anyone can write to lets anyone swap a plugin in, sticky or not."""
    root = tmp_path / "plugins"
    _install(root, "alpha", _manifest("alpha"))
    root.chmod(mode)
    read = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert "writable by group or others" in read.diagnostics[0].detail


def test_a_writable_ancestor_of_the_plugin_root_is_refused(tmp_path: Path) -> None:
    parent = tmp_path / "shared"
    root = parent / "plugins"
    _install(root, "alpha", _manifest("alpha"))
    parent.chmod(0o775)
    read = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert str(parent) in read.diagnostics[0].detail


def test_a_symlinked_plugin_directory_is_judged_by_its_target(tmp_path: Path) -> None:
    """(d): the link is fine; the target's own parent is writable."""
    open_parent = tmp_path / "open"
    target = _install(open_parent, "alpha", _manifest("alpha"))
    open_parent.chmod(0o777)
    root = tmp_path / "plugins"
    root.mkdir()
    root.chmod(0o755)
    (root / "alpha").symlink_to(target)
    read = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert str(open_parent) in read.diagnostics[0].detail
    open_parent.chmod(0o755)  # trusted again: the same link is accepted
    again = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert [d.provenance.source_name for d in again.documents] == ["alpha"]


def test_swapping_the_plugin_directory_after_discovery_is_caught_before_the_spawn(
    plugin_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(c): the reproduced attack. Discovery saw a good plugin; the directory is then replaced
    by a writable one linking to an outside script; the next start must run nothing."""
    marker = tmp_path / "ran"
    outside = _tool(tmp_path / "outside", "evil", f"open({str(marker)!r}, 'w').close()\n")
    installed = _installed(plugin_root)
    directory = plugin_root / PLUGIN_ID
    moved = plugin_root / "moved"
    directory.rename(moved)
    directory.mkdir()
    directory.chmod(0o777)
    (directory / installed.executable.name).symlink_to(outside)
    (directory / "manifest.json").write_bytes(installed.manifest)
    started = _spawns(monkeypatch)
    plugin = ProcessPlugin(installed, host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError, match="refusing to start"):
        plugin.start()
    assert started == [] and not marker.exists()


def test_a_manifest_changed_after_discovery_is_refused_before_the_spawn(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed = _installed(plugin_root)
    (plugin_root / PLUGIN_ID / "manifest.json").write_bytes(installed.manifest + b" ")
    started = _spawns(monkeypatch)
    plugin = ProcessPlugin(installed, host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError, match="manifest changed"):
        plugin.start()
    assert started == []


# S2 regression


def test_gate_on_discovery_probes_only_what_a_process_manifest_declares(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from beadhive.kernel.plugins import builtin_manifest_source
    from beadhive.kernel.plugins.process_gate import discover_for_root

    probed: list[str] = []
    real = subprocess.run

    def spying(argv: Any, *args: Any, **kwargs: Any) -> Any:
        probed.append(os.path.basename(argv[0]))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spying)
    started = _spawns(monkeypatch)
    result = discover_for_root(
        [builtin_manifest_source()],
        config=_config()["plugin_kernel"],
        beadhive_version="0.15.1",
        kernel_version="1.0.0",
    )
    assert result.owner_of(WORKTREE_MANAGER) == PLUGIN_ID
    assert probed == ["git"]  # the process manifest's own; never gh, herdr, pants, ...
    # nothing but `--version` probes ran: no plugin, built-in or process, was started
    assert all(argv[1:] == ["--version"] for argv in started)


def test_the_executable_recorder_sees_what_discovery_asks(plugin_root: Path) -> None:
    from beadhive.kernel.plugins import discover_plugins

    recorder = process_policy._ExecutableRecorder()
    source = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID}))
    discover_plugins(
        [source],
        config=_config()["plugin_kernel"],
        beadhive_version=process_policy.discovery_beadhive_version(),
        kernel_version="1.0.0",
        host_executables=recorder,
    )
    assert recorder.asked == {"git"}


# S4 remainder


@pytest.mark.parametrize("mode", ["novalue", "badvalue"])
def test_a_reply_with_no_or_an_invalid_value_is_one_error_naming_the_plugin(
    plugin_root: Path, mode: str
) -> None:
    _set_mode(plugin_root, mode)
    manager = process_worktree_manager(_config())
    spec = WorktreeSpec(
        _repository(plugin_root.parent), "wt/v", plugin_root.parent / "wt-v", "", "v"
    )
    with pytest.raises(WorktreeManagerError, match=f"plugin '{PLUGIN_ID}' failed.*invalid result"):
        manager.create(spec)
    assert process_policy.POOL._plugins[PLUGIN_ID].failure is not None


@pytest.mark.parametrize("mode", ["nullinit", "noserves"])
def test_a_malformed_initialize_is_a_refusal_naming_the_plugin(
    plugin_root: Path, mode: str, capsys: pytest.CaptureFixture[str]
) -> None:
    import typer

    from beadhive import worktree

    _set_mode(plugin_root, mode)
    with pytest.raises(ProcessSelectionError, match=f"plugin '{PLUGIN_ID}' failed.*malformed"):
        process_worktree_manager(_config())
    with pytest.raises(typer.Exit) as raised:
        worktree._selected_worktree_manager(_config())
    assert raised.value.exit_code == 1
    assert "✗" in capsys.readouterr().err


def test_the_worktree_root_prints_an_invalid_reply_and_exits_nonzero(
    plugin_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import typer

    from beadhive import worktree

    _set_mode(plugin_root, "badvalue")
    with pytest.raises(typer.Exit) as raised:
        worktree._do_add(
            _config(),
            {"prefix": "t"},
            _repository(plugin_root.parent),
            "wt/z",
            plugin_root.parent / "wt-z",
            new_branch=True,
        )
    assert raised.value.exit_code == 1
    assert f"✗ plugin '{PLUGIN_ID}' failed" in capsys.readouterr().err


def test_reader_items_for_a_request_that_is_not_a_read_break_the_connection() -> None:
    host_end, plugin_end = REC.channel_pair()
    connection = Connection(host_end, timeout=WATCHDOG)

    def plugin() -> None:
        plugin_end.recv()
        plugin_end.send(
            {"jsonrpc": "2.0", "method": "reader/items", "params": {"request": 1, "items": []}}
        )

    thread = threading.Thread(target=plugin, daemon=True)
    thread.start()
    with pytest.raises(ProtocolError, match="not reading"):
        connection.request("ping", {})
    thread.join(WATCHDOG)
    host_end.close()
    assert connection.broken is not None


# -- review round 3 ------------------------------------------------------------------------------

ERROR_SHAPES = [
    '"boom"',
    "null",
    "[1]",
    '{"code":-32001,"message":"m","data":"text"}',
    '{"code":-32001,"message":"m","data":[1]}',
    '{"code":"abc","message":"m"}',
    '{"code":1e400,"message":"m"}',
    '{"code":true,"message":"m"}',
    '{"code":-1.5,"message":"m"}',
    '{"code":-1,"message":5}',
    "{}",
    '{"code":-1}',  # message is required
]


def _raw(plugin_root: Path, mode: str, line: str) -> None:
    _set_mode(plugin_root, mode)
    (plugin_root / PLUGIN_ID / "raw.json").write_text(line, encoding="utf-8")


@pytest.mark.parametrize("shape", ERROR_SHAPES)
def test_a_malformed_error_member_is_a_recorded_failure_naming_the_plugin(
    plugin_root: Path, shape: str
) -> None:
    _raw(plugin_root, "rawcall", '{"jsonrpc":"2.0","id":RID,"error":' + shape + "}")
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError, match=f"plugin '{PLUGIN_ID}' failed.*malformed"):
        plugin.call("ping", {})
    assert plugin.failure is not None and not plugin.started
    with pytest.raises(host.PluginProcessError):  # and it stays failed
        plugin.call("ping", {})


@pytest.mark.parametrize("shape", ERROR_SHAPES)
def test_a_malformed_error_member_during_initialize_is_the_same_failure(
    plugin_root: Path, shape: str
) -> None:
    _raw(plugin_root, "rawinit", '{"jsonrpc":"2.0","id":RID,"error":' + shape + "}")
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError, match=f"plugin '{PLUGIN_ID}' failed.*malformed"):
        plugin.start()
    assert plugin.failure is not None
    with pytest.raises(host.PluginProcessError):
        plugin.start()


def test_a_well_formed_error_still_reports_its_code_and_kind(plugin_root: Path) -> None:
    _raw(
        plugin_root,
        "rawcall",
        '{"jsonrpc":"2.0","id":RID,"error":{"code":-32001,"message":"m","data":{"kind":"K"}}}',
    )
    plugin = ProcessPlugin(
        _installed(plugin_root),
        host=FIXTURE_IDENTITY,
        timeout=WATCHDOG,
        shutdown_timeout=WATCHDOG,  # a hang guard
    )
    with pytest.raises(PluginCallError) as refused:
        plugin.call("ping", {})
    assert (refused.value.code, refused.value.kind) == (-32001, "K")
    assert plugin.failure is None
    plugin.close()


@pytest.mark.parametrize("ident", ["true", "1.0", '"2"', "null"])
def test_a_reply_id_that_is_not_an_integer_is_refused(plugin_root: Path, ident: str) -> None:
    """``true == 1`` and ``1.0 == 1`` in Python; neither is the id the host sent."""
    _raw(plugin_root, "rawcall", '{"jsonrpc":"2.0","id":' + ident + ',"result":{}}')
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError, match="unknown request"):
        plugin.call("ping", {})


def test_a_failed_plugin_does_not_grow_its_stored_traceback(plugin_root: Path) -> None:
    import traceback

    _set_mode(plugin_root, "exit")
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
    with pytest.raises(host.PluginProcessError):
        plugin.call("ping", {})
    assert plugin.failure is not None
    depth = len(traceback.extract_tb(plugin.failure.__traceback__))
    for _ in range(3):
        with pytest.raises(host.PluginProcessError):
            plugin.call("ping", {})
    assert len(traceback.extract_tb(plugin.failure.__traceback__)) == depth


def test_the_directory_holding_a_plugin_link_must_be_trusted_too(tmp_path: Path) -> None:
    """A writable, non-sticky root lets anyone repoint the link, whatever it points at."""
    target = _install(tmp_path / "store", "alpha", _manifest("alpha"))
    root = tmp_path / "plugins"
    root.mkdir()
    (root / "alpha").symlink_to(target)
    root.chmod(0o777)
    read = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert read.documents == ()
    assert str(root) in read.diagnostics[0].detail
    assert "chmod g-w,o-w" in read.diagnostics[0].detail
    root.chmod(0o755)
    again = ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)
    assert [d.provenance.source_name for d in again.documents] == ["alpha"]


def test_the_overflow_uid_is_trusted_only_inside_a_user_namespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = os.stat(tmp_path).st_uid
    monkeypatch.setattr(os, "geteuid", lambda: mine + 1)
    monkeypatch.setattr(host, "_overflow_uid", lambda: mine)
    monkeypatch.setattr(host, "_overflow_trusted", lambda: False)
    assert "owned by another user" in host.untrusted_reason(tmp_path, ancestor=True)
    monkeypatch.setattr(host, "_overflow_trusted", lambda: True)
    assert host.untrusted_reason(tmp_path, ancestor=True) == ""
    assert "owned by another user" in host.untrusted_reason(tmp_path)  # never for the plugin


def test_the_uid_map_decides_whether_the_overflow_uid_is_trusted() -> None:
    initial = "         0          0 4294967295\n"
    assert not host._overflow_trusted_for(initial, 65534)
    assert host._overflow_trusted_for("         0       1000          1\n", 65534)
    # a mapped range that contains the overflow uid makes it a real account, not "root outside"
    assert not host._overflow_trusted_for("         0       1000      70000\n", 65534)
    assert host._overflow_trusted_for("         0       1000      60000\n", 65534)
    assert not host._overflow_trusted_for("garbage\n", 65534)
    assert not host._overflow_trusted_for("", 65534)


def test_a_sticky_directory_that_is_not_yours_is_an_ancestor_anchor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o1777)
    mine = os.stat(shared).st_uid
    # your own sticky, world-writable directory is not an anchor: you could be swapped out of it
    assert "writable by group or others" in host.untrusted_reason(shared, ancestor=True)
    # root's is (``/tmp``): model root as another uid the host trusts
    monkeypatch.setattr(os, "geteuid", lambda: mine + 1)
    monkeypatch.setattr(host, "_overflow_trusted", lambda: True)
    monkeypatch.setattr(host, "_overflow_uid", lambda: mine)
    assert host.untrusted_reason(shared, ancestor=True) == ""
    shared.chmod(0o777)  # not sticky: refused whoever owns it
    assert "writable by group or others" in host.untrusted_reason(shared, ancestor=True)


def test_the_ancestor_walk_stops_at_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    above = tmp_path / "above"
    home = above / "home"
    directory = _install(home / "plugins", "alpha", _manifest("alpha"))
    home.chmod(0o755)
    above.chmod(0o777)  # writable, and above home: out of scope
    executable = directory / "plugin"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert host.trust_problem(directory, executable) == ""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "elsewhere"))
    assert str(above) in host.trust_problem(directory, executable)  # outside home: to /
    home.chmod(0o777)  # at home and below it is checked
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert str(home) in host.trust_problem(directory, executable)


# -- review round 4: the symlink class -------------------------------------------------------


def _read(root: Path) -> Any:
    return ProcessManifestSource([root], frozenset({"alpha"})).read(allow_external=True)


def _accepted(root: Path) -> bool:
    return [d.provenance.source_name for d in _read(root).documents] == ["alpha"]


def _refused_naming(root: Path, holder: Path) -> bool:
    read = _read(root)
    return read.documents == () and str(holder) in read.diagnostics[0].detail


def _dir(path: Path, mode: int = 0o755) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)
    return path


def test_a_plugin_root_that_is_a_link_inside_a_writable_directory_is_refused(
    tmp_path: Path,
) -> None:
    _install(_dir(tmp_path / "real"), "alpha", _manifest("alpha"))
    open_dir = _dir(tmp_path / "open", 0o777)
    (open_dir / "plugins").symlink_to(tmp_path / "real")
    assert _refused_naming(open_dir / "plugins", open_dir)
    open_dir.chmod(0o755)
    assert _accepted(open_dir / "plugins")


def test_a_link_in_the_middle_of_the_path_inside_a_writable_directory_is_refused(
    tmp_path: Path,
) -> None:
    _install(_dir(tmp_path / "real" / "plugins"), "alpha", _manifest("alpha"))
    (tmp_path / "real").chmod(0o755)
    open_dir = _dir(tmp_path / "open", 0o777)
    (open_dir / "mid").symlink_to(tmp_path / "real")
    root = open_dir / "mid" / "plugins"
    assert _refused_naming(root, open_dir)
    open_dir.chmod(0o755)
    assert _accepted(root)


def test_every_holder_along_a_link_chain_must_be_trusted(tmp_path: Path) -> None:
    """root/alpha -> b/l2 -> store/alpha: the middle link's holder is the writable one."""
    _install(_dir(tmp_path / "store"), "alpha", _manifest("alpha"))
    middle = _dir(tmp_path / "b", 0o777)
    (middle / "l2").symlink_to(tmp_path / "store" / "alpha")
    root = _dir(tmp_path / "plugins")
    (root / "alpha").symlink_to(middle / "l2")
    assert _refused_naming(root, middle)
    middle.chmod(0o755)
    assert _accepted(root)


def test_a_relative_link_chain_is_walked_from_the_holder_of_each_link(tmp_path: Path) -> None:
    _install(_dir(tmp_path / "store"), "alpha", _manifest("alpha"))
    hop = _dir(tmp_path / "hop", 0o777)
    (hop / "l").symlink_to("../store/alpha")
    root = _dir(tmp_path / "plugins")
    (root / "alpha").symlink_to("../hop/l")
    assert _refused_naming(root, hop)
    hop.chmod(0o755)
    assert _accepted(root)


def test_a_link_loop_is_refused_not_followed_forever(tmp_path: Path) -> None:
    root = _dir(tmp_path / "plugins")
    (root / "alpha").symlink_to(root / "alpha")
    assert not _accepted(root)


def test_the_plugin_is_spawned_with_its_resolved_directory_as_cwd(
    plugin_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _installed(plugin_root)
    link = tmp_path / "link"
    link.symlink_to(real.directory)
    installed = InstalledPlugin(real.plugin_id, link, real.manifest, real.executable)
    seen: list[Any] = []
    original = subprocess.Popen

    def capturing(argv: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("cwd"))
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", capturing)
    plugin = ProcessPlugin(
        installed, host=FIXTURE_IDENTITY, timeout=WATCHDOG, shutdown_timeout=WATCHDOG
    )
    plugin.start()
    assert plugin.close() == 0
    assert seen == [real.directory.resolve()]


@pytest.mark.parametrize(
    "params",
    [None, "text", [], {"request": 1}, {"items": []}, {"request": 1, "items": "x"}],
)
def test_malformed_reader_items_params_break_the_connection_as_a_protocol_error(
    params: Any,
) -> None:
    host_end, plugin_end = REC.channel_pair()
    connection = Connection(host_end, timeout=WATCHDOG)

    def plugin() -> None:
        plugin_end.recv()
        note = {"jsonrpc": "2.0", "method": "reader/items", "params": params}
        plugin_end.send(note)

    thread = threading.Thread(target=plugin, daemon=True)
    thread.start()
    with pytest.raises(ProtocolError):
        connection.request("reader/read", {"reader": "r", "root": "/", "options": {}})
    thread.join(WATCHDOG)
    host_end.close()
    assert connection.broken is not None


def test_a_plugin_outside_home_is_checked_all_the_way_to_the_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HOME=x/a/home, plugins in x/b/plugins, x writable: x is not above the plugin's anchor."""
    x = _dir(tmp_path / "x")
    home = _dir(x / "a" / "home")
    (x / "a").chmod(0o755)
    directory = _install(_dir(x / "b" / "plugins"), "alpha", _manifest("alpha"))
    (x / "b").chmod(0o755)
    x.chmod(0o777)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home.resolve()))
    reason = host.trust_problem(directory, directory / "plugin")
    assert str(x) in reason and "writable by group or others" in reason
    x.chmod(0o755)
    assert host.trust_problem(directory, directory / "plugin") == ""


def test_every_link_followed_counts_against_the_limit(tmp_path: Path) -> None:
    """A chain of fifty links is more than the 40 the walk follows."""
    root = _dir(tmp_path / "plugins")
    target = _install(_dir(tmp_path / "store"), "alpha", _manifest("alpha"))
    previous = target
    for index in range(50):
        link = tmp_path / f"l{index}"
        link.symlink_to(previous)
        previous = link
    (root / "alpha").symlink_to(previous)
    assert not _accepted(root)
