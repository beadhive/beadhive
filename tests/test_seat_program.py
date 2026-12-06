"""A missing seat program is refused before any claim (bh-hywm7, GitHub issue 39 / bh-fia7a).

The resolver must answer the way the spawn will: these tests hold its verdict against what
``subprocess`` actually does with the same argv, environment and working directory, and check
that the program is never run to decide. The loop-level guarantees (no claim, no bead write)
are in ``test_localloop.py`` and, against a real ``bd``, ``test_localloop_int.py``.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from beadhive import hive_ready, localloop, seat_manager, seat_program
from beadhive.runtime import can_check_launch, manager

STUB_SEAT = Path(__file__).parent / "fixtures" / "stub_seat.py"
ROLES = ("developer", "dispatcher", "merger", "reviewer")


def _program(directory: Path, name: str, *, mode: int = 0o755) -> Path:
    """A program that, if it were ever run, leaves a marker beside itself."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    marker = directory / f"{name}.ran"
    path.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 0\n")
    path.chmod(mode)
    return path


def _ran(path: Path) -> bool:
    return (path.parent / f"{path.name}.ran").exists()


def _spawns(argv0: str, *, env: dict, cwd: Path) -> bool:
    """Does the real spawn path (``subprocess``, which ``asyncio`` uses) start *argv0*?"""
    try:
        subprocess.run([argv0], env=env, cwd=str(cwd), check=False, capture_output=True)
    except OSError:
        return False
    return True


# ---- the resolver, held against the spawn --------------------------------------------------


def test_a_bare_name_resolves_on_the_childs_path_not_this_process(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    seat = _program(bin_dir, "bh-developer")
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))

    found = seat_program.resolve("bh-developer", env={"PATH": str(bin_dir)})
    assert (found.state, found.path) == (seat_program.FOUND, str(seat))
    assert seat_program.resolve("bh-developer").state == seat_program.MISSING
    assert not _ran(seat), "resolving must never run the program"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("bare-on-path", seat_program.FOUND),
        ("bare-missing", seat_program.MISSING),
        ("bare-not-executable", seat_program.MISSING),
        ("absolute", seat_program.FOUND),
        ("absolute-missing", seat_program.MISSING),
        ("absolute-not-executable", seat_program.MISSING),
        ("relative-in-cwd", seat_program.FOUND),
        ("relative-missing-in-cwd", seat_program.MISSING),
        ("relative-path-entry", seat_program.FOUND),
        ("directory", seat_program.MISSING),
    ],
)
def test_the_verdict_matches_what_the_spawn_does(tmp_path, case, expected):
    """With the child's env and cwd known, FOUND exactly when the spawn starts it."""
    bin_dir, cwd = tmp_path / "bin", tmp_path / "worktree"
    cwd.mkdir()
    _program(bin_dir, "bh-developer")
    _program(bin_dir, "plain", mode=0o644)
    _program(cwd / "scripts", "seat")
    _program(cwd / "rel-bin", "rel-seat")
    (bin_dir / "adir").mkdir()
    env = {"PATH": str(bin_dir)}
    argv0 = {
        "bare-on-path": "bh-developer",
        "bare-missing": "bh-reviewer",
        "bare-not-executable": "plain",
        "absolute": str(bin_dir / "bh-developer"),
        "absolute-missing": str(bin_dir / "bh-merger"),
        "absolute-not-executable": str(bin_dir / "plain"),
        "relative-in-cwd": "scripts/seat",
        "relative-missing-in-cwd": "scripts/other",
        "relative-path-entry": "rel-seat",
        "directory": str(bin_dir / "adir"),
    }[case]
    if case == "relative-path-entry":
        env = {"PATH": f"{bin_dir}{os.pathsep}rel-bin"}

    verdict = seat_program.resolve(argv0, env=env, cwd=cwd)
    assert verdict.state == expected
    assert (verdict.state == seat_program.FOUND) == _spawns(argv0, env=env, cwd=cwd)


def test_what_depends_on_the_worktree_is_not_judged_before_it_is_known(tmp_path):
    """Before the claim the cwd is unknown: a relative program, or a program found only through
    a relative PATH entry, is UNKNOWN (let the launch decide), never MISSING."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    assert seat_program.resolve("scripts/seat").state == seat_program.UNKNOWN
    env = {"PATH": f"{bin_dir}{os.pathsep}rel-bin"}
    assert seat_program.resolve("rel-seat", env=env).state == seat_program.UNKNOWN
    assert not seat_program.resolve("rel-seat", env=env).refuses


def test_an_env_without_path_uses_the_default_search_path_as_exec_does():
    assert seat_program.resolve("sh", env={}).state == seat_program.FOUND


@pytest.mark.parametrize(
    ("template", "role", "program"),
    [
        ("bh-{role}", "developer", "bh-developer"),
        ("bh-{role} --bundle /b.json", "merger", "bh-merger"),
        ("'/opt/my seats/bh-{role}' --x", "reviewer", "/opt/my seats/bh-reviewer"),
        ("env FOO=1 bh-{role}", "developer", "env"),
    ],
)
def test_the_program_is_what_seat_argv_execs(template, role, program):
    assert seat_program.program_for(template, role) == program
    argv = localloop.seat_argv(
        template, role, workspace="/w", bead="b", instructions="-", session_id="s"
    )
    assert argv[0] == program


@pytest.mark.parametrize(
    "template",
    ["", "   ", "bh-{role", "bh-{other}", "'unterminated", "bh-{role.x}", "bh-{role[x]}", "{0}"],
)
def test_a_template_the_launch_cannot_build_is_refused(template, tmp_path, monkeypatch):
    """INVALID, never a traceback, for every template `seat_argv` could not build either."""
    assert seat_program.check(template, "developer").state == seat_program.INVALID
    assert seat_program.refusal(template, "developer") is not None
    if template.strip():
        with pytest.raises((ValueError, KeyError, IndexError, AttributeError, TypeError)):
            localloop.seat_argv(
                template, "developer", workspace="/w", bead="b", instructions="-", session_id="s"
            )
        monkeypatch.setenv("PATH", str(tmp_path))
        check = hive_ready._seat_program_check(_cfg(seat_command=template), None)
        assert check is not None and check.state == "warn"


def test_the_message_names_the_program_the_key_and_what_provides_it(tmp_path):
    text = seat_program.refusal("bh-{role}", "developer", env={"PATH": str(tmp_path)})
    assert text is not None
    assert text.startswith("seat_program_missing:")
    assert "'bh-developer'" in text
    assert "work.dispatch.seat_command" in text
    assert "beadhive/baml-harness" in text
    assert "{role}" not in text, "the template itself is never repeated"


# ---- the local runtime ---------------------------------------------------------------------


def test_the_local_runtime_checks_the_program_it_would_spawn(tmp_path):
    rt = localloop.LocalRuntime(seat_command="bh-{role}", env={"PATH": str(tmp_path)})
    assert can_check_launch(rt)
    refusal = rt.check_launch("reviewer")
    assert refusal is not None and "'bh-reviewer'" in refusal

    bin_dir = tmp_path / "bin"
    seats = [_program(bin_dir, f"bh-{role}") for role in ROLES]
    rt = localloop.LocalRuntime(seat_command="bh-{role}", env={"PATH": str(bin_dir)})
    assert localloop.check_launches(rt) == ()
    assert not any(_ran(s) for s in seats)

    stub = localloop.LocalRuntime(seat_command=f"{sys.executable} {STUB_SEAT}")
    assert stub.check_launch("developer") is None


def test_the_local_runtime_checks_a_launch_contexts_command(tmp_path):
    missing = tmp_path / "artifact" / "bh-developer-claude"

    def context(role):
        return localloop.SeatLaunchContext(
            command=str(missing),
            bundle="",
            hive="h",
            driver="baml",
            provider="claude",
            manifest_digest="d",
        )

    rt = localloop.LocalRuntime(seat_command="ignored", launch_context=context)
    refusal = rt.check_launch("developer")
    assert refusal is not None and str(missing) in refusal and "--baml-required" in refusal


def test_check_launches_names_every_refused_role_and_ignores_runtimes_that_cannot_judge(tmp_path):
    rt = localloop.LocalRuntime(seat_command="bh-{role}", env={"PATH": str(tmp_path)})
    assert [role for role, _ in localloop.check_launches(rt)] == sorted(ROLES)

    class _Elsewhere:
        name = "elsewhere"

        def schedule(self, *a, **k):  # pragma: no cover - never scheduled here
            raise AssertionError

        def observe(self, handle):  # pragma: no cover
            raise AssertionError

        def on_gate_resolved(self, resolution):  # pragma: no cover
            pass

    assert localloop.check_launches(_Elsewhere()) == ()


# ---- the seat manager ----------------------------------------------------------------------


def test_the_manager_check_reads_the_configured_template(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    refusal = manager.check_launch("merger", hive_dir=tmp_path)
    assert refusal is not None and "'bh-merger'" in refusal and "--seat-command" in refusal
    assert manager.check_launch("merger", hive_dir=tmp_path, env={"PATH": str(tmp_path)})
    assert (
        manager.check_launch(
            "merger", hive_dir=tmp_path, seat_command=f"{sys.executable} {STUB_SEAT}"
        )
        is None
    )


def test_a_manager_spawn_failure_names_the_missing_program(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    instructions = tmp_path / "brief.md"
    instructions.write_text("STUB_STATUS=done\n")
    request = seat_manager.SeatRequest(
        bead_id="b1",
        role="developer",
        workspace=str(workspace),
        instructions=str(instructions),
        session_id="provider-1",
        seat_command="bh-{role}",
        seat_bundle="",
    )
    mgr = seat_manager.SeatManager(
        request,
        state_dir=tmp_path / "state",
        env={"PATH": str(tmp_path / "empty")},
        watchdog=False,
        install_signal_handlers=False,
        lock_wait=0.0,
    )
    asyncio.run(mgr.run())
    summary = str(mgr.record)
    assert "seat_program_missing" in summary
    assert "'bh-developer'" in summary and "work.dispatch.seat_command" in summary


# ---- bh hive ready -------------------------------------------------------------------------


def _cfg(**dispatch):
    return {"work": {"runtime": "local", "dispatch": dispatch}}


def test_hive_ready_warns_when_the_local_runtime_would_miss_a_seat_program(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    check = hive_ready._seat_program_check(_cfg(), None)
    assert check is not None
    assert (check.label, check.required, check.state) == ("seat programs", False, "warn")
    assert "'bh-developer'" in check.detail and "work.dispatch.seat_command" in check.detail


def test_hive_ready_is_ok_when_every_seat_program_resolves(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    seats = [_program(bin_dir, f"bh-{role}") for role in ROLES]
    monkeypatch.setenv("PATH", str(bin_dir))
    check = hive_ready._seat_program_check(_cfg(), None)
    assert check is not None and check.state == "ok"
    assert not any(_ran(s) for s in seats)


def test_hive_ready_does_not_judge_a_worktree_relative_program(tmp_path, monkeypatch):
    check = hive_ready._seat_program_check(_cfg(seat_command="scripts/seat {role}"), None)
    assert check is not None and check.state == "na"


@pytest.mark.parametrize(
    "cfg",
    [
        {"work": {"runtime": "claude"}},
        {"work": {"runtime": "temporal"}},
        {"work": {"runtime": "gascity"}},
        {"work": {"runtime": "local", "dispatch": {"loop": "gc"}}},
    ],
)
def test_hive_ready_stays_quiet_when_the_runtime_does_not_launch_it_here(
    tmp_path, monkeypatch, cfg
):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert hive_ready._seat_program_check(cfg, None) is None


# ---- the template is never printed (it may carry a credential) -------------------------------

FAKE_SECRET = "FAKESECRET-9f3c1e"


@pytest.mark.parametrize(
    "template",
    [
        f"bh-{{role}} --api-key {FAKE_SECRET}",
        f"API_KEY={FAKE_SECRET} bh-{{role}}",
        f"bh-{{role.{FAKE_SECRET}}}",
        f"bh-{{role}} '--token={FAKE_SECRET}",
    ],
)
def test_no_refusal_output_carries_the_template(tmp_path, monkeypatch, template):
    """Every output this change adds: the runtime's refusal, `check_launches`, `bh hive ready`
    (warn), the manager's pre-claim check, and the record a seat manager writes to the bead."""
    empty = tmp_path / "no-seats"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    rt = localloop.LocalRuntime(seat_command=template, env={"PATH": str(empty)})
    outputs = [rt.check_launch("developer") or ""]
    outputs += [text for _role, text in localloop.check_launches(rt)]
    outputs.append(hive_ready._seat_program_check(_cfg(seat_command=template), None).detail)
    outputs.append(manager.check_launch("developer", hive_dir=tmp_path, seat_command=template))
    assert all(outputs), "each output is a refusal"
    for text in outputs:
        assert FAKE_SECRET not in text
        assert "seat_program_missing" in text


def test_the_seat_manager_record_for_an_assignment_first_word_drops_its_value(tmp_path):
    """exec takes `API_KEY=…` as the program name, so the OSError quotes it: the record keeps
    only the error's strerror, and the published document carries no secret either."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    instructions = tmp_path / "brief.md"
    instructions.write_text("STUB_STATUS=done\n")
    published: list[dict] = []
    request = seat_manager.SeatRequest(
        bead_id="b1",
        role="developer",
        workspace=str(workspace),
        instructions=str(instructions),
        session_id="provider-1",
        seat_command=f"API_KEY={FAKE_SECRET} bh-{{role}} --api-key {FAKE_SECRET}",
        seat_bundle="",
    )
    mgr = seat_manager.SeatManager(
        request,
        state_dir=tmp_path / "state",
        publisher=lambda record: published.append(record) or True,
        env={"PATH": str(tmp_path / "empty")},
        watchdog=False,
        install_signal_handlers=False,
        lock_wait=0.0,
    )
    asyncio.run(mgr.run())
    assert published, "the record reached the bead publisher"
    for text in (str(mgr.record), str(published), mgr.files.log_path.read_text()):
        assert FAKE_SECRET not in text
    assert "'API_KEY=…'" in str(mgr.record) and "work.dispatch.seat_command" in str(mgr.record)


def test_a_local_runtime_subclass_that_launches_its_own_way_is_not_judged(tmp_path):
    class _OwnLaunch(localloop.LocalRuntime):
        def schedule(self, bead_id, role, **_kw):  # pragma: no cover - never scheduled here
            raise AssertionError

    rt = _OwnLaunch(seat_command="bh-{role}", env={"PATH": str(tmp_path)})
    assert rt.check_launch("developer") is None
    assert localloop.check_launches(rt) == ()
