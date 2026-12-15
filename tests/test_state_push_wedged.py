"""The "wedged push lock" diagnostic (bh-hm1jnw): a store's ``running`` lock held past the push
timeout by a process with no bd/dolt child. Report only: nothing here takes, breaks or kills.

Every clock is injected (``now``); a bounded wait is only a hang guard, never an assertion.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from beadhive import doctor, hive_ready, state_push

_BOUND = 60.0  # a hang guard for waits, never a timing assertion
_TIMEOUT = 960.0


def _record(path, pid, since):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": pid, "since": since}) + "\n")
    return path


def _wedged(locks, *, now, holds=True, busy=False):
    return state_push.wedged_locks(
        locks,
        now=now,
        timeout=_TIMEOUT,
        holds=lambda path, pid: holds,
        has_push_child=lambda pid: busy,
    )


def test_a_lock_held_past_the_timeout_with_no_push_child_is_wedged(tmp_path):
    path = _record(tmp_path / "1a50590af35bb7b8.running.lock", 1998802, 1000.0)

    [found] = _wedged(tmp_path, now=1000.0 + _TIMEOUT + 1)

    assert (found.store, found.pid, found.path) == ("1a50590af35bb7b8", 1998802, path)
    assert "wedged push lock" in found.line()
    assert "pid 1998802" in found.line()


@pytest.mark.parametrize(
    ("now", "holds", "busy"),
    [
        (1000.0 + _TIMEOUT, True, False),  # not past the timeout yet
        (1000.0 + _TIMEOUT + 1, True, True),  # a bd/dolt child: the push is running
        (1000.0 + _TIMEOUT + 1, False, False),  # the recorded pid no longer holds the lock
    ],
)
def test_a_running_or_released_lock_is_not_wedged(tmp_path, now, holds, busy):
    _record(tmp_path / "k.running.lock", 4242, 1000.0)

    assert _wedged(tmp_path, now=now, holds=holds, busy=busy) == []


def test_a_lock_without_a_holder_record_is_not_reported(tmp_path):
    (tmp_path / "k.running.lock").write_text("")
    (tmp_path / "j.running.lock").write_text("not json")

    assert _wedged(tmp_path, now=10.0**12) == []


def test_a_missing_lock_dir_reports_nothing(tmp_path):
    assert _wedged(tmp_path / "absent", now=10.0**12) == []


def test_the_holder_records_itself_while_it_holds_and_clears_on_release(tmp_path):
    path = tmp_path / f"{state_push.store_key('/hive')}.running.lock"

    with state_push.store_lock("/hive", locks=tmp_path):
        record = json.loads(path.read_text())
        assert record["pid"] == os.getpid()
        with state_push.store_lock("/hive", locks=tmp_path):  # a re-entry writes nothing
            assert json.loads(path.read_text()) == record
        [found] = state_push.wedged_locks(
            tmp_path,
            now=record["since"] + _TIMEOUT + 1,
            timeout=_TIMEOUT,
            has_push_child=lambda pid: False,
        )
        assert (found.pid, found.path) == (os.getpid(), path)

    assert path.read_text() == ""
    assert state_push.wedged_locks(tmp_path, now=10.0**12, timeout=_TIMEOUT) == []


def test_a_wedged_holder_in_another_process_is_named_and_left_running(tmp_path):
    """The real lock table and process table: another process holds the store and runs no
    bd/dolt, so it is reported by pid; the diagnostic leaves it alive and holding."""
    holder = subprocess.Popen(  # noqa: S603 - fixed argv, our own module
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from pathlib import Path\n"
            "from beadhive import state_push\n"
            "with state_push.store_lock('/hive', locks=Path(sys.argv[1])):\n"
            "    print('held', flush=True)\n"
            "    sys.stdin.readline()\n",
            str(tmp_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=dict(os.environ),
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        [found] = state_push.wedged_locks(tmp_path, now=10.0**12, timeout=_TIMEOUT)

        assert found.pid == holder.pid
        assert holder.poll() is None  # still running: nothing was killed
        assert state_push._flock_holders(found.path) in (None, {holder.pid})
    finally:
        holder.stdin.write("go\n")
        holder.stdin.flush()
        holder.wait(_BOUND)
    assert holder.returncode == 0  # it finished its own hold normally


def test_a_bd_or_dolt_descendant_means_the_push_is_running(monkeypatch):
    table = [(10, 1, "python3"), (11, 10, "sh"), (12, 11, "dolt"), (20, 1, "python3")]
    monkeypatch.setattr(state_push, "_process_table", lambda: table)

    assert state_push._has_push_child(10) is True
    assert state_push._has_push_child(20) is False


def test_an_unreadable_process_table_never_reports_a_lock(monkeypatch):
    monkeypatch.setattr(state_push, "_process_table", lambda: None)

    assert state_push._has_push_child(10) is True


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, 900.0 + 60.0),
        ({"BEADS_FSCK_TIMEOUT": "30m"}, 1800.0 + 60.0),
        ({"BH_STATE_TIMEOUT_CAP": "1h"}, 3600.0 + 60.0),
        ({"BH_STATE_TIMEOUT_CAP": "1s"}, 300.0 + 60.0),
    ],
)
def test_the_push_timeout_is_the_largest_store_allowance(environ, expected):
    assert state_push.push_timeout(environ) == expected


def _one_wedged(monkeypatch, store):
    found = state_push.WedgedLock(store, 1998802, 5000.0, state_push.lock_dir() / "x")
    monkeypatch.setattr(state_push, "wedged_locks", lambda *a, **k: [found])
    return found


def test_hive_ready_reports_its_own_wedged_store_and_never_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(state_push, "store_key", lambda cwd: "a" * 16)
    monkeypatch.setattr(state_push, "wedged_locks", lambda *a, **k: [])
    assert hive_ready._push_lock_check(tmp_path).state == "na"

    _one_wedged(monkeypatch, "b" * 16)  # another store's wedge is not this hive's
    assert hive_ready._push_lock_check(tmp_path).state == "na"

    _one_wedged(monkeypatch, "a" * 16)
    check = hive_ready._push_lock_check(tmp_path)
    assert (check.required, check.state) == (False, "warn")
    assert "wedged push lock" in check.detail and "pid 1998802" in check.detail


def test_doctor_warns_with_the_hive_and_the_holder_pid(tmp_path, monkeypatch):
    entry = {"provider": "github", "org": "o", "repo": "r"}
    monkeypatch.setattr(doctor.registry, "hives", lambda cfg: [entry])
    monkeypatch.setattr(doctor.registry, "hive_dir", lambda e: tmp_path)
    monkeypatch.setattr(state_push, "store_key", lambda cwd: "a" * 16)
    monkeypatch.setattr(state_push, "wedged_locks", lambda *a, **k: [])
    assert doctor._wedged_push_lock_warnings({}) == []

    _one_wedged(monkeypatch, "a" * 16)
    [line] = doctor._wedged_push_lock_warnings({})
    assert line.startswith("github/o/r: wedged push lock: pid 1998802 ")
