"""`bh host beads` and the host runtime's supervised Beads API service owner (bh-bwnys.4).

The service contract itself (record, readiness, backoff) is proven in the Beads client package
(`test_service_supervision.py`). These tests prove the Beadhive binding: hive identity and
embedded-Dolt refusal, the CLI verbs over a loopback stand-in `bd`, the consumer resolver's
fail-closed message, and host-daemon intent reconciliation. No network beyond loopback.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path

import pytest
from scripts import isolation
from typer.testing import CliRunner

from beadhive import host_beads, registry
from beadhive.cli import app

pytestmark = pytest.mark.reads_host(kinds=["proc"])

runner = CliRunner()

# Answers only the negotiation routes on 127.0.0.1, with the bd serve process contract (argv,
# bearer token file, SIGTERM). It is not a Beads emulation.
_STAND_IN_BD = r"""
import json, os, signal, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

args = sys.argv[1:]
repo = args[args.index("-C") + 1]
host, port = args[args.index("--addr") + 1].rsplit(":", 1)
token_file = args[args.index("--auth-token-file") + 1]
meta = json.load(open(os.path.join(repo, ".beads", "metadata.json")))
context = {
    "api_version": "v0", "bd_version": "1.3.0", "schema_version": 1, "backend": "dolt",
    "dolt_mode": "server", "database": meta["dolt_server_database"],
    "project_id": meta["project_id"],
    "capabilities": ["project.enforce", "issues.get", "issues.list", "ready.list"],
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/healthz":
            return self.reply(200, {"status": "ok"})
        tokens = {line.strip() for line in open(token_file) if line.strip()}
        if self.headers.get("Authorization", "")[7:] not in tokens:
            return self.reply(401, {"status": 401, "title": "Unauthorized",
                                    "code": "unauthorized", "request_id": "r"})
        if path == "/v0/beads/context":
            return self.reply(200, context)
        return self.reply(200, {"items": [], "has_more": False})


server = ThreadingHTTPServer((host, int(port)), Handler)
signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
server.serve_forever()
"""

HIVE = "github/acme/widgets"


def _hive(tmp_path: Path, *, mode: str = "server") -> Path:
    main = tmp_path / "workspace" / HIVE
    (main / ".beads").mkdir(parents=True)
    (main / ".beads" / "metadata.json").write_text(
        json.dumps(
            {
                "dolt_mode": mode,
                "dolt_database": "beads",
                "dolt_server_database": "acme_w",
                "project_id": "proj-acme",
            }
        )
    )
    return main


@pytest.fixture
def stand_in_bd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bd = bin_dir / "bd"
    bd.write_text(f"#!{sys.executable}\n{_STAND_IN_BD}")
    bd.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return bd


@pytest.fixture
def served_hive(tmp_path: Path, stand_in_bd: Path, monkeypatch: pytest.MonkeyPatch):
    main = _hive(tmp_path)
    monkeypatch.setattr(host_beads, "locate", lambda _cfg, _hive="": (main, HIVE))
    monkeypatch.setattr(registry, "workspace_root", lambda: tmp_path / "workspace")
    yield main
    record, _ = host_beads.service_module().load_record(host_beads.service_spec(main, HIVE).paths)
    if record is not None:
        try:
            os.kill(record.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_spec_binds_hive_identity_and_private_runtime_dir(tmp_path, stand_in_bd):
    main = _hive(tmp_path)

    spec = host_beads.service_spec(main, HIVE, root=tmp_path / "run")

    assert (spec.workspace, spec.project_id, spec.database) == (HIVE, "proj-acme", "acme_w")
    assert spec.repo_root == main
    assert spec.paths.directory == tmp_path / "run" / "github-acme-widgets"
    assert spec.start_command == f"bh host beads start --hive {HIVE}"
    assert host_beads.runtime_root(tmp_path) == tmp_path / "run" / "beads-serve"


def test_embedded_dolt_hive_is_refused_with_a_clear_message(tmp_path, stand_in_bd):
    main = _hive(tmp_path, mode="embedded")

    with pytest.raises(host_beads.HiveNotServable, match="embedded Dolt.*server mode"):
        host_beads.service_spec(main, HIVE)


def test_cli_start_is_idempotent_status_verifies_and_stop_retracts(served_hive):
    first = runner.invoke(app, ["host", "beads", "start", "--json"])
    assert first.exit_code == 0, first.output
    started = json.loads(first.stdout)
    assert started["started"] is True
    record = started["record"]
    assert record["address"] == "127.0.0.1"
    assert record["database"] == "acme_w"
    token = Path(record["token_file"]).read_text().strip()
    assert token not in first.stdout

    again = runner.invoke(app, ["host", "beads", "start", "--json"])
    assert again.exit_code == 0, again.output
    assert json.loads(again.stdout)["started"] is False
    assert json.loads(again.stdout)["record"]["pid"] == record["pid"]

    status = runner.invoke(app, ["host", "beads", "status", "--json"])
    assert status.exit_code == 0, status.output
    assert json.loads(status.stdout)["state"] == "running"

    listed = runner.invoke(app, ["host", "beads", "status", "--all", "--json"])
    assert [row["hive"] for row in json.loads(listed.stdout)["hives"]] == [HIVE]

    stopped = runner.invoke(app, ["host", "beads", "stop"])
    assert stopped.exit_code == 0, stopped.output
    assert f"stopped bd serve pid {record['pid']}" in stopped.stdout

    after = runner.invoke(app, ["host", "beads", "status"])
    assert after.exit_code == 1
    assert "absent" in after.stdout
    assert f"start it with `bh host beads start --hive {HIVE}`" in after.stdout


def test_resolver_fails_closed_until_started_then_returns_loopback_endpoint(served_hive):
    entry = {"provider": "github", "org": "acme", "repo": "widgets"}
    service = host_beads.service_module()
    spec = host_beads.service_spec(served_hive, HIVE)

    with pytest.raises(service.ServiceUnavailable) as absent:
        host_beads.resolve_endpoint(served_hive, entry=entry, cfg={})
    assert f"start it with `bh host beads start --hive {HIVE}`" in str(absent.value)

    record = service.start(spec).record
    try:
        endpoint = host_beads.resolve_endpoint(served_hive, entry=entry)
        session = host_beads.resolve_session(served_hive, entry=entry)
    finally:
        service.stop(spec)
    assert endpoint.url == f"http://127.0.0.1:{record.port}"
    assert session.expected.project_id == "proj-acme"
    assert session.expected.database == "acme_w"
    assert session.context is None  # handed over unopened; the caller opens (and re-verifies)


def test_stop_refuses_a_daemon_supervised_service(served_hive):
    service = host_beads.service_module()
    spec = host_beads.service_spec(served_hive, HIVE)
    record = service.start(spec).record
    service.write_record(
        spec.paths,
        service.EndpointRecord(
            **{**record.payload(), "supervisor": "host-daemon", "supervisor_pid": os.getpid()}
        ),
    )

    refused = runner.invoke(app, ["host", "beads", "stop"])

    assert refused.exit_code == 1
    assert f"release it with `bh host beads disable --hive {HIVE}`" in refused.output


class _FakeSupervisor:
    def __init__(self, spec) -> None:
        self.spec = spec
        self.ticks = 0
        self.stopped = False

    def tick(self) -> None:
        self.ticks += 1

    def shutdown(self) -> None:
        self.stopped = True


def _supervision(tmp_path: Path, made: list[_FakeSupervisor]) -> host_beads.DaemonBeadsSupervision:
    def factory(spec):
        made.append(_FakeSupervisor(spec))
        return made[-1]

    return host_beads.DaemonBeadsSupervision(
        tmp_path / "run", interval=0.01, supervisor_factory=factory
    )


def test_daemon_supervises_enabled_hives_and_releases_disabled_ones(tmp_path, stand_in_bd):
    main = _hive(tmp_path)
    spec = host_beads.service_spec(main, HIVE, root=tmp_path / "run")
    made: list[_FakeSupervisor] = []
    supervision = _supervision(tmp_path, made)

    supervision.reconcile()
    assert made == []

    host_beads.enable(spec)
    assert host_beads.is_enabled(spec)
    supervision.reconcile()
    supervision.reconcile()
    assert len(made) == 1 and made[0].ticks == 2
    assert made[0].spec.workspace == HIVE

    assert host_beads.disable(spec) is True
    supervision.reconcile()
    assert made[0].stopped is True
    assert supervision.supervisors == {}


def test_daemon_records_an_unservable_intent_without_supervising_it(tmp_path, stand_in_bd):
    main = _hive(tmp_path)
    spec = host_beads.service_spec(main, HIVE, root=tmp_path / "run")
    host_beads.enable(spec)
    (main / ".beads" / "metadata.json").write_text(json.dumps({"dolt_mode": "embedded"}))
    made: list[_FakeSupervisor] = []
    supervision = _supervision(tmp_path, made)

    supervision.reconcile()

    assert made == []
    assert "embedded Dolt" in supervision.errors[HIVE]
    assert host_beads.supervision_status(spec)["state"] == "failed"


def test_cli_projects_terminal_daemon_failure(served_hive):
    spec = host_beads.service_spec(served_hive, HIVE)
    host_beads.enable(spec)
    supervision = host_beads.DaemonBeadsSupervision(host_beads.runtime_root())
    supervision._publish(HIVE, "failed", "gave up: external Dolt gate is read-only", 5)
    result = runner.invoke(app, ["host", "beads", "status", "--json"])
    assert result.exit_code == 1
    row = json.loads(result.stdout)
    assert row["state"] == "absent"
    assert row["supervision"]["failures"] == 5
    assert "external Dolt gate is read-only" in row["detail"]
    assert "token" not in row["supervision"]
    host_beads.disable(spec)
    assert host_beads.supervision_status(spec) is None


def _deny_snapshot_publication(monkeypatch, hive, stage):
    directory_name = registry.sanitize(hive)
    if stage == "replace":
        original = os.replace

        def denied(source, destination):
            if Path(destination).parent.name == directory_name:
                raise PermissionError("snapshot storage is read-only")
            return original(source, destination)

        monkeypatch.setattr(os, "replace", denied)
    else:
        original = getattr(Path, stage)

        def denied(path, *args, **kwargs):
            if path.parent.name == directory_name and path.name.startswith(".supervision."):
                raise OSError("snapshot storage is full")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, stage, denied)


@pytest.mark.parametrize("stage", ["write_text", "chmod", "replace"])
@pytest.mark.parametrize("failure", ["spec", "tick", "none"])
def test_snapshot_failure_is_isolated_to_one_hive_and_tick(
    tmp_path, stand_in_bd, monkeypatch, caplog, stage, failure
):
    main = _hive(tmp_path)
    root = tmp_path / "run"
    other = f"{HIVE}-other"
    specs = {hive: host_beads.service_spec(main, hive, root=root) for hive in (HIVE, other)}
    for spec in specs.values():
        host_beads.enable(spec)

    def spec_factory(_main, hive):
        if hive == HIVE and failure == "spec":
            raise host_beads.HiveNotServable("not servable")
        return specs[hive]

    class Supervisor(_FakeSupervisor):
        def tick(self):
            super().tick()
            if self.spec.workspace == HIVE and failure == "tick":
                raise OSError("child could not start")
            return host_beads.service_module().SupervisorSnapshot("running", 0, "ready")

    supervision = host_beads.DaemonBeadsSupervision(
        root, spec_factory=spec_factory, supervisor_factory=Supervisor
    )
    _deny_snapshot_publication(monkeypatch, HIVE, stage)

    supervision.reconcile()
    supervision.reconcile()

    assert supervision.supervisors[other].ticks == 2
    assert host_beads.supervision_status(specs[other])["state"] == "running"
    assert f"Cannot publish Beads supervision state for {HIVE}" in caplog.text
    assert not list(specs[HIVE].paths.directory.glob(".supervision.*"))
    children = list(supervision.supervisors.values())
    supervision.shutdown()
    assert all(supervisor.stopped for supervisor in children)


@pytest.mark.parametrize("stage", ["write_text", "chmod", "replace", "shutdown"])
def test_shutdown_attempts_every_child_when_one_hive_fails(
    tmp_path, stand_in_bd, monkeypatch, caplog, stage
):
    main = _hive(tmp_path)
    root = tmp_path / "run"
    other = f"{HIVE}-other"
    specs = [host_beads.service_spec(main, hive, root=root) for hive in (HIVE, other)]
    for spec in specs:
        host_beads.enable(spec)

    class Supervisor(_FakeSupervisor):
        def shutdown(self):
            super().shutdown()
            if self.spec.workspace == HIVE and stage == "shutdown":
                raise OSError("child stop failed")

    children = {spec.workspace: Supervisor(spec) for spec in specs}
    supervision = host_beads.DaemonBeadsSupervision(root)
    supervision.supervisors = children.copy()
    if stage != "shutdown":
        _deny_snapshot_publication(monkeypatch, HIVE, stage)

    supervision.shutdown()

    assert all(child.stopped for child in children.values())
    assert supervision.supervisors == {}
    assert host_beads.supervision_status(specs[1])["state"] == "stopped"
    assert HIVE in caplog.text


def test_removed_snapshot_directory_does_not_prevent_other_child_shutdown(
    tmp_path, stand_in_bd, caplog
):
    main = _hive(tmp_path)
    root = tmp_path / "run"
    specs = [host_beads.service_spec(main, hive, root=root) for hive in (HIVE, f"{HIVE}-other")]
    for spec in specs:
        host_beads.enable(spec)
    children = {spec.workspace: _FakeSupervisor(spec) for spec in specs}
    supervision = host_beads.DaemonBeadsSupervision(root)
    supervision.supervisors = children.copy()
    shutil.rmtree(specs[0].paths.directory)

    supervision.shutdown()

    assert all(child.stopped for child in children.values())
    assert host_beads.supervision_status(specs[1])["state"] == "stopped"
    assert "Cannot publish Beads supervision state" in caplog.text


def test_supervision_loop_retries_after_intent_directory_io_failure(tmp_path, monkeypatch, caplog):
    supervision = host_beads.DaemonBeadsSupervision(tmp_path, interval=0.001)
    calls = []

    def reconcile():
        calls.append(None)
        if len(calls) == 1:
            raise OSError("intent directory disappeared")

    monkeypatch.setattr(supervision, "reconcile", reconcile)

    async def exercise():
        task = asyncio.create_task(supervision.run())
        try:
            for _ in range(200):
                if len(calls) >= 2:
                    break
                await asyncio.sleep(0.001)
            assert len(calls) >= 2
            assert not task.done()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(exercise())
    assert "Cannot reconcile Beads supervision intents" in caplog.text


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        # A zombie still answers kill(0); it is dead for our purposes.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def _reap_own_child(pid_file: Path) -> None:
    """Kill, by pid, only the stand-in child this test spawned behind bwrap; assert it is gone.

    The bwrap wrapper does not forward SIGTERM, so the supervisor stopping its own pid leaves
    the real child serving as an orphan; the child records its pid for exactly this reaping.
    """
    if not pid_file.exists() or not pid_file.read_text().strip():
        return
    pid = int(pid_file.read_text())
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + 5
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    if _pid_alive(pid):
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.1)
    assert not _pid_alive(pid), f"stand-in child {pid} left running"


def test_supervised_child_uses_repo_cwd_and_external_gate_write_boundary(
    tmp_path, stand_in_bd, monkeypatch
):
    """Model ProtectSystem=strict with only BH_HOME and the gate file writable."""
    # A raw bwrap on purpose: it models systemd's ProtectSystem=strict, not a validation fence, so
    # it is not run through the port's adapters; it skips by the port's capability check instead.
    if not isolation.bwrap_usable():
        pytest.skip("service write-boundary regression needs a usable bubblewrap here")
    bwrap = shutil.which("bwrap")
    main = _hive(tmp_path)
    runtime = tmp_path / "bh-home"
    runtime.mkdir()
    gate = tmp_path / "external-dolt" / "dolt.gate.lock"
    gate.parent.mkdir()
    gate.touch()
    child = tmp_path / "real-bd"
    child_pid_file = runtime / "child.pid"
    child.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        f"open({str(child_pid_file)!r}, 'w').write(str(os.getpid()))\n"
        "assert os.getcwd() == sys.argv[sys.argv.index('-C') + 1]\n"
        "gate_path = os.path.join(os.environ['BEADS_SHARED_SERVER_DIR'], 'dolt.gate.lock')\n"
        "with open(gate_path, 'a') as gate: gate.write('acquired\\n')\n"
        "try:\n"
        "    open('forbidden-write', 'w').close()\n"
        "except OSError:\n"
        "    pass\n"
        "else:\n"
        "    raise AssertionError('repository must remain read-only')\n" + _STAND_IN_BD
    )
    child.chmod(0o755)
    stand_in_bd.write_text(
        "#!/bin/sh\n"
        f'exec "{bwrap}" --ro-bind / / --bind "{runtime}" "{runtime}" '
        f'--bind "{gate}" "{gate}" -- "{child}" "$@"\n'
    )
    monkeypatch.setenv("BH_HOME", str(runtime))
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(gate.parent))
    monkeypatch.chdir(tmp_path)
    spec = host_beads.service_spec(main, HIVE, root=runtime / "run" / "beads-serve")
    host_beads.enable(spec)
    supervision = host_beads.DaemonBeadsSupervision(
        runtime / "run" / "beads-serve", spec_factory=lambda _main, _hive: spec
    )
    try:
        supervision.reconcile()
        assert host_beads.service_module().status(spec).state == "running"
        assert host_beads.supervision_status(spec)["state"] == "running"
        assert gate.read_text() == "acquired\n"
        assert not (main / "forbidden-write").exists()
    finally:
        supervision.shutdown()
        _reap_own_child(child_pid_file)


def test_daemon_component_shuts_supervisors_down_on_drain(tmp_path, stand_in_bd):
    main = _hive(tmp_path)
    host_beads.enable(host_beads.service_spec(main, HIVE, root=tmp_path / "run"))
    made: list[_FakeSupervisor] = []
    supervision = _supervision(tmp_path, made)
    component = supervision.component()

    async def exercise() -> None:
        async with component.lifespan(None):
            for _ in range(200):
                if made and made[0].ticks:
                    break
                await asyncio.sleep(0.01)

    asyncio.run(exercise())

    assert component.name == "beads-service-supervision"
    assert made and made[0].ticks >= 1
    assert made[0].stopped is True


def _live_foreign_service(served_hive):
    """A live service whose recorded database differs from the hive's (a workspace mismatch)."""
    service = host_beads.service_module()
    spec = host_beads.service_spec(served_hive, HIVE)
    record = service.start(spec).record
    service.write_record(
        spec.paths, service.EndpointRecord(**{**record.payload(), "database": "other_db"})
    )
    return service, spec


def test_start_refused_on_workspace_mismatch_prints_the_ladder(served_hive):
    service, spec = _live_foreign_service(served_hive)
    try:
        refused = runner.invoke(app, ["host", "beads", "start"])
    finally:
        service.stop(spec)

    assert refused.exit_code == 1
    assert "mismatch" in refused.output
    assert "bound to a different workspace" in refused.output
    assert f"host beads status --hive {HIVE}" in refused.output
    assert f"host beads stop --hive {HIVE}" in refused.output
    assert f"host beads start --hive {HIVE}" in refused.output
    assert refused.output.index("status --hive") < refused.output.index("stop --hive")


def test_status_stale_endpoint_prints_the_ladder(served_hive):
    service = host_beads.service_module()
    spec = host_beads.service_spec(served_hive, HIVE)
    record = service.start(spec).record
    service.write_record(
        spec.paths,
        service.EndpointRecord(
            **{**record.payload(), "state": "stale", "stale_reason": "recorded service is gone"}
        ),
    )

    stale = runner.invoke(app, ["host", "beads", "status"])
    try:
        assert stale.exit_code == 1
        assert "stale" in stale.stdout
        assert "endpoint record is stale" in stale.stdout
        assert f"host beads stop --hive {HIVE}" in stale.stdout
    finally:
        service.stop(spec)


def test_remediation_ladder_orders_status_stop_start():
    lines = host_beads.remediation_ladder(HIVE, "mismatch", "other database")
    text = "\n".join(lines)
    assert text.index("status --hive") < text.index("stop --hive") < text.index("start --hive")
    assert "other database" in text
