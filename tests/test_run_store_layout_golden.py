"""On-disk byte identity of one recorded validation run (bh-987m0n).

The run-record store port moved the directory-of-manifests code behind a filesystem adapter.
Manifests are a permanent audit trail that older bh versions keep reading, so the bytes a recorded
run leaves on disk must not change. The golden fixture was captured from the pre-port code
(``defc2b2a1``); this test replays the same lifecycle with planted ids, a fixed clock and a planted
load average, and compares every file below both roots byte for byte.

Regenerate only for a deliberate, reviewed format change:
``BH_RUN_STORE_GOLDEN_WRITE=1 uv run pytest tests/test_run_store_layout_golden.py``.
"""

from __future__ import annotations

import itertools
import json
import os
import secrets
import subprocess
from pathlib import Path

import pytest

from beadhive import host, validation_records

GOLDEN = Path(__file__).parent / "fixtures" / "validation_run_store" / "recorded_run.json"
_PLACEHOLDER = "<REPO>"


def _snapshot(repo: Path) -> dict[str, str]:
    """Every regular file below the control and artifact roots, repo path normalised."""
    files: dict[str, str] = {}
    for base in (repo / ".git" / "bh" / "validation", repo / ".bh" / "validation"):
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.name != ".verdict-transaction.lock":
                text = path.read_text().replace(str(repo), _PLACEHOLDER)
                files[path.relative_to(repo).as_posix()] = text
    return files


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    repo = repo.resolve()
    tokens = (f"{n:032x}" for n in itertools.count(1))
    ticks = (f"2026-12-20T00:00:{n:02d}+00:00" for n in itertools.count(1))
    monkeypatch.setattr(secrets, "token_hex", lambda _n=None: next(tokens))
    monkeypatch.setattr(validation_records, "_now", lambda: next(ticks))
    monkeypatch.setattr(host, "host_id", lambda: "host-planted")
    monkeypatch.delenv("BH_VALIDATION_ARTIFACT_ROOT", raising=False)
    return repo


def _record(repo: Path) -> None:
    load = lambda: (1.0, 2.0, 3.0)  # noqa: E731 - planted load average, never the host's
    run = validation_records.begin_run(
        repo,
        bead="bh-golden",
        phase="submit",
        branch="wt/bead/issue/bh-golden",
        worktree=repo,
        sha="a" * 40,
        tree="b" * 40,
        command_hash="c" * 64,
        command="just check",
        owner_pid=4242,
        owner_start="start-token",
        admission={"slot": 1, "queue_seconds": 0.5, "memory": None},
        priority={"class": "submit"},
        memory={"limit_bytes": 1024},
        load_provider=load,
    )
    assert run is not None
    run_id = run["run_id"]
    assert validation_records.attach_priority(repo, run_id, {"class": "landing"})
    assert validation_records.attach_memory(repo, run_id, {"limit_bytes": 2048, "peak": 7})
    assert validation_records.attach_summary(repo, run_id, {"passed": 3, "failed": 0})
    assert validation_records.finish_run(repo, run_id, exit_code=0, load_provider=load)
    assert validation_records.record_use(
        repo,
        run_id=run_id,
        bead="bh-golden",
        phase="submit",
        branch="wt/bead/issue/bh-golden",
        worktree=repo,
        sha="a" * 40,
        tree="b" * 40,
        command_hash="c" * 64,
        reused=False,
    )
    assert validation_records.record_bypass(repo, {"bead": "bh-golden", "reason": "planted"})
    second = validation_records.begin_run(
        repo,
        bead="bh-golden",
        phase="check",
        branch=None,
        worktree=None,
        sha="d" * 40,
        tree="b" * 40,
        command_hash="c" * 64,
        owner_pid=4243,
        load_provider=load,
    )
    assert second is not None
    assert validation_records.abandon_run(repo, second["run_id"])
    assert validation_records.mark_artifacts_uploaded(repo, run_id)
    # Left running: its liveness pointer and raw artifact directory are part of the layout too.
    assert validation_records.begin_run(
        repo,
        bead=None,
        phase="attest",
        branch=None,
        worktree=None,
        sha="e" * 40,
        tree="f" * 40,
        command_hash="c" * 64,
        owner_pid=4244,
        load_provider=load,
    )


def test_recorded_run_is_byte_identical_to_the_pre_port_layout(repo):
    _record(repo)
    actual = _snapshot(repo)
    if os.environ.get("BH_RUN_STORE_GOLDEN_WRITE") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(actual, indent=2, sort_keys=True) + "\n")
    assert actual == json.loads(GOLDEN.read_text())
