"""A worktree whose folder was deleted leaves only its record, which may be the one place that
holds work (bh-foutnw): submodule commits, a detached HEAD, staged files, an operation in
progress, refs and settings of its own.  Such a record is kept; a plainly empty one is dropped."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import typer

from beadhive import config, retire, work, worktree
from beadhive import worktree_local_reclaim as local_reclaim
from beadhive.validation_run_root import SubprocessGit
from test_hive_retire import _add_managed_worktree, _make_clone, _register
from test_removal_discard import beads
from test_work import _git, _wt, fakebd, hive
from test_worktree_loose_commits import _stopped_rebase_with_autostash
from test_worktree_precious_removal import BEAD, _minted_host_identity
from test_worktree_submodules import SUB, _add_submodule, _commit_in, _sha

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

# fixtures, re-exported for pytest
__all__ = ["_minted_host_identity", "beads", "fakebd", "hive"]

OTHER = "mr-b"


@pytest.fixture
def seat(hive, fakebd):
    """A claimed worktree of :data:`BEAD`, below a root with a space and a quote in its name."""
    hive.wts = hive.root / "work tree's"
    hive.monkeypatch.setenv("WS_WORKTREES", str(hive.wts))
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    return _wt(hive, BEAD)


def _record(tree: Path) -> Path:
    pointer = (tree / ".git").read_text().partition("gitdir:")[2].strip()
    return Path(pointer)


def _recorded(main: Path, tree: Path) -> bool:
    listed = _git("worktree", "list", "--porcelain", cwd=main).stdout.splitlines()
    return f"worktree {tree}" in listed


def _tracked_edit(tree: Path, name="staged.txt") -> None:
    (tree / name).write_text("planted\n")
    _git("add", name, cwd=tree)


# -- what a record alone can hold.  Each row plants it and returns what the message must name. --


def _submodule_commit(tree):
    _add_submodule(tree)
    sub = tree / SUB
    _git("checkout", "-q", "-b", "side", cwd=sub)
    sha = _commit_in(sub)
    _git("checkout", "-q", "main", cwd=sub)
    return sha


def _submodule_staged(tree):
    _add_submodule(tree)
    _tracked_edit(tree / SUB)
    return f"staged changes in the submodule {SUB}"


def _detached_commit(tree):
    _git("checkout", "-q", "--detach", cwd=tree)
    return _commit_in(tree)


def _staged(tree):
    _tracked_edit(tree)
    return "staged changes"


def _rebase(tree):
    _commit_in(tree)
    _stopped_rebase_with_autostash(tree)
    return "an operation in progress (rebase-merge)"


def _merge(tree):
    _commit_in(tree)
    _git("checkout", "-q", "-b", "theirs", "HEAD~1", cwd=tree)
    _commit_in(tree, "theirs.txt")
    _git("checkout", "-q", "-", cwd=tree)
    _git("merge", "-q", "--no-commit", "--no-ff", "-s", "ours", "theirs", cwd=tree)
    return "an operation in progress (MERGE_HEAD)"


def _private_ref(tree):
    _git("update-ref", "refs/worktree/mine", "HEAD", cwd=tree)
    return "refs of its own (refs/worktree/mine)"


def _setting(tree):
    _git("config", "--worktree", "planted.key", "planted-value", cwd=tree)
    return "settings of its own (planted.key)"


def _broken_index(tree):
    (_record(tree) / "index").write_bytes(b"not an index")
    return "an index that could not be checked"


HELD = {
    "submodule-commit": _submodule_commit,
    "submodule-staged": _submodule_staged,
    "detached-commit": _detached_commit,
    "staged": _staged,
    "rebase": _rebase,
    "merge": _merge,
    "private-ref": _private_ref,
    "setting": _setting,
    "cannot-be-checked": _broken_index,
}


def _nothing(tree):
    """As claim left it: bh's own settings are in ``config.worktree``."""


def _committed(tree):
    _commit_in(tree)


def _only_the_reflog(tree):
    _commit_in(tree)
    _git("reset", "-q", "--hard", "HEAD~1", cwd=tree)


def _detached_on_a_branch(tree):
    _git("checkout", "-q", "--detach", cwd=tree)


def _pushed_submodule(tree):
    _add_submodule(tree)


def _sparse(tree):
    _git("sparse-checkout", "set", "--no-cone", "/*", cwd=tree)


EMPTY = {
    "nothing": _nothing,
    "committed": _committed,
    "reflog-only": _only_the_reflog,
    "detached-on-a-branch": _detached_on_a_branch,
    "pushed-submodule": _pushed_submodule,
    "sparse": _sparse,
}


def _gone(tree: Path, plant) -> str:
    named = plant(tree)
    shutil.rmtree(tree)
    return named or ""


def _output(capsys) -> str:
    seen = capsys.readouterr()
    return seen.out + seen.err


def _paste(command: str, cwd: Path) -> None:
    pasted = subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True)
    assert pasted.returncode == 0, f"{command}\n{pasted.stderr}"


def _printed(output: str, start: str) -> list[str]:
    return [part for part in re.findall(r"`([^`]*)`", output) if part.startswith(start)]


# -- the verbs ---------------------------------------------------------------------------------


def _prune(hive):
    worktree.prune(hive="myrepo")


def _rm(hive, force=False, discard=False):
    worktree.remove("myrepo", BEAD, force, discard=discard)


def _rm_force(hive):
    _rm(hive, force=True)


def _attach(hive):
    worktree.ensure(config.load(), "myrepo", bead=BEAD)


def _after_a_landing(hive):
    worktree.reclaim_merged("myrepo", BEAD)


def _refusing(verb, hive):
    """Run *verb*; ``rm`` and attach exit, prune and the landing reclaim do not."""
    try:
        verb(hive)
    except typer.Exit:
        assert verb in (_rm, _rm_force, _attach)
    else:
        assert verb not in (_rm, _rm_force, _attach)


VERBS = {
    "prune": _prune,
    "rm": _rm,
    "rm-force": _rm_force,
    "attach": _attach,
    "after-a-landing": _after_a_landing,
}


@pytest.mark.parametrize("row", list(HELD))
@pytest.mark.parametrize("verb", list(VERBS))
def test_a_held_record_is_kept_and_named(hive, seat, capsys, verb, row):
    named = _gone(seat, HELD[row])
    capsys.readouterr()

    _refusing(VERBS[verb], hive)

    assert _recorded(hive.main, seat) and not seat.exists()
    output = _output(capsys)
    assert named in output, output
    assert "git -C " in output and "worktree repair" in output


@pytest.mark.parametrize("row", list(EMPTY))
@pytest.mark.parametrize("verb", list(VERBS))
def test_a_plainly_empty_record_is_dropped_as_before(hive, seat, capsys, verb, row):
    _gone(seat, EMPTY[row])
    capsys.readouterr()

    VERBS[verb](hive)

    if verb == "attach":
        assert (seat / ".git").is_file()
    else:
        assert not _recorded(hive.main, seat), _output(capsys)


@pytest.mark.parametrize("row", list(HELD))
def test_rm_discard_drops_a_held_record_with_the_printed_command(hive, seat, capsys, row):
    _gone(seat, HELD[row])
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    (command,) = _printed(_output(capsys), "bh worktree rm")
    assert command == f"bh worktree rm {BEAD} --hive mr --discard"

    _rm(hive, discard=True)

    assert not _recorded(hive.main, seat)
    assert "discarded" in _output(capsys)


def _brought_back(hive, seat, capsys) -> str:
    with pytest.raises(typer.Exit):
        _rm(hive)
    output = _output(capsys)
    (way,) = _printed(output, "mkdir -p ")
    _paste(way, hive.root)
    assert (seat / ".git").is_file()
    return output


def _show(tree: Path, *args: str) -> str:
    return _git(*args, cwd=tree).stdout


#: what is still there once the printed commands have run, by row
RESTORED = {
    "submodule-commit": lambda tree, named: (
        named in _show(tree, "-C", _store(tree), "log", "--all")
    ),
    "submodule-staged": lambda tree, _: "staged.txt" in _show(tree, "-C", _store(tree), "ls-files"),
    "detached-commit": lambda tree, named: named in _show(tree, "rev-parse", "HEAD"),
    "staged": lambda tree, _: (tree / "staged.txt").read_text() == "planted\n",
    "rebase": lambda tree, _: "rebas" in _show(tree, "status"),
    "merge": lambda tree, _: _show(tree, "rev-parse", "MERGE_HEAD") != "",
    "private-ref": lambda tree, _: "mine" in _show(tree, "for-each-ref", "refs/worktree"),
    "setting": lambda tree, _: "planted-value" in _show(tree, "config", "planted.key"),
}


def _store(tree: Path) -> str:
    return str(_record(tree) / "modules" / SUB)


@pytest.mark.parametrize("row", list(RESTORED))
def test_the_printed_way_back_restores_the_worktree(hive, seat, capsys, row):
    named = _gone(seat, HELD[row])
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    output = _output(capsys)
    (way,) = _printed(output, "mkdir -p ")
    (files,) = [part for part in _printed(output, "git -C ") if "checkout-index" in part]

    _paste(way, hive.root)
    _paste(files, hive.root)

    assert RESTORED[row](seat, named)
    assert _show(seat, "status", "--porcelain", "--ignore-submodules=all").count(" D ") == 0


def test_the_printed_command_copies_what_is_staged_in_a_submodule(hive, seat, capsys):
    _gone(seat, _submodule_staged)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    (command,) = [p for p in _printed(_output(capsys), "git ") if "--prefix=" in p]

    _paste(command, hive.root)

    (copy,) = seat.parent.glob("*-staged-*")
    assert (copy / "staged.txt").read_text() == "planted\n"


def test_the_printed_copy_command_saves_a_submodule_commit(hive, seat, capsys):
    sha = _gone(seat, _submodule_commit)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    (save,) = _printed(_output(capsys), "git init ")

    _paste(save, hive.root)

    (copy,) = seat.parent.glob("*.git")
    assert _git("cat-file", "-t", sha, cwd=copy).stdout.strip() == "commit"


def test_rm_force_refuses_staged_submodule_work_after_the_way_back(hive, seat, capsys):
    _gone(seat, _submodule_staged)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    output = _output(capsys)
    (way,) = _printed(output, "mkdir -p ")
    (files,) = [part for part in _printed(output, "git -C ") if "checkout-index" in part]
    _paste(way, hive.root)
    _paste(files, hive.root)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _rm_force(hive)

    refusal = _output(capsys)
    assert f"staged changes in the submodule {SUB}" in refusal and seat.exists()
    (copy,) = [part for part in _printed(refusal, "git ") if "--prefix=" in part]
    _paste(copy, hive.root)
    (folder,) = seat.parent.glob("*-staged-*")
    assert (folder / "staged.txt").read_text() == "planted\n"


def test_the_printed_way_back_works_for_a_broken_index(hive, seat, capsys):
    _gone(seat, _broken_index)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    output = _output(capsys)
    (way,) = _printed(output, "mkdir -p ")
    (fresh,) = _printed(output, "cp ")
    (files,) = [part for part in _printed(output, "git -C ") if "checkout-index" in part]

    for command in (way, fresh, files):
        _paste(command, hive.root)

    assert not _show(seat, "status", "--porcelain")
    assert seat.with_name(f"{seat.name}.index-broken").read_bytes() == b"not an index"


def test_a_moved_folder_is_reattached_by_the_printed_command(hive, seat, capsys):
    _tracked_edit(seat)
    moved = seat.parent / "moved here"
    seat.rename(moved)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _rm(hive)

    (command,) = [p for p in _printed(_output(capsys), "git -C ") if "<new path>" in p]
    _paste(command.replace("<new path>", f'"{moved}"'), hive.root)
    assert "staged.txt" in _git("status", "--porcelain", cwd=moved).stdout


def test_a_folder_that_lost_only_its_git_file_keeps_its_record(hive, seat, capsys):
    (seat / ".git").unlink()

    _prune(hive)

    assert _recorded(hive.main, seat) and seat.is_dir()
    assert "without its .git file" in _output(capsys)


def test_a_locked_record_is_left_to_git(hive, seat, capsys):
    _git("worktree", "lock", str(seat), cwd=hive.main)
    shutil.rmtree(seat)

    _prune(hive)

    assert _recorded(hive.main, seat)


def test_status_shows_a_held_record_as_held_and_an_empty_one_as_before(hive, seat, capsys):
    _gone(seat, _staged)
    capsys.readouterr()

    worktree.status_cmd("myrepo", True)

    (row,) = json.loads(capsys.readouterr().out)
    assert row["classification"] == "held" and row["safe"] is False
    assert "staged changes" in row["precious"][0]["note"]


def test_status_of_an_empty_record_is_not_held(hive, seat, capsys):
    _gone(seat, _nothing)
    capsys.readouterr()

    worktree.status_cmd("myrepo", True)

    (row,) = json.loads(capsys.readouterr().out)
    assert row["classification"] != "held" and row["precious"] == []


def test_prune_drops_exactly_the_clean_one_of_two(hive, seat, fakebd, capsys):
    fakebd.seed(OTHER, title="t")
    work.claim(bead=OTHER, as_="", hive="myrepo")
    clean = _wt(hive, OTHER)
    _gone(seat, _staged)
    shutil.rmtree(clean)

    _prune(hive)

    assert _recorded(hive.main, seat) and not _recorded(hive.main, clean)
    assert f"{BEAD}  HELD" in _output(capsys)


def test_claiming_another_bead_leaves_a_held_record_alone(hive, seat, fakebd):
    _gone(seat, _submodule_commit)
    fakebd.seed(OTHER, title="t")

    work.claim(bead=OTHER, as_="", hive="myrepo")

    assert _recorded(hive.main, seat) and list((hive.main / ".git").rglob("modules"))


def test_attaching_another_bead_leaves_a_held_record_alone(hive, seat, fakebd):
    fakebd.seed(OTHER, title="t")
    work.claim(bead=OTHER, as_="", hive="myrepo")
    worktree.remove("myrepo", OTHER)  # its branch stays, so the next provision attaches
    _gone(seat, _staged)

    worktree.ensure(config.load(), "myrepo", bead=OTHER)

    assert (_wt(hive, OTHER) / ".git").is_file() and _recorded(hive.main, seat)


def test_attach_refuses_a_held_record_of_the_same_branch_at_another_path(hive, seat, capsys):
    _gone(seat, _staged)
    hive.monkeypatch.setenv("WS_WORKTREES", str(hive.root / "another root"))
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _attach(hive)

    assert _recorded(hive.main, seat)
    assert "not attaching" in _output(capsys)


def test_the_validation_run_cleanup_drops_only_its_own_record(hive, seat):
    _gone(seat, _staged)
    checkout = hive.root / "run" / "checkout"
    git = SubprocessGit()
    git.worktree_add(hive.main, checkout, _sha(hive.main))
    shutil.rmtree(checkout)

    git.worktree_remove(hive.main, checkout)

    assert _recorded(hive.main, seat) and not _recorded(hive.main, checkout)


def test_local_reclaim_reports_a_missing_worktree_and_leaves_its_record(hive, seat):
    _gone(seat, _staged)
    out = io.StringIO()

    local_reclaim.main(["--repo", str(hive.main), "--json"], out=out, err=io.StringIO())

    (admin,) = json.loads(out.getvalue())["stale_admin"]
    assert admin["status"] == "kept" and "bh worktree prune" in admin["detail"]
    assert _recorded(hive.main, seat)


# -- retiring the hive: only --purge deletes the records ----------------------------------------


def _retired_world(row):
    clone, _remote = _make_clone()
    _register()
    tree = _add_managed_worktree(clone, "held", dirty=False)
    _git("push", "-q", "-u", "origin", "wt/held", cwd=clone)
    _gone(tree, row)
    return clone, tree


@pytest.mark.parametrize("confirm", [False, True], ids=["plain", "confirm"])
def test_retire_purge_refuses_a_held_record_until_discard(world, capsys, confirm):
    clone, tree = _retired_world(_staged)

    with pytest.raises(typer.Exit):
        retire.retire_hive("mr", purge=True, confirm=confirm)

    output = _output(capsys)
    assert _recorded(clone, tree) and "staged changes" in output
    assert "--purge" in output and "--discard" in output

    plan = retire.retire_hive("mr", purge=True, confirm=confirm, discard=True)

    assert plan.purged and not clone.exists()
    assert "discarded" in _output(capsys)


def test_retire_purge_drops_a_plainly_empty_record(world, beads):
    clone, _tree = _retired_world(_nothing)

    assert retire.retire_hive("mr", purge=True).purged and not clone.exists()


def test_retire_without_purge_keeps_a_held_record_with_the_archived_clone(world):
    _clone, tree = _retired_world(_staged)

    plan = retire.retire_hive("mr")

    record = Path(plan.archived_to) / ".git" / "worktrees" / tree.name
    assert (record / "index").is_file()
