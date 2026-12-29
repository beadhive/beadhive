"""Nothing bh runs in a worktree writes over a file git ignores there (bh-mq1elp).

``git status`` does not show an ignored file, and reset, checkout, ``read-tree -u``, fast-forward
and rebase all replace one without a word when the tree they write tracks its path. Real git in a
tmp hive; every planted file holds a dummy value.

| Operation | Test |
|---|---|
| assign/claim re-pointing a stale child | ``*_re_point_*`` |
| container refresh (assign/claim, ``work refresh``) | ``*_refresh_*`` |
| shared-integration fast-forward of the local branch | ``*_shared_*`` |
| ``work refine``'s rebase | ``*_refine_*`` |
| What is no loss, or out of the way, blocks nothing | ``*_nothing_*``, ``*_holds_already*`` |
"""

from __future__ import annotations

import pytest
import typer
from tests.test_worktree import _ensure_hive, _git, _gitout

from beadhive import work, work_refine, work_shared_land, worktree, worktree_merge

MINE = "dummy-only-copy\n"
CONTAINER = "wt/bead/epic/mr-e"


def _commit(where, name, text="upstream\n", subject="feat: track it"):
    (where / name).parent.mkdir(parents=True, exist_ok=True)
    (where / name).write_text(text)
    _git("add", "-f", name, cwd=where)
    _git("commit", "-qm", subject, cwd=where)


def _plant(repo, tree, name, text=MINE, ignore="local.env"):
    (repo / ".git" / "info" / "exclude").write_text(ignore + "\n")
    (tree / name).parent.mkdir(parents=True, exist_ok=True)
    (tree / name).write_text(text)


def _said(capsys) -> str:
    captured = capsys.readouterr()
    return captured.out + captured.err


def _named(output: str, path: str) -> None:
    assert f"{path} (ignored, so git status does not show it)" in output, output
    assert "move it away or delete it" in output, output
    assert MINE.strip() not in output


def test_re_point_leaves_a_child_with_an_ignored_file_in_the_way(tmp_path, monkeypatch, capsys):
    cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _, target, _branch = worktree.ensure(cfg, "mr", "ag-1")
    head = _gitout("rev-parse", "HEAD", cwd=target)
    _plant(repo, target, "local.env")
    _commit(repo, "local.env")
    capsys.readouterr()

    worktree.ensure(cfg, "mr", "ag-1")

    assert (target / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "HEAD", cwd=target) == head
    _named(_said(capsys), "local.env")


def _seat(tmp_path, monkeypatch):
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    seat = tmp_path / "seat"
    _git("worktree", "add", "-q", "-b", CONTAINER, str(seat), "main", cwd=repo)
    return entry, repo, seat


def test_refresh_reports_the_seat_dirty_and_names_the_ignored_file(tmp_path, monkeypatch, capsys):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    head = _gitout("rev-parse", "HEAD", cwd=seat)
    _plant(repo, seat, "local.env")
    _commit(repo, "local.env")

    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty"
    assert (seat / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "HEAD", cwd=seat) == head
    _named(outcome.detail, "local.env")
    _named(_said(capsys), "local.env")


def test_nothing_ignored_and_untracked_upstream_blocks_a_refresh(tmp_path, monkeypatch):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    ignore = ".venv/\n__pycache__/\n*.log\nvendored/"
    for name in (".venv/lib/a.py", "pkg/__pycache__/a.pyc", "run.log", "vendored/x"):
        _plant(repo, seat, name, ignore=ignore)
    _git("init", "-q", "vendored", cwd=seat)
    # upstream tracks a neighbour inside an ignored directory: the same directory, another file
    _commit(repo, ".venv/keep.txt")
    _commit(repo, "pkg/a.py")

    assert worktree.refresh_container(entry, CONTAINER, "main").status == "refreshed"
    assert (seat / ".venv/lib/a.py").read_text() == MINE


def test_refresh_sees_an_ignored_file_inside_an_ignored_directory(tmp_path, monkeypatch):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    _plant(repo, seat, "cache/deep/mine.txt", ignore="cache/")
    _commit(repo, "cache/deep/mine.txt")

    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty" and "cache/deep/mine.txt" in outcome.detail
    assert (seat / "cache/deep/mine.txt").read_text() == MINE


def test_refresh_goes_on_over_an_ignored_file_that_holds_already_what_is_written(
    tmp_path, monkeypatch
):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    _plant(repo, seat, "local.env", "upstream\n")
    _commit(repo, "local.env")

    assert worktree.refresh_container(entry, CONTAINER, "main").status == "refreshed"


def test_the_same_content_is_still_refused_where_the_way_there_writes_something_else(
    tmp_path, monkeypatch
):
    """A checkout of ``base`` writes its bytes first, and a merge that then fails leaves them."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "local.env", "of-main\n")
    _git("checkout", "-qb", "incoming", cwd=repo)
    _commit(repo, "local.env", "upstream\n")
    _git("checkout", "-qb", "side", "main~1", cwd=repo)
    _plant(repo, repo, "local.env", "upstream\n")

    assert "local.env" in worktree_merge.merge_workspace_issue(repo, "main", "incoming")


def test_shared_fast_forward_refuses_before_it_touches_anything(tmp_path, monkeypatch, capsys):
    cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    bare, other = tmp_path / "origin.git", tmp_path / "other"
    _git("init", "-q", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    _git("remote", "add", "origin", str(bare), cwd=repo)
    _git("push", "-q", "origin", "main", cwd=repo)
    _git("clone", "-q", str(bare), str(other), cwd=tmp_path)
    _git("config", "user.email", "o@example.com", cwd=other)
    _git("config", "user.name", "o", cwd=other)
    _commit(other, "local.env")
    _git("push", "-q", "origin", "main", cwd=other)
    head = _gitout("rev-parse", "main", cwd=repo)
    _plant(repo, repo, "local.env")
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)

    with pytest.raises(typer.Exit):
        work_shared_land.sync_base(work, cfg, entry, "main")

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "main", cwd=repo) == head
    _named(_said(capsys), "local.env")


def test_refine_refuses_to_replay_over_a_file_an_earlier_commit_tracked(tmp_path, monkeypatch):
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _git("checkout", "-qb", "work", cwd=repo)
    _commit(repo, "a.txt", "1", "feat: a")
    _commit(repo, "local.env", subject="feat: env")
    _git("rm", "-q", "local.env", cwd=repo)
    _git("commit", "-qm", "fix: drop env", cwd=repo)
    _commit(repo, "a.txt", "2", "fixup! feat: a")
    _plant(repo, repo, "local.env")
    head = _gitout("rev-parse", "HEAD", cwd=repo)

    with pytest.raises(work.WorkError) as refused:
        work_refine.impl__apply_refine_rebase(work, entry, repo, "work", "main", True, [], [])

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "HEAD", cwd=repo) == head
    _named("\n".join(refused.value.messages), "local.env")
