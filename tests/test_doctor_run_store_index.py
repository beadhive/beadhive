"""``bh doctor`` run-record index section (bh-yogi05): drift between index and manifests.

| Case | Expected | Tests |
|---|---|---|
| filesystem adapter | silent, nothing created | ``test_filesystem_adapter_*`` |
| no index file | silent; no index created | ``test_no_index_*`` |
| consistent store | one ok item | ``test_consistent_store_is_ok`` |
| planted drift | warning naming run, problem, rebuild command | ``test_planted_drift_*`` |
| bounded | at most ``limit`` manifests re-read, via the injected sampler | ``test_sampling_*`` |
| read only | manifests are byte-identical after the check | ``test_check_never_writes_manifests`` |

A temporary directory stands in for the git-private validation root; the sampler is injected
and no clock is read.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from beadhive import doctor, registry, validation_records
from beadhive.modules.work.adapters.run_store_fs import FilesystemRunStore, manifest_path
from beadhive.modules.work.adapters.run_store_index import SqliteIndexRunStore, stride_sample

ENTRY = {"provider": "github", "org": "o", "repo": "r"}


def _manifest(run_id: str, **fields) -> dict:
    value = {
        "schema": 1,
        "run_id": run_id,
        "bead": "bh-x",
        "phase": "submit",
        "branch": "b",
        "tree": f"tree-{run_id}",
        "command_hash": "hash",
        "lifecycle": "completed",
    }
    value.update(fields)
    return value


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A real sqlite-indexed store with five runs, wired in as the only registered hive."""
    root = tmp_path / "validation"
    fs = FilesystemRunStore(root)
    index = SqliteIndexRunStore(fs, validation_root=root)
    for n in range(5):
        index.write_manifest(_manifest(f"run-{n}"))
    hive = tmp_path / "hive"
    hive.mkdir()
    monkeypatch.setattr(registry, "hives", lambda cfg: [ENTRY])
    monkeypatch.setattr(registry, "hive_dir", lambda entry: hive)
    monkeypatch.setattr(validation_records, "_validation_root", lambda h, create=False: root)
    monkeypatch.setattr(validation_records, "run_store_adapter", lambda: "sqlite")
    return index


def test_filesystem_adapter_is_silent(store, monkeypatch):
    monkeypatch.setattr(validation_records, "run_store_adapter", lambda: "filesystem")
    assert doctor._data_run_store_index({}) == []


def test_no_index_is_silent_and_not_created(store):
    store.index_path.unlink()
    assert doctor._data_run_store_index({}) == []
    assert not store.index_path.exists()


def test_consistent_store_is_ok(store, capsys):
    (item,) = doctor._data_run_store_index({})
    assert item["ok"] and item["drift"] == []
    assert (item["indexed"], item["on_disk"], item["sampled"]) == (5, 5, 5)
    doctor._render_run_store_index([item])
    assert "matches the manifests" in capsys.readouterr().out


def test_planted_drift_unindexed_run_is_named_with_the_rebuild_command(store, tmp_path, capsys):
    FilesystemRunStore(store.root).write_manifest(_manifest("run-new"))  # an older bh's write
    (item,) = doctor._data_run_store_index({})
    assert not item["ok"]
    assert item["drift"] == [{"run_id": "run-new", "problem": "unindexed"}]
    assert "rebuild-index" in item["rebuild"] and str(tmp_path / "hive") in item["rebuild"]
    doctor._render_run_store_index([item])
    out = capsys.readouterr().out
    assert "run-new: unindexed" in out and "rebuild: " in out


def test_planted_drift_rewritten_manifest_is_stale(store):
    path = manifest_path(store.root, "run-2")
    path.write_text(json.dumps(_manifest("run-2", tree="other")))
    (item,) = doctor._data_run_store_index({})
    assert [d["run_id"] for d in item["drift"]] == ["run-2"]
    assert item["drift"][0]["problem"] == "stale"


def test_planted_drift_orphaned_row(store):
    path = manifest_path(store.root, "run-4")
    path.unlink()
    path.parent.rmdir()
    (item,) = doctor._data_run_store_index({})
    assert item["drift"] == [{"run_id": "run-4", "problem": "orphaned"}]


def test_sampling_is_bounded_and_uses_the_injected_sampler(store):
    seen = []

    def pick(ids, limit):
        seen.append((list(ids), limit))
        return ids[:1]

    (item,) = doctor._data_run_store_index({}, limit=3, pick=pick)
    assert seen == [(["run-0", "run-1", "run-2", "run-3", "run-4"], 3)]
    assert item["sampled"] == 1


def test_sampling_misses_drift_outside_the_sample(store):
    manifest_path(store.root, "run-3").write_text(json.dumps(_manifest("run-3", tree="x")))
    (item,) = doctor._data_run_store_index({}, limit=1, pick=lambda ids, n: ids[:1])
    assert item["ok"] and item["sampled"] == 1


def test_stride_sample_is_deterministic_and_even():
    ids = [f"r{n:02d}" for n in range(10)]
    assert stride_sample(ids, 5) == ["r00", "r02", "r04", "r06", "r08"]
    assert stride_sample(ids, 50) == ids
    assert stride_sample(ids, 0) == []


def test_check_never_writes_manifests(store):
    before = {p: p.read_bytes() for p in Path(store.runs_dir).rglob("*") if p.is_file()}
    FilesystemRunStore(store.root).write_manifest(_manifest("run-new"))
    before[manifest_path(store.root, "run-new")] = manifest_path(store.root, "run-new").read_bytes()
    doctor._data_run_store_index({})
    after = {p: p.read_bytes() for p in Path(store.runs_dir).rglob("*") if p.is_file()}
    assert after == before


def test_rebuild_command_clears_the_drift(store):
    FilesystemRunStore(store.root).write_manifest(_manifest("run-new"))
    assert validation_records.main(["rebuild-index", "ignored"]) == 0
    (item,) = doctor._data_run_store_index({})
    assert item["ok"] and item["indexed"] == 6


def test_rebuild_command_usage(capsys):
    assert validation_records.main(["nope"]) == 2
