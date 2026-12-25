"""A bead merge never discards uncommitted work in the bead's own worktree (bh-ktxadq).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``; ``submit``, ``approve`` and ``merge``
are the real verbs. No sleeps and no clocks: what happens "meanwhile" happens at an injected step.

| Case | Outcome | Tests |
|---|---|---|
| The merge conflicts, edits in the worktree | refused, all as before | ``*_before_a_conflict_*`` |
| Same, but the worktree cannot be read, or is elsewhere | refused | ``*_unreadable_*`` |
| Same, but there is no worktree | bounced, as before | ``*_without_a_worktree_*`` |
| Same, but its directory is still there | refused | ``*_reclaimed_*`` |
| No conflict, edits in the worktree | merges, edits kept | ``*_without_a_conflict_*`` |
| Untracked files | kept on every path | ``*_untracked_*`` |
| Edits made while the replay is stopped or running | replay left as it is | ``*_stopped_*`` |
| Edits made after the replay, before its undo | replay not undone | ``*_not_undone_*`` |
| Same, without edits | replay undone, as before | ``*_is_undone_*`` |
| Edits made while the union tier works | kept | ``*_union_tier_*`` |
| Edits git does not show (assume-unchanged) | as other edits | ``_hidden`` in the above |
| Edits a clean filter or line-ending conversion drops | as other edits | ``DROPPED`` in the above |
| No edits, but git shows or hides files | as a clean worktree | ``*_nobody_edited_*`` |
| Main moved, removed or renamed a submodule | its checkout is left alone | ``*_submodule_*`` |

A conflict with a clean worktree behaves as before; ``test_work``, ``test_worktree`` and
``test_work_land_proof`` cover it.
"""

from __future__ import annotations

import os
import shlex
import shutil
from pathlib import Path

import pytest
import typer

from beadhive import config_store, host, work, worktree, worktree_merge
from test_work import CONFIG_YAML, _commit, _git, _set_line, _wt, fakebd, hive
from test_work_land_proof import _during_validation

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

BEAD = "mr-11"
BRANCH = f"wt/bead/issue/{BEAD}"
CONFIG_YAML_WITH_UNION = CONFIG_YAML.replace(
    "managed_repos:", '  conflict:\n    union_globs: ["shared.txt"]\nmanaged_repos:'
)


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """Merge-slot holder tokens key on ``host.host_id()``: mint it as ``bh config init`` does."""
    host.mint_if_needed()


# ---- the scene: mr-11 is approved, and main has moved under it ----------------------------------

#: What mr-11 commits, and what main then does, as contents of ``shared.txt`` (``None``: delete).
SCENES = {
    "clean": ([], ["L0\nmain\n"]),  # mr-11 touches other files only
    "replayable": (["L0\nsame\n", "L0\nsame\nown\n"], ["L0\nsame\n"]),
    "zero-delta": (["L0\nsame\n"], ["L0\nsame\n", "L0\nsame\nmore\n"]),
    "divergent": (["mine\n"], ["theirs\n"]),
    "crlf": (["mine\r\n"], ["theirs\n"]),
    "deleted": (["L0\nmine\n"], [None]),
}


def _ready(hive, fakebd, scene: str, own=lambda tree: None) -> str:
    """Set ``scene`` up, with what ``own`` commits for mr-11 too; return the commit approved."""
    theirs, ours = SCENES[scene]
    _commit(hive.main, "keep\n", fname="keep.txt")
    _commit(hive.main, "other\n", fname="other.txt")
    _commit(hive.main, "*.ign\n", fname=".gitignore")
    _set_line(hive.main, "L0\n")
    fakebd.seed(BEAD, title="t")
    work.claim(bead=BEAD, as_="", hive="myrepo")
    tree = _wt(hive, BEAD)
    for content in theirs:
        _set_line(tree, content)
    if scene != "zero-delta":
        _commit(tree, "feat: work of its own", fname="own.txt")
    own(tree)
    work.submit(bead=BEAD, hive="myrepo")
    fakebd.approve(BEAD)
    for content in ours:
        _land(hive, content)
    return _sha(hive, BRANCH)


def _land(hive, content) -> None:
    if content is None:
        _git("rm", "-q", "shared.txt", cwd=hive.main)
        _git("commit", "-qm", "chore: delete shared", cwd=hive.main)
    else:
        _set_line(hive.main, content)


def _union(hive, glob="shared.txt") -> None:
    hive.cfg_path.write_text(CONFIG_YAML_WITH_UNION.replace("shared.txt", glob))
    config_store.clear_load_cache()


def _sha(hive, ref="main") -> str:
    return _git("rev-parse", ref, cwd=hive.main).stdout.strip()


def _merge() -> None:
    work.merge(bead=BEAD, hive="myrepo", rm=False, molecule=False)


def _unstaged(tree):
    (tree / "keep.txt").write_text("edited\n")


def _staged(tree):
    (tree / "keep.txt").write_text("edited\n")
    (tree / "new.txt").write_text("new\n")
    _git("add", "keep.txt", "new.txt", cwd=tree)


def _both(tree):
    _staged(tree)
    (tree / "keep.txt").write_text("edited again\n")
    (tree / "other.txt").unlink()


def _hidden(tree):
    """Git shows no edit of a file marked so, but a reset or an abort overwrites it."""
    _git("update-index", "--assume-unchanged", "keep.txt", cwd=tree)
    _unstaged(tree)
    assert "keep.txt" not in _git("status", "--porcelain", cwd=tree).stdout


EDITS = pytest.mark.parametrize("edit", [_unstaged, _staged, _both, _hidden])


def _attribute(clone, line) -> None:
    """For every worktree of the hive, without a commit."""
    path = _git("rev-parse", "--path-format=absolute", "--git-path", "info/attributes", cwd=clone)
    Path(path.stdout.strip()).write_text(line)


def _filtered(tree):
    """As a filter that keeps the output of a notebook out of its commits."""
    _git("config", "filter.strip.clean", "sed /^output/d", cwd=tree)
    _attribute(tree, "keep.txt filter=strip\n")
    (tree / "keep.txt").write_text("keep\noutput\n")
    _dropped(tree)


def _line_endings(tree):
    _attribute(tree, "keep.txt text\n")
    (tree / "keep.txt").write_bytes(b"keep\r\n")
    _dropped(tree)


def _dropped(tree):
    """``git status`` shows the edit, but what git would commit is what it has already."""
    status = _git("--no-optional-locks", "status", "--porcelain", "keep.txt", cwd=tree).stdout
    assert status == " M keep.txt\n"
    assert not _git("diff", "--name-only", "keep.txt", cwd=tree).stdout


DROPPED = [_filtered, _line_endings]


def _index(tree) -> bytes:
    path = _git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=tree).stdout
    return Path(path.strip()).read_bytes()


def _held(tree) -> tuple:
    """The worktree byte for byte: its index, and every file in it."""
    files = {p.name: p.read_bytes() for p in tree.iterdir() if p.is_file()}
    return _index(tree), files


def _refs(hive) -> str:
    return _git("for-each-ref", "--format=%(refname) %(objectname)", cwd=hive.main).stdout


def _bounced(fakebd) -> bool:
    return fakebd.states[BEAD].get("review") == "changes-requested"


def _refused(hive, fakebd, capsys) -> str:
    """The merge refuses, lands nothing, gives the slot back and leaves the approval standing."""
    capsys.readouterr()
    before, gates = _sha(hive), [dict(gate) for gate in fakebd.gates]
    with pytest.raises(typer.Exit) as stopped:
        _merge()
    err = capsys.readouterr().err
    assert stopped.value.exit_code == 1
    assert _sha(hive) == before and fakebd.beads[BEAD]["status"] != "closed"
    assert not _bounced(fakebd) and fakebd.gates == gates
    assert fakebd.did("merge-slot", "release")
    assert "nothing landed" in err and str(_wt(hive, BEAD)) in err
    return err


def _printed(err: str) -> list[list[str]]:
    lines = [line for line in err.splitlines() if line.startswith("      bh ")]
    return [shlex.split(line, comments=True) for line in lines]


def _after(monkeypatch, owner, name, act, *, call=1, before=False) -> None:
    """Run ``act()`` once, right after (or before) the ``call``-th real call of ``owner.name``."""
    real, calls = getattr(owner, name), []

    def step(*args, **kwargs):
        calls.append(name)
        if before and len(calls) == call:
            act()
        result = real(*args, **kwargs)
        if not before and len(calls) == call:
            act()
        return result

    monkeypatch.setattr(owner, name, step)


# ---- edits made before the merge ----------------------------------------------------------------


@EDITS
@pytest.mark.parametrize("scene", ["replayable", "zero-delta", "divergent", "union"])
def test_edits_before_a_conflict_are_refused_and_nothing_changes(hive, fakebd, capsys, scene, edit):
    _ready(hive, fakebd, "divergent" if scene == "union" else scene)
    if scene == "union":
        _union(hive)
    tree = _wt(hive, BEAD)
    edit(tree)
    held, refs = _held(tree), _refs(hive)

    err = _refused(hive, fakebd, capsys)

    assert _held(tree) == held and _refs(hive) == refs
    assert "keep.txt" in err and "Commit or remove the edits" in err


def test_edits_before_a_conflict_are_never_stashed(hive, fakebd, capsys):
    """Not by git either, where the operator has it stash for a rebase."""
    _ready(hive, fakebd, "divergent")
    _git("config", "rebase.autoStash", "true", cwd=hive.main)
    tree = _wt(hive, BEAD)

    # Too late for the check before the replay: git itself must refuse.
    with pytest.MonkeyPatch.context() as scoped:
        _after(scoped, worktree, "rebase_onto", lambda: _both(tree), before=True)
        _refused(hive, fakebd, capsys)

    assert (tree / "keep.txt").read_text() == "edited again\n"
    assert _git("show", ":keep.txt", cwd=tree).stdout == "edited\n"
    assert not (tree / "other.txt").exists()
    assert _git("reflog", "--all", cwd=tree).stdout.count("autostash") == 0


@pytest.mark.parametrize("keep", [False, True], ids=["removed", "committed"])
def test_the_way_on_after_edits_before_a_conflict_works(hive, fakebd, capsys, keep):
    """The commands the refusal prints land the bead: at once when the edits are gone, after
    another review when they were committed."""
    _ready(hive, fakebd, "replayable")
    tree = _wt(hive, BEAD)
    _unstaged(tree)
    merge, *review = _printed(_refused(hive, fakebd, capsys))
    assert merge == ["bh", "work", "merge", BEAD]
    assert [words[2] for words in review] == ["submit", "approve", "merge"]

    if keep:
        _git("commit", "-qam", "feat: the edits", cwd=tree)
        with pytest.raises(typer.Exit):
            _merge()  # the approval does not cover it
        assert review[0][3:5] == [BEAD, "--as"]
        work.submit(bead=BEAD, as_=review[0][5], hive="myrepo")
        work.approve(bead=BEAD, as_="rev/other", hive="myrepo")
    else:
        _git("checkout", "-q", "keep.txt", cwd=tree)
    _merge()

    assert fakebd.beads[BEAD]["status"] == "closed"
    assert (hive.main / "keep.txt").read_text() == ("edited\n" if keep else "keep\n")


def _older_attributes(tree):
    """Git wrote the file before they applied, and a commit of them does not write it again."""
    _attribute(tree, "keep.txt eol=crlf\n")


def _mode_not_asked_for(tree):
    _git("config", "core.fileMode", "false", cwd=tree)
    (tree / "keep.txt").chmod(0o755)


@pytest.mark.parametrize("how", [_older_attributes, _mode_not_asked_for])
def test_a_refusal_over_a_file_without_visible_edits_says_what_helps(hive, fakebd, capsys, how):
    """Only the time of the file is new, but it is not what git would write there now."""
    approved, tree = _ready(hive, fakebd, "divergent"), _wt(hive, BEAD)
    how(tree)
    _touch(tree / "keep.txt")

    err = _refused(hive, fakebd, capsys)

    assert "keep.txt" in err
    assert "If you see no edits there, run git status in that worktree and merge again" in err
    assert not _git("status", "--porcelain", cwd=tree).stdout
    with pytest.raises(typer.Exit):
        _merge()
    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved


def test_an_unreadable_worktree_is_not_taken_for_a_clean_one(hive, fakebd, capsys):
    _ready(hive, fakebd, "divergent")
    tree, refs = _wt(hive, BEAD), _refs(hive)
    index = _git("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=tree).stdout
    Path(index.strip()).write_bytes(b"not an index")

    err = _refused(hive, fakebd, capsys)

    assert "cannot inspect" in err and _refs(hive) == refs
    assert Path(index.strip()).read_bytes() == b"not an index"


def test_an_unreadable_branch_state_moves_no_other_branch(hive, fakebd, capsys):
    """The worktree is on another branch: the replay would move that one."""
    _ready(hive, fakebd, "divergent")
    _git("switch", "-qc", "mine", cwd=_wt(hive, BEAD))
    _commit(_wt(hive, BEAD), "feat: elsewhere", fname="elsewhere.txt")
    refs = _refs(hive)

    assert "no longer has" in _refused(hive, fakebd, capsys)

    assert _refs(hive) == refs


@EDITS
def test_edits_without_a_conflict_survive_the_merge(hive, fakebd, edit):
    approved = _ready(hive, fakebd, "clean")
    tree = _wt(hive, BEAD)
    edit(tree)
    held = _held(tree)

    # --rm keeps it too, where git itself sees the edits
    work.merge(bead=BEAD, hive="myrepo", rm=edit is not _hidden, molecule=False)

    assert _held(tree) == held
    assert _sha(hive, "main^2") == approved and fakebd.beads[BEAD]["status"] == "closed"


def test_a_conflict_without_a_worktree_is_bounced(hive, fakebd):
    """A reclaimed worktree holds no edits; the conflict is reported as such, as before."""
    approved = _ready(hive, fakebd, "divergent")
    _git("worktree", "remove", str(_wt(hive, BEAD)), cwd=hive.main)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved


@pytest.mark.parametrize("left", [[], [".cache"]], ids=["empty", "cache"])
def test_the_directory_of_a_reclaimed_worktree_is_refused_until_it_is_deleted(
    hive, fakebd, capsys, left
):
    """Nothing says whose files are in it, and git there may find some other repository."""
    approved, tree = _ready(hive, fakebd, "divergent"), _wt(hive, BEAD)
    _git("worktree", "remove", str(tree), cwd=hive.main)
    tree.mkdir()
    for name in left:
        (tree / name).write_text("left\n")

    err = _refused(hive, fakebd, capsys)

    assert "no git worktree any more" in err and "delete the directory" in err
    assert sorted(path.name for path in tree.iterdir()) == left
    shutil.rmtree(tree)
    with pytest.raises(typer.Exit):
        _merge()
    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved


# ---- files git shows or hides, though nobody edited them ----------------------------------------

#: Like git-lfs: a file becomes a pointer to it, and a pointer stays as it is.
POINTER = (
    """awk 'NR == 1 && $0 == "pointer" {p = 1} p {print} """
    """END {if (!p) {print "pointer"; print NR}}'"""
)


def _convert(clone, attributes: str) -> None:
    """Commit ``attributes`` in ``clone``, with every file there converted accordingly."""
    _git("config", "filter.pointer.clean", POINTER, cwd=clone)
    _git("config", "filter.pointer.smudge", "cat", cwd=clone)
    (clone / ".gitattributes").write_text(attributes)
    _git("add", "--renormalize", ".", cwd=clone)
    _git("add", "-A", cwd=clone)
    _git("commit", "-qm", "chore: attributes", cwd=clone)


def _touch(path) -> None:
    """Another time, same content: git has to look into the file again."""
    os.utime(path, (1, 1))


def _shown_unedited(hive, fakebd, monkeypatch, how) -> str:
    """The replay stops, and ``git diff`` shows a file only git has written."""
    approved = _ready(hive, fakebd, "crlf" if how == "crlf" else "divergent")
    if how == "touched":
        _git("config", "diff.autoRefreshIndex", "false", cwd=hive.main)
        keep = _wt(hive, BEAD) / "keep.txt"
        _after(monkeypatch, worktree, "rebase_onto", lambda: _touch(keep))
    else:
        _convert(hive.main, "* text=auto\n" if how == "crlf" else "shared.txt filter=pointer\n")
    return approved


@pytest.mark.parametrize("union", [False, True], ids=["", "union"])
@pytest.mark.parametrize("how", ["crlf", "filter", "touched"])
def test_a_conflict_in_a_file_nobody_edited_is_no_edit(hive, fakebd, monkeypatch, how, union):
    """Its text need not survive the way back from disk, where git compares it."""
    approved = _shown_unedited(hive, fakebd, monkeypatch, how)
    if union:
        _union(hive)
        _merge()
        assert fakebd.beads[BEAD]["status"] == "closed" and _sha(hive, "main^2") == approved
    else:
        with pytest.raises(typer.Exit):
            _merge()
        assert _bounced(fakebd)
    assert _sha(hive, BRANCH) == approved
    assert not _git("status", "--porcelain", cwd=_wt(hive, BEAD)).stdout


def _other_line_endings(tree):
    path = tree / "shared.txt"
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))


def _executable(tree):
    (tree / "shared.txt").chmod(0o755)


def _linked(tree):
    (tree / "shared.txt").rename(tree / "moved.ign")
    (tree / "shared.txt").symlink_to("moved.ign")


def _deleted(tree):
    (tree / "shared.txt").unlink()


def _in_the_conflict(tree):
    path = tree / "shared.txt"
    path.write_text(path.read_text() + "resolved by hand\n")


@pytest.mark.parametrize(
    "act", [_in_the_conflict, _other_line_endings, _executable, _linked, _deleted, _hidden]
)
def test_an_edit_is_seen_where_git_shows_files_nobody_edited_too(
    hive, fakebd, monkeypatch, capsys, act
):
    approved, tree, held = _ready(hive, fakebd, "crlf"), _wt(hive, BEAD), []
    _convert(hive.main, "* text=auto\n")

    def arrives():
        act(tree)
        held.append((_held(tree), (tree / "shared.txt").is_symlink()))

    _after(monkeypatch, worktree, "rebase_onto", arrives)

    err = _refused(hive, fakebd, capsys)

    assert ("keep.txt" if act is _hidden else "shared.txt") in err
    assert [(_held(tree), (tree / "shared.txt").is_symlink())] == held
    assert _sha(hive, BRANCH) == approved


@pytest.mark.parametrize("step", ["abort", "undo"])
def test_a_file_nobody_edited_does_not_stop_the_way_back(hive, fakebd, monkeypatch, step):
    """``own.dat`` has line endings its attribute converts, so git shows it as soon as it has to
    look into it: here after the abort of a stopped replay, or before the undo of a finished one."""

    def own(tree):
        (tree / "own.dat").write_bytes(b"own\r\n")
        _touch(tree / "own.dat")
        _git("add", "own.dat", cwd=tree)
        _git("commit", "-qm", "feat: add data", cwd=tree)
        if step == "abort":
            (tree / ".gitattributes").write_text("*.dat text\n")
            _git("add", ".gitattributes", cwd=tree)
            _git("commit", "-qm", "feat: its attribute", cwd=tree)

    approved = _ready(hive, fakebd, "divergent" if step == "abort" else "replayable", own)
    data, shown = _wt(hive, BEAD) / "own.dat", []

    def look():
        os.utime(data, (2, 2))
        shown.append(_git("--no-optional-locks", "status", "--porcelain", cwd=data.parent).stdout)

    if step == "abort":
        _after(monkeypatch, worktree, "rebase_abort", look)
    else:
        _convert(hive.main, "*.dat text\n")
        _undone_after(monkeypatch, hive, "retry-conflicts", look)

    with pytest.raises(typer.Exit):
        _merge()

    assert shown == [" M own.dat\n"]
    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved
    assert data.read_bytes() == b"own\r\n"


@pytest.mark.parametrize("scene", ["replayable", "zero-delta", "divergent", "union"])
@pytest.mark.parametrize("ignore_stat", [False, True], ids=["marked", "core.ignoreStat"])
def test_files_marked_assume_unchanged_that_nobody_edited_stop_nothing(
    hive, fakebd, scene, ignore_stat
):
    """Not even where git converts them on the way to disk, with or without a way back."""

    def own(tree):
        if scene != "zero-delta":  # that one has nothing of its own
            (tree / "own.dat").write_bytes(b"own\r\n")
            _convert(tree, "keep.txt eol=crlf\nother.txt filter=pointer\n")
        if scene == "divergent":  # nor over this one
            with (tree / ".gitattributes").open("a") as attributes:
                attributes.write("*.dat text\n")
            _git("add", ".gitattributes", cwd=tree)
            _git("commit", "-qm", "feat: no way back for data", cwd=tree)
        if ignore_stat:
            _git("config", "--worktree", "core.ignoreStat", "true", cwd=tree)
        _git("rm", "-rq", "--cached", ".", cwd=tree)
        _git("reset", "-q", "--hard", cwd=tree)  # every file as git writes it
        names = _git("ls-files", cwd=tree).stdout.split()
        _git("update-index", "--assume-unchanged", *names, cwd=tree)
        # Git does not replay over a marked file with another time that the replay has to write.
        for name in names if scene == "divergent" else ["keep.txt"]:
            _touch(tree / name)

    _ready(hive, fakebd, "divergent" if scene == "union" else scene, own)
    if scene == "union":
        _union(hive)
    if scene != "zero-delta":
        assert (_wt(hive, BEAD) / "keep.txt").read_bytes() == b"keep\r\n"

    if scene in ("replayable", "union"):
        _merge()
        assert fakebd.beads[BEAD]["status"] == "closed"
    else:
        with pytest.raises(typer.Exit):
            _merge()
        assert _bounced(fakebd)


@pytest.mark.parametrize("scene", ["replayable", "zero-delta", "divergent"])
def test_edits_of_a_file_marked_skip_worktree_survive(hive, fakebd, scene):
    """Git leaves such a file alone, also in a reset, so its edits stop nothing."""
    _ready(hive, fakebd, scene)
    tree = _wt(hive, BEAD)
    _git("update-index", "--skip-worktree", "keep.txt", cwd=tree)
    _unstaged(tree)

    if scene == "replayable":
        _merge()
    else:
        with pytest.raises(typer.Exit):
            _merge()
        assert _bounced(fakebd)

    assert (tree / "keep.txt").read_text() == "edited\n"


# ---- untracked files ----------------------------------------------------------------------------


@pytest.mark.parametrize("scene", ["clean", "replayable", "zero-delta", "divergent", "union"])
def test_untracked_files_survive(hive, fakebd, scene):
    """In nobody's way, they stop nothing: each scene ends as it does without them."""
    _ready(hive, fakebd, "divergent" if scene == "union" else scene)
    if scene == "union":
        _union(hive)
    tree = _wt(hive, BEAD)
    (tree / "notes").write_text("mine\n")
    (tree / "cache.ign").write_text("mine\n")

    lands = scene in ("clean", "replayable", "union")
    if lands:
        _merge()
    else:
        with pytest.raises(typer.Exit):
            _merge()

    assert (tree / "notes").read_text() == (tree / "cache.ign").read_text() == "mine\n"
    assert (fakebd.beads[BEAD]["status"] == "closed") is lands and _bounced(fakebd) is not lands


@pytest.mark.parametrize("name", ["notes", "notes.ign"], ids=["untracked", "ignored"])
@pytest.mark.parametrize("where", ["base", "passing"])
def test_untracked_files_in_the_way_of_the_replay_are_refused(hive, fakebd, capsys, name, where):
    """Git overwrites an ignored file without a word. The base may hold the path, or only a commit
    the replay passes through."""
    if where == "passing":
        real = work.submit

        def submit(**kwargs):
            tree = _wt(hive, BEAD)
            (tree / name).write_text("a commit's\n")
            _git("add", "-f", name, cwd=tree)
            _git("commit", "-qm", "feat: add it", cwd=tree)
            _git("rm", "-q", name, cwd=tree)
            _git("commit", "-qm", "feat: drop it", cwd=tree)
            return real(**kwargs)

        with pytest.MonkeyPatch.context() as scoped:
            scoped.setattr(work, "submit", submit)
            _ready(hive, fakebd, "replayable")
    else:
        _ready(hive, fakebd, "replayable")
        (hive.main / name).write_text("main's\n")
        _git("add", "-f", name, cwd=hive.main)
        _git("commit", "-qm", "chore: main tracks it", cwd=hive.main)
    tree, refs = _wt(hive, BEAD), _refs(hive)
    (tree / name).write_text("mine\n")

    assert name in _refused(hive, fakebd, capsys)

    assert (tree / name).read_text() == "mine\n" and _refs(hive) == refs


@pytest.mark.parametrize("name", ["vendor", "vendor.ign"], ids=["untracked", "ignored"])
@pytest.mark.parametrize("scene", ["replayable", "divergent"])
def test_a_file_in_a_nested_repository_in_the_way_is_refused(hive, fakebd, capsys, scene, name):
    """Git lists such a repository as one directory, and writes into it like into any other."""
    _ready(hive, fakebd, scene)
    (hive.main / name).mkdir()
    (hive.main / name / "file").write_text("main's\n")
    _git("add", "-f", f"{name}/file", cwd=hive.main)
    _git("commit", "-qm", "chore: main tracks it", cwd=hive.main)
    nested, refs = _wt(hive, BEAD) / name, _refs(hive)
    nested.mkdir()
    _git("init", "-q", cwd=nested)
    _git("config", "user.name", "t", cwd=nested)
    _git("config", "user.email", "t@example.com", cwd=nested)
    _commit(nested, "mine\n", fname="file")

    assert name in _refused(hive, fakebd, capsys)

    assert (nested / "file").read_text() == "mine\n" and _refs(hive) == refs


# ---- work that arrives during the replay --------------------------------------------------------


def _staged_only(tree):
    _staged(tree)
    (tree / "keep.txt").write_text("keep\n")


def _untracked_in_the_way(tree):
    (tree / "own.txt").write_text("mine\n")  # the commit after the conflict adds it


def _committed(tree):
    _git("add", "-A", cwd=tree)  # at a conflict: resolves it
    _git("commit", "-q", "--allow-empty", "-m", "feat: meanwhile", cwd=tree)


@pytest.mark.parametrize(
    "act",
    [
        _unstaged,
        _staged,
        _both,
        _hidden,
        _staged_only,
        _in_the_conflict,
        _untracked_in_the_way,
        _committed,
        *DROPPED,
    ],
)
def test_a_replay_stopped_at_a_conflict_keeps_work_that_arrived(
    hive, fakebd, monkeypatch, capsys, act
):
    """An abort would discard it, so the replay stays as it is until someone ends it."""
    approved, tree, held = _ready(hive, fakebd, "divergent"), _wt(hive, BEAD), []

    def arrives():
        act(tree)
        held.append((_held(tree), _git("rev-parse", "HEAD", cwd=tree).stdout))

    with monkeypatch.context() as scoped:
        _after(scoped, worktree, "rebase_onto", arrives)
        err = _refused(hive, fakebd, capsys)

    assert [(_held(tree), _git("rev-parse", "HEAD", cwd=tree).stdout)] == held
    assert _sha(hive, BRANCH) == approved and approved in err
    assert "is left there as it is" in err

    assert str(tree) in _refused(hive, fakebd, capsys)  # nor does the next merge discard it
    assert _held(tree) == held[0][0]

    if act is _untracked_in_the_way:
        (tree / "own.txt").unlink()
    command = err[err.index("git -C ") :].splitlines()[0]
    _git(*shlex.split(command)[1:], cwd=hive.main)
    assert _sha(hive, BRANCH) == approved
    assert not _git("status", "--porcelain", cwd=tree).stdout
    with pytest.raises(typer.Exit):
        _merge()
    assert _bounced(fakebd)  # the real conflict, now that the worktree is clean


def test_a_replay_stopped_by_an_edit_made_while_it_runs_keeps_it(hive, fakebd, monkeypatch, capsys):
    """Git stops at the edit itself, and records no tree of its own for it."""
    approved, tree, real = _ready(hive, fakebd, "replayable"), _wt(hive, BEAD), worktree.run

    def run(cmd, **kwargs):
        replaying = "rebase" in cmd and "--abort" not in cmd
        extra = ["--exec", "echo edited > keep.txt"] if replaying else []
        return real([*cmd, *extra], **kwargs)

    monkeypatch.setattr(worktree, "run", run)

    err = _refused(hive, fakebd, capsys)

    assert (tree / "keep.txt").read_text() == "edited\n" and "keep.txt" in err
    assert _sha(hive, BRANCH) == approved and "rebase --abort" in err


def test_a_conflict_in_a_clean_worktree_is_bounced_with_the_other_rebase_backend(hive, fakebd):
    """Only the merge backend records the tree it stopped at, so the replay asks for that one."""
    approved = _ready(hive, fakebd, "divergent")
    _git("config", "rebase.backend", "apply", cwd=hive.main)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved
    assert not _git("status", "--porcelain", cwd=_wt(hive, BEAD)).stdout


# ---- work that arrives after the replay ---------------------------------------------------------


def _undone_after(monkeypatch, hive, scene, act) -> None:
    """Have the replay of ``scene`` undone, with ``act()`` just before that."""
    if scene == "zero-delta":
        _after(monkeypatch, worktree, "rebase_onto", act)
        return

    def main_moves():
        act()
        if scene == "retry-conflicts":
            _set_line(hive.main, "landed meanwhile\n")
        else:
            (hive.main / "keep.txt").write_text("the operator's\n")

    _after(monkeypatch, worktree_merge, "merge_no_ff", main_moves, call=2, before=True)


UNDONE = pytest.mark.parametrize("scene", ["zero-delta", "retry-conflicts", "retry-refused"])


@UNDONE
@pytest.mark.parametrize("act", [_unstaged, _staged, _both, _hidden, _committed, *DROPPED])
def test_a_replay_is_not_undone_over_work_that_arrived(
    hive, fakebd, monkeypatch, capsys, scene, act
):
    approved = _ready(hive, fakebd, "zero-delta" if scene == "zero-delta" else "replayable")
    tree, held = _wt(hive, BEAD), []

    def arrives():
        act(tree)
        held.append((_held(tree), _sha(hive, BRANCH)))

    _undone_after(monkeypatch, hive, scene, arrives)
    capsys.readouterr()
    with pytest.raises(typer.Exit) as stopped:
        _merge()
    err = capsys.readouterr().err

    assert stopped.value.exit_code == 1 and [(_held(tree), _sha(hive, BRANCH))] == held
    assert not _bounced(fakebd) and fakebd.beads[BEAD]["status"] != "closed"
    assert fakebd.did("merge-slot", "release") and "nothing landed" in err
    assert held[0][1] != approved and held[0][1][:12] in err
    assert act is _committed or str(tree) in err

    if act is _unstaged:  # the printed way back keeps the edit, and comes before the merge
        command = err[err.index("git -C ") :].splitlines()[0]
        assert f"      {command}\n      bh work merge {BEAD}\n" in err
        _git(*shlex.split(command)[1:], cwd=hive.main)
        assert _sha(hive, BRANCH) == approved
        assert (tree / "keep.txt").read_text() == "edited\n"
        if scene == "zero-delta":
            _git("checkout", "-q", "keep.txt", cwd=tree)
            with pytest.raises(typer.Exit):
                _merge()
            assert _bounced(fakebd)  # for what is wrong with it, and not refused again


def test_a_replay_is_undone_to_the_approved_commit_where_git_moves_branches_along(
    hive, fakebd, monkeypatch
):
    """With ``rebase.updateRefs`` a replay would move the snapshot of the branch as well."""
    approved = _ready(hive, fakebd, "replayable")
    _git("config", "rebase.updateRefs", "true", cwd=hive.main)
    _undone_after(monkeypatch, hive, "retry-conflicts", lambda: None)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved
    snapshots = [line for line in _refs(hive).splitlines() if ".premerge-" in line]
    assert snapshots and all(line.endswith(approved) for line in snapshots)


@UNDONE
def test_a_replay_is_undone_in_a_clean_worktree(hive, fakebd, monkeypatch, scene):
    approved = _ready(hive, fakebd, "zero-delta" if scene == "zero-delta" else "replayable")
    tree, undone_from = _wt(hive, BEAD), []
    _undone_after(monkeypatch, hive, scene, lambda: undone_from.append(_sha(hive, BRANCH)))

    with pytest.raises(typer.Exit):
        _merge()

    assert _sha(hive, BRANCH) == approved != undone_from[0]
    assert not _git("status", "--porcelain", cwd=tree).stdout
    assert _bounced(fakebd) is (scene != "retry-refused")


# ---- work that arrives while the union tier works -----------------------------------------------


@pytest.mark.parametrize("step", ["not-eligible", "main-not-ready", "union-conflicts"])
def test_the_union_tier_leaves_the_worktree_alone(hive, fakebd, monkeypatch, step):
    """It never touches the bead's worktree, so it has nothing to undo there; and a union merge
    that conflicts was aborted, so it has nothing to undo in the main clone either."""
    approved = _ready(hive, fakebd, "deleted" if step == "union-conflicts" else "divergent")
    _union(hive, "docs/*" if step == "not-eligible" else "shared.txt")
    tree, edited = _wt(hive, BEAD), [_wt(hive, BEAD)]

    def arrives():
        _unstaged(tree)
        if step == "main-not-ready":
            _unstaged(hive.main)
            edited.append(hive.main)

    _after(monkeypatch, worktree_merge, "merge_conflict_paths", arrives)
    if step == "union-conflicts":
        _after(monkeypatch, worktree_merge, "merge_with_union", lambda: _unstaged(hive.main))
        edited.append(hive.main)
    before = _sha(hive)

    with pytest.raises(typer.Exit):
        _merge()

    assert [(where / "keep.txt").read_text() for where in edited] == ["edited\n"] * len(edited)
    assert _sha(hive) == before and _sha(hive, BRANCH) == approved
    assert _bounced(fakebd) is (step != "main-not-ready")


# ---- work that arrives in the main clone while the merge is validated ---------------------------


@pytest.mark.parametrize("edit", DROPPED)
def test_a_red_merge_is_not_undone_over_edits_a_conversion_drops(hive, fakebd, monkeypatch, edit):
    _ready(hive, fakebd, "clean")
    before, held = _sha(hive), []

    def arrives():
        edit(hive.main)
        held.append((hive.main / "keep.txt").read_bytes())

    _during_validation(monkeypatch, arrives, 1)

    with pytest.raises(typer.Exit):
        _merge()

    assert [(hive.main / "keep.txt").read_bytes()] == held
    assert _sha(hive, "main^1") == before and fakebd.beads[BEAD]["status"] != "closed"


# ---- submodules ---------------------------------------------------------------------------------


def _submodule(hive) -> None:
    """Commit the submodule ``sub`` on main, at the first of the two commits it has."""
    lib = hive.root / "lib"
    lib.mkdir()
    _git("init", "-q", cwd=lib)
    _git("config", "user.name", "t", cwd=lib)
    _git("config", "user.email", "t@example.com", cwd=lib)
    _commit(lib, "one\n", fname="file")
    _commit(lib, "two\n", fname="file")
    add = ("submodule", "--quiet", "add", str(lib), "sub")
    _git("-c", "protocol.file.allow=always", *add, cwd=hive.main)
    _git("checkout", "-q", "HEAD~1", cwd=hive.main / "sub")
    _git("add", "-A", cwd=hive.main)
    _git("commit", "-qm", "chore: add a submodule", cwd=hive.main)


def _check_out_submodule(tree) -> None:
    update = ("submodule", "--quiet", "update", "--init")
    _git("-c", "protocol.file.allow=always", *update, cwd=tree)


def _move_submodule(tree) -> None:
    """Commit it at its second commit."""
    _git("fetch", "-q", "origin", cwd=tree / "sub")
    _git("checkout", "-q", "FETCH_HEAD", cwd=tree / "sub")
    _git("commit", "-qam", "chore: move the submodule", cwd=tree)


def _in_submodule(tree) -> tuple:
    files = {path.name: path.read_text() for path in (tree / "sub").iterdir() if path.is_file()}
    return _git("rev-parse", "HEAD", cwd=tree / "sub").stdout, files


def _untouched(sub):
    pass


def _worked_in(sub):
    """A commit that no branch holds, and an edit on top."""
    _git("config", "user.name", "t", cwd=sub)
    _git("config", "user.email", "t@example.com", cwd=sub)
    _commit(sub, "mine\n", fname="mine")
    (sub / "file").write_text("edited\n")


@pytest.mark.parametrize("recurse", ["false", "true"])
@pytest.mark.parametrize("act", [_untouched, _worked_in])
@pytest.mark.parametrize("step", ["stopped", "undone", "main"])
def test_a_moved_submodule_stops_nothing_and_its_checkout_is_left_alone(
    hive, fakebd, monkeypatch, step, act, recurse
):
    """A merge or a replay moves the pointer only, so git shows the submodule as changed. The way
    back touches it as little, also where ``submodule.recurse`` has a reset go into it."""
    _submodule(hive)
    scene = {"stopped": "divergent", "undone": "replayable", "main": "clean"}[step]

    def own(tree):
        _check_out_submodule(tree)
        if step == "main":
            _move_submodule(tree)

    approved = _ready(hive, fakebd, scene, own)
    _git("config", "submodule.recurse", recurse, cwd=hive.main)
    where, held = hive.main if step == "main" else _wt(hive, BEAD), []

    def arrives():
        assert " M sub\n" in _git("status", "--porcelain", cwd=where).stdout
        act(where / "sub")
        held.append(_in_submodule(where))

    if step == "main":
        _during_validation(monkeypatch, arrives, 1)
    else:
        _move_submodule(hive.main)
        if step == "stopped":
            _after(monkeypatch, worktree, "rebase_onto", arrives)
        else:
            _undone_after(monkeypatch, hive, "retry-conflicts", arrives)
    before = _sha(hive)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved
    assert [_in_submodule(where)] == held
    if step == "main":
        assert _sha(hive) == before
    if act is _untouched:
        assert not _git("status", "--porcelain", cwd=where).stdout


def _remove_submodule(tree) -> None:
    _git("rm", "-q", "sub", cwd=tree)
    _git("commit", "-qm", "chore: drop the submodule", cwd=tree)


def _rename_submodule(tree) -> None:
    _git("mv", "sub", "moved", cwd=tree)
    _git("commit", "-qm", "chore: rename the submodule", cwd=tree)


def _submodule_gone(hive, fakebd, monkeypatch, step, gone, recurse, arrives) -> str:
    """Main drops the submodule that mr-11 has checked out. ``arrives()`` runs when the replay
    has stopped, or before it is undone, with the checkout left behind as an untracked one."""
    _submodule(hive)
    scene = "divergent" if step == "stopped" else "replayable"
    approved = _ready(hive, fakebd, scene, _check_out_submodule)
    gone(hive.main)
    _git("config", "submodule.recurse", recurse, cwd=hive.main)

    def left_behind():
        assert "?? sub/\n" in _git("status", "--porcelain", cwd=_wt(hive, BEAD)).stdout
        arrives()

    if step == "stopped":
        _after(monkeypatch, worktree, "rebase_onto", left_behind)
    else:
        _undone_after(monkeypatch, hive, "retry-conflicts", left_behind)
    return approved


GONE = pytest.mark.parametrize("gone", [_remove_submodule, _rename_submodule])
RECURSE = pytest.mark.parametrize("recurse", ["false", "true"])
WAY_BACK = pytest.mark.parametrize("step", ["stopped", "undone"])


@RECURSE
@GONE
@WAY_BACK
@pytest.mark.parametrize("act", [_untouched, _worked_in])
def test_a_submodule_main_dropped_stops_nothing_and_its_checkout_is_left_alone(
    hive, fakebd, monkeypatch, step, gone, recurse, act
):
    tree, held = _wt(hive, BEAD), []

    def arrives():
        act(tree / "sub")
        held.append(_in_submodule(tree))

    approved = _submodule_gone(hive, fakebd, monkeypatch, step, gone, recurse, arrives)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved
    assert [_in_submodule(tree)] == held
    if act is _untouched:
        assert not _git("status", "--porcelain", cwd=tree).stdout


@RECURSE
@GONE
@WAY_BACK
def test_the_printed_way_back_leaves_a_submodule_main_dropped_alone(
    hive, fakebd, monkeypatch, capsys, step, gone, recurse
):
    """An edit elsewhere has the replay left standing. The printed command ends it once and for
    all, and keeps the work in the submodule."""
    tree, held = _wt(hive, BEAD), []
    committed = []

    def arrives():
        committed.append(_git("rev-parse", "HEAD", cwd=tree / "sub").stdout.strip())
        _worked_in(tree / "sub")
        _unstaged(tree)
        held.append(_in_submodule(tree))

    with monkeypatch.context() as scoped:
        approved = _submodule_gone(hive, fakebd, scoped, step, gone, recurse, arrives)
        capsys.readouterr()
        with pytest.raises(typer.Exit):
            _merge()
    err = capsys.readouterr().err
    assert "nothing landed" in err and "keep.txt" in err and not _bounced(fakebd)

    command = err[err.index("git -C ") :].splitlines()[0]
    _git(*shlex.split(command)[1:], cwd=hive.main)

    assert [_in_submodule(tree)] == held and _sha(hive, BRANCH) == approved
    _git("checkout", "-q", "keep.txt", cwd=tree)
    _git("checkout", "-qf", committed[0], cwd=tree / "sub")
    with pytest.raises(typer.Exit):
        _merge()
    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved


@pytest.mark.parametrize("at", ["sub", "sub.ign"], ids=["file", "directory"])
@WAY_BACK
def test_a_nested_repository_in_the_way_of_no_submodule_is_still_refused(
    hive, fakebd, monkeypatch, capsys, step, at
):
    """Main dropped a file, or a directory, and a repository was made in its place meanwhile:
    the way back would write into it, or put the file there."""
    name = at if at == "sub" else f"{at}/file"
    (hive.main / name).parent.mkdir(exist_ok=True)
    (hive.main / name).write_text("main's\n")
    _git("add", "-f", name, cwd=hive.main)
    _git("commit", "-qm", "chore: add it", cwd=hive.main)
    _ready(hive, fakebd, "divergent" if step == "stopped" else "replayable")
    _git("rm", "-q", name, cwd=hive.main)
    _git("commit", "-qm", "chore: drop it", cwd=hive.main)
    nested = _wt(hive, BEAD) / at

    def arrives():
        nested.mkdir()
        _git("init", "-q", cwd=nested)
        _git("config", "user.name", "t", cwd=nested)
        _git("config", "user.email", "t@example.com", cwd=nested)
        _commit(nested, "mine\n", fname="file")

    if step == "stopped":
        _after(monkeypatch, worktree, "rebase_onto", arrives)
    else:
        _undone_after(monkeypatch, hive, "retry-refused", arrives)

    assert at in _refused(hive, fakebd, capsys)

    assert (nested / "file").read_text() == "mine\n"


def test_edits_in_a_submodule_are_kept_where_the_way_back_has_files(
    hive, fakebd, monkeypatch, capsys
):
    """Main made a submodule of a directory: undoing the replay would write the files into it."""
    (hive.main / "sub").mkdir()
    _commit(hive.main, "vendored\n", fname="sub/file")
    _ready(hive, fakebd, "replayable")
    _git("rm", "-rq", "sub", cwd=hive.main)
    _submodule(hive)
    tree = _wt(hive, BEAD)

    def arrives():
        _check_out_submodule(tree)
        (tree / "sub" / "file").write_text("edited\n")

    _undone_after(monkeypatch, hive, "retry-refused", arrives)

    assert "sub" in _refused(hive, fakebd, capsys)

    assert (tree / "sub" / "file").read_text() == "edited\n"
