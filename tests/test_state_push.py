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


# --- one flock per Dolt store around every push (bh-8jvrue) -----------------------------------

import ast  # noqa: E402
import json  # noqa: E402
import threading  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402

from beadhive import bd  # noqa: E402

_BOUND = 60.0  # a hang guard for joins and waits, never a timing assertion


def _clone(root: Path, name: str, database: str) -> Path:
    """A hive clone whose tracked metadata names ``database`` on the shared server."""
    beads = root / name / ".beads"
    beads.mkdir(parents=True)
    (beads / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": database})
    )
    return root / name


@pytest.fixture
def store_env(tmp_path, monkeypatch):
    """A scratch shared-server root (the bh home is already the suite's sandbox): no test here
    reads the host's."""
    assert os.environ.get("BH_HOME")
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared-server"))
    return tmp_path


class _FakeBd:
    """A fake ``bd`` at the process boundary that records how many pushes overlap.

    A push of a clone listed in ``hold`` stays inside bd until its event is set, so a test can
    keep one push running while another caller arrives."""

    def __init__(self, hold=None, rc=0):
        self.hold = hold or {}
        self.rc = rc
        self.guard = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.pushed: list[str] = []
        self.entered = {name: threading.Event() for name in self.hold}

    def __call__(self, cmd, **kwargs):
        if cmd[-2:] != ["dolt", "push"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        where = cmd[cmd.index("-C") + 1]
        with self.guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if where in self.hold:
                self.entered[where].set()
                assert self.hold[where].wait(_BOUND)
            with self.guard:
                self.pushed.append(where)
        finally:
            with self.guard:
                self.active -= 1
        return subprocess.CompletedProcess(cmd, self.rc, "", "" if self.rc == 0 else "Error: boom")


@pytest.fixture
def blocked_on_lock(monkeypatch):
    """Record each wait on a held ``running`` lock (deterministic: no sleeps). The real flock
    still runs; a contended non-blocking probe first marks the waiter."""
    real = fcntl.flock
    waits: list[threading.Event] = []
    seen = threading.Event()

    def flock(fd, op):
        if op == fcntl.LOCK_EX:
            try:
                real(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                seen.set()
                waits.append(seen)
                real(fd, fcntl.LOCK_EX)
            return None
        return real(fd, op)

    monkeypatch.setattr(
        state_push,
        "fcntl",
        types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB),
    )
    return seen


def _push_in_thread(eng, cwd, results, message="m"):
    def run():
        results[str(cwd)] = eng.push_state(str(cwd), message=message, commit=False)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_store_key_follows_the_store_not_the_clone(store_env):
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    other = _clone(store_env, "clone-c", "other")

    assert state_push.store_identity(a) == str(
        (store_env / "shared-server" / "dolt" / "bh").resolve()
    )
    assert state_push.store_key(a) == state_push.store_key(b)
    assert state_push.store_key(a) != state_push.store_key(other)


def test_two_pushes_of_one_store_from_different_clones_never_overlap(
    store_env, monkeypatch, blocked_on_lock, capsys
):
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    release = threading.Event()
    fake = _FakeBd(hold={str(a): release})
    monkeypatch.setattr(bd, "_run", fake)
    eng = engine.BdEngine()
    results = {}

    first = _push_in_thread(eng, a, results)
    assert fake.entered[str(a)].wait(_BOUND)
    second = _push_in_thread(eng, b, results)
    assert blocked_on_lock.wait(_BOUND)  # the second caller is waiting on the store lock
    assert fake.pushed == []  # and has not reached bd while the first push runs
    release.set()
    first.join(_BOUND)
    second.join(_BOUND)

    assert not first.is_alive() and not second.is_alive()
    assert fake.pushed == [str(a), str(b)]
    assert fake.max_active == 1
    assert results[str(a)].returncode == results[str(b)].returncode == 0
    # the caller that had to wait said so, once
    assert capsys.readouterr().err.count("waiting for this store's push lock") == 1


def test_pushes_of_different_stores_do_not_block_each_other(store_env, monkeypatch):
    a = _clone(store_env, "clone-a", "bh")
    other = _clone(store_env, "clone-o", "other")
    release = threading.Event()
    fake = _FakeBd(hold={str(a): release})
    monkeypatch.setattr(bd, "_run", fake)
    eng = engine.BdEngine()
    results = {}

    first = _push_in_thread(eng, a, results)
    assert fake.entered[str(a)].wait(_BOUND)
    second = _push_in_thread(eng, other, results)
    second.join(_BOUND)

    assert not second.is_alive()  # finished while the other store's push is still running
    assert fake.pushed == [str(other)]
    release.set()
    first.join(_BOUND)
    assert fake.pushed == [str(other), str(a)]


def test_a_push_waits_for_another_process_holding_the_store(
    store_env, monkeypatch, blocked_on_lock
):
    """The lock is a real ``flock``: a pusher in another process holds the store and a push
    from a different clone of it waits for that process."""
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    fake = _FakeBd()
    monkeypatch.setattr(bd, "_run", fake)
    holder = subprocess.Popen(  # noqa: S603 - fixed argv, our own module
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from beadhive import state_push\n"
            "with state_push.store_lock(sys.argv[1]):\n"
            "    print('held', flush=True)\n"
            "    sys.stdin.readline()\n",
            str(a),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=dict(os.environ),
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        results = {}
        pusher = _push_in_thread(engine.BdEngine(), b, results)
        assert blocked_on_lock.wait(_BOUND)
        assert fake.pushed == []
        holder.stdin.write("go\n")
        holder.stdin.flush()
        pusher.join(_BOUND)
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait(_BOUND)

    assert not pusher.is_alive()
    assert fake.pushed == [str(b)]


def test_the_child_stands_down_behind_a_queued_push_of_the_same_store(store_env, monkeypatch):
    """`pending` is keyed by the store too: a child for one clone stands down behind a queued
    push from another clone of the same store, and never reaches bd."""
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    fake = _FakeBd()
    monkeypatch.setattr(bd, "_run", fake)
    queued = _held(state_push.lock_dir() / f"{state_push.store_key(a)}.pending.lock")
    try:
        code = state_push.main(["--cwd", str(b), "--message", "assign mr-1 -> dev/a"])
    finally:
        os.close(queued)

    assert code == 0
    assert fake.pushed == []
    assert not state_push.log_path().exists()  # no push ran, so none is logged


@pytest.fixture
def never_blocks(monkeypatch):
    """Every blocking ``flock`` becomes non-blocking: a caller that would wait on a lock (its own
    included) raises ``BlockingIOError`` at once instead of hanging the test."""
    real = fcntl.flock

    def flock(fd, op):
        return real(fd, op | fcntl.LOCK_NB if op == fcntl.LOCK_EX else op)

    monkeypatch.setattr(
        state_push,
        "fcntl",
        types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB),
    )


def _clock(monkeypatch, *ticks):
    """``state_push``'s monotonic clock, returning ``ticks`` in order (no real time)."""
    values = iter(ticks)
    monkeypatch.setattr(state_push, "time", types.SimpleNamespace(monotonic=lambda: next(values)))


def test_the_child_re_enters_its_own_store_lock_and_logs_one_line(
    store_env, monkeypatch, never_blocks, capsys
):
    a = _clone(store_env, "clone-a", "bh")
    fake = _FakeBd()
    monkeypatch.setattr(bd, "_run", fake)
    _clock(monkeypatch, 100.0, 103.0)  # run_coalesced queued 3 s on `running`

    code = state_push.main(["--cwd", str(a), "--message", "submit mr-1 @ x"])

    assert code == 0
    assert fake.pushed == [str(a)]
    lines = state_push.log_path().read_text().splitlines()
    assert len(lines) == 1
    assert "✓ state pushed in" in lines[0] and "(submit mr-1 @ x)" in lines[0]
    assert "waited=3.0s" in lines[0]  # the wait run_coalesced measured, not the re-entry's 0
    assert "waiting for this store's push lock" not in capsys.readouterr().err


def test_a_re_entry_yields_the_outer_wait(tmp_path, monkeypatch, never_blocks):
    _clock(monkeypatch, 5.0, 7.5)
    with state_push.store_lock("/hive", locks=tmp_path) as outer:
        with state_push.store_lock("/hive", locks=tmp_path) as inner:
            assert outer == inner == 2.5


def test_an_uncontended_inline_push_prints_no_wait_line(store_env, monkeypatch, capsys):
    monkeypatch.setattr(bd, "_run", _FakeBd())

    engine.BdEngine().push_state(str(_clone(store_env, "clone-a", "bh")), message="m")

    assert "waiting for this store's push lock" not in capsys.readouterr().err


@pytest.mark.parametrize(("rc", "mark"), [(0, "✓ state pushed in"), (1, "⚠ state push failed")])
def test_an_inline_push_is_logged_to_the_one_push_log(store_env, monkeypatch, rc, mark):
    a = _clone(store_env, "clone-a", "bh")
    monkeypatch.setattr(bd, "_run", _FakeBd(rc=rc))

    result = engine.BdEngine().push_state(str(a), actor="disp/a", message="finish epic-1")

    assert result.returncode == rc
    [line] = state_push.log_path().read_text().splitlines()
    assert mark in line
    assert f"for {a} (finish epic-1)" in line
    assert f"store={state_push.store_key(a)}" in line


def test_a_forwarded_checkout_neither_locks_nor_logs(store_env, monkeypatch):
    monkeypatch.setattr(
        engine,
        "_forward_noop",
        lambda cwd, args: subprocess.CompletedProcess(["bd", *args], 0, "", ""),
    )
    monkeypatch.setattr(state_push, "store_lock", lambda *a, **k: pytest.fail("locked"))

    assert engine.BdEngine().push_state(str(store_env), message="m").returncode == 0
    assert not state_push.log_path().exists()


def test_a_push_that_cannot_take_the_lock_does_not_run(store_env, monkeypatch):
    blocker = store_env / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("BH_HOME", str(blocker))
    fake = _FakeBd()
    monkeypatch.setattr(bd, "_run", fake)

    result = engine.BdEngine().push_state(str(_clone(store_env, "a", "bh")), message="m")

    assert result.returncode == 1
    assert "push lock" in result.stderr
    assert fake.pushed == []


# The inline push paths of the bh-1as1m7 E1 / bh-hfjbtx.3 E6 table: each must reach bd through
# Engine.push_state, whose store lock covers it. A new push_state caller or a new raw
# `bd dolt push` argv fails here until it is classified.
_E6_PUSH_STATE_CALLERS = {
    "contributor.py",  # bh contrib publish, only where the hive already pushes by itself
    "hive_fence_cli.py",  # fence publish of a merged orphan
    "hive_sync_loop.py",  # hive.sync auto-push loop
    "hq.py",  # bh hq push / hq init
    "onboard.py",  # bh hive onboard
    "public_publish.py",  # public publish
    "report.py",  # bh report
    "state_push.py",  # the background child
    "sync_remote.py",  # bh sync / remote sync / host retire
    "work.py",  # submit, assign, finish (_durable_push), non-writer merge publish
    "work_close.py",  # bh work close
}
# Every raw push site in src/: a `["dolt", "push", ...]` argv (or `x("dolt", "push", ...)` call),
# a `_dolt("push", ...)` CLI call, or a `CALL DOLT_PUSH(` statement, keyed by file and enclosing
# function, with how the per-store lock covers it (bh-x1g80e.3). A new site fails here until it
# is classified.
_RAW_PUSH_SITES = {
    ("engine.py", "BdEngine._push_state_locked"): "runs only under push_state's store_lock",
    ("fence_data.py", "DoltCliEngine.push"): "with self._push_lock(): C5 / R4 / adopt step 2",
    ("fence_data.py", "DoltCliEngine.push_branch"): "with self._push_lock(): orphan divert",
    ("fence_data.py", "BdServerEngine.push"): "with self._push_lock(): C5 / R4 / adopt step 2 / "
    "open-policy frame publish",
    ("fence_data.py", "BdServerEngine.push_branch"): "with self._push_lock(): orphan divert",
}
#: The context managers that hold the per-store `running` lock.
_LOCK_CALLS = {"_push_lock", "store_lock", "identity_lock"}


def _src() -> Path:
    return Path(engine.__file__).parent


def _sources():
    for path in sorted(_src().rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "push" in text or "PUSH" in text:  # parse only modules that could push
            yield path, ast.parse(text, filename=str(path))


def _constant_words(nodes) -> list:
    """The string value of each node, ``None`` for anything not a string constant."""
    return [
        n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None for n in nodes
    ]


def _has_dolt_push_pair(words) -> bool:
    """Whether ``"dolt", "push"`` appear as a contiguous pair anywhere in ``words``."""
    return any(a == "dolt" and b == "push" for a, b in zip(words, words[1:], strict=False))


def _dolt_push_literal(node) -> bool:
    """A list or tuple literal carrying a contiguous ``"dolt", "push"`` pair anywhere, so
    ``["bd", "-C", hive, "dolt", "push"]`` counts as well as ``["dolt", "push", ...]``."""
    return isinstance(node, ast.List | ast.Tuple) and _has_dolt_push_pair(
        _constant_words(node.elts)
    )


def _call_name(call) -> str:
    func = call.func if isinstance(call, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _result_shape(node, parents) -> bool:
    """Whether ``node`` is the ``args`` of a ``CompletedProcess(...)`` result: it describes a
    push (a refusal or a skip), it runs none."""
    parent = parents.get(node)
    if isinstance(parent, ast.keyword) and parent.arg == "args":
        parent = parents.get(parent)
    elif not (isinstance(parent, ast.Call) and parent.args[:1] == [node]):
        return False
    return isinstance(parent, ast.Call) and _call_name(parent) == "CompletedProcess"


def _push_site(node, parents) -> bool:
    """Whether ``node`` issues a push (not one that only classifies or describes an argv)."""
    if _dolt_push_literal(node):
        parent = parents.get(node)
        if isinstance(parent, ast.Compare):  # `pos[:2] == ["dolt", "push"]` classifies
            return False
        if _result_shape(node, parents):  # `CompletedProcess(args=["bd", "dolt", "push"], ...)`
            return False
        # `_forward_noop(cwd, ["dolt", "push"])` asks whether a forwarded checkout skips it
        return not (isinstance(parent, ast.Call) and _call_name(parent) == "_forward_noop")
    if isinstance(node, ast.Call) and node.args:
        words = _constant_words(node.args)
        if _has_dolt_push_pair(words):  # `x("dolt", "push")`, `x("bd", "-C", h, "dolt", "push")`
            return _call_name(node) != "CompletedProcess"
        return _call_name(node) == "_dolt" and words[0] == "push"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "DOLT_PUSH(" in node.value.upper() and not isinstance(parents.get(node), ast.Expr)
    return False


def _enclosing(node, parents) -> tuple[str, list[ast.AST]]:
    names, chain = [], []
    while node in parents:
        node = parents[node]
        chain.append(node)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.append(node.name)
    return ".".join(reversed(names)), chain


def _under_lock(chain) -> bool:
    for node in chain:
        if isinstance(node, ast.With):
            for item in node.items:
                call = item.context_expr
                func = call.func if isinstance(call, ast.Call) else None
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in _LOCK_CALLS:
                    return True
    return False


def _tree_push_sites(tree):
    """``(enclosing function, under the lock)`` for every push site in one parsed module."""
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    for node in ast.walk(tree):
        if _push_site(node, parents):
            where, chain = _enclosing(node, parents)
            yield where, _under_lock(chain)


def _raw_push_sites():
    for path, tree in _sources():
        rel = path.relative_to(_src()).as_posix()
        for where, locked in _tree_push_sites(tree):
            yield (rel, where), locked


@pytest.mark.parametrize(
    ("source", "sites"),
    [
        # a push argv whose `dolt push` pair is not at the head still counts (bh-x1g80e.3)
        ('def f(h):\n    run(["bd", "-C", h, "dolt", "push"])\n', [("f", False)]),
        (
            'def f(h):\n    run(("bd", "--actor", "a", "dolt", "push", "--remote", "o"))\n',
            [("f", False)],
        ),
        ('def f(h, flags):\n    run(["bd", *flags, "dolt", "push"])\n', [("f", False)]),
        ('def f(h):\n    run("bd", "-C", h, "dolt", "push")\n', [("f", False)]),
        ("def f(h):\n    q.execute(\"call dolt_push('origin')\")\n", [("f", False)]),
        (
            "def f(h):\n    with state_push.store_lock(h):\n"
            '        run(["bd", "-C", h, "dolt", "push"])\n',
            [("f", True)],
        ),
        # what only describes or classifies a push is no site
        ('def f():\n    return CompletedProcess(args=["bd", "dolt", "push"], returncode=1)\n', []),
        ('def f():\n    return subprocess.CompletedProcess(["bd", "dolt", "push"], 1)\n', []),
        ('def f(pos):\n    return pos[:2] == ["dolt", "push"]\n', []),
        ('def f(cwd):\n    return _forward_noop(cwd, ["dolt", "push"])\n', []),
        ('def f(h):\n    run(["bd", "-C", h, "dolt", "pull"])\n', []),
        ('def f(h):\n    run(["bd", "comments", "add", "x", "dolt push"])\n', []),
    ],
)
def test_the_sweep_finds_a_push_wherever_its_argv_puts_dolt_push(source, sites):
    assert list(_tree_push_sites(ast.parse(source))) == sites


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_every_e6_push_caller_goes_through_the_locked_engine_push():
    callers = set()
    for path, tree in _sources():
        rel = path.relative_to(_src()).as_posix()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "push_state"
            ):
                callers.add(rel)

    assert callers == _E6_PUSH_STATE_CALLERS


@pytest.mark.reads_repo(paths=["src/beadhive/**"])
def test_every_raw_push_site_is_classified_and_held_under_the_store_lock():
    """Every raw push in src/ is a known site, and every one outside ``Engine.push_state`` sits
    lexically inside a ``with`` that holds the per-store lock (bh-x1g80e.3)."""
    sites = dict(_raw_push_sites())

    assert set(sites) == set(_RAW_PUSH_SITES), sorted(set(sites) ^ set(_RAW_PUSH_SITES))
    unlocked = [
        site
        for site, locked in sites.items()
        if not locked and site != ("engine.py", "BdEngine._push_state_locked")
    ]
    assert unlocked == []


@pytest.mark.reads_repo(paths=["src/beadhive/bd.py"])
def test_the_bd_passthrough_holds_the_store_lock_around_a_dolt_push():
    tree = ast.parse((_src() / "bd.py").read_text(encoding="utf-8"))
    [run_one] = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_run_one"]
    body = ast.unparse(run_one)

    assert "guard.is_store_publish(args)" in body
    assert "state_push.store_lock(cwd)" in body


@pytest.mark.reads_repo(paths=["src/beadhive/engine.py"])
def test_the_engine_push_holds_the_store_lock_around_the_bd_push():
    tree = ast.parse((_src() / "engine.py").read_text(encoding="utf-8"))
    [bd_engine] = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BdEngine"]
    methods = {n.name: n for n in bd_engine.body if isinstance(n, ast.FunctionDef)}
    push = ast.unparse(methods["push_state"])

    assert "state_push.store_lock(cwd)" in push
    assert "self._push_state_locked(" in push
    assert "state_push.record(" in push
    # the bd push argv is built only once the lock is held
    assert any(_dolt_push_literal(n) for n in ast.walk(methods["_push_state_locked"]))


# --- the detached child never waits on its own `running` lock (bh-hm1jnw) ---------------------
#
# v0.49.0 wedged every detached child: `python -m beadhive.state_push` runs this file as
# `__main__`, a second copy of the module, so `run_coalesced` recorded its hold in `__main__`'s
# re-entry registry while `Engine.push_state` (which imports `beadhive.state_push`) looked in the
# canonical module's, missed, opened a second descriptor of the same `running` file and blocked on
# its own flock. These run the real child and the real flock; a bounded wait is only a hang guard.

_FAKE_BD = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_BD_LOG"
exit 0
"""

#: Runs the module exactly as `python -m` does, after making the canonical module's config load
#: move the bh home to another spelling of the same directory (the symlink resolved).
_HOME_MOVES = """
import os, runpy, sys
from beadhive import state_push
real = state_push._load_config
def load():
    os.environ["BH_HOME"] = os.path.realpath(os.environ["BH_HOME"])
    return real()
state_push._load_config = load
runpy.run_module("beadhive.state_push", run_name="__main__", alter_sys=True)
"""


@pytest.fixture
def child_world(tmp_path):
    """A bh home reached through a symlink, a scratch shared-server root, one hive clone and a
    fake ``bd`` first on PATH: nothing here reads or writes the host's."""
    real_home = tmp_path / "real-home"
    real_home.mkdir()
    (real_home / "config.yaml").write_text("{}\n")
    home = tmp_path / "home"
    home.symlink_to(real_home, target_is_directory=True)
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "bd").write_text(_FAKE_BD)
    (fakebin / "bd").chmod(0o755)
    env = dict(os.environ)
    env.pop("BH_CONFIG", None)
    env.pop("WS_CONFIG", None)
    env.update(
        BH_HOME=str(home),
        BEADS_SHARED_SERVER_DIR=str(tmp_path / "shared-server"),
        PATH=f"{fakebin}{os.pathsep}{env.get('PATH', '')}",
        FAKE_BD_LOG=str(tmp_path / "bd.log"),
    )
    return types.SimpleNamespace(
        hive=_clone(tmp_path, "clone-a", "bh"),
        home=home,
        real_home=real_home,
        env=env,
        bd_log=tmp_path / "bd.log",
    )


def _run_child(argv, env, cwd):
    child = subprocess.Popen(  # noqa: S603 - fixed argv, our own module
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        out, _ = child.communicate(timeout=_BOUND)
    except subprocess.TimeoutExpired:
        child.kill()  # our own child, by its handle
        out, _ = child.communicate()
        pytest.fail(f"the state_push child never finished (waiting on itself?):\n{out}")
    return child.returncode, out


@pytest.mark.parametrize("launch", ["module", "home-moves-after-config-load"])
def test_a_real_child_pushes_once_without_waiting_on_itself(child_world, launch):
    argv = state_push.worker_argv(child_world.hive, "dev/a", "submit mr-1 @ x")
    if launch != "module":
        argv = [sys.executable, "-P", "-c", _HOME_MOVES, *argv[4:]]

    code, out = _run_child(argv, child_world.env, child_world.real_home)

    assert code == 0, out
    assert "waiting for this store's push lock" not in out  # it never queued behind itself
    pushes = [line for line in child_world.bd_log.read_text().splitlines() if "dolt push" in line]
    assert len(pushes) == 1, pushes  # exactly one push
    assert pushes[0].startswith(f"-C {child_world.hive} ")
    [line] = (child_world.real_home / "logs" / "state-push.log").read_text().splitlines()
    assert "✓ state pushed in" in line and "(submit mr-1 @ x)" in line


def test_run_coalesced_whose_push_runs_on_another_thread_does_not_block_on_itself(
    store_env, monkeypatch
):
    a = _clone(store_env, "clone-a", "bh")
    fake = _FakeBd()
    monkeypatch.setattr(bd, "_run", fake)
    results = {}

    def push():
        pusher = _push_in_thread(engine.BdEngine(), a, results)
        pusher.join(_BOUND)
        assert not pusher.is_alive(), "the push thread is waiting on run_coalesced's own hold"
        return results[str(a)].returncode

    outcome = state_push.run_coalesced(state_push.lock_dir(), state_push.store_key(a), push)

    assert outcome == "pushed"
    assert fake.pushed == [str(a)]


def test_a_re_entry_through_another_spelling_of_the_lock_dir_does_not_wait(tmp_path, never_blocks):
    real = tmp_path / "real-locks"
    real.mkdir()
    spelled = tmp_path / "locks"
    spelled.symlink_to(real, target_is_directory=True)

    with state_push.store_lock("/hive", locks=spelled):
        with state_push.store_lock("/hive", locks=real):
            pass
