"""The host daemon's runtime alerts (bh-7r6859.4; docs/HOST-RUNTIME.md, "Runtime alerts").

The crash loop is read from the launcher's start history (read only), the alerts are shown in
``/health`` and the control record, and a loop that was configured but could not be built is
logged and alerted. The wall clock is injected; nothing sleeps, binds a port or reaches HQ.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from beadhive import host_daemon
from beadhive import host_runtime_alerts as alerts_mod
from beadhive import host_runtime_reader as reader

pytestmark = pytest.mark.reads_repo(
    paths=[
        "docs/schemas/host-runtime/examples/invalid/**",
        "docs/schemas/host-runtime/examples/valid/**",
    ]
)

NONCE = "0123456789abcdef0123456789abcdef"
EXEC = 1_796_412_600  # 2026-12-04T19:30:00Z
_EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "schemas" / "host-runtime" / "examples"


def _history(**over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "format": 1,
        "release": "2.0.0",
        "nonce": NONCE,
        "last_exec_unix": EXEC,
        "quick_exits": 3,
        "backoff_until_unix": None,
    }
    doc.update(over)
    return doc


def _home(tmp_path: Path, history: dict[str, Any] | str | None = None) -> Path:
    """`current` on 2.0.0, a confirmed record, and the given start history."""
    home = tmp_path / "home"
    (home / "releases" / "2.0.0").mkdir(parents=True)
    (home / "current").symlink_to("releases/2.0.0")
    (home / "switch.json").write_text(
        json.dumps(
            {
                "format": 1,
                "nonce": NONCE,
                "from": "1.0.0",
                "to": "2.0.0",
                "started_at": "2026-12-04T19:00:00Z",
                "gate_s": 600,
                "attempt": {"n": 1, "ready": "ready"},
                "failures": 0,
                "state": "confirmed",
                "reason": None,
            }
        )
    )
    if history is not None:
        text = history if isinstance(history, str) else json.dumps(history)
        (home / alerts_mod.START_HISTORY).write_text(text)
    return home


# ---------------------------------------------------------------- the start history


@pytest.mark.parametrize(
    "path",
    sorted((_EXAMPLES / "valid").glob("start-history-*.json")),
    ids=lambda p: p.name,
)
def test_every_valid_start_history_example_parses(path: Path) -> None:
    alerts_mod.parse_start_history(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "path",
    sorted((_EXAMPLES / "invalid").glob("start-history-*.json")),
    ids=lambda p: p.name,
)
def test_every_invalid_start_history_example_is_refused(path: Path) -> None:
    with pytest.raises(ValueError):
        alerts_mod.parse_start_history(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("over", "now", "looping", "backoff"),
    [
        ({}, EXEC + 59, True, None),  # the run is younger than the window
        ({}, EXEC + 60, False, None),  # it lasted past the window: not a loop any more
        ({"quick_exits": 2}, EXEC + 1, False, None),  # below the threshold
        ({"release": "1.0.0"}, EXEC + 1, False, None),  # about another release
        ({"nonce": "f" * 32}, EXEC + 1, False, None),  # about another switch
        ({"backoff_until_unix": EXEC + 300}, EXEC + 120, True, "2026-12-04T19:35:00Z"),
        ({}, EXEC - 30, True, None),  # a wall clock that stepped back counts as no time
    ],
)
def test_crash_looping_is_the_launchers_rule(
    tmp_path: Path, over: dict[str, Any], now: int, looping: bool, backoff: str | None
) -> None:
    status = alerts_mod.read_crash_loop(_home(tmp_path, _history(**over)), now=now)
    assert status.history == "ok"
    assert status.crash_looping is looping
    assert status.backoff_until == backoff


def test_an_absent_history_is_not_a_crash_loop(tmp_path: Path) -> None:
    status = alerts_mod.read_crash_loop(_home(tmp_path), now=EXEC)
    assert (status.history, status.crash_looping) == ("absent", False)


@pytest.mark.parametrize("text", ["{", "[]", json.dumps({**_history(), "format": 2})])
def test_an_unreadable_history_is_unknown_never_a_failure(tmp_path: Path, text: str) -> None:
    status = alerts_mod.read_crash_loop(_home(tmp_path, text), now=EXEC)
    assert (status.history, status.crash_looping) == ("unreadable", None)
    assert status.unreadable_because
    assert status.payload()["crash_looping"] is None


def test_a_history_that_cannot_be_opened_is_unknown(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / alerts_mod.START_HISTORY).mkdir()  # exists, but is not a readable file
    status = alerts_mod.read_crash_loop(home, now=EXEC)
    assert (status.history, status.crash_looping) == ("unreadable", None)


def test_an_unreadable_pointer_makes_the_crash_loop_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path, _history())

    def unreadable(_path: Path) -> reader.Pointer:
        raise PermissionError("denied")

    monkeypatch.setattr(reader, "read_pointer", unreadable)
    status = alerts_mod.read_crash_loop(home, now=EXEC + 1)
    assert (status.history, status.crash_looping) == ("ok", None)
    assert "pointer" in status.unreadable_because


def test_reading_the_crash_loop_writes_nothing(tmp_path: Path) -> None:
    home = _home(tmp_path, _history())
    before = {p: p.read_bytes() for p in home.rglob("*") if p.is_file()}
    alerts_mod.read_crash_loop(home, now=EXEC + 1)
    assert {p: p.read_bytes() for p in home.rglob("*") if p.is_file()} == before


# ---------------------------------------------------------------- the registry


def test_crash_looping_is_raised_once_and_cleared(caplog: pytest.LogCaptureFixture) -> None:
    alerts = alerts_mod.RuntimeAlerts()
    changes: list[int] = []
    alerts.add_listener(lambda: changes.append(1))
    looping = alerts_mod.crash_loop(
        alerts_mod.parse_start_history(json.dumps(_history(quick_exits=5))),
        release="2.0.0",
        nonce=NONCE,
        now=EXEC + 1,
        settings=reader.RuntimeSettings(),
    )
    with caplog.at_level(logging.INFO, logger="beadhive.host_runtime_alerts"):
        alerts.observe_crash_loop(looping)
        alerts.observe_crash_loop(looping)  # the same reading again: nothing new
        alerts.observe_crash_loop(alerts_mod.CrashLoop("ok", False, quick_exits=5))
    assert [a.code for a in alerts.raised] == [alerts_mod.CRASH_LOOPING]
    assert "5 quick exits in a row" in alerts.raised[0].message
    assert alerts.active() == ()
    assert [r.getMessage() for r in caplog.records][-1] == "runtime alert crash-looping cleared"
    assert len(changes) == 2  # raised, then cleared (and the reading changed with it)
    assert alerts.payload()["crash_loop"]["crash_looping"] is False


# ---------------------------------------------------------------- /health


def _alerts_with_everything() -> alerts_mod.RuntimeAlerts:
    alerts = alerts_mod.RuntimeAlerts()
    alerts.observe_crash_loop(
        alerts_mod.CrashLoop(
            "ok",
            True,
            quick_exits=4,
            last_exec="2026-12-04T19:30:00Z",
            backoff_until="2026-12-04T19:30:08Z",
        )
    )
    alerts.raise_alert(
        alerts_mod.Alert(
            alerts_mod.HELD_MAX, "error", "held 1.0.0 -> 2.0.0", since="2026-12-04T19:50:00Z"
        )
    )
    return alerts


def test_health_shows_the_alerts_without_their_wording() -> None:
    runtime = host_daemon.DaemonRuntime()
    runtime.alerts = _alerts_with_everything()
    with TestClient(host_daemon.build_application(runtime=runtime)) as client:
        body = client.get("/health").json()
    assert body["ready"] is True
    assert body["runtime"] == {
        "alerts": [
            {"code": "crash-looping", "severity": "error", "since": "2026-12-04T19:30:00Z"},
            {"code": "held-max", "severity": "error", "since": "2026-12-04T19:50:00Z"},
        ],
        "crashLoop": {
            "history": "ok",
            "crashLooping": True,
            "quickExits": 4,
            "backoffUntil": "2026-12-04T19:30:08Z",
        },
    }
    assert "1.0.0" not in json.dumps(body)  # releases are named only in the control record


def test_health_without_alerts_keeps_the_baseline_shape_and_never_fails() -> None:
    runtime = host_daemon.DaemonRuntime()
    with TestClient(host_daemon.build_application(runtime=runtime)) as client:
        assert "runtime" not in client.get("/health").json()

    class Broken:
        def payload(self) -> dict[str, Any]:
            raise RuntimeError("boom")

    runtime = host_daemon.DaemonRuntime()
    runtime.alerts = Broken()
    with TestClient(host_daemon.build_application(runtime=runtime)) as client:
        response = client.get("/health")
    assert response.status_code == 200 and "runtime" not in response.json()


def test_unknown_crash_loop_is_shown_as_null() -> None:
    runtime = host_daemon.DaemonRuntime()
    runtime.alerts = alerts_mod.RuntimeAlerts()
    runtime.alerts.observe_crash_loop(
        alerts_mod.CrashLoop("unreadable", None, unreadable_because="is not a JSON object")
    )
    with TestClient(host_daemon.build_application(runtime=runtime)) as client:
        body = client.get("/health").json()
    assert body["runtime"]["crashLoop"]["crashLooping"] is None
    assert body["runtime"]["alerts"] == []


# ---------------------------------------------------------------- the control record


def _key(tmp_path: Path) -> host_daemon.DaemonKey:
    return host_daemon.DaemonKey(
        account_id="uid:1234", bh_home=str(tmp_path.resolve()), host_id="host-1"
    )


def test_the_control_record_carries_the_alerts_and_stays_verified(tmp_path: Path) -> None:
    key = _key(tmp_path)
    home = _home(tmp_path, _history(quick_exits=5))
    singleton = host_daemon.DaemonSingleton.acquire(
        key, listener_host="127.0.0.1", listener_port=8737
    )
    try:
        alerts = alerts_mod.RuntimeAlerts()
        clock = [float(EXEC + 1)]
        step = host_daemon._watch_runtime(singleton, alerts, home=home, wall=lambda: clock[0])
        document = json.loads(singleton.paths.control.read_text())
        assert [a["code"] for a in document["runtime"]["alerts"]] == ["crash-looping"]
        assert "5 quick exits" in document["runtime"]["alerts"][0]["message"]
        assert document["runtime"]["crash_loop"]["crash_looping"] is True
        # Advisory, outside the HMAC: the record still verifies, with or without alerts.
        assert host_daemon.daemon_status(key).verified
        # Another alert reaches the record at once, not at the next refresh.
        alerts.raise_alert(alerts_mod.Alert(alerts_mod.HELD_MAX, "error", "held", since="x"))
        codes = [
            a["code"] for a in json.loads(singleton.paths.control.read_text())["runtime"]["alerts"]
        ]
        assert codes == ["crash-looping", "held-max"]
        # Past the window the periodic look clears the crash loop.
        clock[0] = EXEC + 61
        step()
        document = json.loads(singleton.paths.control.read_text())
        assert [a["code"] for a in document["runtime"]["alerts"]] == ["held-max"]
        assert document["runtime"]["crash_loop"]["crash_looping"] is False
        assert host_daemon.daemon_status(key).verified
    finally:
        singleton.release()
    assert host_daemon.daemon_status(key).state == "stopped"


# ---------------------------------------------------------------- loops that cannot be built


def _boom(*_a: Any, **_k: Any) -> Any:
    raise OSError("registry unreadable")


@pytest.mark.parametrize(("configured", "alerted"), [(True, True), (None, True), (False, False)])
def test_a_sync_loop_that_cannot_be_built_is_logged_and_alerted_when_configured(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    configured: bool | None,
    alerted: bool,
) -> None:
    from beadhive import hive_sync_loop

    def known(_cfg: Any) -> bool:
        if configured is None:
            raise OSError("cannot tell")
        return configured

    monkeypatch.setattr(hive_sync_loop, "build_loop", _boom)
    monkeypatch.setattr(hive_sync_loop, "configured", known)
    alerts = alerts_mod.RuntimeAlerts()
    with caplog.at_level(logging.WARNING, logger="beadhive.host_daemon"):
        assert host_daemon._sync_loop({"any": "cfg"}, alerts) is None
    assert any("the hive.sync loop could not be built" in r.getMessage() for r in caplog.records)
    codes = [a.code for a in alerts.active()]
    assert codes == ([alerts_mod.SYNC_LOOP_UNAVAILABLE] if alerted else [])


def test_the_sync_loop_is_decided_from_the_loaded_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from beadhive import hive_sync_loop

    class NoLoad:
        def load(self) -> dict:
            raise AssertionError("the daemon's config was already loaded")

    monkeypatch.setattr(hive_sync_loop, "_settings_port", lambda: NoLoad())
    assert hive_sync_loop.build_loop(cfg={}) is None
    assert hive_sync_loop.configured({}) is False
    assert host_daemon._sync_loop({}, alerts_mod.RuntimeAlerts()) is None


@pytest.mark.parametrize(("configured", "alerted"), [(True, True), (False, False)])
def test_a_tenure_loop_that_cannot_be_built_is_logged_and_alerted_when_configured(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    configured: bool,
    alerted: bool,
) -> None:
    from beadhive import hq_tenure_refresh

    monkeypatch.setattr(hq_tenure_refresh, "build_refresher", _boom)
    monkeypatch.setattr(host_daemon, "_tenure_configured", lambda _cfg: configured)
    alerts = alerts_mod.RuntimeAlerts()
    with caplog.at_level(logging.WARNING, logger="beadhive.host_daemon"):
        assert host_daemon._tenure_loop({}, alerts) is None
    assert any(
        "tenure cache refresher could not be built" in r.getMessage() for r in caplog.records
    )
    codes = [a.code for a in alerts.active()]
    assert codes == ([alerts_mod.TENURE_LOOP_UNAVAILABLE] if alerted else [])


def test_tenure_configured_reads_the_loaded_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BH_HQ_TENURE_CACHE", "on")
    assert host_daemon._tenure_configured({"hq": {"sql": {"enabled": True}}}) is True
    assert host_daemon._tenure_configured({"hq": {"sql": {"enabled": False}}}) is False
    monkeypatch.setenv("BH_HQ_TENURE_CACHE", "off")
    assert host_daemon._tenure_configured({"hq": {"sql": {"enabled": True}}}) is False
