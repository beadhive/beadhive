"""The Python facts the native `bh bd` read port mirrors (bh-wr0cn5).

``crates/beadhive/src/native/ops/bd.rs`` answers ``bh bd show|comments|list|search`` without
the payload. It is only right while the payload's passthrough keeps the shape it was ported
from: bd started by bare name in the process directory, uncaptured, bounded at 120 s with a
silent exit 124; those four verbs classed as reads by every guard; ``bd`` behind the setup
gate; the same marker and overlay paths. These tests pin each fact on the Python side and,
where the port carries a constant, compare it with the Rust source, so a change on either
side fails here instead of drifting. No process is started: the bd seam is faked.
"""

from __future__ import annotations

import inspect
import re
import subprocess
from pathlib import Path

import pytest

from beadhive import bd, cli_root, engine, guard, hive_forward, observaloop_env, private_paths
from beadhive import setup as setup_mod

ROOT = Path(__file__).resolve().parents[1]
PORT = ROOT / "crates" / "beadhive" / "src" / "native" / "ops" / "bd.rs"
READ_VERBS = ("comments", "list", "search", "show")


def _rust_const(name: str) -> str:
    match = re.search(rf"^const {name}: [^=]+= (.+);$", PORT.read_text(), re.MULTILINE)
    assert match, f"{name} is not declared in {PORT.name}"
    return match.group(1)


def test_a_passthrough_read_runs_bare_bd_uncaptured_and_times_out_silently_with_124(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict = {}

    def hang(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))

    monkeypatch.setattr(bd, "_run", hang)
    monkeypatch.setattr(engine, "get_engine", lambda cfg=None: engine.BdEngine())
    # The forward path's marker lookup asks git; no marker is the case the port runs in.
    monkeypatch.setattr(engine, "_forwarded", lambda cwd, env: (env, None, False))

    assert bd._run_one(["show", "fx-aaa", "--json"], None, {}) == 124
    assert seen["cmd"] == ["bd", "show", "fx-aaa", "--json"]
    assert seen["capture"] is False
    assert seen["cwd"] is None
    assert seen["timeout"] == engine.STATE_TIMEOUT == 120.0
    assert capsys.readouterr().err == ""


@pytest.mark.reads_repo(paths=["crates/beadhive/src/native/ops/bd.rs"])
def test_the_ports_bound_and_timeout_status_equal_the_payloads() -> None:
    assert inspect.signature(bd.run).parameters["timeout"].default == engine.STATE_TIMEOUT
    bound = re.fullmatch(r"Duration::from_(secs|mins)\((\d+)\)", _rust_const("BD_TIMEOUT"))
    assert bound, "BD_TIMEOUT is not a whole number of seconds or minutes"
    seconds = int(bound.group(2)) * (60 if bound.group(1) == "mins" else 1)
    assert seconds == engine.STATE_TIMEOUT
    assert _rust_const("TIMED_OUT") == "124"


@pytest.mark.parametrize("verb", READ_VERBS)
def test_every_guard_classes_the_allow_listed_verbs_as_plain_reads(verb: str) -> None:
    args = [verb, "fx-aaa", "--json"]
    assert verb in guard.BD_READ_VERBS
    assert not guard.is_bd_write(args)
    assert not guard.break_glass_form(args)
    assert not guard.is_intake_create(args)
    assert guard.publish_refusal(args, "dev/x") is None
    assert not bd._is_guarded_wisp_cleanup(args)
    assert verb not in guard._BD_WRITE_FLAGS
    assert verb not in guard._BD_READ_SUBCOMMANDS
    # The one writing subcommand among them is `comments add`, which the port refuses.
    assert guard._BD_WRITE_SUBCOMMANDS.get(verb, frozenset()) <= {"add"}
    assert guard.is_bd_write(["comments", "add", "fx-aaa"])


def test_bd_is_behind_the_setup_gate() -> None:
    assert "bd" not in cli_root._SETUP_GATE_ALLOW
    assert "bd" not in cli_root._SETUP_GATE_ALLOW_VERBS


@pytest.mark.reads_repo(paths=["crates/beadhive/src/native/ops/bd.rs"])
def test_the_ports_paths_equal_the_payloads() -> None:
    assert _rust_const("FORWARD_MARKER") == (
        f'["{private_paths.GIT_PRIVATE_DIRNAME}", "{hive_forward.MARKER}"]'
    )
    overlays = (observaloop_env._ENV_REL, observaloop_env._LEGACY_ENV_REL)
    assert (
        _rust_const("TELEMETRY_OVERLAYS")
        == "[" + ", ".join(f'"{path.as_posix()}"' for path in overlays) + "]"
    )
    assert _rust_const("SETUP_STATE") == '"setup-state.json"'
    assert '"setup-state.json"' in inspect.getsource(setup_mod.setup_state_path)
