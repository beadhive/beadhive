from __future__ import annotations

import concurrent.futures
import copy
import json
from pathlib import Path

import pytest

from beadhive import host, private_paths, validation_records
from beadhive.modules.work.adapters import run_store_fs


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    import subprocess

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _begin(repo, n=0):
    return validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="submit",
        branch="wt/bead/issue/bh-x",
        worktree=repo,
        sha=f"sha{n}",
        tree="tree",
        command_hash="hash",
        command="check",
        owner_start="token",
    )


def _copy_manifest(repo, source, run_id, **changes):
    manifest = copy.deepcopy(source)
    manifest.update(run_id=run_id, **changes)
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run_id / "manifest.json", manifest
    )
    return manifest


def test_validation_root_fails_closed_when_canonical_git_resolution_misses(tmp_path, monkeypatch):
    """A plain .git directory is not authority to create validation control state."""
    hive = tmp_path / "malformed-hive"
    (hive / ".git").mkdir(parents=True)
    monkeypatch.setattr(private_paths, "git_private_root", lambda _hive: None)
    monkeypatch.setattr(private_paths, "ensure_git_private_root", lambda _hive: None)

    assert validation_records._validation_root(hive) is None
    assert validation_records._validation_root(hive, create=True) is None
    assert not (hive / ".git" / "bh").exists()
    assert not (hive / ".bh").exists()


def test_manifest_directory_queries_resolve_private_root_once_not_per_manifest(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    completed = validation_records.finish_run(repo, _begin(repo)["run_id"], exit_code=0)
    running = _begin(repo, 1)
    for index in range(24):
        _copy_manifest(
            repo,
            completed,
            f"run-unrelated-{index:03d}",
            tree=f"unrelated-tree-{index}",
            command_hash=f"unrelated-command-{index}",
        )

    original_metadata = private_paths._metadata
    probes = []

    def counted_metadata(hive):
        probes.append(Path(hive))
        return original_metadata(hive)

    monkeypatch.setattr(private_paths, "_metadata", counted_metadata)
    queries = (
        lambda: validation_records.matching_runs(repo, tree="tree", command_hash="hash"),
        lambda: validation_records.completed_run(repo, tree="tree", command_hash="hash"),
        lambda: validation_records.latest_run(repo, tree="tree", command_hash="hash"),
        lambda: validation_records.running_runs(repo),
        lambda: validation_records.prune_artifacts(repo),
    )
    for query in queries:
        before = len(probes)
        query()
        assert len(probes) - before == 1

    assert validation_records.read_run(repo, completed["run_id"]) == completed
    assert validation_records.read_run(repo, running["run_id"]) == running


def test_directory_queries_ignore_corrupt_and_run_id_mismatched_manifests(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    valid = validation_records.finish_run(repo, _begin(repo)["run_id"], exit_code=0)
    runs = repo / ".git/bh/validation/runs"
    corrupt = runs / "run-corrupt" / "manifest.json"
    corrupt.parent.mkdir()
    corrupt.write_text("{")
    mismatched = runs / "run-mismatched" / "manifest.json"
    mismatched.parent.mkdir()
    mismatched.write_text(json.dumps({**valid, "run_id": "different-id"}))

    assert validation_records.read_run(repo, "run-corrupt") is None
    assert validation_records.read_run(repo, "run-mismatched") is None
    assert validation_records.matching_runs(repo, tree="tree", command_hash="hash") == [valid]
    assert validation_records.completed_run(repo, tree="tree", command_hash="hash") == valid
    assert validation_records.latest_run(repo, tree="tree", command_hash="hash") == valid


def test_concurrent_runs_and_repeated_uses_have_independent_identity(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        runs = list(pool.map(lambda n: _begin(repo, n), range(20)))
    assert all(runs)
    assert len({run["run_id"] for run in runs}) == 20
    for run in runs:
        validation_records.finish_run(repo, run["run_id"], exit_code=0)
    uses = [
        validation_records.record_use(
            repo,
            run_id=runs[0]["run_id"],
            bead="bh-x",
            phase="merge",
            branch="b",
            worktree=repo,
            sha="sha",
            tree="tree",
            command_hash="hash",
            reused=True,
        )
        for _ in range(5)
    ]
    assert len({use["use_id"] for use in uses}) == 5
    assert len(list((repo / ".git/bh/validation/runs").iterdir())) == 20
    assert len({run["artifacts"]["directory"] for run in runs}) == 20
    assert all(Path(run["artifacts"]["reports"]).is_dir() for run in runs)


def test_run_admission_and_coalesced_use_stay_in_existing_records(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="submit",
        branch="branch",
        worktree=repo,
        sha="sha",
        tree="tree",
        command_hash="hash",
        admission={"slot": 1, "queue_seconds": 2.5, "ignored": "not persisted"},
        load_provider=lambda: (1.0, 0.5, 0.25),
    )
    assert run["admission"] == {
        "slot": 1,
        "queue_seconds": 2.5,
        "memory": None,
        "wait_seconds": 2.5,
        "command_wait_seconds": None,
        "load_at_admission": {"load1": 1.0, "load5": 0.5},
        "load_at_completion": None,
    }
    validation_records.finish_run(repo, run["run_id"], exit_code=0)
    use = validation_records.record_use(
        repo,
        run_id=run["run_id"],
        bead="bh-x",
        phase="submit",
        branch="branch",
        worktree=None,
        sha="sha",
        tree="tree",
        command_hash="hash",
        reused=True,
        coalesced=True,
    )
    assert use["reused"] is True
    assert use["coalesced"] is True


def test_artifact_root_precedence_and_relative_rejection(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    configured = tmp_path / "configured"
    override = tmp_path / "override"

    assert validation_records.artifact_root(repo, configured) == configured
    monkeypatch.setenv("BH_VALIDATION_ARTIFACT_ROOT", str(override))
    assert validation_records.artifact_root(repo, configured) == override
    monkeypatch.delenv("BH_VALIDATION_ARTIFACT_ROOT")
    with pytest.raises(ValueError, match="absolute"):
        validation_records.artifact_root(repo, "relative/artifacts")

    run = validation_records.begin_run(
        repo,
        bead="b",
        phase="check",
        branch="b",
        worktree=repo,
        sha="s",
        tree="t",
        command_hash="h",
        artifact_root_config=configured,
    )
    assert Path(run["artifacts"]["directory"]).parent == configured
    assert Path(run["artifacts"]["reports"]).parent == Path(run["artifacts"]["directory"])
    assert Path(run["artifacts"]["gate_log"]).parent == Path(run["artifacts"]["directory"])

    # The environment-root form is the CI upload staging path, but its run layout
    # is deliberately byte-for-byte the configured external-root layout.
    monkeypatch.setenv("BH_VALIDATION_ARTIFACT_ROOT", str(override))
    overridden = _begin(repo, 1)
    assert Path(overridden["artifacts"]["directory"]).parent == override
    assert Path(overridden["artifacts"]["reports"]).parent == Path(
        overridden["artifacts"]["directory"]
    )


def test_run_manifest_references_complete_default_artifact_directory(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")

    run = _begin(repo)

    artifacts = run["artifacts"]
    assert Path(artifacts["directory"]).is_absolute()
    assert Path(artifacts["reports"]).is_dir()
    assert Path(artifacts["reports"]).parent == Path(artifacts["directory"])
    assert Path(artifacts["gate_log"]).parent == Path(artifacts["directory"])
    assert ".git" not in Path(artifacts["directory"]).parts


def test_upload_handoff_prunes_superseded_raw_but_protects_retry_history(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    first, second = _begin(repo), _begin(repo, 1)
    for run, rc in ((first, 1), (second, 0)):
        Path(run["artifacts"]["gate_log"]).write_text("gate")
        validation_records.finish_run(repo, run["run_id"], exit_code=rc)
        validation_records.mark_artifacts_uploaded(repo, run["run_id"])

    assert not Path(first["artifacts"]["directory"]).exists()
    assert Path(second["artifacts"]["directory"]).is_dir()
    assert Path(second["artifacts"]["gate_log"]).is_file()
    retired = validation_records.read_run(repo, first["run_id"])["artifacts"]
    # The control manifest remains for history, but cannot point at a removed raw
    # directory. Thus every retained manifest which *does* reference artifacts
    # protects a real directory.
    assert set(retired) == {"pruned_at"}


def test_verdict_pointer_protects_but_audit_use_does_not_pin_raw_artifacts(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = _begin(repo)
    validation_records.record_use(
        repo,
        run_id=run["run_id"],
        bead="bh-x",
        phase="submit",
        branch="b",
        worktree=repo,
        sha="sha",
        tree="tree",
        command_hash="hash",
        reused=False,
    )
    run = validation_records.finish_run(repo, run["run_id"], exit_code=0)
    verdict = repo / ".git/bh/validation/verdicts/tree/hash.json"
    verdict.parent.mkdir(parents=True)
    verdict.write_text(
        json.dumps(
            {
                "schema": 1,
                "run_id": run["run_id"],
                "tree": "tree",
                "command_hash": "hash",
                "rc": 0,
                "at": 1.0,
                "sha": "sha",
                "shas": ["sha", "same-tree-merge-sha"],
                "host": "host",
            }
        )
    )
    assert run_store_fs.FilesystemRunStore(repo / ".git/bh/validation").verdict_run_ids() == {
        run["run_id"]
    }
    validation_records.mark_artifacts_uploaded(repo, run["run_id"])

    assert Path(run["artifacts"]["directory"]).is_dir()
    verdict.unlink()
    assert validation_records.prune_artifacts(repo) == 1
    assert not Path(run["artifacts"]["directory"]).exists()


def test_legacy_manifest_without_artifacts_never_resolves_to_the_current_directory(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = _begin(repo)
    run = validation_records.finish_run(repo, run["run_id"], exit_code=0)
    run.pop("artifacts")
    run["artifacts_uploaded_at"] = validation_records._now()
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run["run_id"] / "manifest.json", run
    )
    removals = []
    monkeypatch.setattr(
        validation_records.shutil, "rmtree", lambda path, **_kwargs: removals.append(path)
    )

    assert validation_records.prune_artifacts(repo) == 0
    assert removals == []


def test_retained_manifest_and_running_artifacts_cannot_be_pruned(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")

    retained = _begin(repo)
    validation_records.finish_run(repo, retained["run_id"], exit_code=0)
    # Handoff is the explicit permission to prune raw output. Until it occurs,
    # the retained run manifest remains an artifact reference and is protected.
    assert validation_records.prune_artifacts(repo) == 0
    assert Path(retained["artifacts"]["directory"]).is_dir()

    running = _begin(repo, 1)
    validation_records.mark_artifacts_uploaded(repo, running["run_id"])
    assert Path(running["artifacts"]["directory"]).is_dir()


def test_typed_outcomes_fail_closed(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = _begin(repo)
    malformed = {"protocol": validation_records.PROTOCOL_NAME, "version": 1, "verdict": "green"}
    assert (
        validation_records.finish_run(repo, run["run_id"], exit_code=2, protocol=malformed)[
            "verdict"
        ]
        == "red"
    )
    missing = _begin(repo, 1)
    done = validation_records.finish_run(
        repo, missing["run_id"], exit_code=127, reason="missing_binary"
    )
    assert done["verdict"] == "none"
    interrupted = _begin(repo, 2)
    assert (
        validation_records.finish_run(repo, interrupted["run_id"], signal_number=15)["verdict"]
        == "none"
    )


def test_protocol_requires_exact_version_schema_and_consistency():
    valid = {
        "protocol": validation_records.PROTOCOL_NAME,
        "version": 1,
        "verdict": "none",
        "reason": "refused",
    }
    assert validation_records.parse_protocol(valid, exit_code=2) == {
        "verdict": "none",
        "reason": "refused",
    }
    assert validation_records.parse_protocol({**valid, "version": 2}, exit_code=2) is None
    assert validation_records.parse_protocol({**valid, "extra": True}, exit_code=2) is None
    assert validation_records.parse_protocol({**valid, "verdict": "green"}, exit_code=2) is None


def test_qualifying_green_requires_an_exact_authentic_completed_manifest():
    valid = {
        "schema": 1,
        "run_id": "run-1",
        "lifecycle": "completed",
        "verdict": "green",
        "exit_code": 0,
        "signal": None,
        "reason": "command_exit",
    }
    assert validation_records.is_qualifying_green(valid)

    contradictions = (
        {"schema": True},
        {"exit_code": False},
        {"lifecycle": "running"},
        {"verdict": "red"},
        {"verdict": "none"},
        {"exit_code": 1},
        {"signal": 15},
        {"reason": "missing_binary"},
        {"reason": "checkout_failure"},
        {"reason": "setup_failure"},
        {"reason": "interrupted"},
        {"reason": "owner_dead"},
    )
    for contradiction in contradictions:
        candidate = copy.deepcopy(valid)
        candidate.update(contradiction)
        assert not validation_records.is_qualifying_green(candidate)


def test_abandon_removes_active_without_touching_checkout(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = _begin(repo)
    sentinel = repo / "sentinel"
    sentinel.write_text("safe")
    done = validation_records.abandon_run(repo, run["run_id"])
    assert done["lifecycle"] == "abandoned" and done["verdict"] == "none"
    assert sentinel.read_text() == "safe"
    assert not (repo / ".git/bh/validation/active" / f"{run['run_id']}.json").exists()


def test_legacy_active_migration_refuses_ownership_disagreement(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    run = _begin(repo)
    active = repo / ".git/bh/validation/active"
    good = active / "verify-good.json"
    good.write_text(
        json.dumps(
            {
                "run_id": run["run_id"],
                "host": "host",
                "pid": run["owner"]["pid"],
                "pid_start": "token",
            }
        )
    )
    bad = active / "verify-bad.json"
    bad.write_text(
        json.dumps(
            {
                "run_id": run["run_id"],
                "host": "other",
                "pid": run["owner"]["pid"],
                "pid_start": "token",
            }
        )
    )
    assert validation_records.migrate_legacy_active(repo) == 1
    assert not good.exists() and bad.exists()


def test_command_durations_are_medians_of_real_completed_runs_only(tmp_path, monkeypatch):
    """bh-2kodj: the cheapest-first scheduling hint reads only genuine executions."""
    repo = _repo(tmp_path)
    monkeypatch.setattr(host, "host_id", lambda: "host")
    template = validation_records.finish_run(repo, _begin(repo)["run_id"], exit_code=0)

    def run(run_id, command_hash, seconds, **changes):
        _copy_manifest(
            repo,
            template,
            run_id,
            command_hash=command_hash,
            started_at="2026-10-04T10:00:00+00:00",
            finished_at=f"2026-10-04T10:{seconds // 60:02d}:{seconds % 60:02d}+00:00",
            **changes,
        )

    run("run-cheap-1", "cheap", 3)
    run("run-cheap-2", "cheap", 5)
    run("run-cheap-3", "cheap", 4)
    run("run-slow-1", "slow", 600, verdict="red", exit_code=1)  # red still measures cost
    run("run-slow-2", "slow", 800)
    run("run-slow-infra", "slow", 1, reason="checkout_failure", verdict="none")
    run("run-slow-live", "slow", 2, lifecycle="running")
    run("run-slow-legacy", "slow", 3, phase="legacy-ledger-import")
    run("run-other", "other", 9)

    durations = validation_records.command_durations(repo, {"cheap", "slow", "absent"})

    assert durations == {"cheap": 4.0, "slow": 700.0}
    assert validation_records.command_durations(repo, set()) == {}


def test_run_record_carries_admission_wait_and_planted_load(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "host_id", lambda: "host")
    repo = _repo(tmp_path)
    run = validation_records.begin_run(
        repo,
        bead="bh-x",
        phase="submit",
        branch="b",
        worktree=repo,
        sha="s",
        tree="t",
        command_hash="h",
        admission={"slot": 1, "queue_seconds": 4.0, "wait_seconds": 5.5},
        load_provider=lambda: (3.0, 2.0, 1.0),
    )
    done = validation_records.finish_run(
        repo, run["run_id"], exit_code=0, load_provider=lambda: (7.0, 4.0, 2.0)
    )
    view = validation_records.admission_view(validation_records.read_run(repo, done["run_id"]))
    assert view["wait_seconds"] == 5.5
    assert view["load_at_admission"] == {"load1": 3.0, "load5": 2.0}
    assert view["load_at_completion"] == {"load1": 7.0, "load5": 4.0}
    assert "admission wait 5.500s" in validation_records.admission_line(done)


def test_old_run_records_without_the_new_fields_still_read(tmp_path, monkeypatch):
    monkeypatch.setattr(host, "host_id", lambda: "host")
    repo = _repo(tmp_path)
    run = _begin(repo)
    old = {**run, "admission": {"slot": 0, "queue_seconds": 2.0, "memory": None}}
    validation_records._atomic_json(
        repo / ".git/bh/validation/runs" / run["run_id"] / "manifest.json", old
    )
    view = validation_records.admission_view(validation_records.read_run(repo, run["run_id"]))
    assert view["wait_seconds"] == 2.0 and view["load_at_admission"] is None
    assert validation_records.admission_view({"run_id": "x"})["wait_seconds"] is None
    assert validation_records.admission_line({"run_id": "x"}) is None
    assert validation_records.finish_run(repo, run["run_id"], exit_code=0) is not None
    assert validation_records.load_snapshot(lambda: (_ for _ in ()).throw(OSError())) is None
