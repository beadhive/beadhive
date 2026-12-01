"""`work.state_push`: where assign/submit run their bead-state push (bh-ez4hp4).

Deterministic behaviour only: which mode a config selects, how the detached child is started,
and how concurrent children coalesce through their two flock files. No wall-time assertions.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import sys

import pytest

from beadhive import state_push


@pytest.mark.parametrize(
    ("cfg", "entry", "expected"),
    [
        ({}, None, "sync"),
        ({"work": {"state_push": "background"}}, None, "background"),
        ({"work": {"state_push": "background"}}, {"work": {"state_push": "sync"}}, "sync"),
        ({}, {"work": {"state_push": "background"}}, "background"),
        ({"work": {"state_push": "Background "}}, None, "background"),
        ({"work": {"state_push": "later"}}, None, "sync"),
    ],
)
def test_mode_reads_per_hive_then_global_and_falls_back_to_sync(cfg, entry, expected):
    assert state_push.mode(cfg, entry) == expected


def test_spawn_starts_a_detached_worker_that_logs_to_the_bh_home(tmp_path, monkeypatch):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    calls = []

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))

    log = state_push.spawn(tmp_path / "hive", "disp/lead", "assign mr-1 -> dev/a", popen=popen)

    assert log == tmp_path / "bhhome" / "logs" / "state-push.log"
    assert log.parent.is_dir()
    [(argv, kwargs)] = calls
    assert argv == [
        sys.executable,
        "-m",
        "beadhive.state_push",
        "--cwd",
        str(tmp_path / "hive"),
        "--actor",
        "disp/lead",
        "--message",
        "assign mr-1 -> dev/a",
    ]
    assert kwargs["start_new_session"] is True
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["stderr"] is subprocess.STDOUT
    assert kwargs["stdout"].name == str(log)


def test_store_key_is_stable_per_store(tmp_path):
    assert state_push.store_key(tmp_path / "a") == state_push.store_key(tmp_path / "a" / ".")
    assert state_push.store_key(tmp_path / "a") != state_push.store_key(tmp_path / "b")


def _held(path):
    """Take an exclusive flock on ``path`` from a separate descriptor, as another child would."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def _is_free(path) -> bool:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    else:
        return True
    finally:
        os.close(fd)


def test_run_coalesced_pushes_when_nothing_is_queued(tmp_path):
    pushes = []

    outcome = state_push.run_coalesced(tmp_path, "k", lambda: pushes.append(1) or 0)

    assert outcome == "pushed"
    assert pushes == [1]
    assert _is_free(tmp_path / "k.pending.lock")
    assert _is_free(tmp_path / "k.running.lock")


def test_run_coalesced_stands_down_behind_an_already_queued_push(tmp_path):
    queued = _held(tmp_path / "k.pending.lock")
    pushes = []
    try:
        outcome = state_push.run_coalesced(tmp_path, "k", lambda: pushes.append(1) or 0)
    finally:
        os.close(queued)

    assert outcome == "coalesced"
    assert pushes == []


def test_run_coalesced_frees_the_queue_slot_before_it_pushes(tmp_path):
    """While the push runs, `running` is held and `pending` is free: a writer arriving now
    queues a fresh push instead of trusting a commit that has already been taken."""
    seen = {}

    def push():
        seen["pending_free"] = _is_free(tmp_path / "k.pending.lock")
        seen["running_free"] = _is_free(tmp_path / "k.running.lock")
        return 0

    assert state_push.run_coalesced(tmp_path, "k", push) == "pushed"
    assert seen == {"pending_free": True, "running_free": False}


def test_run_coalesced_reports_a_failed_push(tmp_path):
    assert state_push.run_coalesced(tmp_path, "k", lambda: 1) == "failed"
    assert _is_free(tmp_path / "k.pending.lock")


def test_run_coalesced_keys_locks_per_store(tmp_path):
    queued = _held(tmp_path / "other.pending.lock")
    try:
        outcome = state_push.run_coalesced(tmp_path, "k", lambda: 0)
    finally:
        os.close(queued)
    assert outcome == "pushed"


@pytest.mark.parametrize(("rc", "exit_code"), [(0, 0), (3, 1)])
def test_worker_main_pushes_and_maps_the_outcome(tmp_path, monkeypatch, rc, exit_code):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    pushed = []

    def push_once(main, actor, message):
        pushed.append((main, actor, message))
        return rc

    monkeypatch.setattr(state_push, "_push_once", push_once)

    code = state_push.main(["--cwd", "/hive", "--actor", "dev/a", "--message", "submit mr-1 @ x"])

    assert code == exit_code
    assert pushed == [("/hive", "dev/a", "submit mr-1 @ x")]


def test_worker_main_exits_clean_when_coalesced(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    monkeypatch.setattr(state_push, "_push_once", lambda *a: pytest.fail("must not push"))
    locks = state_push.lock_dir()
    queued = _held(locks / f"{state_push.store_key('/hive')}.pending.lock")
    try:
        code = state_push.main(["--cwd", "/hive", "--message", "assign mr-1 -> dev/a"])
    finally:
        os.close(queued)

    assert code == 0
    assert "coalesced" in capsys.readouterr().out
