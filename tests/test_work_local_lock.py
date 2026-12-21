"""Open + shared non-writer merge / finish take a host-local lock, not the bd merge slot
(bh-vx6qni.5). One test per row of the bead's outcome table.

Real git in a tmp hive plus the faked ``bd`` of ``test_work``; every remote is the hive's own
scratch bare repo under ``tmp_path``. The host and writer decisions are stubbed at their seams
(``worktree.shared_integration_active`` and ``write_policy.open_write``); the lock is real
``flock(2)`` under the fixture's own ``BH_HOME``. No clocks, no sleeps, no real origin.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest
import typer

from beadhive import guard, work, work_local_lock, work_merge, worktree
from test_work import _commit, _land_two_bead_molecule, _take_to_approved, _wt_of, fakebd, hive
from test_work_shared_land import Race, _is_ancestor, _sha, _share

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]


@pytest.fixture(autouse=True)
def _minted_host_identity():
    from beadhive import host

    host.mint_if_needed()


def _as_nonwriter(monkeypatch, nonwriter=True):
    monkeypatch.setattr(work_local_lock, "off_writer", lambda cfg, entry: nonwriter)


def _slot_calls(fakebd):
    return [args for _actor, args in fakebd.calls if args[:1] == ["merge-slot"]]


def _entry(hive):
    return {"prefix": "mr", "provider": "github", "org": "o", "repo": "myrepo"}


def _published(monkeypatch):
    """Record the frame-ref publishes; each notes whether the remote already had the land."""
    seen = []

    def push(cfg, main, actor, message, entry=None, **_kw):
        if not message.startswith("submit"):  # submit publishes under every mode
            seen.append(message)

    monkeypatch.setattr(work, "_push_state", push)
    return seen


# ---- row: not open, or open + local -> bd merge slot exactly as today -------------------------


def test_not_shared_non_writer_keeps_the_bd_merge_slot(hive, fakebd, monkeypatch):
    _git_push_main(hive)
    _as_nonwriter(monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: False)
    published = _published(monkeypatch)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")

    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)

    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")
    assert not list(_lock_dir().glob("merge-lock-*"))
    assert published == []  # local mode publishes nothing at merge, as today


def test_applies_matrix_only_shared_and_non_writer(hive, monkeypatch):
    cfg, entry = SimpleNamespace(), _entry(hive)
    for shared, nonwriter, expected in [
        (False, False, False),
        (False, True, False),
        (True, False, False),
        (True, True, True),
    ]:
        monkeypatch.setattr(worktree, "shared_integration_active", lambda c, e, s=shared: s)
        _as_nonwriter(monkeypatch, nonwriter)
        assert work_local_lock.applies(cfg, entry) is expected
    # an unresolvable writer decision fails closed to the bd slot
    monkeypatch.setattr(worktree, "shared_integration_active", lambda c, e: True)
    monkeypatch.setattr(work_local_lock, "off_writer", lambda *a: (_ for _ in ()).throw(OSError()))
    assert work_local_lock.applies(cfg, entry) is False


# ---- row: open + shared, writer -> bd merge slot exactly as today -----------------------------


def test_shared_writer_merge_keeps_the_bd_merge_slot(hive, fakebd, monkeypatch):
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch, nonwriter=False)
    published = _published(monkeypatch)
    fakebd.seed("mr-11", title="t")
    _take_to_approved(hive, fakebd, "mr-11")

    work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)

    assert fakebd.did("merge-slot", "acquire") and fakebd.did("merge-slot", "release")
    assert not list(_lock_dir().glob("merge-lock-*"))
    assert published == []
    assert fakebd.beads["mr-11"]["status"] == "closed"


def test_shared_writer_finish_keeps_the_bd_merge_slot(hive, fakebd, monkeypatch):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch, nonwriter=False)
    _published(monkeypatch)
    setup_slot_calls = len(_slot_calls(fakebd))

    work.finish(epic="mr-1", hive="myrepo")

    assert len(_slot_calls(fakebd)) > setup_slot_calls  # finish itself took the bd slot
    assert not list(_lock_dir().glob("merge-lock-*"))


# ---- row: open + shared, non-writer -> local lock, no bd slot write, lands via the CAS push ---


def test_shared_non_writer_merge_takes_the_local_lock_and_lands_through_the_cas_push(
    hive, fakebd, monkeypatch
):
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    race = Race(hive, fakebd, "mr-12", times=0)
    monkeypatch.setattr(worktree, "shared_push", race)
    published = _published(monkeypatch)

    work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert _slot_calls(fakebd) == []  # no bd merge-slot write (nor read) at all
    assert [status for status, _ in race.pushes] == [worktree.SHARED_PUSHED]
    assert fakebd.beads["mr-12"]["status"] == "closed"
    assert _sha(hive.remote) == _sha(hive.main)
    assert (_lock_dir() / "merge-lock-mr.lock").exists()
    assert published == ["merge mr-12"]


def test_shared_non_writer_finish_takes_the_local_lock_and_closes_the_swarm_bead(
    hive, fakebd, monkeypatch
):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    fakebd.seed("mr-swarm", title="Swarm: mr-1", issue_type="molecule")
    fakebd.swarms = [{"id": "mr-swarm", "epic_id": "mr-1", "status": "active"}]
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    race = Race(hive, fakebd, "mr-1", times=0)
    monkeypatch.setattr(worktree, "shared_push", race)
    published = _published(monkeypatch)
    setup_slot_calls = len(_slot_calls(fakebd))  # the children's own merges, before shared mode

    work.finish(epic="mr-1", hive="myrepo")

    assert len(_slot_calls(fakebd)) == setup_slot_calls
    assert [status for status, _ in race.pushes] == [worktree.SHARED_PUSHED]
    assert fakebd.beads["mr-1"]["status"] == "closed"
    assert fakebd.beads["mr-swarm"]["status"] == "closed"
    assert _sha(hive.remote) == _sha(hive.main)
    assert published == ["finish mr-1"]


def test_both_slot_cycles_of_a_merge_take_the_local_lock(hive, fakebd, monkeypatch):
    """The slot is taken twice per merge (the pre-land base sync and the land): both are local."""
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    _published(monkeypatch)
    taken = []
    real = work_local_lock.acquire
    monkeypatch.setattr(
        work_local_lock, "acquire", lambda entry, actor: taken.append(actor) or real(entry, actor)
    )
    fakebd.seed("mr-13", title="t")
    _take_to_approved(hive, fakebd, "mr-13")

    work.merge(bead="mr-13", hive="myrepo", rm=False, molecule=False)

    assert len(taken) == 2
    assert _slot_calls(fakebd) == []


# ---- row: two merges on the same host at once -------------------------------------------------


def test_a_second_merge_on_the_same_host_refuses_on_the_lock_naming_its_holder(
    hive, fakebd, monkeypatch, capsys
):
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    _published(monkeypatch)
    fakebd.seed("mr-14", title="t")
    _take_to_approved(hive, fakebd, "mr-14")
    held = work_local_lock.acquire(_entry(hive), "dev/first")
    before = _sha(hive.remote)
    capsys.readouterr()

    try:
        with pytest.raises(typer.Exit) as exc:
            work.merge(bead="mr-14", hive="myrepo", rm=False, molecule=False)
    finally:
        held.release()

    assert exc.value.exit_code == 1
    err = capsys.readouterr().err
    assert "another merge on this host holds the host-local merge lock" in err
    assert "dev/first" in err and f"pid {os.getpid()}" in err
    assert "bd merge slot" not in err and "another merge holds it" not in err
    assert fakebd.beads["mr-14"]["status"] != "closed"
    assert _sha(hive.remote) == before  # never both inside: nothing landed
    assert _slot_calls(fakebd) == []

    # once the holder lets go the same merge goes through
    work.merge(bead="mr-14", hive="myrepo", rm=False, molecule=False)
    assert fakebd.beads["mr-14"]["status"] == "closed"


def test_the_lock_is_exclusive_within_one_process_and_reusable_after_release(hive):
    entry = _entry(hive)
    first = work_local_lock.acquire(entry, "dev/a")
    with pytest.raises(work_local_lock.LockHeld):
        work_local_lock.acquire(entry, "dev/b")
    first.release()
    first.release()  # idempotent
    work_local_lock.acquire(entry, "dev/b").release()


# ---- row: process dies holding the lock -------------------------------------------------------

_HOLDER = textwrap.dedent(
    """
    import sys
    from beadhive import work_local_lock
    work_local_lock.acquire({"prefix": "mr"}, "dev/doomed")
    print("held", flush=True)
    sys.stdin.read()
    """
)


def test_a_process_killed_holding_the_lock_leaves_no_stale_lock(hive):
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLDER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ},
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "held"
        with pytest.raises(work_local_lock.LockHeld) as held:
            work_local_lock.acquire(_entry(hive), "dev/next")
        assert "dev/doomed" in str(held.value)
        os.kill(child.pid, signal.SIGKILL)  # no cleanup runs: only the kernel releases it
        child.wait()
        work_local_lock.acquire(_entry(hive), "dev/next").release()
    finally:
        if child.poll() is None:
            os.kill(child.pid, signal.SIGKILL)
            child.wait()


# ---- row: two non-writer frames on different hosts --------------------------------------------


def test_two_non_writer_frames_on_different_hosts_each_take_their_own_lock_and_the_cas_serializes(
    hive, fakebd, monkeypatch, tmp_path, capsys
):
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    _published(monkeypatch)
    fakebd.seed("mr-15", title="t")
    _take_to_approved(hive, fakebd, "mr-15")
    # frame B's host holds ITS lock (another host's BH_HOME): frame A is unaffected by it
    other = tmp_path / "other-host-home"
    with monkeypatch.context() as m:
        m.setenv("BH_HOME", str(other))
        from beadhive import host

        host.mint_if_needed()
        theirs = work_local_lock.acquire(_entry(hive), "dev/frame-b")
        assert theirs.path.parent == other / "state"
    race = Race(hive, fakebd, "mr-15")  # frame B lands on the remote just before A's first push
    monkeypatch.setattr(worktree, "shared_push", race)
    capsys.readouterr()

    try:
        work.merge(bead="mr-15", hive="myrepo", rm=False, molecule=False)
    finally:
        theirs.release()

    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE, worktree.SHARED_PUSHED]
    assert fakebd.beads["mr-15"]["status"] == "closed"
    (b_tip,) = race.frame_b.landed
    assert _is_ancestor(hive.main, b_tip, _sha(hive.remote))  # the loser retried on top of it
    assert _slot_calls(fakebd) == []
    assert "lost the push race" in capsys.readouterr().err


# ---- row: merge-slot check is a read; swarm list is a read ------------------------------------


@pytest.mark.parametrize(
    ("args", "write"),
    [
        (["merge-slot", "check"], False),
        (["merge-slot", "check", "--json"], False),
        (["--json", "merge-slot", "check"], False),
        (["swarm", "list"], False),
        (["swarm", "list", "--json"], False),
        (["merge-slot", "create"], True),
        (["merge-slot", "acquire", "--holder", "x"], True),
        (["merge-slot", "release"], True),
        (["merge-slot"], True),
        (["swarm", "create", "bh-1"], True),
        (["swarm", "status", "bh-1"], True),
        (["swarm"], True),
    ],
)
def test_merge_slot_check_and_swarm_list_are_reads_everything_else_under_them_writes(args, write):
    assert guard.is_bd_write(args) is write


def test_the_refusal_after_a_failed_acquire_names_the_local_holder_not_a_bd_slot(
    hive, fakebd, monkeypatch, capsys
):
    _as_nonwriter(monkeypatch)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
    held = work_local_lock.acquire(_entry(hive), "dev/holder")
    capsys.readouterr()
    cfg = work.config.load()
    entry = next(e for e in cfg["managed_repos"] if e.get("prefix") == "mr")
    try:
        with pytest.raises(typer.Exit):
            with work.work_group.merge_slot(hive.main, cfg=cfg, entry=entry):
                pytest.fail("entered the slot while the local lock was held")
    finally:
        held.release()

    err = capsys.readouterr().err
    assert "dev/holder" in err and "merge-lock-mr.lock" in err
    assert "another merge holds it" not in err
    assert _slot_calls(fakebd) == []


# ---- row: merge to main or to a container publishes close + linkage after the push ------------


def test_a_non_writer_merge_publishes_only_after_the_push_landed(hive, fakebd, monkeypatch):
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    fakebd.seed("mr-16", title="t")
    _take_to_approved(hive, fakebd, "mr-16")
    order = []
    real_push = worktree.shared_push

    def push(cfg, entry, sha, expected):
        result = real_push(cfg, entry, sha, expected)
        order.append(("push", result.status, fakebd.beads["mr-16"]["status"]))
        return result

    monkeypatch.setattr(worktree, "shared_push", push)
    monkeypatch.setattr(
        work,
        "_push_state",
        lambda cfg, main, actor, message, entry=None, **_kw: order.append(
            (
                "publish",
                message,
                fakebd.beads["mr-16"]["status"],
                "git.commits" in str(fakebd.beads["mr-16"].get("metadata")),
            )
        ),
    )

    work.merge(bead="mr-16", hive="myrepo", rm=False, molecule=False)

    assert order == [
        ("push", worktree.SHARED_PUSHED, "in_progress"),
        ("publish", "merge mr-16", "closed", True),
    ]


def test_a_non_writer_merge_into_a_container_publishes_and_takes_the_local_lock(
    hive, fakebd, monkeypatch
):
    _land_two_bead_molecule(
        hive, fakebd, "mr-1"
    )  # beads merged into the container wt/bead/epic/mr-1
    _share(hive, monkeypatch)
    _as_nonwriter(monkeypatch)
    published = _published(monkeypatch)
    locks = []
    real = work_local_lock.acquire
    monkeypatch.setattr(
        work_local_lock, "acquire", lambda entry, actor: locks.append(actor) or real(entry, actor)
    )
    fakebd.seed("mr-1.3", title="t", parent="mr-1")
    work.claim(bead="mr-1.3", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.3"), "feat: mr-1.3", fname="c3.txt")
    work.submit(bead="mr-1.3", hive="myrepo")
    fakebd.approve("mr-1.3")
    setup_slot_calls = len(_slot_calls(fakebd))

    work.merge(bead="mr-1.3", hive="myrepo", rm=False, molecule=False)

    assert locks and len(_slot_calls(fakebd)) == setup_slot_calls
    assert published == ["merge mr-1.3"]
    assert fakebd.beads["mr-1.3"]["status"] == "closed"


def test_publish_is_a_noop_off_shared_and_on_the_writer(hive, monkeypatch):
    sent = _published(monkeypatch)
    api = SimpleNamespace(_push_state=work._push_state)
    for shared, nonwriter in [(False, True), (True, False), (False, False)]:
        monkeypatch.setattr(worktree, "shared_integration_active", lambda c, e, s=shared: s)
        _as_nonwriter(monkeypatch, nonwriter)
        work_merge._publish_nonwriter_merge(api, SimpleNamespace(), _entry(hive), hive.main, "mr-1")
    assert sent == []


def _lock_dir():
    from beadhive.config_consumer_ports import work_settings as config

    return config.home() / "state"


def _git_push_main(hive):
    from test_work import _git

    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
