"""bh-3n5p1h: each long-running bh process reports its own version; stale ones are named."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path

import pytest

from beadhive import heartbeat_conformance as hc
from beadhive import process_versions as pv

NOW = 1_800_000_000.0


def _clock():
    return NOW


def _install(root: Path, version: str) -> Path:
    """A per-release virtualenv with a ``bin/python`` and ``bin/bh`` of ``version``."""
    (root / "bin").mkdir(parents=True)
    (root / "lib" / "python3.12" / "site-packages" / f"beadhive-{version}.dist-info").mkdir(
        parents=True
    )
    for name in ("python", "bh"):
        (root / "bin" / name).write_text("#!/bin/sh\n")
    return root


def test_record_round_trips_and_timer_records_expire(tmp_path):
    path = pv.record(
        "heartbeat-beat",
        live_for_seconds=90,
        home=tmp_path,
        clock=_clock,
        version="0.42.5",
        pid=4242,
    )
    assert path == tmp_path / "processes" / "heartbeat-beat.json"
    document = json.loads(path.read_text())
    assert document["version"] == "0.42.5" and document["format"] == pv.FORMAT
    (record,) = pv.read_records(tmp_path)
    assert record.role == "heartbeat-beat" and record.pid == 4242
    assert pv.live([record], now=NOW + 90) == [record]
    assert pv.live([record], now=NOW + 91) == []


def test_resident_record_is_live_while_its_pid_is(tmp_path):
    pv.record("host-daemon", home=tmp_path, clock=_clock, version="0.44.3", pid=7)
    (record,) = pv.read_records(tmp_path)
    assert pv.live([record], now=NOW + 10**6, alive=lambda pid: pid == 7) == [record]
    assert pv.live([record], now=NOW, alive=lambda _pid: False) == []


def test_record_never_raises_and_refuses_odd_roles(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    assert pv.record("heartbeat-beat", home=blocker, clock=_clock) is None
    assert pv.record("../escape", home=tmp_path, clock=_clock) is None


def test_malformed_records_are_skipped(tmp_path):
    directory = tmp_path / "processes"
    directory.mkdir()
    (directory / "a.json").write_text("not json")
    (directory / "b.json").write_text(json.dumps({"format": "other"}))
    assert pv.read_records(tmp_path) == []


def test_release_of_reads_interpreters_and_symlinked_entry_points(tmp_path):
    release = _install(tmp_path / "releases" / "beadhive-0.42.5", "0.42.5")
    stable = tmp_path / "local-bin"
    stable.mkdir()
    (stable / "bh").symlink_to(release / "bin" / "bh")
    assert pv.release_of(str(release / "bin" / "python")) == "0.42.5"
    assert pv.release_of(str(stable / "bh")) == "0.42.5"
    assert pv.release_of(str(tmp_path / "missing" / "bh")) is None
    assert pv.release_of("bh") is None


def test_stale_unit_and_process_are_named_against_the_cli(tmp_path):
    old = _install(tmp_path / "releases" / "beadhive-0.42.5", "0.42.5")
    current = _install(tmp_path / "releases" / "beadhive-0.44.3", "0.44.3")
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    (agents / "dev.beadhive.heartbeat.plist").write_bytes(
        plistlib.dumps(
            {"ProgramArguments": [str(old / "bin" / "python"), "-m", "beadhive.heartbeat_sender"]}
        )
    )
    (agents / "dev.beadhive.session-renew.plist").write_bytes(
        plistlib.dumps({"ProgramArguments": [str(current / "bin" / "bh"), "_service"]})
    )
    user = tmp_path / "systemd"
    user.mkdir()
    (user / "beadhive-heartbeat-conformance.service").write_text(
        f'[Service]\nExecStart="{old / "bin" / "python"}" "-m" "beadhive.heartbeat_sender"\n'
    )
    (user / "unrelated.service").write_text(f"[Service]\nExecStart={old / 'bin' / 'python'}\n")
    units = pv.unit_versions(systemd_dir=user, launchd_dir=agents)
    assert {unit.unit: unit.version for unit in units} == {
        "beadhive-heartbeat-conformance.service": "0.42.5",
        "dev.beadhive.heartbeat.plist": "0.42.5",
        "dev.beadhive.session-renew.plist": "0.44.3",
    }
    pv.record("frame-bridge", home=tmp_path, clock=_clock, version="0.43.0", pid=11)
    pv.record("host-daemon", home=tmp_path, clock=_clock, version="0.44.3", pid=12)
    # Older processes publish no version: unknown, never a finding.
    pv.record("session-renew", home=tmp_path, clock=_clock, version="", pid=13, live_for_seconds=60)
    findings = pv.stale(
        reference="0.44.3",
        records=pv.read_records(tmp_path),
        units=units,
        now=NOW,
        alive=lambda _pid: True,
    )
    assert {(item.kind, item.name, item.version) for item in findings} == {
        ("unit", "beadhive-heartbeat-conformance.service", "0.42.5"),
        ("unit", "dev.beadhive.heartbeat.plist", "0.42.5"),
        ("process", "frame-bridge", "0.43.0"),
    }
    lines = pv.describe(findings, "0.44.3")
    assert any(
        "dev.beadhive.heartbeat.plist runs 0.42.5" in line and "0.44.3" in line for line in lines
    )


def test_stale_warnings_never_raise(monkeypatch):
    def boom(**_kwargs):
        raise RuntimeError("unreadable")

    monkeypatch.setattr(pv, "stale", boom)
    assert pv.stale_warnings() == []


def test_doctor_names_a_stale_unit(monkeypatch):
    from beadhive import doctor

    finding = pv.Finding("unit", "dev.beadhive.heartbeat.plist", "0.42.5", "runs 0.42.5 via x")
    monkeypatch.setattr(pv, "stale", lambda **_kwargs: [finding])
    monkeypatch.setattr(pv, "installed_version", lambda: "0.44.3")
    (line,) = doctor._stale_process_warnings()
    assert "dev.beadhive.heartbeat.plist runs 0.42.5, older than the installed CLI 0.44.3" in line


def test_conformance_cache_carries_the_measuring_release(tmp_path):
    path = tmp_path / "heartbeat" / "conformance.json"
    checks = [{"id": name, "status": "pass"} for name in hc.CACHED_CHECK_IDS]
    cached = hc.refresh(lambda: checks, path=path, clock=_clock, release="0.44.4")
    assert json.loads(path.read_text())["release"] == "0.44.4"
    assert hc.read(path) == cached and cached.release == "0.44.4"
    # A cache an older job wrote has no release: unknown, still a valid cache.
    document = json.loads(path.read_text())
    del document["release"]
    path.write_text(json.dumps(document))
    assert hc.read(path).release is None


@pytest.mark.parametrize(
    ("argv", "role", "resident"),
    [
        (["beat"], "heartbeat-beat", False),
        (["conformance"], "heartbeat-conformance", False),
        (["renew"], "session-renew", False),
        (["renew", "--loop"], "session-renew", True),
    ],
)
def test_sender_records_each_long_running_verb(monkeypatch, tmp_path, argv, role, resident):
    from beadhive import heartbeat_sender as sender

    monkeypatch.setenv("BH_HOME", str(tmp_path))
    sender.record_process(argv)
    (record,) = pv.read_records(tmp_path)
    assert record.role == role
    assert (record.live_for_seconds is None) is resident
    sender.record_process(["status"])
    assert len(pv.read_records(tmp_path)) == 1


def test_a_reused_pid_is_not_the_recorded_process(tmp_path):
    pv.record("host-daemon", home=tmp_path, clock=_clock, version="0.42.5", pid=7, started="100")
    (record,) = pv.read_records(tmp_path)
    assert record.started == "100"
    alive = {"alive": lambda _pid: True}
    assert pv.live([record], now=NOW, start_of=lambda _pid: "100", **alive) == [record]
    assert pv.live([record], now=NOW, start_of=lambda _pid: "999", **alive) == []
    # Where the start time cannot be read (macOS), the pid alone decides.
    assert pv.live([record], now=NOW, start_of=lambda _pid: None, **alive) == [record]


def test_own_record_carries_this_process_start_and_is_forgotten_on_exit(tmp_path):
    import os

    pv.record("frame-bridge", home=tmp_path, clock=_clock, version="0.44.3")
    (record,) = pv.read_records(tmp_path)
    assert record.pid == os.getpid()
    assert record.started == pv.process_start(os.getpid())
    pv.forget("frame-bridge", home=tmp_path, pid=os.getpid() + 1)  # someone else's: kept
    assert pv.read_records(tmp_path) == [record]
    pv.forget("frame-bridge", home=tmp_path)
    assert pv.read_records(tmp_path) == []


def test_factory_bridge_system_unit_is_reported_but_not_a_config_reader(tmp_path):
    env = _install(tmp_path / "opt" / "beadhive-frame-bridge", "0.42.5")
    system = tmp_path / "system"
    system.mkdir()
    (system / "beadhive-frame-bridge@factory.service").write_text(
        f"[Service]\nExecStart={env / 'bin' / 'python'} -m beadhive.frame_bridge_factory\n"
    )
    (system / "unrelated.service").write_text("[Service]\nExecStart=/usr/bin/true\n")
    units = pv.unit_versions(
        systemd_dir=tmp_path / "none", launchd_dir=tmp_path / "none", system_dir=system
    )
    assert units == [
        pv.UnitVersion(
            "beadhive-frame-bridge@factory.service",
            str(env / "bin" / "python"),
            "0.42.5",
            "system",
        )
    ]
    (finding,) = pv.stale(reference="0.44.3", records=[], units=units, now=NOW)
    assert finding.name == "beadhive-frame-bridge@factory.service"
    assert pv.live_reader_versions(records=[], units=units, now=NOW) == []
