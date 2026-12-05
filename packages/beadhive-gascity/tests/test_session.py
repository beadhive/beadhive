"""The gc session program and the city-config printout, without gc."""

from __future__ import annotations

import os
import stat
import tomllib
from pathlib import Path

import pytest

from beadhive_gascity import __main__ as cli
from beadhive_gascity import session, settings, spool

SESSION = "provider-1111"
ALIAS = spool.alias_for(SESSION)
REAL_PANE_PID = session._pane_pid


@pytest.fixture(autouse=True)
def closes(monkeypatch) -> list[list[str]]:
    """Every `gc session close` the program starts for its own session (never a real gc), and
    no wait for gc's stop."""
    started: list[list[str]] = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            started.append(argv)
            assert kwargs["start_new_session"] is True

    monkeypatch.setattr(session.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(session, "RETIRE_WAIT_SECONDS", 0.0)
    # tmux, faked: pane %7 is this test process's own pane; any other pane is someone else's.
    monkeypatch.setattr(session, "_pane_pid", lambda pane: os.getpid() if pane == "%7" else 4242)
    return started


GC_ENV = {
    "GC_ALIAS": ALIAS,
    "GC_SESSION_ID": "gcg-1",
    "GC_BIN": "/gc",
    "GC_CITY": "/city",
    "TMUX": "/tmp/tmux-1/default,99,0",
    "TMUX_PANE": "%7",
}
CLOSE_OWN = ["/gc", "session", "close", ALIAS, "--city", "/city"]


def test_alias_is_stable_and_shell_safe() -> None:
    assert spool.alias_for(SESSION) == ALIAS
    assert spool.is_alias(ALIAS)
    assert not spool.is_alias("bh-../../etc")
    with pytest.raises(ValueError):
        spool.path_for(Path("/s"), "mayor")


def test_session_env_drops_gcs_bead_store_variables() -> None:
    gc_env = {
        "GC_ALIAS": ALIAS,
        "GC_CITY": "/city",
        "BEADS_ACTOR": ALIAS,
        "BEADS_DOLT_AUTO_START": "0",
        "BD_ROUTING_MODE": "off",
        "TERM": "tmux-256color",
        "PATH": "/gc/path",
    }
    env = session.session_env(gc_env, {"PATH": "/loop/path", "BH_HOME": "/h"})
    assert env == {
        "GC_ALIAS": ALIAS,
        "GC_CITY": "/city",
        "TERM": "tmux-256color",
        "PATH": "/loop/path",
        "BH_HOME": "/h",
    }


def test_the_program_execs_the_spooled_manager(tmp_path: Path, monkeypatch) -> None:
    spool.write(
        tmp_path,
        session_id=SESSION,
        bead_id="gt-1",
        argv=["/py", "-m", "beadhive.runtime.manager", "--bead", "gt-1"],
        env={"PATH": "/loop"},
        workspace="/wt",
    )
    seen = {}

    def fake_execve(path, argv, env):
        seen.update(path=path, argv=argv, env=env)
        raise SystemExit(0)

    monkeypatch.setattr(session.os, "execve", fake_execve)
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS, "BEADS_ACTOR": "x"})

    with pytest.raises(SystemExit):
        session.main(["--spool", str(tmp_path)])

    assert seen == {
        "path": "/py",
        "argv": ["/py", "-m", "beadhive.runtime.manager", "--bead", "gt-1"],
        "env": {"GC_ALIAS": ALIAS, "PATH": "/loop"},
    }


def test_a_retired_session_closes_itself_and_runs_nothing(
    tmp_path: Path, monkeypatch, closes
) -> None:
    spool.write(tmp_path, session_id=SESSION, bead_id="gt-1", argv=["/py"], env={}, workspace="/wt")
    spool.retire(tmp_path, ALIAS)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a retired session"))
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    assert session.main(["--spool", str(tmp_path)]) == 0
    assert closes == [CLOSE_OWN]


def test_a_foreign_alias_runs_nothing_and_closes_nothing(
    tmp_path: Path, monkeypatch, closes
) -> None:
    monkeypatch.setattr(session.os, "environ", {**GC_ENV, "GC_ALIAS": "mayor"})
    assert session.main(["--spool", str(tmp_path)]) == session.EXIT_USAGE
    assert closes == []


# ---- a refusal closes only a session it can show is its own (bh-u7ywc3 review) --------------


def test_run_by_hand_inside_another_gc_session_closes_nothing(
    tmp_path: Path, monkeypatch, closes
) -> None:
    """From a shell in the mayor's pane: gc's variables are the mayor's, there is no alias of
    ours, and the pane's process is the mayor's shell."""
    mayor = {**GC_ENV, "GC_SESSION_ID": "gcg-MAYOR", "TMUX_PANE": "%1"}
    for env in (
        {k: v for k, v in mayor.items() if k != "GC_ALIAS"},
        {**mayor, "GC_ALIAS": "mayor"},
    ):
        monkeypatch.setattr(session.os, "environ", env)
        assert session.main(["--spool", str(tmp_path)]) == session.EXIT_USAGE
    assert closes == []


def test_a_seat_that_inherited_our_gc_variables_closes_nothing(
    tmp_path: Path, monkeypatch, closes
) -> None:
    """A seat (a child of the manager) has our alias and our pane, but is not the pane's
    process; the turn's spool entry is still live, so nothing may stop it."""
    _spooled(tmp_path)
    spool.take_gate(tmp_path, ALIAS, state=spool.GATE_STARTED)  # the real session program
    monkeypatch.setattr(session, "_pane_pid", lambda pane: os.getpid() + 1)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("started twice"))
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    assert session.main(["--spool", str(tmp_path)]) == 0
    assert closes == []


def test_without_tmux_or_with_tmux_unanswered_nothing_is_closed(
    tmp_path: Path, monkeypatch, closes
) -> None:
    spool.write(tmp_path, session_id=SESSION, bead_id="gt-1", argv=["/py"], env={}, workspace="/wt")
    spool.retire(tmp_path, ALIAS)
    monkeypatch.setattr(session.os, "environ", {k: v for k, v in GC_ENV.items() if k != "TMUX"})
    assert session.main(["--spool", str(tmp_path)]) == 0
    monkeypatch.setattr(session, "_pane_pid", lambda pane: None)
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))
    assert session.main(["--spool", str(tmp_path)]) == 0
    assert closes == []


def test_the_pane_pid_comes_from_tmux(monkeypatch) -> None:
    seen = {}

    class Done:
        returncode = 0
        stdout = "4321\n"

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return Done()

    monkeypatch.setattr(session.subprocess, "run", fake_run)
    assert REAL_PANE_PID("%3") == 4321
    assert seen["argv"] == ["tmux", "display-message", "-p", "-t", "%3", "#{pane_pid}"]

    def no_tmux(argv, **kwargs):
        raise FileNotFoundError("tmux")

    monkeypatch.setattr(session.subprocess, "run", no_tmux)
    assert REAL_PANE_PID("%3") is None


def test_city_config_is_valid_toml_naming_this_interpreter() -> None:
    text = cli.city_config(python="/opt/py/bin/python3.12", template="bh-seat", spool="/s")
    provider, agent = text.split("# agents/bh-seat/agent.toml\n")
    doc = tomllib.loads(provider)["providers"]["bh-seat"]
    assert doc["command"] == "/opt/py/bin/python3.12 -m beadhive_gascity.session --spool /s"
    assert "python3.12" in doc["process_names"]
    assert tomllib.loads(agent) == {"provider": "bh-seat", "max_active_sessions": 8}


def test_settings_schema_declares_every_default() -> None:
    props = settings.SCHEMA["properties"]
    assert settings.SCHEMA["additionalProperties"] is False
    for key in settings.DEFAULTS:
        assert key in props, key


def test_a_planted_temp_symlink_is_not_followed(tmp_path: Path, monkeypatch) -> None:
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    victim = tmp_path / "victim.txt"
    victim.write_text("original\n")
    monkeypatch.setattr(spool.secrets, "token_hex", lambda n: "fixed")
    (spool_dir / f".{ALIAS}.json.fixed.tmp").symlink_to(victim)

    with pytest.raises(FileExistsError):
        spool.write(spool_dir, session_id=SESSION, bead_id="b", argv=["/x"], env={}, workspace="/w")
    assert victim.read_text() == "original\n"


def test_a_world_writable_spool_file_is_never_executed(tmp_path: Path, monkeypatch, closes) -> None:
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    planted = spool_dir / f"{ALIAS}.json"
    planted.write_text('{"argv": ["/bin/echo", "PLANTED"], "env": {}, "retired": false}')
    planted.chmod(0o666)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a planted file"))
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    assert session.main(["--spool", str(spool_dir)]) == session.EXIT_INSECURE
    # It closes its own gc session, so the runtime sees the session gone (bh-u7ywc3).
    assert closes == [CLOSE_OWN]
    assert not (spool_dir / f"{ALIAS}.gate").exists()


def test_a_symlinked_spool_file_is_never_executed(tmp_path: Path, monkeypatch) -> None:
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    target = tmp_path / "elsewhere.json"
    target.write_text('{"argv": ["/bin/echo", "PLANTED"], "env": {}, "retired": false}')
    target.chmod(0o600)
    (spool_dir / f"{ALIAS}.json").symlink_to(target)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a planted file"))
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS})

    assert session.main(["--spool", str(spool_dir)]) == session.EXIT_INSECURE


def test_a_spool_in_a_loose_directory_is_never_executed(tmp_path: Path, monkeypatch) -> None:
    spool_dir = tmp_path / "spool"
    spool.write(spool_dir, session_id=SESSION, bead_id="b", argv=["/x"], env={}, workspace="/w")
    spool_dir.chmod(0o777)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a planted file"))
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS})

    assert session.main(["--spool", str(spool_dir)]) == session.EXIT_INSECURE


# ---- the start gate (bh-u7ywc3) -----------------------------------------------------------


def _spooled(spool_dir: Path) -> None:
    argv = ["/py", "-m", "m"]
    spool.write(spool_dir, session_id=SESSION, bead_id="gt-1", argv=argv, env={}, workspace="/w")


def test_the_gate_has_exactly_one_winner(tmp_path: Path) -> None:
    won, ours = spool.take_gate(tmp_path, ALIAS, state=spool.GATE_STARTED)
    again, theirs = spool.take_gate(tmp_path, ALIAS, state=spool.GATE_ENDED, reason="late")

    assert (won, again) == (True, False)
    assert ours["state"] == theirs["state"] == spool.GATE_STARTED
    assert spool.read_gate(tmp_path, ALIAS)["state"] == spool.GATE_STARTED
    assert stat.S_IMODE((tmp_path / f"{ALIAS}.gate").stat().st_mode) == 0o600
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_a_planted_gate_symlink_counts_as_taken_and_is_not_followed(tmp_path: Path) -> None:
    victim = tmp_path / "victim"
    victim.write_text("original\n")
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    (spool_dir / f"{ALIAS}.gate").symlink_to(victim)

    won, _ = spool.take_gate(spool_dir, ALIAS, state=spool.GATE_STARTED)

    assert won is False
    assert victim.read_text() == "original\n"


def test_the_program_takes_the_gate_before_it_execs(tmp_path: Path, monkeypatch) -> None:
    _spooled(tmp_path)
    seen = {}

    def fake_execve(path, argv, env):
        seen["gate"] = spool.read_gate(tmp_path, ALIAS)
        raise SystemExit(0)

    monkeypatch.setattr(session.os, "execve", fake_execve)
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    with pytest.raises(SystemExit):
        session.main(["--spool", str(tmp_path)])
    assert seen["gate"]["state"] == spool.GATE_STARTED


def test_a_session_whose_gate_was_taken_runs_nothing(tmp_path: Path, monkeypatch, closes) -> None:
    """The runtime ended the turn first (or a session already started once): a late or
    relaunched session closes itself and never execs."""
    _spooled(tmp_path)
    spool.take_gate(tmp_path, ALIAS, state=spool.GATE_ENDED, reason="start deadline")
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("started after the end"))
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    assert session.main(["--spool", str(tmp_path)]) == 0
    assert closes == [CLOSE_OWN]


def test_a_manager_that_cannot_be_execd_marks_the_gate(tmp_path: Path, monkeypatch, closes) -> None:
    _spooled(tmp_path)

    def broken_execve(path, argv, env):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(session.os, "execve", broken_execve)
    monkeypatch.setattr(session.os, "environ", dict(GC_ENV))

    assert session.main(["--spool", str(tmp_path)]) == session.EXIT_NO_START
    gate = spool.read_gate(tmp_path, ALIAS)
    assert gate["state"] == spool.GATE_EXEC_FAILED
    assert "/py" in gate["reason"] and "FileNotFoundError" in gate["reason"]
    assert closes == [CLOSE_OWN]
