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

from beadhive import engine, state_push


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
        "-P",
        "-m",
        "beadhive.state_push",
        "--cwd",
        str(tmp_path / "hive"),
        "--actor",
        "disp/lead",
        "--message",
        "assign mr-1 -> dev/a",
    ]
    assert kwargs["cwd"] == str(log.parent)  # never inside a hive, whose files could shadow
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


def test_spawn_raises_oserror_when_the_log_cannot_be_created(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("BH_HOME", str(blocker))

    with pytest.raises(OSError):
        state_push.spawn(tmp_path / "hive", "a", "m", popen=lambda *a, **k: pytest.fail("ran"))


class _Engine:
    def __init__(self, commit_rc=0, commit_err=""):
        self.calls = []
        self.commit_rc, self.commit_err = commit_rc, commit_err

    def commit_state(self, cwd, actor="", message=""):
        self.calls.append(("commit", cwd, actor, message))
        return subprocess.CompletedProcess(["bd"], self.commit_rc, "", self.commit_err)

    def push_state(self, cwd, actor="", message="", **kwargs):
        self.calls.append(("push", cwd, actor, message, kwargs))
        return subprocess.CompletedProcess(["bd"], 0, "", "")


@pytest.fixture
def fake_engine(monkeypatch):
    def install(**kwargs):
        eng = _Engine(**kwargs)
        monkeypatch.setattr(engine, "get_engine", lambda cfg=None: eng)
        monkeypatch.setattr(engine, "forwarded", lambda cwd: False)
        return eng

    return install


def test_start_commits_inline_before_handing_off_the_push(fake_engine, tmp_path):
    eng = fake_engine()
    order = []

    def popen(argv, **kwargs):
        order.append(list(eng.calls))

    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("BH_HOME", str(tmp_path / "bhhome"))
        log = state_push.start({}, tmp_path / "hive", "disp/a", "assign mr-1 -> dev/b", popen=popen)

    assert log == tmp_path / "bhhome" / "logs" / "state-push.log"
    assert order == [[("commit", tmp_path / "hive", "disp/a", "assign mr-1 -> dev/b")]]


@pytest.mark.parametrize(
    ("commit_rc", "commit_err", "spawns"),
    [
        (0, "", True),
        (1, "Nothing to commit.", True),  # an empty commit is not a failure
        (1, "Error: database is locked", False),  # the inline path re-runs and refuses
    ],
)
def test_start_hands_a_failed_commit_back_to_the_inline_path(
    fake_engine, tmp_path, monkeypatch, commit_rc, commit_err, spawns
):
    monkeypatch.setenv("BH_HOME", str(tmp_path / "bhhome"))
    fake_engine(commit_rc=commit_rc, commit_err=commit_err)
    started = []

    log = state_push.start({}, tmp_path, "a", "m", popen=lambda *a, **k: started.append(1))

    assert bool(started) is spawns
    assert (log is not None) is spawns


def test_start_leaves_a_forwarded_checkout_to_the_inline_path(fake_engine, tmp_path, monkeypatch):
    eng = fake_engine()
    monkeypatch.setattr(engine, "forwarded", lambda cwd: True)

    assert (
        state_push.start({}, tmp_path, "a", "m", popen=lambda *a, **k: pytest.fail("ran")) is None
    )
    assert eng.calls == []


def test_the_child_pushes_without_committing_again(fake_engine, monkeypatch, tmp_path):
    eng = fake_engine()
    monkeypatch.setattr(state_push, "_load_config", lambda: {})

    assert state_push._push_once("/hive", "dev/a", "submit mr-1 @ x") == 0
    assert eng.calls == [("push", "/hive", "dev/a", "submit mr-1 @ x", {"commit": False})]
