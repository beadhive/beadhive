"""The host daemon during a release switch (bh-gb9kb7; host runtime ADR Decision 5, D6).

A config load failure during an unconfirmed switch keeps the daemon up on the HOST layer only,
``/health`` not ready (``load-inconclusive``), until the load succeeds; outside a switch it fails
startup as before. The control record is refreshed in every mode so the launcher's liveness rule
can see the daemon. HQ is never reached: the load is a mock that raises the port's errors, and
no listener is bound (the server is a stand-in that drives the application in process).
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from beadhive import daemon_state_broker, host_daemon, host_runtime_gate
from beadhive.config import ConfigError
from beadhive.daemon_config import HostDaemonConfig
from beadhive.hq_control_plane import HqPlaneUnavailable


def _key(tmp_path: Path) -> host_daemon.DaemonKey:
    return host_daemon.DaemonKey(
        account_id="uid:1234", bh_home=str(tmp_path.resolve()), host_id="host-1"
    )


def _daemon_section(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    credential = tmp_path / "daemon-verifiers.json"
    credential.write_text('{"keys": []}\n')
    credential.chmod(0o600)
    return {"enabled": True, "auth": {"credential_file": str(credential.absolute())}, **overrides}


async def _no_wait(_seconds: float) -> None:
    await asyncio.sleep(0)


def _drive(app: Any, done: threading.Event) -> dict[str, Any]:
    """Run *app*'s lifespan in process (no socket) until *done*, probing it meanwhile."""
    seen: dict[str, Any] = {}
    with TestClient(app) as client:
        seen["health"] = client.get("/health").json()
        seen["other"] = client.get("/api/v1/status").status_code
        assert done.wait(10), "the config load retry never finished"
    return seen


# ---------------------------------------------------------------- the load-inconclusive app


def test_load_inconclusive_serves_health_not_ready_and_retries_until_it_loads() -> None:
    answers: list[Any] = [HqPlaneUnavailable("hq down"), HqPlaneUnavailable("still down"), {"a": 1}]
    finished = threading.Event()
    result: dict[str, Any] = {}

    def retry_load() -> dict:
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    def on_done(loaded: dict | None, error: BaseException | None) -> None:
        result.update(loaded=loaded, error=error)
        finished.set()

    runtime = host_daemon.DaemonRuntime()
    app = host_daemon.build_load_inconclusive_application(
        runtime=runtime,
        components=[],
        retry_load=retry_load,
        on_done=on_done,
        sleep=_no_wait,
    )
    seen = _drive(app, finished)

    assert seen["health"]["ready"] is False
    assert seen["health"]["status"] == "live"
    assert seen["other"] in (404, 503)  # nothing but /health is served
    assert result == {"loaded": {"a": 1}, "error": None}
    assert answers == []
    assert runtime.ready is False


def test_a_schema_refusal_on_retry_ends_the_hold() -> None:
    finished = threading.Event()
    result: dict[str, Any] = {}

    def retry_load() -> dict:
        raise ConfigError("unknown key otel.colour")

    def on_done(loaded: dict | None, error: BaseException | None) -> None:
        result.update(loaded=loaded, error=error)
        finished.set()

    app = host_daemon.build_load_inconclusive_application(
        runtime=host_daemon.DaemonRuntime(),
        components=[],
        retry_load=retry_load,
        on_done=on_done,
        sleep=_no_wait,
    )
    _drive(app, finished)
    assert result["loaded"] is None
    assert isinstance(result["error"], ConfigError)


class _InProcessServer:
    """A uvicorn.Server stand-in: runs the app's lifespan in process until ``should_exit``."""

    def __init__(self, app: Any, options: dict[str, Any], record: dict[str, Any]) -> None:
        self.app = app
        self.options = options
        self.should_exit = False
        self.started = False
        self.record = record

    def run(self) -> None:
        base = f"http://{self.options['host']}:{self.options['port']}"
        with TestClient(self.app, base_url=base, client=("127.0.0.1", 5000)) as client:
            self.started = True  # the lifespan started, as uvicorn.Server sets it
            self.record["health"] = client.get("/health").json()
            other = client.get("/api/v1/status")
            self.record["other"] = (other.status_code, other.json()["error"]["code"])
            self.record["components"] = [c.name for c in self.record.get("components_seen", [])]
            for _ in range(10_000):
                if self.should_exit:
                    break
                client.get("/health")  # yields to the app's loop until the retry finishes
            self.record["exited"] = self.should_exit


def test_serve_load_inconclusive_runs_the_host_layer_until_the_load_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )
    record: dict[str, Any] = {}
    real_app = host_daemon.build_load_inconclusive_application

    def build(**kwargs: Any) -> Any:
        record["components_seen"] = kwargs["components"]
        return real_app(**{**kwargs, "sleep": _no_wait})

    monkeypatch.setattr(host_daemon, "build_load_inconclusive_application", build)
    loads: list[Any] = [HqPlaneUnavailable("hq down"), {"loaded": True}]

    def retry_load() -> dict:
        answer = loads.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    try:
        loaded = host_daemon._serve_load_inconclusive(
            singleton=singleton,
            settings=HostDaemonConfig(**_daemon_section(tmp_path)),
            home=tmp_path / "bh-home",
            context=None,
            frame=False,
            shutdown_budget=1.0,
            retry_load=retry_load,
            server_factory=lambda app, options: _InProcessServer(app, options, record),
        )
    finally:
        singleton.release()

    assert loaded == {"loaded": True}
    assert record["health"]["ready"] is False
    # Refused with its own reason, not as a draining daemon.
    assert record["other"] == (503, "daemon_not_ready")
    assert record["exited"] is True
    assert record["components"] == ["control-record-refresh"]


def test_outside_a_switch_a_load_failure_fails_startup_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: None)

    def down() -> dict:
        raise HqPlaneUnavailable("hq down")

    monkeypatch.setattr(host_daemon.config, "load", down)
    with pytest.raises(HqPlaneUnavailable):
        host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)


def _switch_context(tmp_path: Path) -> host_runtime_gate.SwitchContext:
    from beadhive import host_runtime_reader as reader

    rec = reader.parse_record(
        json.dumps(
            {
                "format": 1,
                "nonce": "0123456789abcdef0123456789abcdef",
                "from": "1.0.0",
                "to": "2.0.0",
                "started_at": "2026-12-04T19:40:00Z",
                "gate_s": 600,
                "attempt": {"n": 1, "ready": None},
                "failures": 0,
                "state": "pending",
                "reason": None,
            }
        )
    )
    return host_runtime_gate.SwitchContext(tmp_path / "bh-home", rec)


def test_during_a_switch_a_load_failure_holds_on_the_host_layer_then_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    context = _switch_context(tmp_path)
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: context)
    section = _daemon_section(tmp_path, port=9100)
    loaded = {"host": {"daemon": section}}

    def down() -> dict:
        raise HqPlaneUnavailable("hq down")

    monkeypatch.setattr(host_daemon.config, "load", down)
    monkeypatch.setattr(host_daemon.config, "load_host", lambda: {"host": {"daemon": section}})
    held: dict[str, Any] = {}

    def hold(**kwargs: Any) -> dict:
        held.update(kwargs)
        assert host_daemon.daemon_status(key).verified  # the singleton is held meanwhile
        return loaded

    monkeypatch.setattr(host_daemon, "_serve_load_inconclusive", hold)
    built: dict[str, Any] = {}

    def product(**kwargs: Any) -> Any:
        built.update(kwargs)
        return host_daemon.build_application(runtime=kwargs["runtime"])

    monkeypatch.setattr(host_daemon, "build_product_application", product)
    import uvicorn

    ran: dict[str, Any] = {}
    # With a gate the daemon runs its own uvicorn.Server (a handle for the restart request).
    monkeypatch.setattr(uvicorn, "Config", lambda app, **kwargs: ran.update(kwargs))
    monkeypatch.setattr(uvicorn, "Server", lambda _config: _FakeServer(None, lambda _s: None))
    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: pytest.fail("not with a gate"))

    host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)

    # The hold ran on the HOST layer's settings, with the switch it judges.
    assert held["settings"].port == 9100
    assert held["context"] is context
    assert held["frame"] is False
    # Then the full config served, with the refresh and the gate as components; the refresh
    # starts in the earliest phase, so nothing delays it.
    assert ran["port"] == 9100
    components = built["host_runtime_components"]
    assert [c.name for c in components] == ["control-record-refresh", "host-runtime-gate"]
    assert components[0].startup_phase == min(type(components[0].startup_phase))
    assert host_daemon.daemon_status(key).state == "stopped"


def test_a_stopped_or_rolled_back_hold_never_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: _switch_context(tmp_path))
    section = _daemon_section(tmp_path)

    def down() -> dict:
        raise HqPlaneUnavailable("hq down")

    monkeypatch.setattr(host_daemon.config, "load", down)
    monkeypatch.setattr(host_daemon.config, "load_host", lambda: {"host": {"daemon": section}})
    monkeypatch.setattr(host_daemon, "_serve_load_inconclusive", lambda **_kw: None)
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: pytest.fail("must not serve"))
    host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert host_daemon.daemon_status(key).state == "stopped"


def test_a_schema_refusal_during_a_switch_still_fails_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: _switch_context(tmp_path))

    def refused() -> dict:
        raise ConfigError("unknown key")

    monkeypatch.setattr(host_daemon.config, "load", refused)
    with pytest.raises(ConfigError):
        host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)


# ---------------------------------------------------------------- the control-record refresh


def test_refresh_moves_the_control_records_mtime_and_keeps_it_verified(tmp_path: Path) -> None:
    key = _key(tmp_path)
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )
    try:
        control = singleton.paths.control
        before = control.read_text()
        os.utime(control, ns=(1_000_000_000, 1_000_000_000))  # as if written long ago
        singleton.refresh()
        assert control.stat().st_mtime_ns != 1_000_000_000
        assert control.read_text() == before
        assert host_daemon.daemon_status(key).verified
        # A removed record is recreated.
        control.unlink()
        singleton.refresh()
        assert host_daemon.daemon_status(key).verified
        # A listener moved by the loaded config is recorded, still verified.
        singleton.relisten("127.0.0.1", 9200)
        assert host_daemon.daemon_status(key).record.listener_port == 9200
    finally:
        singleton.release()
    assert host_daemon.daemon_status(key).state == "stopped"


def test_the_refresh_runs_in_every_mode_on_a_period_below_ready_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    home = tmp_path / "bh-home"
    home.mkdir()
    (home / "runtime.json").write_text('{"ready_timeout_s": 8}')
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )
    periods: list[float] = []
    refreshed: list[int] = []
    release = asyncio.Event()

    async def sleep(seconds: float) -> None:
        periods.append(seconds)
        if len(periods) >= 2:
            release.set()
            await asyncio.Event().wait()

    real = host_runtime_gate.periodic_component
    monkeypatch.setattr(
        host_runtime_gate,
        "periodic_component",
        lambda name, step, period, **kw: real(
            name, lambda: (step(), refreshed.append(1)), period, sleep, **kw
        ),
    )
    try:
        components = host_daemon._runtime_components(singleton, home=home)
        assert [c.name for c in components] == ["control-record-refresh"]

        async def main() -> None:
            async with components[0].lifespan(None):
                await release.wait()

        asyncio.run(main())
    finally:
        singleton.release()
    assert len(refreshed) == 2
    assert periods == [2.0, 2.0]  # ready_timeout_s / 4, read from runtime.json


# ---------------------------------------------------------------- the exit after a gate rollback


class _FakeServer:
    def __init__(self, config: Any, on_run: Any, *, started: bool = True) -> None:
        self.config = config
        self.should_exit = False
        self.started = started
        self.on_run = on_run

    def run(self) -> None:
        self.on_run(self)


def test_after_its_own_rollback_the_daemon_exits_75_not_by_a_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real non-zero exit (75), so the launcher ends with 75 and does not count it, and the
    supervisor (Restart=always / KeepAlive true) starts the daemon again on `from`."""
    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: _switch_context(tmp_path))
    section = _daemon_section(tmp_path)
    monkeypatch.setattr(host_daemon.config, "load", lambda: {"host": {"daemon": section}})
    monkeypatch.setattr(
        host_daemon,
        "build_product_application",
        lambda **kw: host_daemon.build_application(runtime=kw["runtime"]),
    )
    captured: dict[str, Any] = {}
    real_gate = host_daemon._gate

    def gate(context: Any, **kwargs: Any) -> Any:
        captured["restart"] = kwargs["restart"]
        return real_gate(context, **kwargs)

    monkeypatch.setattr(host_daemon, "_gate", gate)
    import uvicorn

    def on_run(server: _FakeServer) -> None:
        captured["restart"]()  # the gate rolled back and asks for the restart
        captured["should_exit"] = server.should_exit

    monkeypatch.setattr(uvicorn, "Config", lambda app, **kwargs: (app, kwargs))
    monkeypatch.setattr(uvicorn, "Server", lambda config: _FakeServer(config, on_run))
    monkeypatch.setattr(
        uvicorn, "run", lambda *_a, **_k: pytest.fail("the gate path needs a handle")
    )

    with pytest.raises(SystemExit) as ended:
        host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)

    assert ended.value.code == host_runtime_gate.EXIT_RESTART == 75
    assert captured["should_exit"] is True  # stopped gracefully, no signal
    assert host_daemon.daemon_status(key).state == "stopped"


def test_a_rollback_during_the_load_inconclusive_hold_exits_75(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: _switch_context(tmp_path))
    section = _daemon_section(tmp_path)

    def down() -> dict:
        raise HqPlaneUnavailable("hq down")

    monkeypatch.setattr(host_daemon.config, "load", down)
    monkeypatch.setattr(host_daemon.config, "load_host", lambda: {"host": {"daemon": section}})

    def hold(**kwargs: Any) -> None:
        kwargs["restart"]()  # the gate rolled back from the hold
        return None

    monkeypatch.setattr(host_daemon, "_serve_load_inconclusive", hold)
    with pytest.raises(SystemExit) as ended:
        host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert ended.value.code == 75


def test_a_restart_request_stops_the_hold_server_and_drops_a_late_load(tmp_path: Path) -> None:
    key = _key(tmp_path)
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )
    restart = host_daemon._Restart()
    seen: dict[str, Any] = {}

    class Server:
        should_exit = False

        def run(self) -> None:
            restart()
            seen["should_exit"] = self.should_exit

    try:
        loaded = host_daemon._serve_load_inconclusive(
            singleton=singleton,
            settings=HostDaemonConfig(**_daemon_section(tmp_path)),
            home=tmp_path / "bh-home",
            context=None,
            frame=False,
            shutdown_budget=1.0,
            retry_load=lambda: {"loaded": True},
            restart=restart,
            server_factory=lambda _app, _options: Server(),
        )
    finally:
        singleton.release()
    assert loaded is None and restart.requested and seen["should_exit"] is True


def test_ready_listeners_run_when_readiness_is_published() -> None:
    runtime = host_daemon.DaemonRuntime()
    heard: list[bool] = []
    runtime.add_ready_listener(lambda: heard.append(runtime.ready))
    runtime.add_ready_listener(lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    runtime.mark_ready()  # a failing listener never blocks readiness
    assert heard == [True] and runtime.ready


# ---------------------------------------------------------------- uvicorn.run's ending


def _gated_serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_run: Any, started: bool):
    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: _switch_context(tmp_path))
    section = _daemon_section(tmp_path)
    monkeypatch.setattr(host_daemon.config, "load", lambda: {"host": {"daemon": section}})
    monkeypatch.setattr(
        host_daemon,
        "build_product_application",
        lambda **kw: host_daemon.build_application(runtime=kw["runtime"]),
    )
    import uvicorn

    monkeypatch.setattr(uvicorn, "Config", lambda app, **kwargs: (app, kwargs))
    monkeypatch.setattr(
        uvicorn, "Server", lambda config: _FakeServer(config, on_run, started=started)
    )
    return key


def test_a_gated_daemon_whose_startup_failed_exits_3_not_0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _gated_serve(tmp_path, monkeypatch, lambda _server: None, started=False)
    with pytest.raises(SystemExit) as ended:
        host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert ended.value.code == host_daemon.EXIT_STARTUP_FAILURE == 3
    assert host_daemon.daemon_status(key).state == "stopped"


def test_ctrl_c_on_the_gated_path_ends_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(_server: Any) -> None:
        raise KeyboardInterrupt

    key = _gated_serve(tmp_path, monkeypatch, interrupted, started=True)
    host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert host_daemon.daemon_status(key).state == "stopped"


def test_a_load_inconclusive_daemon_whose_startup_failed_exits_3(tmp_path: Path) -> None:
    key = _key(tmp_path)
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )

    class NeverStarted:
        should_exit = False
        started = False

        def run(self) -> None:
            raise KeyboardInterrupt  # Ctrl-C during startup: quiet, and still a failure

    try:
        with pytest.raises(SystemExit) as ended:
            host_daemon._serve_load_inconclusive(
                singleton=singleton,
                settings=HostDaemonConfig(**_daemon_section(tmp_path)),
                home=tmp_path / "bh-home",
                context=None,
                frame=False,
                shutdown_budget=1.0,
                retry_load=lambda: {"loaded": True},
                server_factory=lambda _app, _options: NeverStarted(),
            )
    finally:
        singleton.release()
    assert ended.value.code == 3


def test_serve_removes_the_launchers_attempt_from_its_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(host_runtime_gate.ATTEMPT_NONCE_ENV, "0123456789abcdef0123456789abcdef")
    monkeypatch.setenv(host_runtime_gate.ATTEMPT_ENV, "1")
    seen: dict[str, Any] = {}
    real_gate = host_daemon._gate

    def gate(context: Any, **kwargs: Any) -> Any:
        seen["attempt"] = kwargs["attempt"]
        seen["env"] = {
            name: os.environ.get(name)
            for name in (host_runtime_gate.ATTEMPT_NONCE_ENV, host_runtime_gate.ATTEMPT_ENV)
        }
        return real_gate(context, **kwargs)

    monkeypatch.setattr(host_daemon, "_gate", gate)
    _gated_serve(tmp_path, monkeypatch, lambda _server: None, started=True)
    host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert seen["attempt"] == ("0123456789abcdef0123456789abcdef", 1)
    assert seen["env"] == {
        host_runtime_gate.ATTEMPT_NONCE_ENV: None,
        host_runtime_gate.ATTEMPT_ENV: None,
    }


def test_a_held_max_raised_in_the_hold_clears_when_the_full_daemon_has_no_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HQ down -> load-inconclusive -> held past held_max -> the operator confirms -> the load
    succeeds: the hold's gate was cancelled before it saw the confirm, and the full daemon has
    no gate, so it is the full daemon that clears the alert (bh-7r6859.4 review)."""
    from beadhive import host_runtime_alerts as alerts_mod
    from beadhive import host_runtime_reader as reader

    key = _key(tmp_path)
    monkeypatch.setattr(host_daemon.DaemonKey, "current", classmethod(lambda _cls: key))
    held = reader.parse_record(
        json.dumps(
            {
                "format": 1,
                "nonce": "0123456789abcdef0123456789abcdef",
                "from": "1.0.0",
                "to": "2.0.0",
                "started_at": "2026-12-04T19:40:00Z",
                "gate_s": 600,
                "attempt": {"n": 1, "ready": "load-inconclusive"},
                "failures": 0,
                "state": "held",
                "reason": "gate-timeout",
                "held_since": "2026-12-04T19:50:00Z",
            }
        )
    )
    contexts = [host_runtime_gate.SwitchContext(tmp_path / "bh-home", held), None]
    monkeypatch.setattr(host_daemon, "_switch_context", lambda _home: contexts.pop(0))
    section = _daemon_section(tmp_path)
    loaded = {"host": {"daemon": section}}

    def down() -> dict:
        raise HqPlaneUnavailable("hq down")

    monkeypatch.setattr(host_daemon.config, "load", down)
    monkeypatch.setattr(host_daemon.config, "load_host", lambda: {"host": {"daemon": section}})
    seen: dict[str, Any] = {}

    def hold(**kwargs: Any) -> dict:
        # The hold's gate raises held-max (injected clock: past held_max), then is cancelled.
        alert = alerts_mod.held_max_alert(
            held,
            now=host_runtime_gate.parse_timestamp("2026-12-04T19:50:00Z") + 3601,
            held_max=3600,
        )
        assert alert is not None
        kwargs["alerts"].raise_alert(alert)
        seen["alerts"] = kwargs["alerts"]
        seen["during"] = [a.code for a in kwargs["alerts"].active()]
        return loaded  # the operator confirmed; the load then succeeded

    monkeypatch.setattr(host_daemon, "_serve_load_inconclusive", hold)
    monkeypatch.setattr(
        host_daemon,
        "build_product_application",
        lambda **kw: host_daemon.build_application(runtime=kw["runtime"]),
    )
    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda *_a, **_k: None)
    host_daemon.serve(state_broker_factory=daemon_state_broker.DaemonStateBroker.for_host)
    assert seen["during"] == [alerts_mod.HELD_MAX]
    assert seen["alerts"].active() == ()
