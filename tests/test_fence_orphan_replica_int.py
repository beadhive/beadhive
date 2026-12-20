"""A fenced replica's pull on real, disposable stores (bh-cwyj6s).

Two bd frames in server mode share one ``git+file://`` hive remote (``harness.writer_fencing``):
``w`` writes and pushes, ``r`` is a replica. Nothing outside the test's ``tmp_path`` is touched.

Measured first, and pinned here: bd still commits the working set before it pulls
(``auto-commit before pull``) and then merges, so a replica's ``main`` diverges from the
writer's. :func:`beadhive.fence_orphan.replica_pull` instead keeps that on a dated branch and
ends level with the remote, and refuses — touching nothing — when local ``main`` carries a
commit bd did not make on its own.
"""

from __future__ import annotations

import json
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
        ahead = r.query("select message from dolt_log('origin/main..main')")
        assert fence_orphan.BD_AUTO_COMMIT in {row["message"] for row in ahead}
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
    """bd 1.4.0 commits ``bd: recompute is_blocked after pull`` even on a fast-forward, when the
    pulled range leaves the derived ``is_blocked`` stale (here the writer closed a dependency's
    target by raw SQL). The after-pull level keeps that commit and resets; it must not refuse,
    or the replica would stop syncing (bh-cwyj6s review finding)."""
    with Cluster(tmp_path / "cl", [("w", BD_SERVER), ("r", BD_SERVER)]) as cluster:
        w, r = cluster["w"], cluster["r"]
        target, blocked = _create(w, "target"), _create(w, "blocked")
        w.bd("dep", "add", blocked, target).check()
        w.push().check()
        first = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert first.returncode == 0, first.stderr
        assert _heads(r)[0] == _heads(r)[1]

        close = f"update issues set status = 'closed', closed_at = now() where id = '{target}'"
        w.sql(close).check()
        w.commit("raw: close the target without a recompute").check()
        w.push().check()
        pulled = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert pulled.returncode == 0, pulled.stderr
        assert repr(fence_orphan.BD_RECOMPUTE_AFTER_PULL) in pulled.stdout
        assert _heads(r)[0] == _heads(r)[1], "the replica ends level with the remote"
        recomputes = [
            kept
            for kept in _kept(r)
            if r.query(f"select message from dolt_log('origin/main..{kept}')")
            == [{"message": fence_orphan.BD_RECOMPUTE_AFTER_PULL}]
        ]
        assert len(recomputes) == 1

        again = fence_orphan.replica_pull(_store(r), _bd_pull(r), where=str(r.hive))
        assert again.returncode == 0 and fence_orphan.kept_lines(again) == []
