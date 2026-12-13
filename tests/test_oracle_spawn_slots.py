"""The run-wide cap on concurrent real-``bh`` spawns from the replay oracle (bh-19uiwt).

Tested by what the cap must guarantee, never by speed: no more holders than permits, a waiter
proceeds once a holder releases, a misconfiguration or an unusable permit directory refuses rather
than running unbounded, the runner spawns only while it holds a permit, and a child that never
exits still fails at the runner's own hang guard. A static guard keeps every spawn site in the
oracle family classified, so a new real-``bh`` spawn cannot bypass the cap unnoticed.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from scripts import isolation

from harness import oracle_cases as oc
from harness import oracle_spawn_slots as slots


def test_no_more_holders_than_permits(tmp_path):
    first = slots.try_take(tmp_path, 2)
    second = slots.try_take(tmp_path, 2)
    assert first is not None and second is not None
    assert {first[0], second[0]} == {0, 1}
    assert slots.try_take(tmp_path, 2) is None  # both held: a third must wait
    slots.release(first[1])
    third = slots.try_take(tmp_path, 2)
    assert third is not None and third[0] == first[0]
    for _, handle in (second, third):
        slots.release(handle)


def test_a_waiter_takes_the_permit_once_the_holder_releases(tmp_path):
    events: list[str] = []
    held, waiting, done = threading.Event(), threading.Event(), threading.Event()
    lock = threading.Lock()

    def note(event: str) -> None:
        with lock:
            events.append(event)

    def holder() -> None:
        with slots.permit(1, tmp_path):
            note("holder acquired")
            held.set()
            waiting.wait()
            note("holder releasing")

    def waiter() -> None:
        held.wait()
        waiting.set()
        with slots.permit(1, tmp_path):
            note("waiter acquired")
        done.set()

    threads = [threading.Thread(target=holder), threading.Thread(target=waiter)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()  # a lost wake-up hangs here, and the pytest-timeout backstop names it
    assert done.is_set()
    assert events == ["holder acquired", "holder releasing", "waiter acquired"]


class _FakeClock:
    """A clock whose only advance is the sleep it is handed: no real waiting anywhere."""

    def __init__(self, step: float = 1.0) -> None:
        self.now, self.step, self.sleeps = 0.0, step, 0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += self.step


def test_a_waiter_whose_permits_are_all_held_past_the_limit_names_them(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_x.py::test_holder (call)")
    held = [slots.try_take(tmp_path, 2), slots.try_take(tmp_path, 2)]
    assert all(h is not None for h in held)
    clock = _FakeClock()
    with pytest.raises(slots.SpawnPermitWaitError) as caught:
        slots._take(tmp_path, 2, wait=30.0, clock=clock, sleep=clock.sleep)
    message = str(caught.value)
    assert isinstance(caught.value, slots.SpawnSlotError)
    assert "slot-0" in message and "slot-1" in message
    assert f"pid={os.getpid()}" in message and "test_holder" in message
    assert slots.WAIT_ENV_VAR in message and "limit 30s" in message
    assert clock.now == 30.0  # gave up at the limit, not before, not after
    for _, handle in held:  # type: ignore[misc]
        slots.release(handle)


def test_an_unreadable_holder_is_reported_as_such(tmp_path):
    held = slots.try_take(tmp_path, 1)
    assert held is not None
    (tmp_path / "slot-0").write_text("")
    clock = _FakeClock()
    with pytest.raises(slots.SpawnPermitWaitError, match="holder unreadable"):
        slots._take(tmp_path, 1, wait=2.0, clock=clock, sleep=clock.sleep)
    slots.release(held[1])


def test_a_waiter_takes_a_permit_freed_before_the_limit(tmp_path):
    held = slots.try_take(tmp_path, 1)
    assert held is not None
    clock = _FakeClock()

    def sleep_then_release(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.sleeps == 3:
            slots.release(held[1])

    taken = slots._take(tmp_path, 1, wait=30.0, clock=clock, sleep=sleep_then_release)
    assert taken[0] == 0 and clock.sleeps == 3
    slots.release(taken[1])


def test_a_clock_that_runs_backwards_still_hits_the_limit(tmp_path):
    held = slots.try_take(tmp_path, 1)
    assert held is not None
    clock = _FakeClock(step=-1.0)  # time moves backwards; the summed sleeps still bound the wait
    with pytest.raises(slots.SpawnPermitWaitError):
        slots._take(tmp_path, 1, wait=1.0, clock=clock, sleep=clock.sleep)
    assert clock.sleeps < 100
    slots.release(held[1])


def test_the_wait_limit_comes_from_the_environment_and_is_below_the_backstop():
    assert slots.configured_wait({}) == slots.DEFAULT_WAIT_SECONDS
    assert slots.configured_wait({slots.WAIT_ENV_VAR: " 12.5 "}) == 12.5
    assert slots.DEFAULT_WAIT_SECONDS < 600  # pyproject's pytest-timeout backstop


@pytest.mark.parametrize("raw", ["0", "-1", "nan", "inf", "soon"])
def test_a_bad_wait_limit_refuses_rather_than_failing_open(raw):
    with pytest.raises(slots.SpawnSlotError, match=slots.WAIT_ENV_VAR):
        slots.configured_wait({slots.WAIT_ENV_VAR: raw})


def test_an_explicit_nonpositive_wait_refuses(tmp_path):
    with pytest.raises(slots.SpawnSlotError, match="positive"):
        slots._take(tmp_path, 1, wait=0.0)


def test_a_nested_permit_in_one_thread_does_not_deadlock_on_a_single_slot(tmp_path):
    with slots.permit(1, tmp_path) as outer:
        with slots.permit(1, tmp_path) as inner:
            assert (outer, inner) == (0, -1)
        assert slots.try_take(tmp_path, 1) is None  # the outer permit is still held
    taken = slots.try_take(tmp_path, 1)
    assert taken is not None
    slots.release(taken[1])


def test_zero_slots_is_the_explicit_unbounded_arm_and_takes_no_lock(tmp_path):
    directory = tmp_path / "permits"
    with slots.permit(0, directory) as index:
        assert index == -1
    assert not directory.exists()


@pytest.mark.parametrize(
    ("raw", "expected"), [(None, slots.DEFAULT_SPAWN_SLOTS), ("", 4), (" 2 ", 2), ("0", 0)]
)
def test_the_slot_count_comes_from_the_environment(raw, expected):
    env = {} if raw is None else {slots.ENV_VAR: raw}
    assert slots.configured_slots(env) == expected


@pytest.mark.parametrize("raw", ["-1", "1.5", "four", "+2"])
def test_a_bad_slot_count_refuses_rather_than_running_unbounded(raw):
    with pytest.raises(slots.SpawnSlotError, match=slots.ENV_VAR):
        slots.configured_slots({slots.ENV_VAR: raw})


def test_a_negative_explicit_slot_count_refuses(tmp_path):
    with pytest.raises(slots.SpawnSlotError, match="non-negative"):
        with slots.permit(-1, tmp_path):
            pass


def test_an_unusable_permit_directory_refuses_rather_than_running_unbounded(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    with pytest.raises(slots.SpawnSlotError, match="cannot open spawn permit"):
        with slots.permit(2, blocker / "permits"):
            pytest.fail("the body ran without a permit")


def test_the_permit_directory_stays_in_the_runs_tmpdir_when_a_test_repoints_it(
    tmp_path, monkeypatch
):
    before = slots.slot_dir()
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    assert slots.slot_dir() == before
    assert before.name == slots.SLOT_DIR_NAME


def test_the_runner_spawns_only_while_it_holds_a_permit(tmp_path, monkeypatch):
    monkeypatch.setenv(*isolation.FENCE_MARKER)
    monkeypatch.setenv(slots.ENV_VAR, "1")
    monkeypatch.setattr(slots, "slot_dir", lambda: tmp_path)
    seen: list[object] = []

    def fake_run(argv, **kwargs):
        seen.append(slots.try_take(tmp_path, 1))  # None: the runner's permit is held
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "out", "")

    monkeypatch.setattr(oc.subprocess, "run", fake_run)
    result = oc.subprocess_runner(["bh"], timeout=7.5)(["config", "path"])
    assert result == oc.CommandResult(0, "out", "")
    assert seen == [None, 7.5]  # held during the spawn; the hang guard passed through unchanged
    taken = slots.try_take(tmp_path, 1)
    assert taken is not None  # released after it
    slots.release(taken[1])


def test_the_runner_refuses_to_spawn_when_its_permit_cannot_be_taken(tmp_path, monkeypatch):
    monkeypatch.setenv(*isolation.FENCE_MARKER)
    monkeypatch.setenv(slots.ENV_VAR, "bogus")
    spawned: list[object] = []
    monkeypatch.setattr(oc.subprocess, "run", lambda *a, **k: spawned.append(a))
    with pytest.raises(slots.SpawnSlotError):
        oc.subprocess_runner(["bh"])(["config", "path"])
    assert spawned == []


def test_a_child_that_never_exits_still_fails_at_the_hang_guard(tmp_path, monkeypatch):
    """The planted hang: a permit is no timeout, retry or rerun, so the guard still fires."""
    monkeypatch.setenv(*isolation.FENCE_MARKER)
    monkeypatch.setenv(slots.ENV_VAR, "1")
    monkeypatch.setattr(slots, "slot_dir", lambda: tmp_path)
    never_exits = [sys.executable, "-c", "import signal; signal.pause()"]
    with pytest.raises(subprocess.TimeoutExpired) as caught:
        oc.subprocess_runner(never_exits, timeout=0.5)([])
    assert caught.value.timeout == 0.5  # the runner's own guard fired, not something else
    taken = slots.try_take(tmp_path, 1)
    assert taken is not None  # the hung spawn's permit is released with it
    slots.release(taken[1])


# --- static guard: every spawn site in the oracle family is classified ---------------------------

#: Every process spawn in the oracle family, by ``(file, enclosing function)``, and why it may run
#: outside the permit. Only ``subprocess_runner`` spawns a real ``bh``, and it holds a permit. A new
#: spawn site fails the test below until it is listed here: route a real-``bh`` spawn through
#: ``subprocess_runner`` instead of listing it.
SPAWN_SITES = {
    ("tests/harness/oracle_cases.py", "subprocess_runner.run"): "real bh, under a spawn permit",
    ("tests/harness/oracle_corpus.py", "tool_versions"): "bd/git --version",
    ("tests/harness/oracle_corpus.py", "_run"): "git/bd while building a template or worktree",
    ("tests/harness/oracle_corpus.py", "_bd_reader.read"): "bd --json for an effects dump",
    ("tests/harness/oracle_anticheat.py", "_git"): "git history for the anti-cheat baseline",
    ("tests/harness/oracle_effects.py", "_git"): "git for an effects dump",
    ("tests/harness/oracle_effects.py", "world_config_layers"): "python -c, no bh CLI",
    ("tests/test_oracle_anticheat.py", "git"): "git for a fixture repository",
    ("tests/test_oracle_effects.py", "_git"): "git for a fixture repository",
    (
        "tests/test_oracle_corpus.py",
        "test_no_corpus_or_template_file_is_git_ignored",
    ): "git rev-parse / check-ignore",
    (
        "tests/test_oracle_corpus.py",
        "test_a_failing_leak_check_prints_no_value_even_with_showlocals",
    ): "a nested pytest over a planted dummy",
    (
        "tests/test_oracle_corpus.py",
        "test_unreadable_and_odd_files_in_the_scan_never_print_a_value",
    ): "a nested pytest over a planted dummy",
}

_SPAWN_CALLS = {
    "subprocess": {"run", "Popen", "call", "check_call", "check_output", "getoutput"},
    "os": {"system", "popen", "execv", "execve", "execvp", "execvpe", "spawnv", "posix_spawn"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
}


def _spawn_sites(path: Path, rel: str) -> set[tuple[str, str]]:
    tree = ast.parse(path.read_text(), filename=rel)
    imported: dict[str, str] = {}  # `from subprocess import run` -> {"run": "subprocess"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _SPAWN_CALLS:
            for alias in node.names:
                if alias.name in _SPAWN_CALLS[node.module]:
                    imported[alias.asname or alias.name] = node.module
    found: set[tuple[str, str]] = set()

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            scope = (*scope, node.name)
        if isinstance(node, ast.Call):
            func = node.func
            spawn = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.attr in _SPAWN_CALLS.get(func.value.id, ())
            ) or (isinstance(func, ast.Name) and func.id in imported)
            if spawn:
                found.add((rel, ".".join(scope) or "<module>"))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return found


@pytest.mark.reads_repo(
    paths=["tests", "tests/harness", "tests/harness/oracle_*.py", "tests/test_oracle_*.py"]
)
def test_every_spawn_site_in_the_oracle_family_is_classified():
    root = Path(__file__).resolve().parents[1]
    files = sorted(root.glob("tests/harness/oracle_*.py")) + sorted(
        root.glob("tests/test_oracle_*.py")
    )
    assert files, "the oracle family was not found"
    found: set[tuple[str, str]] = set()
    for path in files:
        found |= _spawn_sites(path, path.relative_to(root).as_posix())
    assert sorted(found - SPAWN_SITES.keys()) == [], "unclassified spawn site(s): see SPAWN_SITES"
    assert sorted(SPAWN_SITES.keys() - found) == [], "stale SPAWN_SITES entries"


def test_the_spawn_scanner_sees_aliases_nesting_and_imported_names(tmp_path):
    source = tmp_path / "planted.py"
    source.write_text(
        "import subprocess\n"
        "from subprocess import Popen as P\n"
        "import os\n\n"
        "def outer():\n"
        "    def inner():\n"
        "        return subprocess.check_output(['bh'])\n"
        "    return inner\n\n"
        "class C:\n"
        "    def m(self):\n"
        "        P(['bh'])\n\n"
        "os.system('bh')\n"
        "subprocess.CompletedProcess([], 0)\n"
    )
    assert _spawn_sites(source, "planted.py") == {
        ("planted.py", "outer.inner"),
        ("planted.py", "C.m"),
        ("planted.py", "<module>"),
    }
