"""A worktree whose folder was deleted leaves only its record, which may be the one place that
holds work (bh-foutnw): submodule commits, a detached HEAD, staged files, an operation in
progress, refs and settings of its own.  Such a record is kept; a plainly empty one is dropped."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer

from beadhive import precious, registry, retire, work, worktree, worktree_cleanup
from beadhive import worktree_local_reclaim as local_reclaim
from beadhive.config_consumer_ports import work_settings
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


def _diverged(tree):
    """Two commits that conflict in one file; ``HEAD`` is left on the branch's own."""
    base = _sha(tree)
    (tree / "f.txt").write_text("base\n")
    _git("add", "f.txt", cwd=tree)
    _git("commit", "-q", "-m", "base", cwd=tree)
    (tree / "f.txt").write_text("one\n")
    _git("commit", "-q", "-a", "-m", "one", cwd=tree)
    first = _sha(tree)
    (tree / "f.txt").write_text("two\n")
    _git("commit", "-q", "-a", "-m", "two", cwd=tree)
    return base, first


def _stops(tree, *command):
    done = subprocess.run(["git", *command], cwd=tree, capture_output=True, text=True)
    assert done.returncode != 0, done.stdout


def _cherry_pick(tree):
    _base, first = _diverged(tree)
    _git("checkout", "-q", "--detach", "HEAD~2", cwd=tree)
    _git("checkout", "-q", "-", cwd=tree)
    _stops(tree, "cherry-pick", first)
    return "an operation in progress (CHERRY_PICK_HEAD)"


def _revert(tree):
    _base, first = _diverged(tree)
    _stops(tree, "revert", "--no-edit", first)
    return "an operation in progress (REVERT_HEAD)"


def _bisect(tree):
    _diverged(tree)
    _git("bisect", "start", "HEAD", "HEAD~2", cwd=tree)
    return "an operation in progress (BISECT_START)"


def _am(tree):
    _base, first = _diverged(tree)
    patch = _git("format-patch", "-1", "--stdout", first, cwd=tree).stdout
    mail = tree.parent / f"{tree.name}.patch"
    mail.write_text(patch)
    _stops(tree, "am", str(mail))
    return "an operation in progress (rebase-apply)"


def _bisect_ref(tree):
    _git("update-ref", "refs/bisect/mine", "HEAD", cwd=tree)
    return "refs of its own (refs/bisect/mine)"


def _rewritten_ref(tree):
    _git("update-ref", "refs/rewritten/mine", "HEAD", cwd=tree)
    return "refs of its own (refs/rewritten/mine)"


def _staged_pointer(tree):
    """A submodule commit its remote has, staged; the config asks git to overlook it."""
    _add_submodule(tree)
    _commit_in(tree / SUB)
    _git("push", "-q", "origin", "main", cwd=tree / SUB)
    _git("add", SUB, cwd=tree)
    _git("config", f"submodule.{SUB}.ignore", "all", cwd=tree)
    return "staged changes"


HELD = {
    "cherry-pick": _cherry_pick,
    "revert": _revert,
    "bisect": _bisect,
    "am": _am,
    "bisect-ref": _bisect_ref,
    "rewritten-ref": _rewritten_ref,
    "staged-pointer": _staged_pointer,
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


def _switched_away_from_a_submodule(tree):
    """git itself empties the store's index when it takes the submodule out."""
    _git("branch", "before", cwd=tree)
    _add_submodule(tree)
    ours = _git("branch", "--show-current", cwd=tree).stdout.strip()
    _git("switch", "-q", "--recurse-submodules", "before", cwd=tree)
    _git("switch", "-q", "--no-recurse-submodules", ours, cwd=tree)
    assert not _git(
        "--git-dir", _store(tree), "--work-tree", _store(tree), "ls-files", cwd=tree
    ).stdout


def _sparse(tree):
    _git("sparse-checkout", "set", "--no-cone", "/*", cwd=tree)


EMPTY = {
    "nothing": _nothing,
    "committed": _committed,
    "reflog-only": _only_the_reflog,
    "detached-on-a-branch": _detached_on_a_branch,
    "pushed-submodule": _pushed_submodule,
    "sparse": _sparse,
    "switched-away": _switched_away_from_a_submodule,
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
    worktree.ensure(work_settings.load(), "myrepo", bead=BEAD)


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
    assert ("read-tree" in output) == (row == "cannot-be-checked"), output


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
    (fresh,) = _printed(output, "test -e ")
    (files,) = [part for part in _printed(output, "git -C ") if "checkout-index" in part]

    for command in (way, fresh, files, fresh):  # a second paste does nothing
        _paste(command, hive.root)

    assert not _show(seat, "status", "--porcelain")
    assert seat.with_name(f"{seat.name}.index-broken").read_bytes() == b"not an index"


def test_the_broken_index_copy_never_takes_an_earlier_ones_name(hive, seat, capsys):
    earlier = seat.with_name(f"{seat.name}.index-broken")
    _gone(seat, _broken_index)
    earlier.write_text("kept from before\n")
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _rm(hive)
    output = _output(capsys)
    (way,) = _printed(output, "mkdir -p ")
    (fresh,) = _printed(output, "test -e ")

    _paste(way, hive.root)
    _paste(fresh, hive.root)

    assert earlier.read_text() == "kept from before\n"
    assert seat.with_name(f"{seat.name}.index-broken-2").read_bytes() == b"not an index"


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

    worktree.ensure(work_settings.load(), "myrepo", bead=OTHER)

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


# -- the drop takes the judged record, and nothing else ----------------------------------------


def _repaired(hive, seat):
    """The folder comes back under the same record, with an ignored file in it."""
    seat.mkdir()
    _git("worktree", "repair", cwd=hive.main)
    (seat / ".env").write_text("PLANTED=dummy\n")


def _claimed_again(hive, seat):
    """Another process drops the record and makes a fresh worktree at the same path."""
    _git("worktree", "remove", str(seat), cwd=hive.main)
    _git("worktree", "add", "-q", str(seat), _branch_of(hive), cwd=hive.main)
    (seat / ".env").write_text("PLANTED=dummy\n")


def _branch_of(hive):
    listed = _git("for-each-ref", "--format=%(refname:short)", "refs/heads/wt", cwd=hive.main)
    (branch,) = [name for name in listed.stdout.split() if name.endswith(BEAD)]
    return branch


def _survived(hive, seat):
    assert (seat / ".env").read_text() == "PLANTED=dummy\n"
    assert _recorded(hive.main, seat)
    assert _git("status", "--porcelain", cwd=seat).stdout is not None


@pytest.mark.parametrize("comes", [_repaired, _claimed_again], ids=["repaired", "claimed-again"])
@pytest.mark.parametrize("verb", ["prune", "rm", "after-a-landing", "attach"])
def test_a_folder_that_returns_after_the_judgement_is_left_alone(hive, seat, verb, comes):
    _gone(seat, _nothing)
    judge = precious.record_holds
    done = []

    def judged_then_returned(gone):
        holds = judge(gone)
        if not done:
            done.append(True)
            comes(hive, seat)
        return holds

    hive.monkeypatch.setattr(precious, "record_holds", judged_then_returned)
    rename, moved = os.rename, []
    hive.monkeypatch.setattr(
        worktree_cleanup.os, "rename", lambda a, b: moved.append(a) or rename(a, b)
    )
    with contextlib.suppress(typer.Exit, subprocess.SubprocessError):
        if verb == "attach":
            worktree_cleanup.impl_free_for_attach({}, hive.main, seat, _branch_of(hive))
        elif verb == "rm":  # --force: unforced, the bead check judges once before rm does
            _rm_force(hive)
        else:
            VERBS[verb](hive)

    assert done and not moved  # the record of a returned folder is not even moved
    _survived(hive, seat)


def test_a_folder_that_returns_during_a_prune_removal_is_left_alone(hive, seat):
    """A row whose folder went after it was classified is removed by its record, never by path."""
    st = SimpleNamespace(
        hive="mr", leaf=BEAD, path=str(seat), branch=_branch_of(hive), tip=_sha(seat)
    )
    _gone(seat, _nothing)
    asked = worktree_cleanup._wt_dirty

    def answered_then_returned(path):
        dirty = asked(path)  # the last question before the removal
        _claimed_again(hive, seat)
        return dirty

    hive.monkeypatch.setattr(worktree_cleanup, "_wt_dirty", answered_then_returned)
    cfg = work_settings.load()
    entry = registry.resolve_hive(cfg, "myrepo")

    assert not worktree_cleanup.impl__prune_remove_one(cfg, {"mr": entry}, hive.main, st)

    _survived(hive, seat)


def test_a_folder_that_returns_as_the_record_is_moved_gets_it_back(hive, seat):
    _gone(seat, _nothing)
    rename = os.rename
    moved = []

    def returned_then_moved(source, target):
        if not moved:
            moved.append(True)
            _repaired(hive, seat)
        rename(source, target)

    hive.monkeypatch.setattr(worktree_cleanup.os, "rename", returned_then_moved)
    _prune(hive)

    assert moved
    _survived(hive, seat)
    assert not list((hive.main / ".git" / "bh").glob("dropping-*"))


def test_a_claim_made_while_the_record_is_parked_leaves_nothing_behind(hive, seat, capsys):
    _gone(seat, _nothing)
    rename = os.rename
    moved = []

    def moved_then_claimed(source, target):
        rename(source, target)
        if not moved:
            moved.append(True)
            _git("worktree", "add", "-q", str(seat), _branch_of(hive), cwd=hive.main)
            (seat / ".env").write_text("PLANTED=dummy\n")

    hive.monkeypatch.setattr(worktree_cleanup.os, "rename", moved_then_claimed)
    _prune(hive)

    assert moved
    _survived(hive, seat)
    assert not list((hive.main / ".git" / "bh").glob("dropping-*"))


@pytest.mark.parametrize("how", ["locked", "replaced"])
def test_a_record_remade_under_the_checks_is_no_hold(hive, seat, how):
    """Another claim drops and remakes the record while this one reads it."""
    _gone(seat, _nothing)
    judge = precious.record_holds

    def interrupted(gone):
        judge(gone)
        if how == "locked":  # git writes this first, and reuses the directory's number at times
            (gone.record / "locked").write_text("initializing")
        else:
            (gone.record / "gitdir").write_text("elsewhere/.git\n")
        return precious.RecordHolds(found=("an index that could not be checked",))

    hive.monkeypatch.setattr(precious, "record_holds", interrupted)
    record = hive.main / ".git" / "worktrees" / seat.name

    worktree_cleanup.impl_free_for_attach({}, hive.main, seat, _branch_of(hive))

    assert (record / "index").is_file()


def _flickering(monkeypatch, how) -> list:
    """The folder, or a ``locked`` file, is there only while ``changed()`` looks."""
    asked, seen = precious.changed, []

    def changed(gone):
        planted = gone.record / "locked" if how == "locked" else gone.dot
        planted.parent.mkdir(parents=True, exist_ok=True)
        planted.write_text("planted\n")
        try:
            return asked(gone)
        finally:
            planted.unlink()
            if how == "folder":
                gone.path.rmdir()
            seen.append(True)

    monkeypatch.setattr(precious, "changed", changed)
    return seen


def _rm_after_a_check(hive):
    """What ``abandon --rm`` does once its own check has passed."""
    worktree.remove("myrepo", BEAD, force=True, judged=True)


def _prune_one(hive, seat, st):
    cfg = work_settings.load()
    entry = registry.resolve_hive(cfg, "myrepo")
    assert not worktree_cleanup.impl__prune_remove_one(cfg, {"mr": entry}, hive.main, st)


@pytest.mark.parametrize("how", ["folder", "locked"])
@pytest.mark.parametrize(
    "caller",
    ["attach", "rm", "rm-force", "rm-after-a-check", "prune-row", "prune", "after-a-landing"],
)
def test_a_held_record_that_changes_under_its_check_is_not_dropped(hive, seat, caller, how):
    st = SimpleNamespace(
        hive="mr", leaf=BEAD, path=str(seat), branch=_branch_of(hive), tip=_sha(seat)
    )
    record = _record(seat)
    _gone(seat, _staged)
    seen = _flickering(hive.monkeypatch, how)
    calls = {
        **VERBS,
        "rm-after-a-check": _rm_after_a_check,
        "prune-row": lambda hive: _prune_one(hive, seat, st),
    }

    with contextlib.suppress(typer.Exit, subprocess.SubprocessError):
        calls[caller](hive)

    assert (record / "index").is_file()
    assert seen or caller == "prune"  # that one never asks: holding is enough


@pytest.mark.parametrize("how", ["folder", "locked"])
def test_abandon_rm_keeps_a_held_record_that_changes_under_its_check(hive, seat, fakebd, how):
    hive.monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])
    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)
    record = _record(seat)
    _gone(seat, _staged)
    seen = _flickering(hive.monkeypatch, how)

    with pytest.raises(typer.Exit):
        work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=False)

    assert seen and (record / "index").is_file()


@pytest.mark.parametrize("confirm", [False, True], ids=["plain", "confirm"])
@pytest.mark.parametrize("how", ["folder", "locked"])
def test_retire_purge_refuses_a_held_record_that_changes_under_its_check(world, how, confirm):
    clone, tree = _retired_world(_staged)
    with pytest.MonkeyPatch.context() as patch:
        seen = _flickering(patch, how)
        with pytest.raises(typer.Exit):
            retire.retire_hive("mr", purge=True, confirm=confirm)

    assert seen and clone.exists()


def _judged_record(hive, seat):
    _gone(seat, _nothing)
    (gone,) = precious.gone_worktrees(hive.main)
    return gone


def _while_parked(monkeypatch, then):
    """Run *then* on the parked record, right before its second check."""
    asked = precious.still_gone

    def still_gone(gone, record):
        if record != gone.record:
            then(gone, record)
        return asked(gone, record)

    monkeypatch.setattr(precious, "still_gone", still_gone)


def test_the_record_goes_back_when_git_removed_the_worktrees_folder(hive, seat):
    """``git gc`` and ``git worktree prune`` remove ``.git/worktrees`` once it is empty."""
    gone = _judged_record(hive, seat)

    def pruned_and_returned(gone, parked):
        gone.record.parent.rmdir()
        gone.path.mkdir()
        gone.dot.write_text(f"gitdir: {gone.record}\n")

    _while_parked(hive.monkeypatch, pruned_and_returned)

    assert not worktree_cleanup._drop_record(worktree_cleanup._Droppable(gone))

    assert (gone.record / "index").is_file()


def test_a_parked_record_that_changed_is_kept_when_its_place_is_taken(hive, seat, capsys):
    gone = _judged_record(hive, seat)

    def changed_and_replaced(gone, parked):
        (parked / "gitdir").write_text("elsewhere/.git\n")
        gone.record.mkdir()
        (gone.record / "gitdir").write_text(f"{gone.dot}\n")

    _while_parked(hive.monkeypatch, changed_and_replaced)

    assert not worktree_cleanup._drop_record(worktree_cleanup._Droppable(gone))

    (parked,) = (hive.main / ".git" / "bh").glob("dropping-*/*")
    assert (parked / "index").is_file() and str(parked) in _output(capsys)


def test_a_record_replaced_since_it_was_judged_is_not_moved(hive, seat):
    gone = _judged_record(hive, seat)
    (gone.record / "gitdir").write_text(f"{seat.parent / 'another' / '.git'}\n")
    moved: list = []
    rename = os.rename
    hive.monkeypatch.setattr(
        worktree_cleanup.os, "rename", lambda a, b: moved.append(a) or rename(a, b)
    )

    assert not worktree_cleanup._drop_record(worktree_cleanup._Droppable(gone))

    assert not moved and gone.record.is_dir()


def _second_record(hive, seat, plant):
    """A second record naming the path of *seat*; it sorts after the first."""
    other = seat.parent / "zz-second"
    _git("worktree", "add", "-q", "--detach", str(other), cwd=hive.main)
    record = _record(other)
    plant(other)
    (record / "gitdir").write_text(f"{seat}/.git\n")
    shutil.rmtree(other)
    return record


@pytest.mark.parametrize("held", ["first", "second"])
def test_of_two_records_for_one_path_only_the_empty_one_is_dropped(hive, seat, capsys, held):
    first = _record(seat)
    second = _second_record(hive, seat, _staged if held == "second" else _nothing)
    _gone(seat, _staged if held == "first" else _nothing)
    kept, dropped = (first, second) if held == "first" else (second, first)
    capsys.readouterr()

    _prune(hive)

    output = _output(capsys)
    assert kept.is_dir() and not dropped.exists(), output
    assert f"{BEAD}  HELD" in output, output
    with pytest.raises(typer.Exit):
        _rm(hive)
    _rm(hive, discard=True)
    assert not kept.exists()


def test_rm_of_two_records_is_refused_while_either_holds(hive, seat, capsys):
    first = _record(seat)
    second = _second_record(hive, seat, _staged)
    _gone(seat, _nothing)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _rm_force(hive)

    assert first.is_dir() and second.is_dir()
    _rm(hive, discard=True)
    assert not first.exists() and not second.exists()


# -- a record that cannot be read, the printed give-up command, abandon --------------------------


@pytest.mark.parametrize("how", ["missing", "unreadable"])
def test_a_record_without_a_readable_head_is_held(hive, seat, capsys, how):
    head = _record(seat) / "HEAD"
    shutil.rmtree(seat)
    head.unlink()
    if how == "unreadable":
        head.mkdir()
    capsys.readouterr()

    (gone,) = precious.gone_worktrees(hive.main)
    assert gone.branch == "" and precious.record_holds(gone)
    _prune(hive)
    worktree.status_cmd("myrepo", True)

    assert head.parent.is_dir()


def test_the_refused_claim_names_a_command_that_gives_the_record_up(hive, seat, capsys):
    _gone(seat, _staged)
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        _attach(hive)
    (command,) = _printed(_output(capsys), "bh worktree rm ")
    assert command == f"bh worktree rm {BEAD} --hive mr --discard"

    _rm(hive, discard=True)
    _attach(hive)

    assert (seat / ".git").is_file()


@pytest.mark.parametrize("row", [_nothing, _staged], ids=["empty", "held"])
def test_abandon_rm_on_a_gone_folder_drops_the_record(hive, seat, fakebd, capsys, row):
    hive.monkeypatch.setenv("BH_DEV", fakebd.beads[BEAD]["assignee"])
    work.abandon(bead=BEAD, hive="myrepo", rm=False, discard=False)
    _gone(seat, row)
    capsys.readouterr()
    if row is _staged:
        with pytest.raises(typer.Exit):
            work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=False)
        assert _recorded(hive.main, seat)
        assert f"work abandon {BEAD} --rm --discard" in _output(capsys)

    work.abandon(bead=BEAD, hive="myrepo", rm=True, discard=row is _staged)

    assert not _recorded(hive.main, seat)


def test_a_record_that_appears_after_the_gate_still_stops_a_purge(world, beads, capsys):
    clone, _remote = _make_clone()
    _register()
    gate = retire._gate_failed_teardown

    def held_record_then_gate(*args, **kwargs):
        tree = _add_managed_worktree(clone, "held", dirty=False)
        _gone(tree, _staged)
        return gate(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(retire, "_gate_failed_teardown", held_record_then_gate)
        with pytest.raises(typer.Exit):
            retire.retire_hive("mr", purge=True)

    assert clone.exists() and "staged changes" in _output(capsys)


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
