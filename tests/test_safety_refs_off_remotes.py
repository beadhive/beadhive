"""``assess_retire`` sees commits that only a tag, note or other ref reaches (bh-67gav6): retire,
reclaim and the archive prune all ask it."""

from __future__ import annotations

from pathlib import Path

import pytest

from beadhive.safety import RetireVerdict, assess_retire
from test_hive_archive import _make_archived_repo
from test_work import _git
from test_worktree_submodules import _commit_in

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

PLANTED = "planted-dummy-value"


def _aside(clone: Path) -> str:
    """One commit no branch and no remote has; the clone is left where it was."""
    _commit_in(clone)
    sha = _git("rev-parse", "HEAD", cwd=clone).stdout.strip()
    _git("reset", "-q", "--hard", "HEAD~1", cwd=clone)
    return sha


def _local_tag(clone: Path) -> str:
    _git("tag", "keepme", _aside(clone), cwd=clone)
    return "tag 'keepme' reaches 1 commit(s) on no remote branch"


def _custom_ref(clone: Path) -> str:
    _git("update-ref", "refs/keep/mine", _aside(clone), cwd=clone)
    return "ref 'refs/keep/mine' reaches 1 commit(s)"


def _note(clone: Path) -> str:
    _git("notes", "add", "-m", PLANTED, cwd=clone)
    return "ref 'refs/notes/commits' reaches 1 commit(s)"


def _replace(clone: Path) -> str:
    sha = _aside(clone)
    _git("replace", "HEAD", sha, cwd=clone)
    return "ref 'refs/replace/"


@pytest.fixture
def clone(tmp_path) -> Path:
    made = _make_archived_repo(tmp_path / "clones", "github", "myorg", "tagged")
    _git("config", "user.email", "test@ws.dev", cwd=made)
    _git("config", "user.name", "WS Test", cwd=made)
    return made


@pytest.mark.parametrize("plant", [_local_tag, _custom_ref, _note, _replace])
def test_a_ref_reaching_unpushed_commits_needs_backup(clone, plant):
    named = plant(clone)

    result = assess_retire(clone)

    assert result.verdict == RetireVerdict.NEEDS_BACKUP
    assert any(named in reason for reason in result.reasons), result.reasons


def _annotated_on_pushed(clone: Path) -> None:
    _git("tag", "-a", "-m", "release", "v1", cwd=clone)


def _light_on_pushed(clone: Path) -> None:
    _git("tag", "light", cwd=clone)


def _bh_bookkeeping(clone: Path) -> None:
    _git("update-ref", "refs/bh/heartbeat/frame", _aside(clone), cwd=clone)


@pytest.mark.parametrize("plant", [_annotated_on_pushed, _light_on_pushed, _bh_bookkeeping])
def test_a_tag_on_a_pushed_commit_and_bh_refs_leave_it_safe(clone, plant):
    plant(clone)

    result = assess_retire(clone)

    assert result.verdict == RetireVerdict.SAFE, result.reasons
