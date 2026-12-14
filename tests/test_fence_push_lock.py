"""The per-store push lock covers bh's pushes outside ``Engine.push_state`` (bh-x1g80e.3).

The fence_data engines push on their own (cut-over C5, rollback R4, writer adopt step 2, the
orphan divert, the open-policy frame publish), and so does the operator passthrough
``bh bd dolt push``. Each must hold the same per-store lock ``Engine.push_state`` holds
(``state_push``, bh-8jvrue), keyed by the store and not the clone, and re-enter it when it runs
inside a held push. Fakes at the process boundary record overlap; temp dirs only, no Dolt, no
bd, no remote. No wall-time assertions: waits are observed through the lock itself.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import threading
import types
from pathlib import Path

import pytest

from beadhive import bd, engine, fence_data, guard, state_push
from beadhive.writer_adopt import DataUnreachable

_BOUND = 60.0  # a hang guard for joins and waits, never a timing assertion


def _clone(root: Path, name: str, database: str) -> Path:
    """A server-mode hive clone whose tracked metadata names ``database`` on the server."""
    beads = root / name / ".beads"
    beads.mkdir(parents=True)
    (beads / "metadata.json").write_text(
        json.dumps({"dolt_mode": "server", "dolt_server_database": database})
    )
    return root / name


def _embedded(root: Path, name: str) -> Path:
    """An embedded-mode hive whose one database directory exists (no real Dolt data)."""
    beads = root / name / ".beads"
    (beads / "embeddeddolt" / "beads" / ".dolt").mkdir(parents=True)
    (beads / "metadata.json").write_text(
        json.dumps({"dolt_mode": "embedded", "dolt_database": "beads"})
    )
    return root / name


@pytest.fixture
def store_env(tmp_path, monkeypatch):
    """A scratch shared-server root (the bh home is already the suite's sandbox) and the
    fence engine's ``bd sql`` path (the held DB-API session stays off)."""
    assert os.environ.get("BH_HOME")
    monkeypatch.setenv("BEADS_SHARED_SERVER_DIR", str(tmp_path / "shared-server"))
    monkeypatch.delenv(fence_data.HELD_SESSION_ENV, raising=False)
    return tmp_path


class _Pushes:
    """Records every push that reaches a fake process boundary and how many overlap.

    A push from a place listed in ``hold`` stays inside the fake until its event is set, so a
    test can keep one push running while another caller arrives."""

    def __init__(self, hold=None):
        self.hold = hold or {}
        self.guard = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.pushed: list[str] = []
        self.entered = {name: threading.Event() for name in self.hold}

    def push(self, where: str, cmd):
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
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _is_push(cmd) -> bool:
    words = [str(a) for a in cmd]
    return "push" in words[:5] or any("DOLT_PUSH(" in w for w in words)


def _fence_run(pushes: _Pushes):
    """A fake ``fence_data.run``: ``bd -C <hive> …`` (server engine) or ``dolt …`` run in the
    database directory (CLI engine)."""

    def run(cmd, **kwargs):
        if not _is_push(cmd):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        where = cmd[cmd.index("-C") + 1] if "-C" in cmd else str(kwargs.get("cwd"))
        return pushes.push(where, cmd)

    return run


def _bd_run(pushes: _Pushes):
    """A fake ``bd._run`` for ``Engine.push_state``'s ``bd -C <hive> dolt push``."""

    def run(cmd, **kwargs):
        if cmd[-2:] != ["dolt", "push"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return pushes.push(cmd[cmd.index("-C") + 1], cmd)

    return run


@pytest.fixture
def blocked_on_lock(monkeypatch):
    """Set once a caller finds a ``running`` lock held and starts to wait (no sleeps)."""
    real = fcntl.flock
    seen = threading.Event()

    def flock(fd, op):
        if op == fcntl.LOCK_EX:
            try:
                real(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                seen.set()
                real(fd, fcntl.LOCK_EX)
            return None
        return real(fd, op)

    monkeypatch.setattr(
        state_push,
        "fcntl",
        types.SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB),
    )
    return seen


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


def _in_thread(call):
    out: dict[str, object] = {}

    def run():
        try:
            out["result"] = call()
        except Exception as exc:  # noqa: BLE001 - surfaced to the test through `out`
            out["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


def _running_lock_is_held(cwd) -> bool:
    """Whether another descriptor holds ``cwd``'s store ``running`` lock right now."""
    path = state_push.lock_dir() / f"{state_push.store_key(cwd)}.running.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


_SERVER_PUSHES = {
    "push": lambda e: e.push(),  # C5 / R4 / writer adopt step 2 / open-policy frame publish
    "push_branch": lambda e: e.push_branch("frame/f1/orphan-2-1"),  # the orphan divert
}


# --- the server engine (the fleet's mode) ----------------------------------------------------


@pytest.mark.parametrize("method", sorted(_SERVER_PUSHES))
def test_a_fence_push_waits_for_a_state_push_of_the_same_store(
    store_env, monkeypatch, blocked_on_lock, method
):
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    release = threading.Event()
    pushes = _Pushes(hold={str(a): release})
    monkeypatch.setattr(bd, "_run", _bd_run(pushes))
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    state, state_out = _in_thread(
        lambda: engine.BdEngine().push_state(str(a), message="m", commit=False)
    )
    assert pushes.entered[str(a)].wait(_BOUND)
    fence, fence_out = _in_thread(lambda: _SERVER_PUSHES[method](fence_data.BdServerEngine(b)))
    assert blocked_on_lock.wait(_BOUND)  # the fence push is waiting on the store lock
    assert pushes.pushed == []  # and has not reached bd while the state push runs
    release.set()
    state.join(_BOUND)
    fence.join(_BOUND)

    assert not state.is_alive() and not fence.is_alive()
    assert "error" not in fence_out and "error" not in state_out
    assert pushes.pushed == [str(a), str(b)]
    assert pushes.max_active == 1


def test_a_state_push_waits_for_a_fence_push_of_the_same_store(
    store_env, monkeypatch, blocked_on_lock
):
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    release = threading.Event()
    pushes = _Pushes(hold={str(a): release})
    monkeypatch.setattr(bd, "_run", _bd_run(pushes))
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    fence, fence_out = _in_thread(fence_data.BdServerEngine(a).push)
    assert pushes.entered[str(a)].wait(_BOUND)
    state, state_out = _in_thread(
        lambda: engine.BdEngine().push_state(str(b), message="m", commit=False)
    )
    assert blocked_on_lock.wait(_BOUND)
    assert pushes.pushed == []
    release.set()
    fence.join(_BOUND)
    state.join(_BOUND)

    assert fence_out == {"result": True}
    assert state_out["result"].returncode == 0
    assert pushes.pushed == [str(a), str(b)]
    assert pushes.max_active == 1


def test_two_fence_pushes_of_one_store_never_overlap(store_env, monkeypatch, blocked_on_lock):
    """A push to another ref of the same store still takes the store lock: the remote manifest
    is per database, not per branch."""
    a = _clone(store_env, "clone-a", "bh")
    b = _clone(store_env, "worktree-b", "bh")
    release = threading.Event()
    pushes = _Pushes(hold={str(a): release})
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    first, _ = _in_thread(fence_data.BdServerEngine(a).push)
    assert pushes.entered[str(a)].wait(_BOUND)
    framed = fence_data.BdServerEngine(b, remote="frame-f1")  # the open-policy frame remote
    second, _ = _in_thread(framed.push)
    assert blocked_on_lock.wait(_BOUND)
    release.set()
    first.join(_BOUND)
    second.join(_BOUND)

    assert pushes.pushed == [str(a), str(b)]
    assert pushes.max_active == 1


def test_fence_pushes_of_different_stores_do_not_block_each_other(store_env, monkeypatch):
    a = _clone(store_env, "clone-a", "bh")
    other = _clone(store_env, "clone-o", "other")
    release = threading.Event()
    pushes = _Pushes(hold={str(a): release})
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    first, _ = _in_thread(fence_data.BdServerEngine(a).push)
    assert pushes.entered[str(a)].wait(_BOUND)
    second, out = _in_thread(fence_data.BdServerEngine(other).push)
    second.join(_BOUND)

    assert not second.is_alive() and out == {"result": True}
    assert pushes.pushed == [str(other)]
    release.set()
    first.join(_BOUND)


@pytest.mark.parametrize("method", sorted(_SERVER_PUSHES))
def test_a_fence_push_inside_a_held_state_push_re_enters_the_lock(
    store_env, monkeypatch, never_blocks, method
):
    """The open-policy publish and the orphan divert push from inside ``Engine.push_state``'s
    hold, on the same thread: they re-enter the lock instead of waiting on themselves."""
    a = _clone(store_env, "clone-a", "bh")
    pushes = _Pushes()
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    with state_push.store_lock(str(a)):
        _SERVER_PUSHES[method](fence_data.BdServerEngine(a))

    assert pushes.pushed == [str(a)]


def test_a_fence_push_that_cannot_take_the_lock_does_not_run(store_env, monkeypatch):
    a = _clone(store_env, "clone-a", "bh")
    blocker = store_env / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("BH_HOME", str(blocker))
    pushes = _Pushes()
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    for push in _SERVER_PUSHES.values():
        with pytest.raises(DataUnreachable, match="push lock"):
            push(fence_data.BdServerEngine(a))

    assert pushes.pushed == []


# --- the embedded CLI engine -----------------------------------------------------------------


def test_the_cli_engine_locks_the_store_engine_push_state_locks(store_env):
    """The CLI engine knows its database directory, not the hive: its identity of the store is
    the one ``Engine.push_state`` derives from the hive."""
    hive = _embedded(store_env, "embedded")
    cli = fence_data.engine_for(hive)

    assert isinstance(cli, fence_data.DoltCliEngine)
    assert state_push.database_identity(cli.db_dir) == state_push.store_identity(hive)


@pytest.mark.parametrize("method", ["push", "push_branch"])
def test_a_cli_engine_push_waits_for_the_store_lock(
    store_env, monkeypatch, blocked_on_lock, method
):
    hive = _embedded(store_env, "embedded")
    cli = fence_data.engine_for(hive)
    pushes = _Pushes()
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))
    holding, release = threading.Event(), threading.Event()

    def hold():
        with state_push.store_lock(str(hive)):
            holding.set()
            assert release.wait(_BOUND)

    holder, _ = _in_thread(hold)
    assert holding.wait(_BOUND)
    pusher, out = _in_thread(lambda: _SERVER_PUSHES[method](cli))
    assert blocked_on_lock.wait(_BOUND)
    assert pushes.pushed == []
    release.set()
    holder.join(_BOUND)
    pusher.join(_BOUND)

    assert "error" not in out
    assert pushes.pushed == [str(cli.db_dir)]


@pytest.mark.parametrize("method", ["push", "push_branch"])
def test_a_cli_engine_push_inside_a_held_state_push_re_enters_the_lock(
    store_env, monkeypatch, never_blocks, method
):
    hive = _embedded(store_env, "embedded")
    cli = fence_data.engine_for(hive)
    pushes = _Pushes()
    monkeypatch.setattr(fence_data, "run", _fence_run(pushes))

    with state_push.store_lock(str(hive)):
        _SERVER_PUSHES[method](cli)

    assert pushes.pushed == [str(cli.db_dir)]


# --- the operator passthrough `bh bd dolt push` (and the other store-pushing bd verbs) ---------


@pytest.fixture
def passthrough(store_env, monkeypatch):
    """``bd._run_one`` with its guards cleared and ``run`` replaced by a fake that records, per
    call, whether the store's ``running`` lock was held while bd ran."""
    monkeypatch.setattr(guard, "bd_write_refusal", lambda *a, **k: "")
    monkeypatch.setattr(bd, "wisp_cleanup_refusal", lambda *a, **k: "")
    hive = _clone(store_env, "clone-a", "bh")
    seen: list[tuple[list[str], bool]] = []

    def run(args, cwd, **kwargs):
        seen.append((list(args), _running_lock_is_held(cwd)))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(bd, "run", run)
    return hive, seen


#: Every argv shape that can (True) or cannot (False) push the store. The passthrough's push
#: lock and the guard's publish refusals ask the same matcher (bh-s2vdum), so both tests below
#: run this one table.
PUBLISH_SHAPES = [
    (["dolt", "push"], True),
    (["dolt", "push", "--remote", "origin"], True),
    (["dolt", "--actor", "ops/a", "push"], True),  # a global flag's value is no verb
    (["dolt", "--remote", "origin", "push"], True),  # cobra takes push's flags first
    (["-C", ".", "dolt", "push"], True),
    # an unknown leading flag may have taken a value: classify from `dolt`, fail closed
    (["--unknownflag", "v", "dolt", "push"], True),
    (["federation", "sync"], True),  # pushes to each peer remote
    (["federation", "sync", "--peer", "town-b"], True),
    (["sync"], True),  # pull, conflict check, then push to the configured Dolt remote
    (["sync", "--remote", "origin"], True),
    (["-C", ".", "sync"], True),
    (["--unk", "v", "sync"], True),
    (["sql", "CALL DOLT_PUSH('origin', 'main')"], True),
    (["sql", "-- publish\ncall dolt_push ('origin')"], True),
    (["dolt", "pull"], False),
    (["dolt", "status"], False),
    (["dolt", "remote", "list"], False),
    (["list", "--status", "open"], False),
    (["--unknownflag", "v", "list"], False),
    (["federation", "status"], False),
    (["backup", "sync"], False),  # writes the backup destination, not the store's remote
    (["sql", "SELECT COUNT(*) FROM issues"], False),
    (["comments", "add", "bh-1", "run dolt push after CALL DOLT_PUSH()"], False),
    (["comments", "add", "bh-1", "dolt", "push"], False),
    (["dolt", "sync"], False),  # bd has no `dolt sync`
]


@pytest.mark.parametrize(("args", "locked"), PUBLISH_SHAPES)
def test_bh_bd_dolt_push_holds_the_store_lock(passthrough, args, locked):
    hive, seen = passthrough

    assert bd._run_one(args, str(hive)) == 0

    assert seen == [(args, locked)]


@pytest.mark.parametrize(("args", "publish"), PUBLISH_SHAPES)
def test_the_guard_classifies_every_publish_shape_as_the_lock_does(args, publish):
    """bh-s2vdum: ``guard.is_store_publish`` (the publish refusals and the ``publish``
    capability) is the matcher the passthrough lock uses; bd keeps no second copy."""
    assert guard.is_store_publish(args) is publish
    assert bool(guard.store_publish_form(args)) is publish
    assert not hasattr(bd, "_is_store_publish")


def test_bh_bd_dolt_push_refuses_when_the_lock_cannot_be_taken(
    passthrough, store_env, monkeypatch, capsys
):
    hive, seen = passthrough
    blocker = store_env / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("BH_HOME", str(blocker))

    assert bd._run_one(["dolt", "push"], str(hive)) == 1

    assert seen == []
    assert "push lock" in capsys.readouterr().err


# --- Engine.sync_state (`bd federation sync` from `bh hive sync`) -----------------------------


def test_engine_sync_state_holds_the_store_lock(store_env, monkeypatch):
    """``bd federation sync`` pushes the store to each peer, so the managed caller holds the
    same lock as the passthrough ``bh bd federation sync``."""
    hive = _clone(store_env, "clone-a", "bh")
    seen: list[tuple[list[str], bool]] = []

    def invoke(self, args, *, cwd=None, **kwargs):
        seen.append((list(args), _running_lock_is_held(cwd)))
        return subprocess.CompletedProcess(args, 0, '{"peers":[],"results":[]}', "")

    monkeypatch.setattr(engine.BdEngine, "invoke", invoke)

    engine.BdEngine().sync_state(str(hive))

    assert seen == [(["federation", "sync", "--json"], True)]


def test_engine_sync_state_does_not_sync_when_the_lock_cannot_be_taken(store_env, monkeypatch):
    hive = _clone(store_env, "clone-a", "bh")
    seen: list[list[str]] = []
    monkeypatch.setattr(engine.BdEngine, "invoke", lambda self, args, **kw: seen.append(list(args)))
    blocker = store_env / "not-a-dir"
    blocker.write_text("")
    monkeypatch.setenv("BH_HOME", str(blocker))

    outcome = engine.BdEngine().sync_state(str(hive))

    assert seen == []
    assert not outcome.ok
    assert "push lock" in outcome.error
