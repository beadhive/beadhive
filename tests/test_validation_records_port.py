"""validation_records' lifecycle policy over a substituted run-record store (bh-987m0n).

The store port is replaced by the in-memory fake, so these tests prove the policy reaches the
store only through ``RunRecordStore`` (nothing is written under any validation root, and no git
repository exists). Raw artifacts go to a planted absolute artifact root; the clock, ids, host
and load average are planted.
"""

from __future__ import annotations

import itertools

import pytest

from beadhive import host, validation_records
from harness.run_store_fake import FakeRunStore


@pytest.fixture
def store(tmp_path, monkeypatch) -> FakeRunStore:
    fake = FakeRunStore()
    ticks = (f"2026-12-20T00:00:{n:02d}+00:00" for n in itertools.count(1))
    monkeypatch.setattr(validation_records, "run_store", lambda _hive, *, create=False: fake)
    monkeypatch.setattr(validation_records, "_now", lambda: next(ticks))
    monkeypatch.setattr(host, "host_id", lambda: "host-planted")
    monkeypatch.setenv("BH_VALIDATION_ARTIFACT_ROOT", str(tmp_path / "artifacts"))
    return fake


def _begin(hive, *, tree="tree", phase="submit") -> dict:
    run = validation_records.begin_run(
        hive,
        bead="bh-x",
        phase=phase,
        branch="wt/bead/issue/bh-x",
        worktree=None,
        sha="sha",
        tree=tree,
        command_hash="hash",
        owner_pid=1,
        load_provider=lambda: (1.0, 2.0, 3.0),
    )
    assert run is not None
    return run


def test_a_run_lifecycle_is_published_through_the_port(store, tmp_path) -> None:
    hive = tmp_path / "hive"
    run = _begin(hive)
    assert store.manifests[run["run_id"]]["lifecycle"] == "running"
    assert store.active == {run["run_id"]}
    assert validation_records.running_runs(hive, bead="bh-x") == [store.read_run(run["run_id"])]

    finished = validation_records.finish_run(
        hive, run["run_id"], exit_code=0, load_provider=lambda: (1.0, 2.0, 3.0)
    )
    assert finished is not None and finished["verdict"] == "green"
    assert store.active == set()
    assert validation_records.latest_run(hive, tree="tree", command_hash="hash") == finished
    assert validation_records.completed_run(hive, tree="tree", command_hash="hash") == finished
    assert validation_records.matching_runs(hive, tree="tree", command_hash="hash") == [finished]
    assert validation_records.green_trees(hive, command_hash="hash") == ["tree"]
    assert validation_records.command_durations(hive, ["hash"]) == {"hash": 1.0}
    assert not (hive / ".git").exists() and not (hive / ".bh").exists()


def test_attachments_and_decisions_go_through_the_port(store, tmp_path) -> None:
    hive = tmp_path / "hive"
    run_id = _begin(hive)["run_id"]
    validation_records.attach_summary(hive, run_id, {"passed": 2})
    validation_records.attach_priority(hive, run_id, {"class": "landing"})
    validation_records.attach_memory(hive, run_id, {"peak": 3})
    use = validation_records.record_use(
        hive,
        run_id=run_id,
        bead="bh-x",
        phase="submit",
        branch=None,
        worktree=None,
        sha="sha",
        tree="tree",
        command_hash="hash",
        reused=True,
    )
    bypass = validation_records.record_bypass(hive, {"bead": "bh-x"})

    manifest = store.manifests[run_id]
    assert (manifest["summary"], manifest["priority"], manifest["memory"]) == (
        {"passed": 2},
        {"class": "landing"},
        {"peak": 3},
    )
    assert store.uses[use["use_id"]]["reused"] is True
    assert store.uses[use["use_id"]]["created_at"].startswith("2026-12-20T")
    assert store.bypasses[bypass["bypass_id"]]["status"] == "BYPASSED"
    assert (
        validation_records.record_use(
            hive,
            run_id="run-unknown",
            bead=None,
            phase="submit",
            branch=None,
            worktree=None,
            sha="sha",
            tree="tree",
            command_hash="hash",
            reused=False,
        )
        is None
    )


def test_retention_prunes_uploaded_raw_sets_the_verdict_index_does_not_lease(
    store, tmp_path
) -> None:
    hive = tmp_path / "hive"
    leased = _begin(hive, tree="t1")
    loose = _begin(hive, tree="t2")
    for run in (leased, loose):
        validation_records.finish_run(hive, run["run_id"], exit_code=0)
    store.verdicts = [leased["run_id"]]

    assert validation_records.mark_artifacts_uploaded(hive, leased["run_id"]) is not None
    assert validation_records.mark_artifacts_uploaded(hive, loose["run_id"]) is not None

    assert set(store.manifests[loose["run_id"]]["artifacts"]) == {"pruned_at"}
    assert not (tmp_path / "artifacts" / loose["run_id"]).exists()
    assert "directory" in store.manifests[leased["run_id"]]["artifacts"]
    store.verdicts = [""]  # a malformed pointer fails retention closed
    assert validation_records.prune_artifacts(hive) == 0


def test_a_store_that_cannot_publish_withholds_the_record(store, tmp_path) -> None:
    hive = tmp_path / "hive"
    run_id = _begin(hive)["run_id"]
    store.locked = False
    assert validation_records.finish_run(hive, run_id, exit_code=0) is None
    assert validation_records.abandon_run(hive, run_id) is None
    assert store.manifests[run_id]["lifecycle"] == "running"


def test_legacy_markers_migrate_through_the_port(store, tmp_path) -> None:
    hive = tmp_path / "hive"
    run = _begin(hive)
    store.legacy_active["verify-1"] = {
        "host": "host-planted",
        "pid": 1,
        "pid_start": None,
        "run_id": run["run_id"],
    }
    assert validation_records.migrate_legacy_active(hive) == 1


def test_an_unresolvable_store_reads_empty_and_writes_nothing(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(validation_records, "run_store", lambda _hive, *, create=False: None)
    hive = tmp_path / "hive"
    assert validation_records.read_run(hive, "run-a") is None
    assert validation_records.latest_run(hive, tree="t", command_hash="h") is None
    assert validation_records.completed_run(hive, tree="t", command_hash="h") is None
    assert validation_records.matching_runs(hive, tree="t", command_hash="h") == []
    assert validation_records.running_runs(hive) == []
    assert validation_records.green_trees(hive, command_hash="h") == []
    assert validation_records.command_durations(hive, ["h"]) == {}
    assert validation_records.prune_artifacts(hive) == 0
    assert validation_records.migrate_legacy_active(hive) == 0
    assert validation_records.record_bypass(hive, {"bead": "bh-x"}) is None
    assert validation_records.attach_summary(hive, "run-a", {}) is None
    assert (
        validation_records.begin_run(
            hive,
            bead=None,
            phase="check",
            branch=None,
            worktree=None,
            sha="s",
            tree="t",
            command_hash="h",
        )
        is None
    )
