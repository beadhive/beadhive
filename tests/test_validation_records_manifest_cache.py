"""The scoped run-manifest cache behind verdict lookups (bh-ez4hp4).

One selective validation scans the whole runs directory once per verdict lookup. Inside a
`manifest_cache()` scope a manifest is parsed once and reused while its file identity holds.
These tests pin the behaviour only: what is re-read, what is reused, and that answers never
change. No timings.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from beadhive import host, selective_validation, validation_records


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    return repo


@pytest.fixture
def reads(monkeypatch):
    """Count real manifest parses."""
    seen: list[str] = []
    original = validation_records._read_run_manifest

    def counted(path, expected_run_id):
        seen.append(expected_run_id)
        return original(path, expected_run_id)

    monkeypatch.setattr(validation_records, "_read_run_manifest", counted)
    return seen


def _begin(repo, n=0, tree="tree"):
    return validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="submit",
        branch="wt/bead/issue/bh-x",
        worktree=repo,
        sha=f"sha{n}",
        tree=tree,
        command_hash="hash",
        command="check",
        owner_start="token",
    )


def _runs_dir(repo) -> Path:
    return repo / ".git/bh/validation/runs"


def test_outside_a_scope_every_scan_parses_every_manifest(repo, reads):
    _begin(repo, 0)
    _begin(repo, 1)
    reads.clear()

    validation_records._read_run_directory(_runs_dir(repo))
    validation_records._read_run_directory(_runs_dir(repo))

    assert len(reads) == 4
    assert validation_records._MANIFEST_CACHE is None


def test_inside_a_scope_unchanged_manifests_are_parsed_once(repo, reads):
    _begin(repo, 0)
    _begin(repo, 1)
    reads.clear()
    uncached = validation_records._read_run_directory(_runs_dir(repo))
    reads.clear()

    with validation_records.manifest_cache():
        first = validation_records._read_run_directory(_runs_dir(repo))
        second = validation_records._read_run_directory(_runs_dir(repo))

    assert first == second == uncached
    assert len(reads) == 2
    assert validation_records._MANIFEST_CACHE is None


def test_a_rewritten_manifest_is_re_read_inside_the_scope(repo):
    run = _begin(repo)
    with validation_records.manifest_cache():
        before = validation_records.latest_run(repo, tree="tree", command_hash="hash")
        validation_records.finish_run(repo, run["run_id"], exit_code=0)
        after = validation_records.latest_run(repo, tree="tree", command_hash="hash")

    assert before["lifecycle"] == "running"
    assert after["lifecycle"] == "completed"
    assert after["verdict"] == "green"


def test_a_new_run_directory_is_seen_inside_the_scope(repo):
    _begin(repo, 0, tree="a")
    with validation_records.manifest_cache():
        assert validation_records.latest_run(repo, tree="b", command_hash="hash") is None
        added = _begin(repo, 1, tree="b")
        found = validation_records.latest_run(repo, tree="b", command_hash="hash")

    assert found["run_id"] == added["run_id"]


def test_callers_get_copies_they_may_mutate(repo):
    _begin(repo)
    with validation_records.manifest_cache():
        [first] = validation_records._read_run_directory(_runs_dir(repo))
        first["artifacts"] = {"pruned_at": "never written"}
        first["lifecycle"] = "abandoned"
        [second] = validation_records._read_run_directory(_runs_dir(repo))

    assert second["lifecycle"] == "running"
    assert second["artifacts"] != {"pruned_at": "never written"}


def test_corrupt_and_mismatched_manifests_stay_excluded_inside_the_scope(repo):
    good = _begin(repo)
    corrupt = _runs_dir(repo) / "run-corrupt"
    corrupt.mkdir()
    (corrupt / "manifest.json").write_text("{not json")
    mismatched = _runs_dir(repo) / "run-mismatched"
    mismatched.mkdir()
    validation_records._atomic_json(mismatched / "manifest.json", {**good, "run_id": "run-other"})
    (_runs_dir(repo) / "run-no-manifest").mkdir()

    with validation_records.manifest_cache():
        scanned = validation_records._read_run_directory(_runs_dir(repo))
        rescanned = validation_records._read_run_directory(_runs_dir(repo))

    assert [r["run_id"] for r in scanned] == [good["run_id"]]
    assert rescanned == scanned


def test_nested_scopes_share_the_outer_cache_and_it_ends_with_the_outer(repo, reads):
    _begin(repo)
    reads.clear()
    with validation_records.manifest_cache():
        validation_records._read_run_directory(_runs_dir(repo))
        with validation_records.manifest_cache():
            validation_records._read_run_directory(_runs_dir(repo))
        assert validation_records._MANIFEST_CACHE is not None
        validation_records._read_run_directory(_runs_dir(repo))

    assert len(reads) == 1
    assert validation_records._MANIFEST_CACHE is None


def test_selective_validation_runs_inside_a_manifest_cache_scope(monkeypatch):
    seen = []
    monkeypatch.setattr(
        selective_validation,
        "_run",
        lambda *a, **k: seen.append(validation_records._MANIFEST_CACHE is not None) or 0,
    )

    rc = selective_validation.run({}, {}, base_rev="a", head_rev="b", runner=None)

    assert rc == 0
    assert seen == [True]
    assert validation_records._MANIFEST_CACHE is None
