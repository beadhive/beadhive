"""The host-config freeze while a release switch is unconfirmed (bh-gb9kb7; ADR Decision 13).

``bh config set`` / ``unset`` of the host partition refuse while ``switch.json`` is ``pending``,
``held`` or unreadable. The one exception, ``held`` with ``rollback-refused``, writes only when
``from``'s own ``bh config validate`` exits 0 on the resulting config. ``from``'s binary is stood
in for by an injected runner; nothing here runs a real release or reaches HQ.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from beadhive import config
from beadhive import host_runtime_freeze as freeze
from beadhive.cli import app

pytestmark = pytest.mark.reads_repo(paths=["tests/fixture_config.yaml"])

FIXTURE = Path(__file__).parent / "fixture_config.yaml"
NONCE = "0123456789abcdef0123456789abcdef"
SEAL = {
    "format": 1,
    "version": "VERSION",
    "wire_release": "2.43.0",
    "measured_digest": "1" * 64,
    "artifact_sha256": "2" * 64,
    "target": "x86_64-unknown-linux-gnu",
    "artifact_verified": False,
    "extras": [],
    "catalog_row": None,
    "sealed_at": "2026-12-04T19:30:00Z",
}


@pytest.fixture
def cfg_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.yaml"
    shutil.copy(FIXTURE, path)
    monkeypatch.setenv("BH_CONFIG", str(path))
    monkeypatch.delenv("WS_CONFIG", raising=False)
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "bh-home"
    for version in ("1.0.0", "2.0.0"):
        release = home / "releases" / version
        (release / "bin").mkdir(parents=True)
        (release / "bin" / "bh").write_text(f"bh {version}")
        (release / ".bh-release").write_text(json.dumps({**SEAL, "version": version}))
    (home / "current").symlink_to("releases/2.0.0")
    (home / "switch.lock").write_text("")
    monkeypatch.setenv("BH_HOME", str(home))
    return home


def _switch(home: Path, state: str, reason: str | None = None) -> None:
    rec: dict[str, Any] = {
        "format": 1,
        "nonce": NONCE,
        "from": "1.0.0",
        "to": "2.0.0",
        "started_at": "2026-12-04T19:40:00Z",
        "gate_s": 600,
        "attempt": {"n": 1, "ready": "ready"},
        "failures": 0,
        "state": state,
        "reason": reason,
    }
    if state == "held":
        rec["held_since"] = "2026-12-04T19:50:00Z"
    if state == "confirmed":
        (home / "previous").symlink_to("releases/1.0.0")
    (home / "switch.json").write_text(json.dumps(rec))


class FromValidate:
    """``releases/1.0.0/bin/bh config validate``, answering *code*; records what it checked."""

    def __init__(self, code: int | None) -> None:
        self.code = code
        self.calls: list[list[str]] = []
        self.checked: list[str] = []
        self.paths: list[Path] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        candidate = Path(kwargs["env"]["BH_CONFIG"])
        self.paths.append(candidate)
        self.checked.append(candidate.read_text())
        if self.code is None:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, self.code, "", "")


def _install(monkeypatch: pytest.MonkeyPatch, code: int | None) -> FromValidate:
    check = FromValidate(code)
    monkeypatch.setattr(freeze, "_run", check)
    return check


def test_no_switch_or_a_settled_one_does_not_freeze(cfg_path, home, monkeypatch) -> None:
    check = _install(monkeypatch, 1)
    assert config.set_value("otel.enabled", "true")["ok"] is True
    _switch(home, "confirmed")
    assert config.set_value("otel.enabled", "false")["ok"] is True
    assert config.unset_value("otel.enabled")["ok"] is True
    assert check.calls == []


@pytest.mark.parametrize(("state", "reason"), [("pending", None), ("held", "gate-timeout")])
def test_a_pending_or_held_switch_freezes_host_writes(
    cfg_path, home, monkeypatch, state, reason
) -> None:
    check = _install(monkeypatch, 0)
    _switch(home, state, reason)
    before = cfg_path.read_bytes()

    res = config.set_value("otel.enabled", "true")
    assert res["ok"] is False
    message = " ".join(p["message"] for p in res["problems"])
    assert "frozen" in message and "1.0.0 -> 2.0.0" in message and state in message
    assert config.unset_value("dolt.backend")["ok"] is False
    assert cfg_path.read_bytes() == before
    assert check.calls == []  # from's check is only for rollback-refused


def test_an_unreadable_record_freezes_fail_closed(cfg_path, home, monkeypatch) -> None:
    _install(monkeypatch, 0)
    (home / "switch.json").write_text("{not json")
    res = config.set_value("otel.enabled", "true")
    assert res["ok"] is False
    assert "unreadable" in res["problems"][-1]["message"]


def test_rollback_refused_writes_only_what_from_accepts(cfg_path, home, monkeypatch) -> None:
    _switch(home, "held", "rollback-refused")
    check = _install(monkeypatch, 0)

    res = config.set_value("otel.protocol", "grpc")

    assert res["ok"] is True, res["problems"]
    assert check.calls == [[str(home / "releases" / "1.0.0" / "bin" / "bh"), "config", "validate"]]
    assert "grpc" in check.checked[0]  # from checked the resulting config, not the old one
    assert not check.paths[0].exists()  # the candidate is removed
    assert check.paths[0].parent == cfg_path.parent
    assert config.get_value("otel.protocol")["value"] == "grpc"


@pytest.mark.parametrize("code", [1, 75, 70, None])
def test_rollback_refused_refuses_anything_but_exit_0(cfg_path, home, monkeypatch, code) -> None:
    _switch(home, "held", "rollback-refused")
    check = _install(monkeypatch, code)
    before = cfg_path.read_bytes()

    res = config.set_value("otel.protocol", "grpc")

    assert res["ok"] is False
    assert "only a config it accepts (exit 0)" in res["problems"][-1]["message"]
    assert cfg_path.read_bytes() == before
    assert not check.paths[0].exists()
    assert config.unset_value("dolt.backend")["ok"] is False
    assert len(check.calls) == 2


def test_the_fleet_partition_is_not_the_freezes(cfg_path, home, monkeypatch) -> None:
    _switch(home, "pending")
    # The freeze is asked only for host-scope writes (the fleet reader guard owns the fleet).
    asked: list[Any] = []
    monkeypatch.setattr(config, "_host_runtime_freeze", lambda cfg: asked.append(cfg))
    config.set_value("otel.enabled", "true", scope=config.SCOPE_FLEET)
    assert asked == []


def test_config_set_cli_reports_the_freeze(cfg_path, home, monkeypatch) -> None:
    _install(monkeypatch, 0)
    _switch(home, "pending")
    result = CliRunner().invoke(app, ["config", "set", "otel.enabled", "true"])
    assert result.exit_code == 1
    assert "frozen" in result.output
