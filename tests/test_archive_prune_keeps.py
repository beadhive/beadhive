"""``bh hive archive prune`` keeps an archive that holds work found nowhere else, or whose check
cannot finish (bh-67gav6).  Every archive here is a disposable clone under a planted home."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from typer.testing import CliRunner

from beadhive import archive
from beadhive.cli import app
from test_hive_archive import _cli_prune_env, _make_archived_repo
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
    return "1 unpushed commit"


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


HOLDS = [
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
    assert "--discard" not in said and PLANTED not in said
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


@pytest.mark.parametrize("plant", HOLDS + CANNOT_FINISH)
def test_discard_deletes_it_and_names_what_goes_first(adir, unseal, plant):
    held = _clone(adir, "held")
    named = plant(held)
    said = []

    result = _internal(adir, discard=True, announce=lambda line: said.append((line, held.is_dir())))

    assert result.removed == ["github/myorg/held"] and result.kept == []
    assert any(named in line for line, _there in said), said
    assert all(there for _line, there in said)
    if plant is not _unreadable:  # a folder nobody may read cannot be deleted either
        assert not held.exists()


def test_discard_names_nothing_for_a_clean_archive(adir):
    clean = _clone(adir, "clean")
    said = []

    _internal(adir, discard=True, announce=said.append)

    assert said == [] and not clean.exists()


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
