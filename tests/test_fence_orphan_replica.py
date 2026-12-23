"""A fenced replica's pull never merges (bh-cwyj6s): unit tests over a fake store.

The real-store proof (bd 1.4.0 in server mode, disposable stores) is
``tests/test_fence_orphan_replica_int.py``.
"""

from __future__ import annotations

import datetime as dt
import subprocess
from pathlib import Path

import pytest

from beadhive import engine, fence_orphan, host_adopt

NOW = dt.datetime(2026, 12, 20, 10, 15, 0, tzinfo=dt.UTC)
TRACKING = "origin/main"


class FakeStore:
    """Local ``main`` as a list of ``(hash, message, committer)`` above the tracking ref."""

    def __init__(self, ahead=(), *, dirty=False, head="h" * 32):
        self.ahead = [dict(commit_hash=h, message=m, committer=c) for h, m, c in ahead]
        self.dirty = dirty
        self.head = head
        self.calls: list[tuple] = []

    def query(self, sql: str) -> list[dict]:
        self.calls.append(("query", sql))
        if "dolt_log(" in sql:
            return list(self.ahead)
        if "dolt_status" in sql:
            return [{"table_name": "issues"}] if self.dirty else []
        if "hashof(" in sql:
            return [{"h": self.head}]
        raise AssertionError(sql)

    def execute(self, statements):
        self.calls.append(("execute", tuple(statements)))

    def commit(self, message: str) -> bool:
        self.calls.append(("commit", message))
        self.dirty = False
        return True

    def reset_hard(self, rev: str) -> None:
        self.calls.append(("reset", rev))
        self.ahead = []

    def mutations(self) -> list[tuple]:
        return [c for c in self.calls if c[0] != "query"]


def _ok(stdout="Pull complete.\n"):
    return subprocess.CompletedProcess(["bd", "dolt", "pull"], 0, stdout, "")


AUTO = ("a" * 32, "auto-commit before pull", "beads")
MERGE = ("b" * 32, "Merge branch 'origin/main' into main", "root")
WORK = ("c" * 32, "bd: update bh-1 status", "dev")
RECOMPUTE = ("f" * 32, "bd: recompute is_blocked after pull", "beads")


@pytest.mark.parametrize(
    "message, owned",
    [
        ("auto-commit before pull", True),
        ("Merge branch 'origin/main' into main", True),
        ("Merge branch 'backup/main' into main", True),
        # measured on bd 1.3.4: its pull is Dolt's DOLT_PULL, whose merge names the remote URL
        ("Merge branch 'main' of git+file:///tmp/cl/remote.git into main", True),
        ("Merge branch 'main' of https://example.invalid/hive into main", True),
        ("Merge branch 'frame/x' of git+file:///tmp/cl/remote.git into main", False),
        ("Merge branch 'main' of  into main", False),
        ("Merge branch 'main' of a b into main", False),
        ("bd init", True),
        # measured on bd 1.4.0: bd recomputes is_blocked after a pull (merge AND fast-forward)
        ("bd: recompute is_blocked after pull", True),
        # pinned: only the exact subjects bd writes unasked
        ("bd init --force", False),
        ("bd initialize", False),
        ("bd: recompute is_blocked (full)", False),
        ("doctor: recompute is_blocked for all issues", False),
        (fence_orphan.REPLICA_WORKING_SET_MESSAGE, True),
        ("auto-commit before pull\n\nbody", True),
        ("bd: create issue", False),
        ("Merge branch 'origin/frame/x' into main", False),
        ("bh: merge frame/f1/orphan-3-1", False),
        ("", False),
    ],
)
def test_bd_owned_recognises_only_bds_unasked_commits(message, owned):
    assert fence_orphan.bd_owned(message) is owned


def test_level_with_nothing_local_touches_nothing():
    store = FakeStore()
    assert fence_orphan.level_replica(store, clock=lambda: NOW) == fence_orphan.ReplicaLevel()
    assert store.mutations() == []


def test_level_keeps_a_bd_auto_commit_on_a_dated_branch_then_resets():
    store = FakeStore([MERGE, AUTO], head="q7gpetus37k2vhj23b2erb3e92thk49j")
    out = fence_orphan.level_replica(store, clock=lambda: NOW)
    kept = "bh/replica-kept/20261220T101500Z-q7gpetus"
    assert out.kept == kept and not out.dirty
    assert [c.message for c in out.commits] == [MERGE[1], AUTO[1]]
    assert store.mutations() == [
        ("execute", (f"CALL DOLT_BRANCH('{kept}', 'q7gpetus37k2vhj23b2erb3e92thk49j')",)),
        ("reset", TRACKING),
    ]


def test_level_commits_a_dirty_working_set_before_keeping_it():
    store = FakeStore(dirty=True)
    out = fence_orphan.level_replica(store, clock=lambda: NOW)
    assert out.dirty and out.kept.startswith(fence_orphan.REPLICA_KEPT_PREFIX)
    kinds = [c[0] for c in store.mutations()]
    assert kinds == ["commit", "execute", "reset"]
    assert store.mutations()[0] == ("commit", fence_orphan.REPLICA_WORKING_SET_MESSAGE)
    assert "the uncommitted working set" in out.describe(TRACKING)


def test_level_refuses_a_foreign_commit_naming_it_and_touches_nothing():
    store = FakeStore([AUTO, WORK], dirty=True)
    with pytest.raises(fence_orphan.ReplicaRefused) as caught:
        fence_orphan.level_replica(store, where="/hives/hl", clock=lambda: NOW)
    text = str(caught.value)
    assert "cccccccc" in text and "bd: update bh-1 status" in text and "by dev" in text
    assert "aaaaaaaa" not in text  # bd's own commit is not what is refused
    assert "Nothing was pulled, kept or reset" in text and "/hives/hl" in text
    assert [c.hash for c in caught.value.commits] == [WORK[0]]
    assert store.mutations() == []


def test_level_rejects_a_remote_name_that_is_not_plain():
    with pytest.raises(ValueError):
        fence_orphan.level_replica(FakeStore(), remote="x'; DROP TABLE issues; --")


def test_pull_levels_pulls_then_levels_again_and_reports_what_it_kept():
    store = FakeStore([AUTO], head="d" * 32)
    order: list[str] = []

    def run_pull():
        order.append("pull")
        assert store.ahead == []  # bd pulls onto a level main: a fast-forward
        # bd still committed something of its own before its merge
        store.ahead = [dict(commit_hash="e" * 32, message=AUTO[1], committer="beads")]
        return _ok()

    res = fence_orphan.replica_pull(store, run_pull, clock=lambda: NOW)
    assert res.returncode == 0 and order == ["pull"]
    assert res.stdout.startswith("Pull complete.\n")
    assert res.stdout.count("replica: kept") == 2
    assert [c for c in store.mutations() if c[0] == "reset"] == [("reset", TRACKING)] * 2


def test_pull_keeps_bds_post_pull_recompute_instead_of_refusing():
    """bd 1.4.0 commits ``bd: recompute is_blocked after pull`` even on a fast-forward over a
    remote whose derived ``is_blocked`` is stale (measured, bh-cwyj6s). The after-pull level
    keeps it and resets; it must not refuse, or the replica stops syncing."""
    store = FakeStore(head="d" * 32)

    def run_pull():
        store.ahead = [dict(zip(("commit_hash", "message", "committer"), RECOMPUTE, strict=True))]
        return _ok()

    res = fence_orphan.replica_pull(store, run_pull, clock=lambda: NOW)
    assert res.returncode == 0, res.stderr
    assert not hasattr(res, "replica_refused")
    assert "replica: kept ffffffff 'bd: recompute is_blocked after pull'" in res.stdout
    assert ("reset", TRACKING) in store.mutations()
    assert fence_orphan.kept_lines(res) == [
        line for line in res.stdout.splitlines() if line.startswith("replica: kept")
    ]


def test_a_refusal_after_the_pull_carries_the_named_commits():
    store = FakeStore()

    def run_pull():
        store.ahead = [dict(zip(("commit_hash", "message", "committer"), WORK, strict=True))]
        return _ok()

    res = fence_orphan.replica_pull(store, run_pull)
    assert res.returncode == 1
    assert [c.hash for c in res.replica_refused.commits] == [WORK[0]]
    assert "the level after it refused" in res.stderr


def test_refusal_summary_is_one_line_naming_every_commit():
    exc = fence_orphan.ReplicaRefused(
        "✗ x: long\n    text", [fence_orphan.LocalCommit(WORK[0], WORK[1], WORK[2])]
    )
    line = exc.summary()
    assert "\n" not in line
    assert "cccccccc 'bd: update bh-1 status' by dev" in line


def test_pull_refuses_before_pulling_on_a_foreign_commit():
    store = FakeStore([WORK])
    pulled = []
    res = fence_orphan.replica_pull(store, lambda: pulled.append(1) or _ok())
    assert res.returncode == 1 and pulled == []
    assert isinstance(res.replica_refused, fence_orphan.ReplicaRefused)
    assert "cccccccc" in res.stderr and store.mutations() == []


def test_pull_with_no_tracking_ref_yet_pulls_and_levels_after():
    store = FakeStore()
    real = store.query
    state = {"pulled": False}

    def query(sql):
        if "dolt_log(" in sql and not state["pulled"]:
            raise RuntimeError("branch not found: origin/main")
        return real(sql)

    store.query = query

    def run_pull():
        state["pulled"] = True
        return _ok()

    res = fence_orphan.replica_pull(store, run_pull)
    assert res.returncode == 0
    assert "could not level against origin/main before pulling" in res.stderr


def test_a_failed_pull_is_returned_as_is():
    store = FakeStore()
    failed = subprocess.CompletedProcess(["bd"], 1, "", "remote unreachable\n")
    res = fence_orphan.replica_pull(store, lambda: failed)
    assert res.returncode == 1 and res.stderr == "remote unreachable\n"


# ---- wiring ---------------------------------------------------------------------------------


def test_engine_pull_state_routes_a_fenced_replica_through_the_level(monkeypatch):
    store = FakeStore([AUTO])
    calls = []
    monkeypatch.setattr(fence_orphan, "replica_store_for", lambda *a, **k: store)
    monkeypatch.setattr(
        engine.BdEngine,
        "_state_call",
        lambda self, args, cwd, actor="", **kw: calls.append(args) or _ok(),
    )
    res = engine.BdEngine().pull_state("/hive")
    assert calls == [["dolt", "pull"]]
    assert "replica: kept" in res.stdout
    assert ("reset", TRACKING) in store.mutations()


def test_engine_pull_state_is_unchanged_for_a_writer(monkeypatch):
    """No replica store (the writer, a single-host hive): the plain pull, nothing levelled."""
    calls = []
    monkeypatch.setattr(fence_orphan, "replica_store_for", lambda *a, **k: None)
    monkeypatch.setattr(
        engine.BdEngine,
        "_state_call",
        lambda self, args, cwd, actor="", **kw: calls.append(args) or _ok("plain\n"),
    )
    res = engine.BdEngine().pull_state("/hive", remote="backup")
    assert calls == [["dolt", "pull", "--remote", "backup"]] and res.stdout == "plain\n"


def test_store_for_needs_a_store_before_it_reads_config(monkeypatch, tmp_path):
    """A directory with no bd store is never asked whether it is a replica."""
    monkeypatch.setattr(fence_orphan, "fenced_replica", lambda *a, **k: pytest.fail("read config"))
    assert fence_orphan.replica_store_for(tmp_path) is None


@pytest.mark.parametrize(
    "off, is_open, expected",
    [(None, False, False), (object(), False, True), (object(), True, False)],
)
def test_fenced_replica_is_a_non_writer_without_the_open_policy(
    monkeypatch, off, is_open, expected
):
    from beadhive import write_policy

    class Policy:
        open = is_open

    monkeypatch.setattr(write_policy, "off_primary", lambda **k: off)
    monkeypatch.setattr(write_policy, "for_dir", lambda *a, **k: Policy())
    assert fence_orphan.fenced_replica(Path("/hive"), cfg={}) is expected


def test_fenced_replica_falls_back_to_the_plain_pull_when_undecidable(monkeypatch):
    from beadhive import write_policy

    def boom(**_k):
        raise RuntimeError("fence unreadable")

    monkeypatch.setattr(write_policy, "off_primary", boom)
    assert fence_orphan.fenced_replica(Path("/hive"), cfg={}) is False


def test_level_before_adopt_raises_the_refusal_and_reports_other_failures():
    exc = fence_orphan.ReplicaRefused("named", [])
    refused = fence_orphan.replica_refused_result(exc)
    with pytest.raises(fence_orphan.ReplicaRefused):
        fence_orphan.level_before_adopt(Path("/hive"), pull_fn=lambda _p: refused)
    failed = subprocess.CompletedProcess(["bd"], 1, "", "unreachable")
    assert (
        fence_orphan.level_before_adopt(Path("/hive"), pull_fn=lambda _p: failed) == "unreachable"
    )
    assert fence_orphan.level_before_adopt(Path("/hive"), pull_fn=lambda _p: _ok()) == ""


def test_adopt_refuses_a_replica_with_a_foreign_commit_before_any_remote(monkeypatch, tmp_path):
    (tmp_path / ".git").mkdir()
    exc = fence_orphan.ReplicaRefused("✗ local main carries cccccccc 'mine'", [])

    def level(_hive_dir):
        raise exc

    monkeypatch.setattr(fence_orphan, "level_before_adopt", level)
    monkeypatch.setattr(
        "beadhive.frame_eligibility.require_eligible", lambda *a, **k: None, raising=True
    )
    monkeypatch.setattr(host_adopt.host_lease, "refuse_local_only", lambda *a, **k: None)
    monkeypatch.setattr(
        host_adopt, "_director_placement", lambda *a, **k: pytest.fail("touched HQ")
    )
    with pytest.raises(host_adopt.ReplicaNotLevel) as caught:
        host_adopt.adopt(
            prefix="hl",
            hive_remote="origin",
            hq_remote="origin",
            hive_cwd=tmp_path,
            hq_cwd=tmp_path,
            host_id="f2",
            label="f2",
        )
    assert "cccccccc" in str(caught.value) and isinstance(caught.value, host_adopt.AdoptError)


def test_an_adopt_whose_level_cannot_run_goes_on(monkeypatch, tmp_path):
    def level(_hive_dir):
        raise OSError("config unreadable")

    monkeypatch.setattr(fence_orphan, "level_before_adopt", level)
    host_adopt._level_replica("hl", tmp_path)  # logged, not raised


# ---- claim / resume refresh (work._pull_state) ----------------------------------------------


class _PullEngine:
    def __init__(self, result):
        self.result = result

    def pull_state(self, cwd, **_kw):
        return self.result


def test_claim_refresh_warning_names_the_refused_commit(monkeypatch, capsys):
    from beadhive import work

    exc = fence_orphan.ReplicaRefused(
        "✗ /hive: multi\n    line", [fence_orphan.LocalCommit(WORK[0], WORK[1], WORK[2])]
    )
    res = fence_orphan.replica_refused_result(exc)
    monkeypatch.setattr(engine, "get_engine", lambda cfg: _PullEngine(res))
    reason = work._pull_state({}, "/hive")
    err = capsys.readouterr().err
    assert "state pull refused" in err
    assert "cccccccc 'bd: update bh-1 status' by dev" in err
    assert "cccccccc" in reason


def test_claim_refresh_reports_what_a_level_kept(monkeypatch, capsys):
    from beadhive import work

    kept = "replica: kept ffffffff 'bd: recompute is_blocked after pull' by beads on bh/x"
    res = _ok(f"Pull complete.\n{kept}\n")
    monkeypatch.setattr(engine, "get_engine", lambda cfg: _PullEngine(res))
    assert work._pull_state({}, "/hive") == ""
    assert f"→ {kept}" in capsys.readouterr().err
