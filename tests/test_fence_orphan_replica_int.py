"""A fenced replica's pull on real, disposable stores (bh-cwyj6s).

Two bd frames in server mode share one ``git+file://`` hive remote (``harness.writer_fencing``):
``w`` writes and pushes, ``r`` is a replica. Nothing outside the test's ``tmp_path`` is touched.

Measured first, and pinned here: bd still commits the working set before it pulls
(``auto-commit before pull``) and then merges, so a replica's ``main`` diverges from the
writer's. :func:`beadhive.fence_orphan.replica_pull` instead keeps that on a dated branch and
ends level with the remote, and refuses — touching nothing — when local ``main`` carries a
commit bd did not make on its own.

Both supported bds run here; where they differ the expectation is gated on the version the
frames' own ``bd`` reports (bh-5c9xbu), measured on bd 1.3.4 (7ef2fd05e) and 1.4.0 (98652e20e):

* The merge a diverging pull writes: ``Merge branch 'origin/main' into main`` on 1.4.0 (fetch,
  then merge the tracking ref); ``Merge branch 'main' of <remote URL> into main`` on 1.3.4,
  whose pull is Dolt's ``DOLT_PULL``. Both are bd's own; 1.3.4's used to be refused.
* ``bd dep add`` on 1.3.4 commits the dependency but leaves the derived ``is_blocked`` it sets
  in the uncommitted working set, so the pushed remote carries a stale ``is_blocked`` and a
  replica's first fast-forward pull over it commits ``bd: recompute is_blocked after pull``
  (kept like any other). 1.4.0 commits ``is_blocked`` with the dependency: nothing to recompute.
"""

from __future__ import annotations

import json
import re
import shutil

import pytest

from beadhive import engine, fence_data, fence_orphan
from harness.writer_fencing import BD_SERVER, Cluster, Frame

pytestmark = [
    pytest.mark.integration,
    pytest.mark.dolt_server,
    pytest.mark.skipif(
        shutil.which("bd") is None or shutil.which("dolt") is None, reason="bd/dolt not installed"
    ),
]


def _store(frame: Frame) -> fence_data.BdServerEngine:
    return fence_data.BdServerEngine(frame.hive, env=engine.no_auto_push_env(frame.env))


def _bd_pull(frame: Frame):
    """bd's own ``bd dolt pull`` on the frame (its result duck-types a CompletedProcess)."""
    return frame.pull


def _heads(frame: Frame) -> tuple[str, str]:
    row = frame.query("select hashof('main') m, hashof('origin/main') o")[0]
    return row["m"], row["o"]


def _kept(frame: Frame) -> list[str]:
    rows = frame.query("select name from dolt_branches")
    return sorted(r["name"] for r in rows if r["name"].startswith(fence_orphan.REPLICA_KEPT_PREFIX))


def _create(frame: Frame, title: str) -> str:
    return json.loads(frame.create_issue(title).check().stdout)["id"]


def _bd_version(frame: Frame) -> tuple[int, int, int]:
    """The version of the ``bd`` this frame runs (the first on its PATH), as it reports it."""
    out = frame.bd("version").check().stdout
    match = re.search(r"bd version (\d+)\.(\d+)\.(\d+)", out)
    assert match, out
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _pull_merge(frame: Frame) -> str:
    """The subject of the merge a diverging pull writes (measured; see the module docstring)."""
    if _bd_version(frame) >= (1, 4, 0):
        return fence_orphan.BD_MERGE_AFTER_FETCH
    return fence_orphan.BD_MERGE_FROM_URL


def _dep_add_leaves_is_blocked_uncommitted(frame: Frame) -> bool:
    """Whether ``bd dep add`` leaves the derived ``is_blocked`` uncommitted: bd 1.3.4 does,
    bd 1.4.0 does not (measured on both; see the module docstring)."""
    return _bd_version(frame) < (1, 4, 0)


def _recomputes(frame: Frame) -> list[str]:
    """Kept branches holding exactly one commit over the remote: bd's post-pull recompute."""
    return [
        kept
        for kept in _kept(frame)
        if frame.query(f"select message from dolt_log('origin/main..{kept}')")
        == [{"message": fence_orphan.BD_RECOMPUTE_AFTER_PULL}]
    ]


def test_a_replica_ends_level_keeps_bds_commits_and_refuses_its_own(tmp_path):
    with Cluster(tmp_path / "cl", [("w", BD_SERVER), ("r", BD_SERVER)]) as cluster:
        w, r = cluster["w"], cluster["r"]
        first = _create(w, "first")
        w.push().check()
        r.pull().check()

        # The bug, measured: a plain bd pull over a dirty working set auto-commits and merges.
        r.sql(f"update issues set notes = 'replica-dirty-1' where id = '{first}'").check()
        _create(w, "second")
        w.push().check()
        r.pull().check()
        ahead = [
            row["message"] for row in r.query("select message from dolt_log('origin/main..main')")
        ]
        assert fence_orphan.BD_AUTO_COMMIT in ahead
        # Two merges, on both versions: the first pull over the replica's own ``bd init``, and
        # this one over the auto-commit.
        merges = [message for message in ahead if message.startswith("Merge branch ")]
        assert len(merges) == 2, merges
        assert all(re.fullmatch(_pull_merge(r), merge) for merge in merges), merges
        assert all(fence_orphan.bd_owned(message) for message in ahead), ahead
        assert _heads(r)[0] != _heads(r)[1]  # diverged from the writer

        # Row 1: a dirty working set on top of bd's auto-commit -> level, both kept.
        r.sql(f"update issues set notes = 'replica-dirty-2' where id = '{first}'").check()
        _create(w, "third")
        w.push().check()
        pulled = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert pulled.returncode == 0, pulled.stderr
        assert "replica: kept" in pulled.stdout
        local, remote = _heads(r)
        assert local == remote, "the replica ends level with the remote"
        assert r.query("select * from dolt_status") == []
        assert w.issue_titles() <= r.issue_titles()
        assert r.query(f"select notes from issues where id = '{first}'")[0]["notes"] in ("", None)
        (kept,) = _kept(r)
        log = r.query(f"select message from dolt_log('{kept}')")
        assert fence_orphan.BD_AUTO_COMMIT in {row["message"] for row in log}
        kept_notes = r.query(f"select notes from issues as of '{kept}' where id = '{first}'")
        assert kept_notes == [{"notes": "replica-dirty-2"}]

        # A level replica's next pull is a plain fast-forward: nothing more kept.
        _create(w, "fourth")
        w.push().check()
        again = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert again.returncode == 0 and "replica: kept" not in again.stdout
        assert _heads(r)[0] == _heads(r)[1] and len(_kept(r)) == 1

        # Row 2: a commit bd did not make on its own -> refused, naming it; nothing reset.
        r.sql(f"update issues set notes = 'mine' where id = '{first}'").check()
        r.commit("replica: my own work").check()
        mine = r.query("select hashof('main') h")[0]["h"]
        _create(w, "fifth")
        w.push().check()
        refused = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert refused.returncode == 1
        assert isinstance(refused.replica_refused, fence_orphan.ReplicaRefused)
        assert mine[:8] in refused.stderr and "replica: my own work" in refused.stderr
        assert r.query("select hashof('main') h")[0]["h"] == mine, "nothing was reset"
        assert "fifth" not in r.issue_titles(), "nothing was pulled"
        assert len(_kept(r)) == 1


def test_a_replica_keeps_bds_post_pull_recompute_and_stays_level(tmp_path):
    """bd commits ``bd: recompute is_blocked after pull`` even on a fast-forward, when the
    pulled range leaves the derived ``is_blocked`` stale (here the writer closed a dependency's
    target by raw SQL). The after-pull level keeps that commit and resets; it must not refuse,
    or the replica would stop syncing (bh-cwyj6s review finding). On bd 1.3.4 the first pull
    already recomputes (its ``bd dep add`` pushed a stale ``is_blocked``), so each pull is
    counted on its own: exactly the recomputes that pull kept."""
    with Cluster(tmp_path / "cl", [("w", BD_SERVER), ("r", BD_SERVER)]) as cluster:
        w, r = cluster["w"], cluster["r"]
        target, blocked = _create(w, "target"), _create(w, "blocked")
        w.bd("dep", "add", blocked, target).check()
        w.push().check()
        first = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert first.returncode == 0, first.stderr
        assert _heads(r)[0] == _heads(r)[1]
        stale_dep_add = _dep_add_leaves_is_blocked_uncommitted(r)
        assert (repr(fence_orphan.BD_RECOMPUTE_AFTER_PULL) in first.stdout) is stale_dep_add
        before = _recomputes(r)
        assert len(before) == (1 if stale_dep_add else 0), before

        close = f"update issues set status = 'closed', closed_at = now() where id = '{target}'"
        w.sql(close).check()
        w.commit("raw: close the target without a recompute").check()
        w.push().check()
        pulled = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert pulled.returncode == 0, pulled.stderr
        assert repr(fence_orphan.BD_RECOMPUTE_AFTER_PULL) in pulled.stdout
        assert _heads(r)[0] == _heads(r)[1], "the replica ends level with the remote"
        recomputes = [kept for kept in _recomputes(r) if kept not in before]
        assert len(recomputes) == 1, recomputes

        again = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert again.returncode == 0 and fence_orphan.kept_lines(again) == []
