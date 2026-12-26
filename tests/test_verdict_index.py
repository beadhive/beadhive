"""Derived verdict pointers are never authority without their run manifests."""

from __future__ import annotations

import datetime as dt
import itertools
import json
import subprocess
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from beadhive import host, private_paths, validation_ledger, validation_records
from beadhive.modules.work.adapters import run_store_fs


def _entry(tmp_path, monkeypatch):
    repo = tmp_path / "ws" / "github" / "org" / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(tmp_path / "ws"))
    host.mint_if_needed()
    return {"provider": "github", "org": "org", "repo": "repo"}, repo


def _path(entry, rev="tree"):
    return validation_ledger._verdict_path(entry, rev, validation_ledger.cmd_hash("just check"))


def _copy_unrelated_manifests(repo, source, count):
    root = repo / ".git/bh/validation/runs"
    for index in range(count):
        run_id = f"run-unrelated-{index:04d}"
        manifest = {
            **source,
            "run_id": run_id,
            "tree": f"unrelated-tree-{index}",
            "command_hash": f"unrelated-command-{index}",
        }
        validation_records._atomic_json(root / run_id / "manifest.json", manifest)


def test_verdict_path_fails_closed_when_canonical_git_resolution_misses(tmp_path, monkeypatch):
    """Even a real checkout must not bypass a failed canonical metadata probe."""
    entry, repo = _entry(tmp_path, monkeypatch)
    monkeypatch.setattr(private_paths, "git_private_root", lambda _hive: None)
    monkeypatch.setattr(private_paths, "ensure_git_private_root", lambda _hive: None)

    assert validation_ledger._verdict_path(entry, "tree", "hash") is None
    assert validation_ledger._verdict_path(entry, "tree", "hash", create=True) is None
    assert not (repo / ".git" / "bh").exists()
    assert not (repo / ".bh").exists()


def test_index_rebuild_is_manifest_authoritative_and_revokes_non_green(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    validation_ledger.record(entry, "tree", "just check", 0)
    pointer = _path(entry)
    assert pointer is not None and pointer.is_file()
    assert validation_ledger.green_verdict(entry, "tree", "just check") is not None

    # A later red execution removes the old green pointer; rebuilding reaches the same meaning.
    validation_ledger.record(entry, "tree", "just check", 1)
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None
    assert validation_ledger.rebuild_verdict_index(entry) == 0
    assert not pointer.exists()

    # A corrupt or future-dated pointer cannot manufacture a pass either.
    pointer.parent.mkdir(parents=True, exist_ok=True)
    pointer.write_text("{")
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None
    pointer.write_text(json.dumps({"tree": "tree", "command_hash": "wrong", "at": time.time()}))
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None


def test_index_rebuild_restores_green_and_requires_referenced_completed_run(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    validation_ledger.record(entry, "tree", "just check", 0)
    pointer = _path(entry)
    assert pointer is not None
    pointer.unlink()
    assert validation_ledger.rebuild_verdict_index(entry) == 1
    payload = json.loads(pointer.read_text())
    assert payload["run_id"].startswith("run-") and payload["rc"] == 0
    # A pointer to no manifest is only a cache miss, never a green verdict.
    payload["run_id"] = "run-missing"
    pointer.write_text(json.dumps(payload))
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None


@pytest.mark.perf
def test_large_manifest_queries_are_subsecond_with_constant_metadata_probes(tmp_path, monkeypatch):
    """The measured 689-manifest case is bounded structurally as well as by elapsed time."""
    entry, repo = _entry(tmp_path, monkeypatch)
    command = "just check"
    validation_ledger.record(entry, "tree", command, 0)
    hit = validation_ledger.green_verdict(entry, "tree", command, cfg={"work": {}})
    assert hit is not None
    source = validation_records.read_run(repo, hit["run_id"])
    assert source is not None
    _copy_unrelated_manifests(repo, source, 688)

    original_metadata = private_paths._metadata
    probes = []

    def counted_metadata(hive):
        probes.append(repo)
        return original_metadata(hive)

    monkeypatch.setattr(private_paths, "_metadata", counted_metadata)
    started = time.perf_counter()
    assert (
        validation_records.latest_run(
            repo, tree="tree", command_hash=validation_ledger.cmd_hash(command)
        )["run_id"]
        == hit["run_id"]
    )
    assert validation_records.running_runs(repo) == []
    assert validation_ledger.green_verdict(entry, "tree", command, cfg={"work": {}}) is not None
    elapsed = time.perf_counter() - started

    # Three lookups read 2,067 manifests, but canonical Git metadata is resolved a constant
    # four times: once per directory query plus once for the derived verdict pointer.
    assert len(probes) == 4
    assert elapsed < 1.0, f"689-manifest lookup closure took {elapsed:.3f}s"


def test_index_rebuild_resolves_private_root_once_and_ignores_bad_manifests(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    validation_ledger.record(entry, "tree", "just check", 0)
    pointer = _path(entry)
    assert pointer is not None
    source = validation_records.read_run(repo, json.loads(pointer.read_text())["run_id"])
    assert source is not None
    _copy_unrelated_manifests(repo, source, 24)
    corrupt = repo / ".git/bh/validation/runs/run-corrupt/manifest.json"
    corrupt.parent.mkdir()
    corrupt.write_text("{")
    mismatch = repo / ".git/bh/validation/runs/run-mismatch/manifest.json"
    mismatch.parent.mkdir()
    mismatch.write_text(json.dumps({**source, "run_id": "not-run-mismatch"}))
    pointer.unlink()

    original_metadata = private_paths._metadata
    probes = []

    def counted_metadata(hive):
        probes.append(repo)
        return original_metadata(hive)

    monkeypatch.setattr(private_paths, "_metadata", counted_metadata)
    assert validation_ledger.rebuild_verdict_index(entry) == 25
    assert len(probes) == 1
    assert pointer.is_file()


@pytest.mark.parametrize(("later_verdict", "later_exit"), [("green", 0), ("red", 1)])
def test_index_rebuild_serializes_later_manifest_publication_at_commit_point(
    tmp_path, monkeypatch, later_verdict, later_exit
):
    """A writer arriving after rebuild's snapshot wins after its locked linearization point."""
    entry, repo = _entry(tmp_path, monkeypatch)
    command = "just check"
    key = validation_ledger.cmd_hash(command)
    validation_ledger.record(entry, "tree", command, 0)
    pointer = _path(entry)
    assert pointer is not None and pointer.is_file()
    old = validation_records.read_run(repo, json.loads(pointer.read_text())["run_id"])
    assert old is not None
    later = {
        **old,
        "run_id": f"run-zzzz-later-{later_verdict}",
        "verdict": later_verdict,
        "exit_code": later_exit,
        "reason": "command_exit",
    }
    later_path = repo / ".git/bh/validation/runs" / later["run_id"] / "manifest.json"

    snapshot_seen = threading.Event()
    writer_waiting = threading.Event()
    release_rebuild = threading.Event()
    writer_done = threading.Event()
    failures = []
    results = {}
    original_sync = validation_ledger._sync_index_from_runs
    original_transaction = run_store_fs.verdict_transaction
    paused = False

    def pause_after_snapshot(*args, **kwargs):
        nonlocal paused
        if threading.current_thread().name == "rebuild" and not paused:
            paused = True
            snapshot_seen.set()
            assert release_rebuild.wait(5), "test did not release the rebuild transaction"
        return original_sync(*args, **kwargs)

    @contextmanager
    def observe_writer_wait(root):
        if threading.current_thread().name == "later-writer":
            writer_waiting.set()
        with original_transaction(root) as locked:
            yield locked

    original_metadata = private_paths._metadata
    metadata_probes = []

    def counted_metadata(hive):
        metadata_probes.append(threading.current_thread().name)
        return original_metadata(hive)

    monkeypatch.setattr(validation_ledger, "_sync_index_from_runs", pause_after_snapshot)
    monkeypatch.setattr(run_store_fs, "verdict_transaction", observe_writer_wait)
    monkeypatch.setattr(private_paths, "_metadata", counted_metadata)

    def rebuild():
        try:
            results["rebuilt"] = validation_ledger.rebuild_verdict_index(entry)
        except BaseException as exc:  # pragma: no cover - surfaced by the assertion below
            failures.append(exc)

    def publish_later():
        try:
            run_store_fs.write_manifest_file(later_path, later)
            validation_ledger._sync_index(entry, "tree", key)
        except BaseException as exc:  # pragma: no cover - surfaced by the assertion below
            failures.append(exc)
        finally:
            writer_done.set()

    rebuild_thread = threading.Thread(target=rebuild, name="rebuild")
    writer_thread = threading.Thread(target=publish_later, name="later-writer")
    rebuild_thread.start()
    assert snapshot_seen.wait(5)
    writer_thread.start()
    assert writer_waiting.wait(5)
    # The manifest writer reached the same transaction while rebuild still owns it.  It cannot
    # publish between the retained-manifest read and pointer replace.
    assert not writer_done.is_set()
    release_rebuild.set()
    rebuild_thread.join(5)
    writer_thread.join(5)

    assert not rebuild_thread.is_alive() and not writer_thread.is_alive()
    assert failures == []
    assert results["rebuilt"] == 1  # truthful at rebuild's locked linearization point
    assert metadata_probes.count("rebuild") == 1
    if later_verdict == "green":
        assert json.loads(pointer.read_text())["run_id"] == later["run_id"]
        assert validation_ledger.green_verdict(entry, "tree", command)["run_id"] == later["run_id"]
    else:
        assert not pointer.exists()
        assert validation_ledger.green_verdict(entry, "tree", command) is None


def test_legacy_flat_rows_import_once_as_manifests_and_green_pointer(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    legacy = repo / ".git" / validation_ledger.LEGACY_LEDGER_FILENAME
    observed = [f"legacy-sha-{index:02d}" for index in range(22)]
    legacy.write_text(
        json.dumps(
            [
                {
                    "tree": "tree",
                    "cmd_hash": validation_ledger.cmd_hash("just check"),
                    "rc": 0,
                    "at": time.time() - 60,
                    "sha": observed[-1],
                    "shas": observed,
                    "host": host.host_id(),
                }
            ]
        )
    )

    hit = validation_ledger.green_verdict(entry, "tree", "just check")
    assert hit is not None and hit["run_id"].startswith("run-legacy-")
    assert hit["sha"] == observed[-1]
    assert hit["shas"] == observed[-validation_ledger._MAX_SHAS :]
    run = validation_records.read_run(repo, hit["run_id"])
    assert run is not None
    assert (run["lifecycle"], run["verdict"], run["reason"]) == (
        "completed",
        "green",
        "legacy_ledger_import",
    )
    assert run["shas"] == observed[-validation_ledger._MAX_SHAS :]

    # Rebuilding from the retained manifest preserves the complete capped observation window.
    pointer = _path(entry)
    assert pointer is not None
    pointer.unlink()
    assert validation_ledger.rebuild_verdict_index(entry) == 1
    assert json.loads(pointer.read_text())["shas"] == observed[-validation_ledger._MAX_SHAS :]

    # Migration completion freezes the compatibility input: later edits cannot author runs.
    legacy.write_text("[]")
    assert validation_ledger._migrate_legacy_ledger(entry) == 0
    assert validation_ledger.green_verdict(entry, "tree", "just check") is not None


def test_legacy_red_revokes_green_and_corrupt_input_stays_retryable(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    legacy = repo / ".git" / validation_ledger.LEGACY_LEDGER_FILENAME
    key = validation_ledger.cmd_hash("just check")
    legacy.write_text("{")
    assert validation_ledger._migrate_legacy_ledger(entry) == 0
    marker = repo / ".git/bh/validation/migrations/flat-ledger-v1.json"
    assert not marker.exists()

    legacy.write_text(
        json.dumps(
            [
                {"tree": "tree", "cmd_hash": key, "rc": 0, "at": time.time() - 2},
                {"tree": "tree", "cmd_hash": key, "rc": 1, "at": time.time() - 1},
            ]
        )
    )
    assert validation_ledger._migrate_legacy_ledger(entry) == 2
    assert marker.is_file()
    assert validation_ledger.verdict(entry, "tree", "just check")["rc"] == 1
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None
    assert not _path(entry).exists()


def test_corrupt_green_manifest_with_nonzero_exit_cannot_rebuild_pointer(tmp_path, monkeypatch):
    entry, repo = _entry(tmp_path, monkeypatch)
    validation_ledger.record(entry, "tree", "just check", 0)
    pointer = _path(entry)
    assert pointer is not None and pointer.is_file()
    payload = json.loads(pointer.read_text())
    run = validation_records.read_run(repo, payload["run_id"])
    assert run is not None
    run["exit_code"] = 1  # contradictory: corrupt state, never qualifying green
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run["run_id"] / "manifest.json", run
    )

    assert validation_ledger.rebuild_verdict_index(entry) == 0
    assert not pointer.exists()
    assert validation_ledger.verdict(entry, "tree", "just check") is None


@pytest.mark.parametrize(
    "contradiction",
    [
        {"signal": 15},
        {"schema": True},
        {"exit_code": False},
        {"reason": "setup_failure"},
    ],
)
def test_contradictory_green_manifest_never_qualifies(tmp_path, monkeypatch, contradiction):
    entry, repo = _entry(tmp_path, monkeypatch)
    validation_ledger.record(entry, "tree", "just check", 0)
    pointer = _path(entry)
    assert pointer is not None
    payload = json.loads(pointer.read_text())
    run = validation_records.read_run(repo, payload["run_id"])
    assert run is not None
    run.update(contradiction)
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run["run_id"] / "manifest.json", run
    )

    assert validation_ledger.rebuild_verdict_index(entry) == 0
    assert validation_ledger.green_verdict(entry, "tree", "just check") is None
    assert not pointer.exists()


@pytest.mark.parametrize("typed_verdict", ["red", "none"])
def test_typed_non_green_with_exit_zero_never_qualifies(tmp_path, monkeypatch, typed_verdict):
    entry, repo = _entry(tmp_path, monkeypatch)
    command = "just check"
    run = validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="release",
        branch="main",
        worktree=repo,
        sha="tree",
        tree="tree",
        command_hash=validation_ledger.cmd_hash(command),
        command=command,
    )
    assert run is not None
    done = validation_records.finish_run(
        repo,
        run["run_id"],
        exit_code=0,
        protocol={
            "protocol": validation_records.PROTOCOL_NAME,
            "version": 1,
            "verdict": typed_verdict,
            "reason": "runner refused",
        },
    )
    assert done is not None and done["exit_code"] == 0
    validation_ledger.record(entry, "tree", command, 0, run_id=run["run_id"])

    hit = validation_ledger.verdict(entry, "tree", command)
    assert hit is not None and hit["rc"] == 0 and hit["verdict"] == typed_verdict
    assert not validation_ledger.is_qualifying_green(hit)
    assert validation_ledger.green_verdict(entry, "tree", command) is None


# ---- one scan and one legacy probe per verdict (bh-8u6fxl) -----------------------------------

_NOW = 1_800_000_000.0


class _Lookups:
    """A hive with a fixed clock that counts history scans and legacy-ledger probes."""

    def __init__(self, tmp_path, monkeypatch, adapter):
        self.entry, self.repo = _entry(tmp_path, monkeypatch)
        self.scans = self.probes = 0
        ticks = itertools.count()
        monkeypatch.setattr(validation_records, "run_store_adapter", lambda: adapter)
        monkeypatch.setattr(validation_ledger, "time", SimpleNamespace(time=lambda: _NOW))
        monkeypatch.setattr(
            validation_records,
            "_now",
            lambda: dt.datetime.fromtimestamp(_NOW - 100 + next(ticks), dt.UTC).isoformat(),
        )
        latest = validation_records.latest_run
        migrate = validation_ledger._migrate_legacy_ledger

        def counted_latest(*args, **kwargs):
            self.scans += 1
            return latest(*args, **kwargs)

        def counted_migrate(entry):
            self.probes += 1
            return migrate(entry)

        monkeypatch.setattr(validation_records, "latest_run", counted_latest)
        monkeypatch.setattr(validation_ledger, "_migrate_legacy_ledger", counted_migrate)

    def record(self, rc):
        validation_ledger.record(self.entry, "tree", "just check", rc)

    def read(self):
        return validation_ledger.verdict(self.entry, "tree", "just check", ttl=3600)

    def legacy(self, rc=0):
        key = validation_ledger.cmd_hash("just check")
        path = self.repo / ".git" / validation_ledger.LEGACY_LEDGER_FILENAME
        path.write_text(json.dumps([{"tree": "tree", "cmd_hash": key, "rc": rc, "at": _NOW - 30}]))
        return path

    def manifests(self):
        return sorted((self.repo / ".git/bh/validation/runs").glob("*/manifest.json"))


@pytest.fixture(params=["filesystem", "sqlite"])
def lookups(request, tmp_path, monkeypatch):
    return _Lookups(tmp_path, monkeypatch, request.param)


def test_a_miss_scans_once_and_probes_once_per_process(lookups):
    assert lookups.read() is None
    assert (lookups.scans, lookups.probes) == (1, 1)
    assert lookups.read() is None
    assert (lookups.scans, lookups.probes) == (2, 1)


def test_a_hit_scans_once_and_never_probes(lookups):
    lookups.record(0)
    lookups.probes = 0
    assert lookups.read()["rc"] == 0
    assert (lookups.scans, lookups.probes) == (1, 0)


def test_a_miss_that_imports_the_legacy_ledger_scans_again_and_hits(lookups):
    lookups.legacy()
    assert lookups.read()["rc"] == 0
    assert (lookups.scans, lookups.probes) == (2, 1)


def test_an_incomplete_legacy_import_is_not_retried_in_this_process(lookups):
    lookups.legacy().write_text("{")
    assert lookups.read() is None
    lookups.legacy()
    assert lookups.read() is None
    assert (lookups.scans, lookups.probes) == (2, 1)


def test_a_probe_that_raises_is_not_remembered(lookups, monkeypatch):
    def broken(_entry):
        raise OSError("planted")

    with monkeypatch.context() as patched:
        patched.setattr(validation_ledger, "_migrate_legacy_ledger", broken)
        with pytest.raises(OSError, match="planted"):
            lookups.read()
    lookups.legacy()
    assert lookups.read()["rc"] == 0


def test_an_import_by_another_process_after_the_scan_is_a_miss_then_read(lookups, monkeypatch):
    lookups.legacy()
    migrate = validation_ledger._migrate_legacy_ledger

    def other_process_won(entry):
        migrate(entry)
        return 0

    monkeypatch.setattr(validation_ledger, "_migrate_legacy_ledger", other_process_won)
    assert lookups.read() is None
    assert lookups.read()["rc"] == 0


def test_a_run_appearing_after_a_miss_is_seen_by_the_next_lookup(lookups):
    with validation_records.manifest_cache():
        assert lookups.read() is None
        lookups.record(0)
        assert lookups.read()["rc"] == 0


def test_the_newest_run_wins_in_both_directions(lookups):
    with validation_records.manifest_cache():
        lookups.record(0)
        assert lookups.read()["rc"] == 0
        lookups.record(1)
        assert lookups.read()["rc"] == 1
        green = validation_ledger.green_verdict(lookups.entry, "tree", "just check", ttl=3600)
        assert green is None
        lookups.record(0)
        assert lookups.read()["rc"] == 0


@pytest.mark.parametrize("damage", ["turned-red", "half-written", "deleted", "removed"])
def test_a_run_file_changed_between_lookups_decides_the_next_one(lookups, damage):
    with validation_records.manifest_cache():
        lookups.record(0)
        assert lookups.read()["rc"] == 0
        [path] = lookups.manifests()
        if damage == "turned-red":
            value = {**json.loads(path.read_text()), "verdict": "red", "exit_code": 1}
            validation_records._atomic_json(path, value)
            assert lookups.read()["rc"] == 1
            return
        if damage == "half-written":
            path.write_text(path.read_text()[:40])
        else:
            path.unlink()
            if damage == "removed":
                path.parent.rmdir()
        assert lookups.read() is None


def test_a_record_and_the_next_miss_share_one_probe(lookups):
    lookups.record(0)
    lookups.record(0)
    assert lookups.probes == 1
    assert validation_ledger.verdict(lookups.entry, "tree", "just other", ttl=3600) is None
    assert lookups.probes == 1


def test_each_hive_in_one_process_is_probed_on_its_own(lookups):
    other_repo = lookups.repo.with_name("other")
    subprocess.run(["git", "init", "-q", str(other_repo)], check=True)
    other = {**lookups.entry, "repo": "other"}
    assert lookups.read() is None
    key = validation_ledger.cmd_hash("just check")
    (other_repo / ".git" / validation_ledger.LEGACY_LEDGER_FILENAME).write_text(
        json.dumps([{"tree": "tree", "cmd_hash": key, "rc": 0, "at": _NOW - 30}])
    )
    assert validation_ledger.verdict(other, "tree", "just check", ttl=3600)["rc"] == 0
    assert lookups.probes == 2
