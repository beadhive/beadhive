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
| The same content: a later abort or reset would remove it | ``*_same_content``, ``*_data_*`` |
| The tier's cleanup after its merge | ``*_tier_cleanup_*`` |
| ``hive retire``'s snapshot of a dirty branch | ``*_snapshot_*`` |
| What is out of the way blocks nothing | ``*_nothing_ignored_*``, ``*_out_of_the_way`` |
"""

from __future__ import annotations

import os
import shutil
from types import SimpleNamespace

import pytest
import typer
from tests.test_config_regenerate import GENERATOR
from tests.test_worktree import _ensure_hive, _git, _gitout

from beadhive import safety, work, work_refine, work_shared_land, worktree, worktree_merge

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


def test_a_name_that_is_not_utf_8_is_named_not_crashed_over(tmp_path, monkeypatch, capsys):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    name = os.fsdecode(b"caf\xe9.env")
    _plant(repo, seat, name, ignore="*.env")

    _commit(repo, "other.txt")
    assert worktree.refresh_container(entry, CONTAINER, "main").status == "refreshed"

    _commit(repo, name)
    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty" and "caf\\xe9.env" in outcome.detail
    assert (seat / name).read_text() == MINE
    assert "caf\\xe9.env" in _said(capsys)


def test_refresh_sees_an_ignored_file_inside_an_ignored_directory(tmp_path, monkeypatch):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    _plant(repo, seat, "cache/deep/mine.txt", ignore="cache/")
    _commit(repo, "cache/deep/mine.txt")

    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty" and "cache/deep/mine.txt" in outcome.detail
    assert (seat / "cache/deep/mine.txt").read_text() == MINE


# ---- the same content is still refused: once tracked, a later abort or reset removes the file ----


def _conflicting(tmp_path, monkeypatch):
    """``main`` and ``incoming`` conflict in ``log.txt``; ``incoming`` also tracks ``local.env``,
    which ``main`` holds as an ignored file with the same content."""
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "log.txt", "0\n")
    _git("checkout", "-qb", "incoming", cwd=repo)
    _commit(repo, "local.env")
    _commit(repo, "log.txt", "incoming\n")
    _git("checkout", "-q", "main", cwd=repo)
    _commit(repo, "log.txt", "main\n")
    _plant(repo, repo, "local.env", "upstream\n")
    return entry, repo


def test_a_merge_that_would_abort_is_refused_over_the_same_content(tmp_path, monkeypatch):
    entry, repo = _conflicting(tmp_path, monkeypatch)

    with pytest.raises(worktree.MergePreconditionError, match="local.env"):
        worktree_merge.merge_no_ff(entry, "incoming", "main")

    assert (repo / "local.env").read_text() == "upstream\n"


def test_a_merge_that_could_be_undone_is_refused_over_the_same_content(tmp_path, monkeypatch):
    """A red re-validation resets the merge away, and with it what the merge made tracked."""
    _cfg, entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _git("checkout", "-qb", "incoming", cwd=repo)
    _commit(repo, "local.env")
    _git("checkout", "-q", "main", cwd=repo)
    head = _gitout("rev-parse", "HEAD", cwd=repo)
    _plant(repo, repo, "local.env", "upstream\n")

    with pytest.raises(worktree.MergePreconditionError, match="local.env"):
        worktree_merge.merge_no_ff(entry, "incoming", "main")

    assert _gitout("rev-parse", "HEAD", cwd=repo) == head
    assert (repo / "local.env").read_text() == "upstream\n"


def test_a_refresh_that_would_abort_is_refused_over_the_same_content(tmp_path, monkeypatch):
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    _commit(seat, "log.txt", "seat\n")
    _commit(repo, "log.txt", "main\n")
    _commit(repo, "local.env")
    _plant(repo, seat, "local.env", "upstream\n")

    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty" and "local.env" in outcome.detail
    assert (seat / "local.env").read_text() == "upstream\n"


def _hidden_data(seat):
    (seat / "data").mkdir()
    (seat / "data/.gitignore").write_text("*\n")
    (seat / "data/only-copy.db").write_text(MINE)


def test_a_refresh_keeps_a_directory_that_hides_itself_when_upstream_tracks_its_data_rule(
    tmp_path, monkeypatch
):
    """Overwritten, ``data/.gitignore`` would be removed by the abort, and the cleanup after it
    would see the rest of ``data/`` as output of the merge."""
    entry, repo, seat = _seat(tmp_path, monkeypatch)
    entry["work"] = {"conflict": {"regenerate": [GENERATOR]}}
    _commit(seat, "log.txt", "seat\n")
    _commit(repo, "log.txt", "main\n")
    _commit(repo, "data/.gitignore", "*\n")
    _hidden_data(seat)

    outcome = worktree.refresh_container(entry, CONTAINER, "main")

    assert outcome.status == "dirty" and "data/.gitignore" in outcome.detail
    assert (seat / "data/.gitignore").read_text() == "*\n"
    assert (seat / "data/only-copy.db").read_text() == MINE


@pytest.mark.parametrize("ignore", ["", "data/\n"], ids=["hides-itself", "excluded"])
def test_the_tier_cleanup_removes_only_what_appeared_since_the_merge(tmp_path, monkeypatch, ignore):
    _entry, repo, seat = _seat(tmp_path, monkeypatch)
    (repo / ".git" / "info" / "exclude").write_text(ignore)
    _hidden_data(seat)
    head = _gitout("rev-parse", "HEAD", cwd=seat)
    tier = worktree._TierSeat({}, seat, CONTAINER, head, head, worktree._untracked(seat))
    # what a regenerate command might do: drop the rule that hid the data, and leave output
    (seat / "data/.gitignore").unlink()
    (seat / "out/deep").mkdir(parents=True)
    (seat / "out/deep/made.txt").write_text("output")
    (seat / "made.txt").write_text("output")

    clean = worktree._tier_cleanup(tier)

    assert (seat / "data/only-copy.db").read_text() == MINE
    assert not (seat / "out").exists() and not (seat / "made.txt").exists()
    assert clean == bool(ignore)  # unhidden, the kept data is named as dirt, not removed


def test_the_tier_never_stages_a_file_that_was_there_before_the_merge(tmp_path, monkeypatch):
    """A rule may hide it no longer by the end of the run; staged, a failed tier resets it away."""
    _entry, _repo, seat = _seat(tmp_path, monkeypatch)
    _hidden_data(seat)
    head = _gitout("rev-parse", "HEAD", cwd=seat)
    tier = worktree._TierSeat({}, seat, CONTAINER, head, head, worktree._untracked(seat))
    staged: list = []
    run = SimpleNamespace(run=lambda: (("gen", "data/only-copy.db"),), stage=staged.append)

    with pytest.raises(worktree._TierAbort, match="data/only-copy.db"):
        worktree._tier_bubble(tier, "subject", run)

    assert not staged


def test_a_retire_snapshot_refuses_before_it_writes_over_an_ignored_file(tmp_path, monkeypatch):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "local.env", "of-main\n")
    _git("rm", "-q", "--cached", "local.env", cwd=repo)
    _plant(repo, repo, "local.env")
    head = _gitout("rev-parse", "HEAD", cwd=repo)
    status = _gitout("status", "--porcelain", cwd=repo)

    with pytest.raises(RuntimeError) as refused:
        safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "HEAD", cwd=repo) == head
    assert _gitout("status", "--porcelain", cwd=repo) == status
    assert _gitout("branch", "--list", "wip/x", cwd=repo) == ""
    _named(str(refused.value), "local.env")


def test_a_retire_snapshot_goes_on_past_ignored_files_out_of_the_way(tmp_path, monkeypatch):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _plant(repo, repo, "local.env")
    (repo / "new.txt").write_text("wip")

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("show", "wip/x:new.txt", cwd=repo) == "wip"
    assert _gitout("status", "--porcelain", cwd=repo) == ""


def _replaced_by_folder(repo, kind):
    """``data`` tracked as a link or a file, ignored as a folder, and now a folder."""
    (repo / ".gitignore").write_text("data/\n")
    if kind == "link":
        (repo / "data").symlink_to("elsewhere")
    else:
        (repo / "data").write_text("tracked")
    _git("add", "-f", ".gitignore", "data", cwd=repo)
    _git("commit", "-qm", "feat: data", cwd=repo)
    (repo / "data").unlink()
    (repo / "data").mkdir()


@pytest.mark.parametrize("kind", ["link", "file"])
def test_a_retire_snapshot_refuses_over_a_folder_in_place_of_a_tracked_path(
    tmp_path, monkeypatch, kind
):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _replaced_by_folder(repo, kind)
    (repo / "data/results.csv").write_text(MINE)

    with pytest.raises(RuntimeError) as refused:
        safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (repo / "data/results.csv").read_text() == MINE
    assert _gitout("branch", "--list", "wip/x", cwd=repo) == ""
    _named(str(refused.value), "data/results.csv")
    assert "collides with the incoming merge" not in str(refused.value)


@pytest.mark.parametrize("below", ["", "deep"], ids=["the-folder", "inside-it"])
def test_a_retire_snapshot_refuses_over_a_repository_in_place_of_a_tracked_path(
    tmp_path, monkeypatch, below
):
    """Not ignored: a commit would still hold only the repository's HEAD, not its files."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "data", "tracked")
    (repo / "data").unlink()
    nested = repo / "data" / below
    nested.mkdir(parents=True)
    _git("init", "-q", cwd=nested)
    _git("config", "user.email", "n@example.com", cwd=nested)
    _git("config", "user.name", "n", cwd=nested)
    _commit(nested, "work.txt", MINE)

    with pytest.raises(RuntimeError, match="data"):
        safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (nested / "work.txt").read_text() == MINE


def _own_repository(at):
    at.mkdir(parents=True)
    _git("init", "-q", cwd=at)
    _git("config", "user.email", "n@example.com", cwd=at)
    _git("config", "user.name", "n", cwd=at)
    _commit(at, "work.txt", MINE)


@pytest.mark.parametrize(
    ("before", "after", "below"),
    [
        (("rm", "-q", "--cached", "data"), None, ""),
        (("rm", "-q", "data"), None, ""),
        (("rm", "-q", "--cached", "data"), None, "deep"),
        (("rm", "-q", "data"), None, "deep"),
        (None, "add", ""),
        (None, "add, then edit", "deep"),
        (("mv", "data", "moved"), None, ""),
    ],
    ids=["rm-cached", "rm", "rm-cached-deep", "rm-deep", "added", "added-deep-edit", "mv"],
)
def test_a_retire_snapshot_refuses_over_a_repository_once_the_index_knows(
    tmp_path, monkeypatch, before, after, below
):
    """The switch back writes the files of ``HEAD``, whatever has been staged since."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "data", "tracked")
    if before:
        _git(*before, cwd=repo)
    (repo / "data").unlink(missing_ok=True)
    nested = repo / "data" / below
    _own_repository(nested)
    if after:
        _git("add", "-A", cwd=repo)
    if after == "add, then edit":
        (nested / "later.txt").write_text(MINE)

    with pytest.raises(RuntimeError, match="cannot snapshot.*: data"):
        safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (nested / "work.txt").read_text() == MINE
    assert _gitout("branch", "--list", "wip/x", cwd=repo) == ""


def test_a_retire_snapshot_is_not_stopped_by_a_submodule_dropped_from_the_index(
    tmp_path, monkeypatch
):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    library = tmp_path / "library"
    _own_repository(library)
    _git(
        "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "sub", cwd=repo
    )
    _git("commit", "-qm", "feat: sub", cwd=repo)
    _git("rm", "-q", "--cached", "sub", cwd=repo)
    (repo / "wip.txt").write_text("wip")

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (repo / "sub/work.txt").read_text() == MINE


def test_a_retire_snapshot_of_staged_and_unstaged_work_goes_on(tmp_path, monkeypatch):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    for name in ("gone.txt", "old.txt", "dir/inner.txt", "edited.txt"):
        _commit(repo, name, f"{name}\n")
    _plant(repo, repo, ".venv/lib/a.py", ignore=".venv/")
    _git("rm", "-q", "gone.txt", cwd=repo)
    _git("mv", "old.txt", "new.txt", cwd=repo)
    (repo / "dir/inner.txt").unlink()
    (repo / "dir").rmdir()
    (repo / "dir").write_text("now a file")
    (repo / "edited.txt").write_text("wip")

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert _gitout("show", "wip/x:dir", cwd=repo) == "now a file"
    assert _gitout("show", "wip/x:edited.txt", cwd=repo) == "wip"
    assert (repo / ".venv/lib/a.py").read_text() == MINE


def _tracked_folder(repo, *names):
    for name in names:
        _commit(repo, name, "tracked")
    _git("rm", "-q", "-r", names[0].split("/")[0], cwd=repo)


def _refused_untouched(repo, match):
    head = _gitout("rev-parse", "HEAD", cwd=repo)
    status = _gitout("status", "--porcelain", cwd=repo)

    with pytest.raises(RuntimeError, match=match):
        safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert _gitout("rev-parse", "HEAD", cwd=repo) == head
    assert _gitout("status", "--porcelain", cwd=repo) == status
    assert _gitout("branch", "--show-current", cwd=repo) == "main"
    assert _gitout("branch", "--list", "wip/x", cwd=repo) == ""


@pytest.mark.parametrize("ignore", ["x", ""], ids=["ignored", "not-ignored"])
@pytest.mark.parametrize(
    ("tracked", "at"),
    [
        (("data/x",), "data"),
        (("data/deep/x",), "data"),
        (("data/deep/x",), "data/deep"),
        (("data/x", "data/y", "data/deep/z"), "data"),
    ],
    ids=["folder", "two-deep", "the-inner-folder", "several-files"],
)
def test_a_retire_snapshot_refuses_over_a_tracked_folder_that_is_now_a_repository(
    tmp_path, monkeypatch, tracked, at, ignore
):
    """No path of ``HEAD`` is a folder here: its files would be written into the repository."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _tracked_folder(repo, *tracked)
    _own_repository(repo / at)
    mine = repo / tracked[0]
    _plant(repo, repo, tracked[0], ignore=ignore)

    _refused_untouched(repo, rf"cannot snapshot.*: {at} \(a git repository")

    assert mine.read_text() == MINE


def test_a_retire_snapshot_refuses_over_an_ignored_file_below_a_left_behind_repository_link(
    tmp_path, monkeypatch
):
    """The index still has the folder as a repository after its ``.git`` is gone."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _tracked_folder(repo, "data/x")
    _own_repository(repo / "data")
    _git("add", "-A", cwd=repo)
    shutil.rmtree(repo / "data/.git")
    _plant(repo, repo, "data/x", ignore="x")

    _refused_untouched(repo, "cannot snapshot.*: data ")

    assert (repo / "data/x").read_text() == MINE


def test_a_retire_snapshot_leaves_submodules_and_ignored_repositories_alone(tmp_path, monkeypatch):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    library = tmp_path / "library"
    _own_repository(library)
    _commit(repo, "dir/inner.txt", "tracked")
    _git(
        "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "sub", cwd=repo
    )
    _git("commit", "-qm", "feat: sub", cwd=repo)
    (repo / ".git" / "info" / "exclude").write_text("vendored/\n")
    _own_repository(repo / "vendored")
    _own_repository(repo / "dir/vendored")
    (repo / "sub/work.txt").write_text("dirty in the submodule")
    (repo / "dir/inner.txt").write_text("wip")

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert _gitout("show", "wip/x:dir/inner.txt", cwd=repo) == "wip"
    assert (repo / "sub/work.txt").read_text() == "dirty in the submodule"
    assert (repo / "vendored/work.txt").read_text() == MINE
    assert (repo / "dir/vendored/work.txt").read_text() == MINE


def _recursing_submodule(tmp_path, monkeypatch):
    """A repo with ``submodule.recurse`` on; ``sub`` tracks ``a.txt`` and ``b.txt``."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    library = tmp_path / "library"
    _own_repository(library)
    _commit(library, "a.txt", "one")
    _commit(library, "b.txt", "one")
    _git(
        "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "sub", cwd=repo
    )
    _git("commit", "-qm", "feat: sub", cwd=repo)
    _git("config", "submodule.recurse", "true", cwd=repo)
    _git("config", "user.email", "n@example.com", cwd=repo / "sub")
    _git("config", "user.name", "n", cwd=repo / "sub")
    return repo


def test_a_retire_snapshot_leaves_an_edit_in_a_submodule_that_has_a_new_commit(
    tmp_path, monkeypatch
):
    repo = _recursing_submodule(tmp_path, monkeypatch)
    _commit(repo / "sub", "a.txt", "two")
    (repo / "sub/b.txt").write_text(MINE)

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (repo / "sub/b.txt").read_text() == MINE


def test_a_retire_snapshot_leaves_a_file_a_submodule_stopped_tracking(tmp_path, monkeypatch):
    repo = _recursing_submodule(tmp_path, monkeypatch)
    module = repo / "sub"
    _git("rm", "-q", "--cached", "b.txt", cwd=module)
    (module / ".gitignore").write_text("b.txt\n")
    _git("add", ".gitignore", cwd=module)
    _git("commit", "-qm", "chore: stop tracking b", cwd=module)
    (module / "b.txt").write_text(MINE)

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (module / "b.txt").read_text() == MINE


def test_a_retire_snapshot_goes_on_once_the_named_repository_is_gone(tmp_path, monkeypatch):
    """The index still lists a repository that was moved away, as the message asked."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "data", "tracked")
    (repo / "data").unlink()
    _own_repository(repo / "data/deep")
    _git("add", "-A", cwd=repo)
    _refused_untouched(repo, "cannot snapshot.*: data/deep ")

    (repo / "data/deep").rename(tmp_path / "moved-away")
    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert (tmp_path / "moved-away/work.txt").read_text() == MINE
    assert (repo / "data").read_text() == "tracked"


def test_a_retire_snapshot_takes_a_file_that_is_not_ignored(tmp_path, monkeypatch):
    """``add -A`` commits it, so the switch back loses nothing: no reason to refuse."""
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "kept.txt", "of-main\n")
    _git("rm", "-q", "--cached", "kept.txt", cwd=repo)
    (repo / "kept.txt").write_text(MINE)

    safety._snapshot_dirty_branch(str(repo), "main", "wip/x", False, False)

    assert _gitout("show", "wip/x:kept.txt", cwd=repo) == MINE.strip()


def test_a_retire_snapshot_dry_run_announces_the_refusal(tmp_path, monkeypatch):
    _cfg, _entry, repo = _ensure_hive(tmp_path, monkeypatch)
    _commit(repo, "local.env", "of-main\n")
    _git("rm", "-q", "--cached", "local.env", cwd=repo)
    _plant(repo, repo, "local.env")

    pushed, actions = safety._snapshot_dirty_branch(str(repo), "main", "wip/x", True, True)

    assert not pushed
    assert len(actions) == 1 and actions[0].startswith("would refuse: cannot snapshot")
    _named(actions[0], "local.env")


def test_the_tier_cleanup_removes_nothing_when_the_seat_could_not_be_listed(tmp_path, monkeypatch):
    _entry, _repo, seat = _seat(tmp_path, monkeypatch)
    head = _gitout("rev-parse", "HEAD", cwd=seat)
    (tmp_path / "no-repo").mkdir()
    before = worktree._untracked(tmp_path / "no-repo")
    (seat / "made.txt").write_text(MINE)

    clean = worktree._tier_cleanup(worktree._TierSeat({}, seat, CONTAINER, head, head, before))

    assert before is None and not clean
    assert (seat / "made.txt").read_text() == MINE


def _shared_behind(tmp_path, monkeypatch):
    """A shared hive whose origin has one commit more than ``main``: it tracks ``local.env``,
    which ``main``'s checkout holds as an ignored file."""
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
    return cfg, entry, repo, head


def test_shared_fast_forward_refuses_before_it_touches_anything(tmp_path, monkeypatch, capsys):
    cfg, entry, repo, head = _shared_behind(tmp_path, monkeypatch)

    with pytest.raises(typer.Exit):
        work_shared_land.sync_base(work, cfg, entry, "main")

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "main", cwd=repo) == head
    _named(_said(capsys), "local.env")


def test_shared_fast_forward_keeps_a_file_that_appears_after_the_check(tmp_path, monkeypatch):
    cfg, entry, repo, head = _shared_behind(tmp_path, monkeypatch)
    monkeypatch.setattr(worktree, "merge_workspace_issue", lambda *args, **kwargs: "")

    with pytest.raises(typer.Exit):
        work_shared_land.sync_base(work, cfg, entry, "main")

    assert (repo / "local.env").read_text() == MINE
    assert _gitout("rev-parse", "main", cwd=repo) == head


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
