"""Build counts and copy isolation of the integration lane's shared templates (bh-tx6h9q).

The churn guard (``test_integration_template_churn``) proves no consuming module re-acquires a
template when modules interleave. This proves what is behind that acquisition, on the real
providers: each template is BUILT at most once per worker (the intake store once per run), and a
test that mutates its copy leaves the template as it was. Counts, never elapsed time.
"""

from __future__ import annotations

import shutil

import pytest

import test_hq_authority_backend as git_hq
from harness.beads import bd_json, create, skip_if_no_bd
from harness.integration_templates import (
    BD_HIVE,
    INTAKE_TEMPLATE,
    intake_store_template,
    shared_bd_hive,
)
from harness.shared_build import build_count, tree_digest, worker_build_count

pytestmark = [pytest.mark.integration, skip_if_no_bd]

# The real SSH-signed Git HQ: its per-worker prepared tree, restored into place for each test.
backend, _prepared_hqs = git_hq.backend, git_hq._prepared_hqs


def test_the_intake_store_template_is_built_once_per_run(tmp_path_factory) -> None:
    first = intake_store_template(tmp_path_factory)
    # a second consuming module acquires the same tree; nothing is built again
    assert intake_store_template(tmp_path_factory) == first
    assert build_count(tmp_path_factory, INTAKE_TEMPLATE) == 1


def test_a_test_mutating_its_intake_copy_leaves_the_template_unchanged(
    tmp_path_factory, tmp_path
) -> None:
    template = intake_store_template(tmp_path_factory)
    before = tree_digest(template)
    copy = tmp_path / "store"
    shutil.copytree(template, copy)

    bead = create(copy, "mutates the copy only")  # a real bd write into the copy

    assert bd_json("show", bead, cwd=copy)
    assert tree_digest(copy) != before  # the copy really changed
    assert tree_digest(template) == before


@pytest.fixture(scope="session")
def bd_hive(tmp_path_factory):
    """As in test_runtime_conformance: this worker's shared store, closed at session end."""
    hive = shared_bd_hive(tmp_path_factory)
    yield hive
    hive.close()


def test_the_conformance_bd_hive_is_built_once_per_worker(bd_hive, tmp_path_factory) -> None:
    # a second consuming module acquires the same live store; nothing is built again
    assert shared_bd_hive(tmp_path_factory) is bd_hive
    assert worker_build_count(BD_HIVE) == 1


def test_the_prepared_hq_is_built_once_per_worker_and_a_test_mutating_it_leaves_the_snapshot(
    backend, _prepared_hqs
) -> None:
    prepared = _prepared_hqs(("bh",), False)
    assert worker_build_count((git_hq.PREPARED_HQ, "signed", ("bh",), False)) == 1
    snapshot = tree_digest(prepared.snap)

    repo = backend["repo"]
    (repo / "mutated").write_text("a test's own change\n")
    git_hq.git(repo, "add", "mutated")
    git_hq.git(repo, "commit", "-qm", "mutate the restored copy")

    assert tree_digest(prepared.snap) == snapshot
    prepared.restore()  # what the next test's acquisition does
    assert tree_digest(prepared.live) == snapshot
