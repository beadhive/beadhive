"""``bh hive archive prune`` keeps an archive that holds work found nowhere else, or whose check
cannot finish (bh-67gav6).  Every archive here is a disposable clone under a planted home."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import archive
from beadhive.adapters import dolt_offline
from beadhive.cli import app
from test_hive_archive import _cli_prune_env, _make_archived_repo
from test_safety_refs_off_remotes import _aside, _custom_ref, _local_tag, _note, _replace
from test_work import _git
from test_worktree_submodules import SUB, _add_submodule, _commit_in

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

PLANTED = "planted-dummy-value"


@pytest.fixture
def adir(monkeypatch, tmp_path) -> Path:
    return _cli_prune_env(monkeypatch, tmp_path)


def _clone(adir: Path, repo: str) -> Path:
    clone = _make_archived_repo(adir, "github", "myorg", repo)
    _git("config", "user.email", "test@ws.dev", cwd=clone)
    _git("config", "user.name", "WS Test", cwd=clone)
    return clone


def _ignore(clone: Path, *patterns: str) -> None:
    (clone / ".git" / "info" / "exclude").write_text("".join(f"{p}\n" for p in patterns))


def _ignored_env(clone: Path) -> str:
    _ignore(clone, ".env")
    (clone / ".env").write_text(PLANTED)
    return f".env ({len(PLANTED)} bytes)"


def _ignored_database(clone: Path) -> str:
    _ignore(clone, "data/")
    (clone / "data").mkdir()
    (clone / "data" / "local.sqlite3").write_text(PLANTED)
    return "data/local.sqlite3"


def _untracked(clone: Path) -> str:
    (clone / "notes.txt").write_text(PLANTED)
    return f"notes.txt ({len(PLANTED)} bytes)"


def _modified(clone: Path) -> str:
    (clone / "file.txt").write_text(PLANTED)
    return f"file.txt ({len(PLANTED)} bytes)"


def _hidden_edit(clone: Path) -> str:
    _git("update-index", "--assume-unchanged", "file.txt", cwd=clone)
    (clone / "file.txt").write_text(PLANTED)
    return "hidden from git status"


def _unpushed(clone: Path) -> str:
    _commit_in(clone)
    return "branch 'main' has 1 commit(s) on no remote branch"


def _stash(clone: Path) -> str:
    (clone / "file.txt").write_text(PLANTED)
    _git("stash", "push", "-q", cwd=clone)
    return "1 stash entry"


def _submodule(clone: Path) -> str:
    _add_submodule(clone)
    _git("push", "-q", "origin", "main", cwd=clone)
    _commit_in(clone / SUB)
    _git("checkout", "-q", "HEAD~1", cwd=clone / SUB)
    # the helper puts the submodule's remote beside the clone's parent: inside the archive here
    made = clone.parent.parent / f"remotes-{clone.name}"
    made.rename(clone.parents[3] / made.name)
    return f"the submodule {SUB} holds"


def _leftover_worktree(clone: Path) -> str:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    _commit_in(tree)
    return f"the detached HEAD of {tree} has 1 commit(s) on no remote branch"


def _leftover_staged(clone: Path) -> str:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    (tree / "file.txt").write_text(PLANTED)
    _git("add", "file.txt", cwd=tree)
    (tree / "file.txt").write_text("changed again since")
    return "has staged versions that are not on its disk, kept only in this clone: file.txt"


def _leftover_staged_mode(clone: Path) -> str:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    _git("update-index", "--chmod=+x", "file.txt", cwd=tree)
    return "has staged versions that are not on its disk, kept only in this clone: file.txt"


def _leftover_staged_link(clone: Path) -> str:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    (tree / "link").symlink_to("file.txt")
    _git("add", "link", cwd=tree)
    (tree / "link").unlink()
    (tree / "link").symlink_to("elsewhere")
    return "kept only in this clone: link"


HOLDS = [
    _leftover_staged,
    _leftover_staged_mode,
    _leftover_staged_link,
    _local_tag,
    _custom_ref,
    _note,
    _replace,
    _leftover_worktree,
    _ignored_env,
    _ignored_database,
    _untracked,
    _modified,
    _hidden_edit,
    _unpushed,
    _stash,
    _submodule,
]


def _not_a_clone(clone: Path) -> str:
    (clone / ".git").rename(clone / "moved-aside")
    return "not a git clone"


def _unreadable(clone: Path) -> str:
    _ignore(clone, "sealed/")
    (clone / "sealed").mkdir()
    (clone / "sealed" / "file").write_text(PLANTED)
    (clone / "sealed").chmod(0)
    return "sealed/ could not be scanned"


def _broken(clone: Path) -> str:
    (clone / ".git" / "HEAD").write_text("broken\n")
    return "could not be scanned"


CANNOT_FINISH = [_not_a_clone, _unreadable, _broken]


@pytest.fixture
def unseal(adir):
    yield
    for folder in adir.rglob("sealed"):
        folder.chmod(0o700)


def _prune(*flags: str):
    return CliRunner().invoke(app, ["hive", "archive", "prune", "--all-ages", *flags])


def _internal(adir: Path, **options):
    return archive.prune_archived(adir, cfg={}, older_than_days=0, **options)


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
@pytest.mark.parametrize("plant", HOLDS + CANNOT_FINISH)
def test_a_held_or_unchecked_archive_is_kept_and_the_rest_pruned(adir, unseal, plant, dry_run):
    held = _clone(adir, "held")
    named = plant(held)
    clean = _clone(adir, "other")

    result = _prune(*(["--dry-run"] if dry_run else []))

    said = result.output
    assert result.exit_code == 1, said
    assert ("would keep" if dry_run else "kept") + ": github/myorg/held (" in said
    assert named in said
    again = "--all-ages --dry-run --discard" if dry_run else "--all-ages --discard"
    assert f"`bh hive archive prune {again}`" in said and PLANTED not in said
    assert ("would remove" if dry_run else "removed") + ": github/myorg/other" in said
    assert held.is_dir() and clean.is_dir() is dry_run


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_an_archive_with_nothing_unique_is_deleted(adir, dry_run):
    clean = _clone(adir, "clean")
    _ignore(clean, ".bh/")
    (clean / ".bh").mkdir()
    (clean / ".bh" / "otel.env").write_text(PLANTED)  # bh writes this one again

    result = _prune(*(["--dry-run"] if dry_run else []))

    assert result.exit_code == 0, result.output
    assert clean.is_dir() is dry_run


def _branch_without_upstream(clone: Path) -> None:
    _git("branch", "--no-track", "topic", "HEAD", cwd=clone)


def _detached_on_pushed(clone: Path) -> None:
    _git("checkout", "-q", "--detach", cwd=clone)


def _tag_on_pushed(clone: Path) -> None:
    _git("tag", "light", cwd=clone)


def _bh_safety_copy(clone: Path) -> None:
    _git("branch", "wt/bead/issue/zz-1.refine-20260101T000000Z-planted", _aside(clone), cwd=clone)


def _bh_ref(clone: Path) -> None:
    _git("update-ref", "refs/bh/lease/zz", _aside(clone), cwd=clone)


def _beads_store_elsewhere(clone: Path) -> None:
    _ignore(clone, ".beads/")
    (clone / ".beads").mkdir()
    (clone / ".beads" / "metadata.json").write_text('{"dolt_mode": "server"}')


def _leftover_staged_and_on_disk(clone: Path) -> None:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    (tree / "file.txt").write_text(PLANTED)
    _git("add", "file.txt", cwd=tree)


def _touched(path: Path) -> None:
    os.utime(path, (1, 1), follow_symlinks=False)  # the same content, another time


def _leftover_staged_and_touched(clone: Path) -> None:
    tree = clone.parents[3] / f"left-{clone.name}"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    (tree / "file.txt").write_text(PLANTED)
    (tree / "link").symlink_to("file.txt")
    _git("add", "file.txt", "link", cwd=tree)
    _touched(tree / "file.txt")
    _touched(tree / "link")


def _prefetched(clone: Path) -> None:
    _git("update-ref", "refs/prefetch/remotes/origin/main", _aside(clone), cwd=clone)


@pytest.mark.parametrize(
    "plant",
    [
        _leftover_staged_and_on_disk,
        _leftover_staged_and_touched,
        _prefetched,
        _branch_without_upstream,
        _detached_on_pushed,
        _tag_on_pushed,
        _bh_safety_copy,
        _bh_ref,
        _beads_store_elsewhere,
    ],
)
def test_what_a_remote_has_or_bh_made_does_not_hold(adir, plant):
    clone = _clone(adir, "clean")
    plant(clone)

    result = _prune()

    assert result.exit_code == 0, result.output
    assert not clone.exists()


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_annotated_tags_on_pushed_commits_are_counted_and_hold_nothing(adir, dry_run):
    clone = _clone(adir, "released")
    for number in range(40):
        _git("tag", "-a", "-m", PLANTED, f"v{number}", cwd=clone)

    result = _prune(*(["--dry-run"] if dry_run else []))

    said = result.output
    assert result.exit_code == 0, said
    [line] = [line for line in said.splitlines() if "annotated tag" in line]
    assert "github/myorg/released: 40 annotated tag(s) cannot be compared" in line
    assert "messages go with the archive" in line and PLANTED not in said
    assert clone.is_dir() is dry_run


def _safety_copy(clone: Path) -> str:
    return "wt/bead/issue/zz-1.refine-20260101T000000Z-planted"


def _premerge_copy(clone: Path) -> str:
    return "wt/bead/issue/zz-1.premerge-20260101T000000Z-planted"


def _backup_ref(clone: Path) -> str:
    return "refs/bh/backup/zz-1/frame"


def _release_recovery_ref(clone: Path) -> str:
    return "refs/bh/release-recovery/planted"


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
@pytest.mark.parametrize("copy", [_safety_copy, _premerge_copy, _backup_ref, _release_recovery_ref])
def test_work_only_in_a_copy_bh_made_is_named_and_holds_nothing(adir, copy, dry_run):
    clone = _clone(adir, "copied")
    name = copy(clone)
    ref = name if name.startswith("refs/") else f"refs/heads/{name}"
    _git("update-ref", ref, _aside(clone), cwd=clone)  # the branch it copied is gone

    result = _prune(*(["--dry-run"] if dry_run else []))

    assert result.exit_code == 0, result.output
    assert f"only in a copy bh made, and going with the archive: {name} (1 commit(s))" in (
        result.output
    )
    assert clone.is_dir() is dry_run


def test_a_copy_of_work_still_on_a_branch_is_not_named(adir):
    clone = _clone(adir, "copied")
    sha = _aside(clone)
    _git("branch", "topic", sha, cwd=clone)
    _git("update-ref", "refs/bh/backup/zz-1/frame", sha, cwd=clone)

    result = _prune()

    assert result.exit_code == 1, result.output
    assert "branch 'topic' has 1 commit(s)" in result.output
    assert "only in a copy" not in result.output


def test_a_timed_out_check_does_not_delay_the_exit(tmp_path):
    """The check hangs for good, with a child it waits on; the process still ends.  The timeout
    here only stops a broken run from hanging the suite."""
    (tmp_path / "archive" / "github" / "myorg" / "slow").mkdir(parents=True)
    script = tmp_path / "prune.py"
    script.write_text(
        "import subprocess, sys\n"
        "from pathlib import Path\n"
        "from beadhive import archive\n"
        "def hang(*_args):\n"
        "    child = [sys.executable, '-c', 'import sys; sys.stdin.read()']\n"
        "    subprocess.run(child, stdin=subprocess.PIPE, capture_output=True)\n"
        "    import threading; threading.Event().wait()\n"
        "archive.what_it_holds = hang\n"
        "result = archive.prune_archived(\n"
        "    Path(sys.argv[1]), cfg={}, older_than_days=0, check_seconds=0.1\n"
        ")\n"
        "print(result.kept[0].holds[0])\n"
    )

    done = subprocess.run(
        [sys.executable, str(script), str(tmp_path / "archive")],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert "the check could not finish in 0.1s" in done.stdout


@pytest.mark.parametrize("plant", HOLDS + CANNOT_FINISH)
def test_discard_deletes_it_and_names_what_goes_first(adir, unseal, plant):
    held = _clone(adir, "held")
    named = plant(held)

    result = _prune("--discard")

    said = result.output
    assert result.exit_code == 0, said
    assert "deleting with github/myorg/held: " in said and named in said
    assert said.index("deleting with") < said.index("removed: github/myorg/held")
    assert PLANTED not in said
    if plant is not _unreadable:  # a folder nobody may read cannot be deleted either
        assert not held.exists()


def test_a_discard_dry_run_names_it_and_deletes_nothing(adir):
    held = _clone(adir, "held")
    named = _ignored_env(held)

    result = _prune("--discard", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "would delete with github/myorg/held: " in result.output and named in result.output
    assert held.is_dir()


def test_the_internal_discard_announces_while_the_archive_is_there(adir):
    held = _clone(adir, "held")
    _ignored_env(held)
    there = []

    result = _internal(adir, discard=True, announce=lambda _line: there.append(held.is_dir()))

    assert result.removed == ["github/myorg/held"] and result.kept == []
    assert there and all(there) and not held.exists()


def test_discard_names_nothing_for_a_clean_archive(adir):
    clean = _clone(adir, "clean")

    result = _prune("--discard")

    assert "deleting with" not in result.output and not clean.exists()


def test_a_check_out_of_time_keeps_the_archive_and_goes_on(adir, monkeypatch):
    slow, quick = _clone(adir, "slow"), _clone(adir, "quick")
    release = threading.Event()

    def holds(_cfg, clone, _triplet):
        if clone.name == "slow":
            release.wait()  # never set before the prune returns: it cannot finish
        return []

    monkeypatch.setattr(archive, "what_it_holds", holds)
    try:
        # the clean one answers at once; a generous bound keeps a loaded host out of it
        result = _internal(adir, check_seconds=5)
    finally:
        release.set()

    [kept] = result.kept
    assert kept.triplet == "github/myorg/slow"
    assert kept.holds == ["the check could not finish in 5s"]
    assert result.removed == ["github/myorg/quick"]
    assert slow.is_dir() and not quick.exists()


def test_a_check_that_fails_keeps_the_archive(adir, monkeypatch):
    held = _clone(adir, "held")

    def holds(*_args):
        raise OSError("planted")

    monkeypatch.setattr(archive, "what_it_holds", holds)

    result = _internal(adir)

    assert result.kept[0].holds == ["the check could not finish (OSError)"] and held.is_dir()


def test_discard_after_a_check_out_of_time_waits_for_it_first(adir, monkeypatch):
    clone = _clone(adir, "slow")
    release = threading.Event()
    seen = []

    def holds(_cfg, path, _triplet):
        release.wait()  # set only by the wait below, so the check is always late
        seen.append(path.is_dir())
        return []

    def settle(thread, _seconds):
        release.set()
        thread.join()

    monkeypatch.setattr(archive, "what_it_holds", holds)
    monkeypatch.setattr(archive, "_settle", settle)
    try:
        result = _internal(adir, discard=True, check_seconds=0.01)
    finally:
        release.set()

    assert seen == [True]
    assert result.removed == ["github/myorg/slow"] and not clone.exists()


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://host.example/o/r", True),
        ("git+ssh://git@host.example/o/r.git", True),
        ("git@host.example:o/r.git", True),
        ("file://{outside}", True),
        ("git+file://{outside}", True),
        ("file://localhost{outside}", True),
        ("file://{inside}", False),
        ("git+file://{inside}", False),
        ("file://localhost{inside}", False),
        ("{inside}", False),
        ("file://{link}", False),
        ("git+file://./relative", False),
        ("git+relative/path", False),
        ("file://{outside}/not-there", False),
    ],
)
def test_which_remotes_outlive_the_clone(tmp_path, url, kept):
    clone, outside = tmp_path / "clone", tmp_path / "outside"
    (clone / "inside").mkdir(parents=True)
    outside.mkdir()
    (tmp_path / "link").symlink_to(clone / "inside")
    address = url.format(outside=outside, inside=clone / "inside", link=tmp_path / "link")

    assert dolt_offline.outlives(address, clone) is kept


def test_an_unreadable_index_takes_no_other_reason_with_it(adir):
    clone = _clone(adir, "orphan")
    _unpushed(clone)
    tree = clone.parents[3] / "left-orphan"
    _git("worktree", "add", "-q", "--detach", str(tree), cwd=clone)
    _git("checkout", "-q", "--orphan", "unborn", cwd=tree)

    result = _prune()

    assert result.exit_code == 1, result.output
    assert "branch 'main' has 1 commit(s) on no remote branch" in result.output
    assert "the index or a file of a linked worktree could not be read" in result.output
