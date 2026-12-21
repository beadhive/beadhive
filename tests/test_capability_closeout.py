from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from harness.data_read_guard import reads_repo_fixture

pytestmark = pytest.mark.reads_repo(paths=["git:*"])

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/capability_closeout.py"


def _module():
    spec = importlib.util.spec_from_file_location("capability_closeout", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


@pytest.fixture(scope="module")
@reads_repo_fixture(paths=["docs/design/capability-module-dependency-map.json", "git:*"])
def proof() -> dict:
    """One real build of the proof from the frozen measured revision, shared by the tests."""
    return _module().build_proof()


def test_capability_closeout_is_reproducible(proof: dict) -> None:
    # The second side is an independent, real build on a fresh module instance (cold caches).
    assert proof == _module().build_proof()


def test_git_object_reader_matches_per_object_git_reads() -> None:
    module = _module()
    revision = module.SOURCE_REVISION

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout

    reader = module.GitObjectReader(ROOT)
    try:
        listed = reader.list_tree(revision, "src/beadhive/modules/config")
        assert listed == tuple(
            git(
                "ls-tree", "-r", "--name-only", revision, "--", "src/beadhive/modules/config"
            ).splitlines()
        )
        assert listed
        assert reader.list_tree(revision, "tests/", recursive=False) == tuple(
            git("ls-tree", "--name-only", revision, "tests/").splitlines()
        )
        for path in listed[:10] + (module.LEDGER_PATH,):
            expected = git("show", f"{revision}:{path}")
            assert reader.read_blob(revision, path) == expected
            assert reader.read_blob(revision, path) == expected  # memoised read is identical
        with pytest.raises(FileNotFoundError):
            reader.read_blob(revision, "no/such/path.py")
    finally:
        reader.close()


def test_capability_closeout_proves_every_acceptance_boundary(proof: dict) -> None:
    data = proof
    assert data["measured_source_revision"] == _module().SOURCE_REVISION
    current = data["repository_history"][-1]
    assert (
        current["python_modules"],
        current["import_edges"],
        current["scc_count"],
        current["cyclic_modules"],
        current["scc_sizes"],
        current["cyclic_edges"],
        current["cyclic_symbols"],
    ) == (281, 2460, 8, 59, [35, 8, 6, 2, 2, 2, 2, 2], 155, 172)
    assert data["material_reduction"]["historical_largest_scc"]["delta"] == -30
    assert data["closure_registry"] == {
        "absent": 0,
        "full_gate": "just check",
        "present": 23,
        "release_gate": "just check-all",
    }
    assert set(data["modules"]) == {
        "agents",
        "config",
        "hives",
        "planning",
        "state",
        "work",
        "worktrees",
    }
    for row in data["modules"].values():
        assert row["after"]["status"] == "present"
        assert row["after"]["tests"]
        assert row["after"]["reverse_dependencies"]
        assert row["after"]["execution"]["passed"] > 0
        assert row["after"]["coverage"]["covered"] > 0
    assert all(
        cycle["owner"] and cycle["followup"] and cycle["rationale"] for cycle in current["cycles"]
    )
    assert sum(len(cycle["active_exception_ids"]) for cycle in current["cycles"]) == 38
    ledger = data["exception_ledger"]
    assert ledger["active_cycle_exceptions"] == 38
    assert ledger["removed_cycle_audit_records"] == 6
    assert ledger["architecture_check_errors"] == []
    assert data["repository_execution"]["after"]["passed"] == 7645


def test_historical_aggregate_snapshot_is_verified_before_it_becomes_per_edge(
    tmp_path: Path,
) -> None:
    """bh-q1xyzo: the measured ledger's committed digest and counts still gate the replay."""
    module = _module()
    source = tmp_path / "src" / "beadhive"
    source.mkdir(parents=True)
    (source / "first.py").write_text("from beadhive import second\n", encoding="utf-8")
    (source / "second.py").write_text("from beadhive import first\n", encoding="utf-8")
    ledger = tmp_path / "ledger.toml"
    aggregate = (
        "format_version = 1\n\n[cycle_snapshot]\n"
        'sha256 = "{sha}"\ncomponents = 1\nmodules = 2\nedges = 2\nsymbols = {symbols}\n'
    )
    digest = module._cycle_digest(
        module._cyclic_edges(*module.collect_imports(tmp_path / "src")[:2])[1]
    )

    ledger.write_text(aggregate.format(sha=digest, symbols=2), encoding="utf-8")
    assert module._per_edge_ledger(tmp_path / "src", ledger) == []
    assert "sha256" not in ledger.read_text(encoding="utf-8")
    assert module.check(tmp_path / "src", ledger).errors == (
        "unowned import cycle: beadhive.first -> beadhive.second",
    )

    ledger.write_text(aggregate.format(sha=digest, symbols=3), encoding="utf-8")
    assert module._per_edge_ledger(tmp_path / "src", ledger) == [
        "historical cycle snapshot symbols changed: expected 3, got 2"
    ]
