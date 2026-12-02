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
import stat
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
from beadhive_plugins.wire import ProtocolError, WireValueError, from_wire
from beadhive_plugins.worktree_slots import WorktreeManager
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
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    return directory


def _manifest(plugin_id: str, **runtime: Any) -> dict[str, Any]:
    document = json.loads(REC._manifest(plugin_id, ["worktree.manager"], "p", "x"))
    document["compatibility"]["beadhive"]["minimum_inclusive"] = "0.15.0"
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
manifest = (Path(__file__).resolve().parent / "manifest.json").read_bytes()
raise SystemExit(
    rec._worktree_plugin(manifest).serve(rec.StdioChannel(sys.stdin.buffer, sys.stdout.buffer))
)
"""


@pytest.fixture
def plugin_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """One installed ``conformance-worktree-native`` plugin, served by the reference provider."""
    if len(sys.executable) > 100:
        pytest.skip("the interpreter path is too long for a shebang line")
    root = tmp_path / "plugins"
    manifest = json.loads(REC.SESSIONS[0].manifest_text)
    manifest["compatibility"]["beadhive"]["minimum_inclusive"] = "0.15.0"
    directory = _install(root, PLUGIN_ID, manifest, LAUNCHER.format(script=str(SCRIPT)))
    # The launcher reads the exact bytes the host validated; the digest ties them together.
    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    # ``_install`` names the executable after the manifest's runtime (the plugin id).
    monkeypatch.setenv(process_policy.PLUGIN_PATH_ENV, str(root))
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
    installed = _installed(plugin_root)
    changed = InstalledPlugin(
        installed.plugin_id, installed.directory, installed.manifest + b" ", installed.executable
    )
    plugin = ProcessPlugin(changed, host=FIXTURE_IDENTITY, timeout=WATCHDOG)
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
    plugin = ProcessPlugin(_installed(plugin_root), host=FIXTURE_IDENTITY, timeout=WATCHDOG)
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
    from beadhive_plugins.wire import PORT_ERROR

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
    assert REC.ReadAhead.__module__ == "beadhive_plugins.wire"
    assert REC.path_to_wire.__module__ == "beadhive_plugins.wire"


def test_the_stub_directory_listing_never_starts_a_process(
    plugin_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("discovery must not start a plugin")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    read = ProcessManifestSource([plugin_root], frozenset({PLUGIN_ID})).read(allow_external=True)
    assert len(read.documents) == 1
