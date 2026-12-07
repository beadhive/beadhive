"""`bh host runtime launcher-restore` puts the previous launcher back (bh-luz16s).

Host runtime ADR Decision 5 ("A bad launcher"), docs/HOST-RUNTIME.md ("Write order"): copy
``launcher/bh-host-launch.previous`` over ``launcher/bh-host-launch`` under ``switch.lock`` and
write the record's nonce into ``launcher/promoted`` (no marker without a readable record). It
writes nothing outside ``launcher/``. Real files and ``flock`` on ``tmp_path``; the lock wait runs
on an injected clock, so nothing sleeps.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import host_cli
from beadhive import host_runtime_launcher as launcher_mod
from beadhive.host_runtime_launcher import RestoreRefused, restore

_NONCE = "0123456789abcdef0123456789abcdef"


def _record(home: Path, **over: object) -> None:
    record = {
        "format": 1,
        "nonce": _NONCE,
        "from": "1.0.0",
        "to": "2.0.0",
        "started_at": "2026-12-04T19:40:00Z",
        "gate_s": 600,
        "attempt": {"n": 1, "ready": None},
        "failures": 0,
        "state": "confirmed",
        "reason": None,
        **over,
    }
    (home / "switch.json").write_text(json.dumps(record), encoding="utf-8")


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "launcher").mkdir(parents=True)
    (home / "launcher" / "bh-host-launch").write_bytes(b"broken launcher")
    (home / "launcher" / "bh-host-launch.previous").write_bytes(b"good launcher")
    (home / "launcher" / "promoted").write_text("f" * 32, encoding="utf-8")
    return home


def _outside_launcher(home: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(home.rglob("*")):
        rel = path.relative_to(home)
        if rel.parts[0] == "launcher":
            continue
        if path.is_symlink():
            out[str(rel)] = f"-> {os.readlink(path)}"
        elif path.is_file():
            out[str(rel)] = path.read_bytes().hex()
    return out


def test_restore_puts_previous_back_and_records_the_switch_nonce(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _record(home)
    (home / "current").symlink_to("releases/2.0.0")
    (home / "switch.lock").touch()  # the lock file every writer opens (and creates)
    before = _outside_launcher(home)

    result = restore(home)

    launcher = home / "launcher" / "bh-host-launch"
    assert launcher.read_bytes() == b"good launcher"
    assert stat.S_IMODE(launcher.stat().st_mode) == 0o755
    # .previous is kept, so the restore can be repeated.
    assert (home / "launcher" / "bh-host-launch.previous").read_bytes() == b"good launcher"
    # The record's nonce, no newline: the next start or reconcile does not re-promote.
    assert (home / "launcher" / "promoted").read_bytes() == _NONCE.encode()
    assert result.promoted == _NONCE
    # No temporaries left, and nothing outside launcher/ written (switch.json included).
    assert sorted(p.name for p in (home / "launcher").iterdir()) == [
        "bh-host-launch",
        "bh-host-launch.previous",
        "promoted",
    ]
    assert _outside_launcher(home) == before


@pytest.mark.parametrize("state", ["pending", "held", "rolled-back"])
def test_an_unconfirmed_switch_keeps_its_own_promotion(tmp_path: Path, state: str) -> None:
    """Writing a pending switch's nonce would make its later confirm skip the promotion."""
    home = _home(tmp_path)
    extra: dict[str, object] = {"state": state}
    if state == "held":
        extra |= {"reason": "gate-timeout", "held_since": "2026-12-04T19:50:00Z"}
    if state == "rolled-back":
        extra["reason"] = "crash-loop"
    _record(home, **extra)

    result = restore(home)

    assert (home / "launcher" / "bh-host-launch").read_bytes() == b"good launcher"
    assert (home / "launcher" / "promoted").read_text(encoding="utf-8") == "f" * 32
    assert result.promoted is None
    assert any("not confirmed" in note for note in result.notes)


@pytest.mark.parametrize("record", [None, "{not json"])
def test_no_marker_without_a_readable_record(tmp_path: Path, record: str | None) -> None:
    home = _home(tmp_path)
    if record is not None:
        (home / "switch.json").write_text(record, encoding="utf-8")

    result = restore(home)

    assert (home / "launcher" / "bh-host-launch").read_bytes() == b"good launcher"
    assert (home / "launcher" / "promoted").read_text(encoding="utf-8") == "f" * 32
    assert result.promoted is None
    assert result.notes and "no nonce" in result.notes[0]


def test_nothing_to_restore_is_refused_and_writes_nothing(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / "launcher" / "bh-host-launch.previous").unlink()
    with pytest.raises(RestoreRefused, match="nothing to restore"):
        restore(home)
    assert (home / "launcher" / "bh-host-launch").read_bytes() == b"broken launcher"

    (home / "launcher" / "bh-host-launch.previous").write_bytes(b"")
    with pytest.raises(RestoreRefused, match="not a regular, non-empty file"):
        restore(home)

    (home / "launcher" / "bh-host-launch.previous").unlink()
    (home / "launcher" / "bh-host-launch.previous").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RestoreRefused):
        restore(home)
    assert (home / "launcher" / "bh-host-launch").read_bytes() == b"broken launcher"


def test_a_symlinked_launcher_directory_is_refused(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    real = tmp_path / "real-launcher"
    real.mkdir()
    (real / "bh-host-launch.previous").write_bytes(b"x")
    (home / "launcher").symlink_to(real)
    with pytest.raises(RestoreRefused, match="not a real directory"):
        restore(home)
    assert not (real / "bh-host-launch").exists()

    with pytest.raises(RestoreRefused, match="not a directory"):
        restore(tmp_path / "absent")


def test_a_planted_symlink_at_a_temporary_never_carries_the_write_out(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _record(home)
    outside = tmp_path / "outside"
    outside.write_bytes(b"untouched")
    for name in ("bh-host-launch.new", "promoted.new"):
        (home / "launcher" / name).symlink_to(outside)

    restore(home)

    assert outside.read_bytes() == b"untouched"
    assert (home / "launcher" / "bh-host-launch").read_bytes() == b"good launcher"
    assert not (home / "launcher" / "bh-host-launch").is_symlink()


def test_it_waits_for_switch_lock_then_refuses_without_writing(tmp_path: Path) -> None:
    home = _home(tmp_path)
    _record(home)
    held = os.open(home / "switch.lock", os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(held, fcntl.LOCK_EX)
    now = [0.0]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    try:
        with pytest.raises(RestoreRefused, match="stayed locked"):
            restore(home, wait_s=5.0, clock=lambda: now[0], sleep=sleep)
        assert now[0] >= 5.0
        assert (home / "launcher" / "bh-host-launch").read_bytes() == b"broken launcher"
    finally:
        os.close(held)

    # Free: restored, and the lock is released afterwards.
    restore(home, wait_s=5.0, clock=lambda: now[0], sleep=sleep)
    probe = os.open(home / "switch.lock", os.O_RDWR)
    try:
        fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(probe)


def test_the_lock_is_held_while_it_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _home(tmp_path)
    _record(home)
    seen: list[bool] = []
    real_replace = launcher_mod._replace

    def replace(tmp: Path, target: Path, data: bytes, mode: int) -> None:
        probe = os.open(home / "switch.lock", os.O_RDWR)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(False)
        except BlockingIOError:
            seen.append(True)
        finally:
            os.close(probe)
        real_replace(tmp, target, data, mode)

    monkeypatch.setattr(launcher_mod, "_replace", replace)
    restore(home)
    assert seen == [True, True]


def test_the_cli_verb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = _home(tmp_path)
    _record(home)
    monkeypatch.setenv("BH_HOME", str(home))

    result = CliRunner().invoke(host_cli.app, ["runtime", "launcher-restore", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["action"] == "restored"
    assert payload["promoted"] == _NONCE

    (home / "launcher" / "bh-host-launch.previous").unlink()
    result = CliRunner().invoke(host_cli.app, ["runtime", "launcher-restore"])
    assert result.exit_code == 1
    assert "launcher-restore refused" in result.output
