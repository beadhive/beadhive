"""Filesystem run-record store internals: layout, the scoped manifest cache, legacy pointers.

Module-internal: only the work module (and the state module's typed record) is imported, and a
plain temporary directory stands in for the git-private validation root. No clocks are read.
"""

from __future__ import annotations

import json

import pytest

from beadhive.modules.work.adapters import run_store_fs
from beadhive.modules.work.adapters.run_store_fs import FilesystemRunStore


@pytest.fixture
def root(tmp_path):
    return tmp_path / "validation"


def _manifest(run_id: str, **fields) -> dict:
    return {"schema": 1, "run_id": run_id, "tree": "tree", "command_hash": "hash", **fields}


def test_a_manifest_lands_at_the_documented_path_as_one_sorted_json_line(root) -> None:
    store = FilesystemRunStore(root)
    store.write_manifest(_manifest("run-a", lifecycle="running"))

    path = root / "runs" / "run-a" / "manifest.json"
    assert run_store_fs.manifest_path(root, "run-a") == path
    assert (
        path.read_text()
        == json.dumps(_manifest("run-a", lifecycle="running"), sort_keys=True) + "\n"
    )
    assert [p.name for p in path.parent.iterdir()] == ["manifest.json"]  # no temp file left


def test_pointers_uses_and_bypasses_land_in_their_own_directories(root) -> None:
    store = FilesystemRunStore(root)
    store.mark_active("run-a")
    use = store.record_use({"schema": 1, "run_id": "run-a"})
    bypass = store.record_bypass({"bead": "bh-x"})

    assert json.loads((root / "active" / "run-a.json").read_text()) == {
        "run_id": "run-a",
        "schema": 1,
    }
    assert json.loads((root / "uses" / f"{use['use_id']}.json").read_text()) == use
    assert json.loads((root / "bypasses" / f"{bypass['bypass_id']}.json").read_text()) == bypass
    store.clear_active("run-a")
    assert not (root / "active" / "run-a.json").exists()


def test_a_manifest_naming_another_run_or_not_json_reads_as_absent(root) -> None:
    store = FilesystemRunStore(root)
    run_store_fs.atomic_json(root / "runs" / "run-a" / "manifest.json", _manifest("run-b"))
    (root / "runs" / "run-c").mkdir(parents=True)
    (root / "runs" / "run-c" / "manifest.json").write_text("{not json")

    assert store.read_run("run-a") is None
    assert store.runs() == []


def test_a_collision_is_retried_with_a_fresh_use_id(root, monkeypatch) -> None:
    ids = iter(["use-taken", "use-taken", "use-fresh"])
    monkeypatch.setattr(run_store_fs, "new_id", lambda _prefix: next(ids))
    store = FilesystemRunStore(root)
    assert store.record_use({"run_id": "run-a"})["use_id"] == "use-taken"
    assert store.record_use({"run_id": "run-b"})["use_id"] == "use-fresh"


def test_inside_a_cache_scope_unchanged_manifests_are_parsed_once(root, monkeypatch) -> None:
    store = FilesystemRunStore(root)
    for name in ("run-a", "run-b"):
        store.write_manifest(_manifest(name))
    parsed: list[str] = []
    original = run_store_fs.read_manifest

    def counted(path, expected_run_id):
        parsed.append(expected_run_id)
        return original(path, expected_run_id)

    monkeypatch.setattr(run_store_fs, "read_manifest", counted)
    with run_store_fs.manifest_cache():
        first = store.runs()
        second = store.runs()
        store.write_manifest(_manifest("run-a", verdict="red"))  # new identity: re-read
        third = store.runs()
    assert parsed == ["run-a", "run-b", "run-a"]
    assert first == second and third[0]["verdict"] == "red"
    assert run_store_fs._MANIFEST_CACHE is None


def test_a_legacy_marker_is_rekeyed_only_for_the_running_run_it_owns(root) -> None:
    store = FilesystemRunStore(root)
    owner = {"host": "h", "pid": 7, "start_token": "s"}
    store.write_manifest(_manifest("run-live", lifecycle="running", owner=owner))
    store.write_manifest(_manifest("run-done", lifecycle="completed", owner=owner))
    marker = {"host": "h", "pid": 7, "pid_start": "s"}
    run_store_fs.atomic_json(root / "active" / "verify-1.json", {**marker, "run_id": "run-live"})
    run_store_fs.atomic_json(root / "active" / "verify-2.json", {**marker, "run_id": "run-done"})
    run_store_fs.atomic_json(
        root / "active" / "verify-3.json", {**marker, "pid": 8, "run_id": "run-live"}
    )

    assert store.migrate_legacy_active() == 1
    assert sorted(p.name for p in (root / "active").iterdir()) == [
        "run-live.json",
        "verify-2.json",
        "verify-3.json",
    ]


def test_verdict_pointers_name_referenced_runs_and_a_malformed_one_fails_closed(root) -> None:
    store = FilesystemRunStore(root)
    run_store_fs.atomic_json(root / "verdicts" / "tree" / "hash.json", {"run_id": "run-a"})
    assert store.verdict_run_ids() == {"run-a"}
    run_store_fs.atomic_json(root / "verdicts" / "tree" / "other.json", {"run_id": ""})
    assert store.verdict_run_ids() is None


def test_artifacts_are_allocated_fresh_below_the_artifact_root(tmp_path) -> None:
    artifact_root = run_store_fs.artifact_runs_dir(tmp_path / ".bh")
    assert artifact_root == tmp_path / ".bh" / "validation" / "runs"

    allocated = run_store_fs.allocate_artifacts(artifact_root, "run-a")
    assert allocated == {
        "directory": str(artifact_root / "run-a"),
        "reports": str(artifact_root / "run-a" / "reports"),
        "gate_log": str(artifact_root / "run-a" / "gate.log"),
    }
    assert (artifact_root / "run-a" / "reports").is_dir()
    assert run_store_fs.allocate_artifacts(artifact_root, "run-a") is None


def test_a_store_with_no_root_directory_is_empty_and_has_no_runs(root) -> None:
    store = FilesystemRunStore(root)
    assert store.has_runs() is False
    assert store.runs() == [] and store.verdict_run_ids() == set()
    assert store.migrate_legacy_active() == 0
    assert not root.exists()  # reading never creates the store
