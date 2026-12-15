"""`work.validation_remote` -> `work.validation_routing` (bh-dc5ova).

The old key keeps working, and the routing table the migration runbook documents produces the same
push as the old lane for the same candidate: same validate ref, same wrapper commit, same request
file. The runbook's own YAML blocks are the fixture, so the doc cannot drift from the test.
Offline: a real git repository and a local bare remote; no network and no `gh`.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from ruamel.yaml import YAML

from beadhive.bootstrap import validation_routing as routing
from beadhive.modules.config.contracts import RemoteValidationConfig, ValidationRoutingConfig
from beadhive.modules.work.application import advisory_lane, remote_backend_gh
from beadhive.modules.work.application.remote_backend_routed import (
    EntryPushConfig,
    RoutedGhActionsBackend,
)
from beadhive.modules.work.application.validation_router import Candidate, RoutedGate
from beadhive.modules.work.domain.remote_validation import REQUEST_PATH

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.reads_repo(paths=["docs/runbooks/validation-routing-migration.md"])
DOC = ROOT / "docs" / "runbooks" / "validation-routing-migration.md"
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _block(name: str) -> dict:
    """The YAML fence of the runbook whose info string is ``yaml <name>``."""
    match = re.search(rf"```yaml {name}\n(.*?)```", DOC.read_text(), re.S)
    assert match is not None, f"{DOC} has no ```yaml {name} block"
    return YAML(typ="safe").load(match.group(1))["work"]


def sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **ENV},
    ).stdout.strip()


def _clone(tmp_path: Path, name: str) -> tuple[Path, Path]:
    """A repository with one commit and an empty bare remote."""
    work = tmp_path / name
    work.mkdir()
    sh(work, "init", "-q", "-b", "main")
    sh(work, "config", "commit.gpgsign", "false")
    (work / "a.txt").write_text("a\n")
    sh(work, "add", "a.txt")
    env = {
        **ENV,
        "GIT_AUTHOR_DATE": "2026-12-14T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-12-14T00:00:00Z",
    }
    subprocess.run(
        ["git", "-C", str(work), "commit", "-q", "-m", "feat: c"],
        check=True,
        env={**os.environ, **env},
    )
    bare = tmp_path / f"{name}.git"
    sh(tmp_path, "init", "-q", "--bare", str(bare))
    return work, bare


@pytest.fixture
def old_section() -> dict:
    return _block("migration-before")["validation_remote"]


@pytest.fixture
def new_section() -> dict:
    return _block("migration-after")["validation_routing"]


def test_the_documented_table_is_valid_and_equals_the_old_section_field_for_field(
    old_section, new_section
):
    old = RemoteValidationConfig.model_validate(old_section)
    table = ValidationRoutingConfig.model_validate(new_section)
    assert old.problems() == []
    assert table.problems(validation_remote_enabled=False, catalog=old.keys) == []
    (entry, local) = table.backends
    assert (entry.name, entry.type, entry.dispatch) == ("gh-actions", "gh-actions", "candidate-ref")
    assert local.type == "local"
    assert entry.repository == old.repository
    assert entry.accepts.keys == old.keys
    assert entry.shards == old.shards
    assert entry.max_parallel == old.max_parallel
    assert entry.ref_prefix == old.ref_prefix
    assert entry.prune_after_days == old.prune_after_days
    for name in (
        "prune_interval_hours",
        "git_timeout_seconds",
        "push_timeout_seconds",
        "gh_timeout_seconds",
    ):
        assert getattr(entry, name) == getattr(old, name), name
    assert table.advisory_shadow is True  # the table behaves like the landed lane


def test_both_enabled_is_refused_and_each_alone_is_accepted(old_section, new_section):
    table = ValidationRoutingConfig.model_validate(new_section)
    (both,) = table.problems(validation_remote_enabled=True)
    assert "both enabled" in both
    assert table.problems(validation_remote_enabled=False) == []
    assert RemoteValidationConfig.model_validate(old_section).problems() == []


def test_the_old_key_alone_keeps_the_old_lane_and_builds_no_router(old_section):
    cfg = {"work": {"validation_remote": old_section}}
    assert routing.routing_table(cfg, {}).enabled is False

    def refuse(*_a, **_k):  # nothing about the hive may even be read
        raise AssertionError("routing off must read nothing")

    router = routing.gate_router(
        cfg,
        {},
        phase="submit",
        target_ref=None,
        settings=refuse,
        keys=[],
        catalog={},
        store_advisory=refuse,
        durations=None,
        echo=refuse,
        warn=refuse,
    )
    assert router is None


def test_the_old_lane_and_the_documented_table_push_the_same_ref_and_wrapper(
    tmp_path, old_section, new_section, monkeypatch
):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    old_repo, old_bare = _clone(tmp_path, "old")
    new_repo, new_bare = _clone(tmp_path, "new")
    commit = sh(old_repo, "rev-parse", "HEAD")
    assert sh(new_repo, "rev-parse", "HEAD") == commit  # same candidate, byte for byte
    tree = sh(old_repo, "rev-parse", "HEAD^{tree}")

    old = RemoteValidationConfig.model_validate(old_section)
    lane = advisory_lane.kick_off(
        old,
        bead="bh-x1",
        commit=commit,
        tree=tree,
        requester="dev/t",
        runs_dir=tmp_path / "runs",
        backend=lambda: remote_backend_gh.GhActionsBackend(
            config=old,
            repo=old_repo,
            workdir=tmp_path / "w1",
            remote=str(old_bare),
            clock=lambda: NOW,
        ),
    )
    assert lane.warnings == () and lane.run is not None

    entry = ValidationRoutingConfig.model_validate(new_section).backend("gh-actions")
    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry),
        repo=new_repo,
        workdir=tmp_path / "w2",
        remote=str(new_bare),
        clock=lambda: NOW,
    )
    # The router's own request builder, for the candidate the gate validates.
    stand_in = SimpleNamespace(
        candidate=Candidate(tree=tree, commit=commit, bead="bh-x1", requester="dev/t")
    )
    request = RoutedGate._request(stand_in, entry, list(old.keys))
    ref = backend.submit(request)

    assert ref.ref == lane.run.ref.ref
    assert ref.head_sha == lane.run.ref.head_sha  # the wrapper commit W is identical
    assert ref.backend == lane.run.ref.backend == "gh-actions"
    for bare, expected in ((old_bare, lane.run.ref), (new_bare, ref)):
        assert sh(bare, "for-each-ref", "--format=%(refname) %(objectname)").splitlines() == [
            f"{expected.ref} {expected.head_sha}"
        ]
        assert sh(bare, "show", f"{expected.head_sha}:{REQUEST_PATH}") == sh(
            old_bare, "show", f"{lane.run.ref.head_sha}:{REQUEST_PATH}"
        )
