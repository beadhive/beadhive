"""A commit that only a worktree's detached ``HEAD`` reaches is never removed with it
(bh-wwqdkn): the landing succeeds, the worktree is kept, and the message says how to save it."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer

from beadhive import precious, worktree
from test_removal_discard import (
    OPERATIONS,
    _abandon,
    _claimed,
    _hive_with_trees,
    _released,
    beads,
)
from test_work import _git, fakebd, hive
from test_worktree_precious_removal import BEAD, _flow, _minted_host_identity

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = [
    "_minted_host_identity",
    "beads",
    "fakebd",
    "hive",
]  # fixtures, re-exported for pytest

LANDINGS = ["merge", "finish"]


def _sha(tree, name="HEAD") -> str:
    return _git("rev-parse", name, cwd=tree).stdout.strip()


def _empty_commit(tree, message="work made while detached") -> str:
    _git("commit", "--allow-empty", "-q", "-m", message, cwd=tree)
    return _sha(tree)


def _detached_commits(tree, count=1) -> str:
    _git("checkout", "-q", "--detach", cwd=tree)
    return [_empty_commit(tree, f"detached {i}") for i in range(count)][-1]


def _landing(hive, fakebd, capsys, flow, arrange):
    """Run a merge or finish on a worktree that *arrange* left in some state."""
    flow = _flow(flow)
    tree = flow.set_up(hive, fakebd)
    branch = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=tree).stdout.strip()
    landed = _sha(tree)
    arranged = arrange(hive, tree)
    capsys.readouterr()

    flow.remove(hive)

    out = capsys.readouterr()
    assert fakebd.beads[flow.bead]["status"] == "closed", out
    _git("merge-base", "--is-ancestor", landed, "main", cwd=hive.main)
    return tree, branch, arranged, out.out + out.err


def _on_the_beads_branch(hive, tree):
    pass


def _on_another_branch(hive, tree):
    _git("checkout", "-q", "-b", "spike", cwd=tree)
    return _empty_commit(tree)


def _detached_at_the_landed_tip(hive, tree):
    _git("checkout", "-q", "--detach", cwd=tree)


def _detached_on_main(hive, tree):
    _git("checkout", "-q", "--detach", "main", cwd=tree)


def _detached_under(ref):
    def arrange(hive, tree):
        sha = _detached_commits(tree)
        _git("update-ref", ref, sha, cwd=tree)
        return sha

    return arrange


def _detached_and_stashed(hive, tree):
    _git("checkout", "-q", "--detach", cwd=tree)
    sha = _empty_commit(tree)
    (tree / "stashed.txt").write_text("planted\n")
    _git("stash", "push", "-q", "--include-untracked", cwd=tree)
    return sha


def _bisecting(hive, tree):
    _git("bisect", "start", cwd=tree)
    _git("checkout", "-q", "--detach", "HEAD~1", cwd=tree)


def _rebasing(hive, tree):
    _git("-c", "sequence.editor=sed -i 1ibreak", "rebase", "-q", "-i", "HEAD~1", cwd=tree)


def _unborn(hive, tree):
    _git("switch", "-q", "--orphan", "empty", cwd=tree)


REMOVED = {
    "on-the-beads-branch": _on_the_beads_branch,
    "on-another-branch": _on_another_branch,
    "detached-at-the-landed-tip": _detached_at_the_landed_tip,
    "detached-on-main": _detached_on_main,
    "detached-reached-by-a-branch": _detached_under("refs/heads/kept"),
    "detached-reached-by-a-tag": _detached_under("refs/tags/kept"),
    "detached-reached-by-a-remote": _detached_under("refs/remotes/origin/kept"),
    "detached-reached-by-the-stash": _detached_and_stashed,
    "bisect-from-a-branch": _bisecting,
    "rebase-from-a-branch": _rebasing,
    "unborn-branch": _unborn,
}


@pytest.mark.parametrize("flow", LANDINGS)
@pytest.mark.parametrize("row", list(REMOVED))
def test_a_worktree_that_holds_no_unnamed_commit_is_removed(hive, fakebd, capsys, flow, row):
    tree, _, sha, output = _landing(hive, fakebd, capsys, flow, REMOVED[row])

    assert not tree.exists(), output
    if sha:
        assert _git("for-each-ref", f"--contains={sha}", cwd=hive.main).stdout.strip()


def _one(hive, tree):
    return _detached_commits(tree)


def _several(hive, tree):
    return _detached_commits(tree, 3)


def _only_a_worktree_ref(hive, tree):
    return _detached_under("refs/worktree/mine")(hive, tree)


def _rebased_from_nowhere(hive, tree):
    """Stopped in a rebase of detached commits: HEAD is back on main, the originals unnamed."""
    sha = _detached_commits(tree, 2)
    _git("-c", "sequence.editor=sed -i 1ibreak", "rebase", "-q", "-i", "main", cwd=tree)
    return sha


def _bisected_from_nowhere(hive, tree):
    sha = _detached_commits(tree)
    _git("bisect", "start", cwd=tree)
    _git("checkout", "-q", "--detach", "main", cwd=tree)
    return sha


KEPT = {
    "one-commit": (_one, "the detached HEAD holds 1 commit"),
    "several-commits": (_several, "the detached HEAD holds 3 commit"),
    "only-a-worktree-ref": (_only_a_worktree_ref, "the detached HEAD holds 1 commit"),
    "rebase-in-progress": (_rebased_from_nowhere, "the rebase in progress holds 2 commit"),
    "bisect-in-progress": (_bisected_from_nowhere, "the bisect in progress holds 1 commit"),
}


@pytest.mark.parametrize("flow", LANDINGS)
@pytest.mark.parametrize("row", list(KEPT))
def test_a_worktree_holding_an_unnamed_commit_is_kept_and_the_way_to_save_it_is_given(
    hive, fakebd, capsys, flow, row
):
    arrange, said = KEPT[row]

    tree, branch, sha, output = _landing(hive, fakebd, capsys, flow, arrange)

    assert tree.exists(), output
    assert worktree._branch_exists(hive.main, branch)
    assert str(tree) in output and said in output
    save = f"git -C {tree} branch saved/{sha[:12]} {sha}"
    assert save in output
    assert f"worktree rm {tree.name} --hive mr --discard" in output

    _git(*save.split()[3:], cwd=tree)  # the printed command saves them, and the hold goes away
    assert not precious.loose_commits(tree)


def _detached_nowhere(hive, tree):
    _git("checkout", "-q", "--detach", cwd=tree)
    Path(_git("rev-parse", "--git-path", "HEAD", cwd=tree).stdout.strip()).write_text("0" * 40)


def _broken_branch(hive, tree):
    _git("symbolic-ref", "HEAD", "refs/heads/broken", cwd=tree)
    (hive.main / ".git" / "refs" / "heads" / "broken").write_text("planted junk\n")


@pytest.mark.parametrize("flow", LANDINGS)
@pytest.mark.parametrize("arrange", [_detached_nowhere, _broken_branch])
def test_a_head_that_cannot_be_read_keeps_the_worktree(hive, fakebd, capsys, flow, arrange):
    tree, _, _, output = _landing(hive, fakebd, capsys, flow, arrange)

    assert tree.exists(), output
    assert "its HEAD could not be read" in output


@pytest.mark.parametrize("flow", LANDINGS)
def test_a_git_that_cannot_answer_keeps_the_worktree(hive, fakebd, capsys, monkeypatch, flow):
    run = precious._run_git

    def fail_for_refs(command, **kwargs):
        if "for-each-ref" in command:
            raise OSError("planted failure")
        return run(command, **kwargs)

    monkeypatch.setattr(precious, "_run_git", fail_for_refs)

    tree, _, _, output = _landing(hive, fakebd, capsys, flow, _one)

    assert tree.exists(), output
    assert "its HEAD could not be read (OSError)" in output


@pytest.mark.parametrize("flow", LANDINGS)
def test_a_commit_made_during_the_scan_is_seen(hive, fakebd, capsys, monkeypatch, flow):
    scan = precious.scan_worktree
    made = []

    def scan_then_commit(path, *args):
        found = scan(path, *args)
        made.append(_detached_commits(Path(path)))
        return found

    def arrange(hive, tree):
        monkeypatch.setattr(precious, "scan_worktree", scan_then_commit)

    tree, _, _, output = _landing(hive, fakebd, capsys, flow, arrange)

    assert tree.exists() and made[0] in output, output


def test_abandon_rm_refuses_an_unnamed_commit_until_discarded(hive, fakebd, capsys, monkeypatch):
    tree = _released(hive, fakebd, monkeypatch)
    sha = _detached_commits(tree)
    fakebd.states.pop(BEAD, None)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _abandon()

    assert tree.exists() and sha in capsys.readouterr().err

    _abandon(discard=True)

    assert not tree.exists()
    assert f"1 commit(s) up to {sha}" in capsys.readouterr().out


@pytest.mark.parametrize("force", [False, True], ids=["plain", "force"])
def test_worktree_rm_refuses_an_unnamed_commit_until_discarded(hive, fakebd, capsys, force):
    tree = _claimed(hive, fakebd, lambda t: None)
    sha = _detached_commits(tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        worktree.remove("myrepo", tree.name, force)

    assert tree.exists() and sha in capsys.readouterr().err

    worktree.remove("myrepo", tree.name, force, discard=True)

    assert not tree.exists()


def test_prune_keeps_a_commit_made_after_it_classified(hive, fakebd, capsys, monkeypatch):
    flow = _flow("prune")
    tree = flow.set_up(hive, fakebd)
    classify = worktree._prune_classify
    made = []

    def classify_then_commit(*args):
        result = classify(*args)
        made.append(_detached_commits(tree))
        return result

    monkeypatch.setattr(worktree, "_prune_classify", classify_then_commit)
    capsys.readouterr()

    flow.remove(hive)

    out = capsys.readouterr().out
    assert tree.exists() and made[0] in out, out


@pytest.mark.parametrize("operation", ["retire", "reclaim"])
def test_hive_teardown_refuses_an_unnamed_commit_until_discarded(world, beads, capsys, operation):
    _clone, _clean, tree = _hive_with_trees(lambda t: None)
    sha = _detached_commits(tree)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        OPERATIONS[operation]("mr")

    assert tree.exists() and sha in capsys.readouterr().err

    OPERATIONS[operation]("mr", discard=True)

    assert not tree.exists()
    assert f"1 commit(s) up to {sha}" in capsys.readouterr().out
