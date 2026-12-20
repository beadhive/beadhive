"""Port contract for ``RunRecordStore``: what every adapter must do (bh-987m0n).

Runs against the filesystem adapter (a plain temporary directory as the validation root, no git),
the SQLite index adapter wrapping it (bh-p65vt6) and the in-memory test fake, so higher-layer tests
that substitute the fake rely on behaviour the real adapters are proven to have. No clocks are
read: manifests carry planted timestamps.
"""

from __future__ import annotations

import pytest

from beadhive.modules.work.adapters.run_store_fs import FilesystemRunStore
from beadhive.modules.work.adapters.run_store_index import SqliteIndexRunStore
from beadhive.modules.work.contracts.run_store import RunQuery, RunRecordStore
from harness.run_store_fake import FakeRunStore


@pytest.fixture(params=["filesystem", "sqlite-index", "fake"])
def store(request, tmp_path) -> RunRecordStore:
    if request.param == "filesystem":
        return FilesystemRunStore(tmp_path / "validation")
    if request.param == "sqlite-index":
        root = tmp_path / "validation"
        return SqliteIndexRunStore(FilesystemRunStore(root), validation_root=root)
    return FakeRunStore()


def _manifest(run_id: str, **fields) -> dict:
    value = {
        "schema": 1,
        "run_id": run_id,
        "bead": "bh-x",
        "phase": "submit",
        "branch": "wt/bead/issue/bh-x",
        "tree": "tree",
        "command_hash": "hash",
        "lifecycle": "completed",
        "verdict": "green",
        "exit_code": 0,
        "signal": None,
        "reason": None,
        "started_at": "2026-12-20T00:00:00+00:00",
        "finished_at": "2026-12-20T00:00:01+00:00",
    }
    value.update(fields)
    return value


def test_both_implementations_satisfy_the_protocol(store) -> None:
    assert isinstance(store, RunRecordStore)


def test_a_claim_is_exclusive_and_a_released_claim_can_be_retaken(store) -> None:
    assert store.has_runs() is False
    assert store.claim_run("run-a") is True
    assert store.claim_run("run-a") is False
    store.release_run("run-a")
    assert store.claim_run("run-a") is True
    assert store.has_runs() is True


def test_a_written_manifest_reads_back_whole_and_callers_get_copies(store) -> None:
    manifest = _manifest("run-a", summary={"passed": 1})
    assert store.claim_run("run-a") is True
    store.write_manifest(manifest)

    read = store.read_run("run-a")
    assert read == manifest
    read["summary"]["passed"] = 99
    assert store.read_run("run-a")["summary"] == {"passed": 1}
    assert store.read_run("run-missing") is None


def test_rewriting_a_manifest_replaces_it_and_changes_its_identity(store) -> None:
    store.write_manifest(_manifest("run-a", lifecycle="running", verdict="none"))
    before = store.manifest_identity("run-a")
    store.write_manifest(_manifest("run-a"))

    assert store.read_run("run-a")["lifecycle"] == "completed"
    assert before is not None and store.manifest_identity("run-a") != before
    assert store.manifest_identity("run-missing") is None


def test_import_publishes_only_when_the_run_has_no_manifest(store) -> None:
    assert store.import_manifest(_manifest("run-legacy", verdict="red")) is True
    assert store.import_manifest(_manifest("run-legacy", verdict="green")) is False
    assert store.read_run("run-legacy")["verdict"] == "red"


def test_runs_filter_on_every_query_field_and_order_by_run_id(store) -> None:
    store.write_manifest(_manifest("run-c", tree="t2"))
    store.write_manifest(_manifest("run-a", phase="check", branch="other"))
    store.write_manifest(_manifest("run-b", lifecycle="running", bead="bh-y"))

    assert [run["run_id"] for run in store.runs()] == ["run-a", "run-b", "run-c"]
    assert [run["run_id"] for run in store.runs(RunQuery(tree="t2"))] == ["run-c"]
    assert [run["run_id"] for run in store.runs(RunQuery(phase="check"))] == ["run-a"]
    assert [run["run_id"] for run in store.runs(RunQuery(lifecycle="running"))] == ["run-b"]
    assert [run["run_id"] for run in store.runs(RunQuery(bead="bh-y"))] == ["run-b"]
    assert [run["run_id"] for run in store.runs(RunQuery(branch="other"))] == ["run-a"]
    assert store.runs(RunQuery(command_hash="other")) == []


def test_latest_run_is_newest_by_authority_aware_order(store) -> None:
    store.write_manifest(_manifest("run-old", finished_at="2026-12-20T00:00:01+00:00"))
    store.write_manifest(_manifest("run-new", finished_at="2026-12-20T00:00:05+00:00"))
    # Imported history with a future timestamp never outranks a canonical execution.
    store.write_manifest(
        _manifest(
            "run-zz-legacy",
            phase="legacy-ledger-import",
            finished_at="2099-01-01T00:00:00+00:00",
        )
    )

    assert store.latest_run(RunQuery(tree="tree", command_hash="hash"))["run_id"] == "run-new"
    assert store.latest_run(RunQuery(tree="absent")) is None


def test_liveness_pointers_are_set_and_cleared_idempotently(store) -> None:
    store.mark_active("run-a")
    store.clear_active("run-a")
    store.clear_active("run-a")  # already gone: not an error


def test_decisions_allocate_distinct_ids_and_keep_their_fields(store) -> None:
    first = store.record_use({"schema": 1, "run_id": "run-a", "reused": False})
    second = store.record_use({"schema": 1, "run_id": "run-a", "reused": True})
    bypass = store.record_bypass({"bead": "bh-x", "reason": "planted"})

    assert first["use_id"] != second["use_id"]
    assert first["use_id"].startswith("use-") and second["reused"] is True
    assert bypass["bypass_id"].startswith("bypass-")
    assert {k: bypass[k] for k in ("schema", "status", "bead")} == {
        "schema": 1,
        "status": "BYPASSED",
        "bead": "bh-x",
    }


def test_no_verdict_index_references_no_runs(store) -> None:
    assert store.verdict_run_ids() == set()


def test_the_transaction_is_acquired_and_released(store) -> None:
    with store.transaction() as locked:
        assert locked is True
    store.write_manifest(_manifest("run-a"))  # a writer takes it again once it is released
    assert store.read_run("run-a") is not None
