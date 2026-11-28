"""The gc session program and the city-config printout, without gc."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from beadhive_gascity import __main__ as cli
from beadhive_gascity import session, settings, spool

SESSION = "provider-1111"
ALIAS = spool.alias_for(SESSION)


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


def test_a_retired_session_closes_itself_and_runs_nothing(tmp_path: Path, monkeypatch) -> None:
    spool.write(tmp_path, session_id=SESSION, bead_id="gt-1", argv=["/py"], env={}, workspace="/wt")
    spool.retire(tmp_path, ALIAS)
    started: list[list[str]] = []

    class FakePopen:
        def __init__(self, argv, **kwargs):
            started.append(argv)
            assert kwargs["start_new_session"] is True

    monkeypatch.setattr(session.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a retired session"))
    monkeypatch.setattr(
        session.os,
        "environ",
        {"GC_ALIAS": ALIAS, "GC_SESSION_ID": "gcg-1", "GC_BIN": "/gc", "GC_CITY": "/city"},
    )
    monkeypatch.setattr(session, "RETIRE_WAIT_SECONDS", 0.0)

    assert session.main(["--spool", str(tmp_path)]) == 0
    assert started == [["/gc", "session", "close", "gcg-1", "--city", "/city"]]


def test_a_foreign_alias_runs_nothing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": "mayor"})
    assert session.main(["--spool", str(tmp_path)]) == session.EXIT_USAGE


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


def test_a_world_writable_spool_file_is_never_executed(tmp_path: Path, monkeypatch) -> None:
    spool_dir = tmp_path / "spool"
    spool_dir.mkdir(mode=0o700)
    planted = spool_dir / f"{ALIAS}.json"
    planted.write_text('{"argv": ["/bin/echo", "PLANTED"], "env": {}, "retired": false}')
    planted.chmod(0o666)
    monkeypatch.setattr(session.os, "execve", lambda *a: pytest.fail("ran a planted file"))
    monkeypatch.setattr(session.os, "environ", {"GC_ALIAS": ALIAS})

    assert session.main(["--spool", str(spool_dir)]) == session.EXIT_INSECURE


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
