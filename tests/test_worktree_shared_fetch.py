"""Shared-integration provisioning forks from the freshly fetched origin tip (bh-fk2xdd).

Every remote here is a scratch bare repo under tmp_path; nothing touches a real origin."""

from __future__ import annotations

import pytest
import typer
from tests.test_worktree import _ensure_hive, _git, _gitout

from beadhive import work_logic, worktree


def _bare_origin(tmp_path, repo):
    bare = tmp_path / "origin.git"
    _git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    _git("remote", "add", "origin", str(bare), cwd=repo)
    _git("push", "-q", "origin", "main", cwd=repo)
    return bare


def _advance_origin(tmp_path, bare, name="up.txt"):
    """Land a commit on the bare origin from a second clone; return its sha."""
    other = tmp_path / "other"
    _git("clone", "-q", str(bare), str(other), cwd=tmp_path)
    _git("config", "user.email", "o@example.com", cwd=other)
    _git("config", "user.name", "o", cwd=other)
    (other / name).write_text("origin work")
    _git("add", name, cwd=other)
    _git("commit", "-qm", "feat(up): origin advance", cwd=other)
    _git("push", "-q", "origin", "main", cwd=other)
    return _gitout("rev-parse", "HEAD", cwd=other)


@pytest.fixture
def shared(monkeypatch):
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)


def test_shared_claim_forks_from_origin_tip_when_local_main_is_behind(
    tmp_path, monkeypatch, shared
):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    bare = _bare_origin(tmp_path, repo)
    tip = _advance_origin(tmp_path, bare)
    assert _gitout("rev-parse", "main", cwd=repo) != tip  # local main is stale

    _, target, br = worktree.ensure(cfg, "mr", "ag-1")

    assert _gitout("rev-parse", "HEAD", cwd=target) == tip
    assert (target / "up.txt").read_text() == "origin work"
    assert _gitout("rev-parse", "main", cwd=repo) != tip  # local main untouched


def test_shared_fetch_failure_refuses_and_provisions_nothing(tmp_path, monkeypatch, shared, capsys):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    bare = _bare_origin(tmp_path, repo)
    import shutil

    shutil.rmtree(bare)

    with pytest.raises(typer.Exit):
        worktree.ensure(cfg, "mr", "ag-1")

    err = capsys.readouterr().err
    assert "fetching origin/main failed" in err
    assert "stale local main" in err
    _, _, target, br = worktree.locate(cfg, "mr", bead="ag-1")
    assert not target.exists()
    assert not worktree._branch_exists(repo, br)


def test_local_mode_ignores_origin_and_forks_from_local_main(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    bare = _bare_origin(tmp_path, repo)
    tip = _advance_origin(tmp_path, bare)
    local_main = _gitout("rev-parse", "main", cwd=repo)

    _, target, _ = worktree.ensure(cfg, "mr", "ag-1")

    assert _gitout("rev-parse", "HEAD", cwd=target) == local_main != tip


def test_shared_detection_fails_closed_to_local(tmp_path, monkeypatch):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    assert worktree.shared_integration_active(cfg, entry) is False  # default mode is local

    def boom(*a, **k):
        raise RuntimeError("unresolvable")

    monkeypatch.setattr("beadhive.guard.shared_integration", boom)
    assert worktree.shared_integration_active(cfg, entry) is False


def test_shared_container_refresh_keeps_subject_and_parent_order(tmp_path, monkeypatch, shared):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    bare = _bare_origin(tmp_path, repo)
    _, seat, br = worktree.ensure(cfg, "mr", "ag-epic", kind="epic")
    (seat / "mol.txt").write_text("container work")
    _git("add", "mol.txt", cwd=seat)
    _git("commit", "-qm", "feat(mol): container-only commit", cwd=seat)
    container_before = _gitout("rev-parse", "HEAD", cwd=seat)
    tip = _advance_origin(tmp_path, bare)

    source = worktree.shared_remote_ref(cfg, entry)
    assert source == "origin/main"
    worktree.refresh_container(entry, br, "main", source)

    assert _gitout("log", "-1", "--format=%s", cwd=seat) == (
        "chore(merge): refresh wt/bead/epic/ag-epic from main"
    )
    assert _gitout("rev-parse", "HEAD^1", cwd=seat) == container_before
    assert _gitout("rev-parse", "HEAD^2", cwd=seat) == tip
    # the lifecycle audit accepts a refresh whose second parent is the fetched origin tip
    row = {
        "sha": _gitout("rev-parse", "HEAD", cwd=seat),
        "subject": _gitout("log", "-1", "--format=%s", cwd=seat),
        "parents": _gitout("log", "-1", "--format=%P", cwd=seat).split(),
    }
    assert work_logic._refresh_identity_errors(entry, row, br, "main") == []
