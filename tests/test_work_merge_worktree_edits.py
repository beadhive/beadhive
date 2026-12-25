"""A bead merge never discards uncommitted work in the bead's own worktree (bh-ktxadq).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``; ``submit``, ``approve`` and ``merge``
are the real verbs. No sleeps and no clocks: what happens "meanwhile" happens at an injected step.

| Case | Outcome | Tests |
|---|---|---|
| The merge conflicts, edits in the worktree | refused, all as before | ``*_before_a_conflict_*`` |
| Same, but the worktree cannot be read, or is elsewhere | refused | ``*_unreadable_*`` |
| Same, but there is no worktree | bounced, as before | ``*_without_a_worktree_*`` |
| No conflict, edits in the worktree | merges, edits kept | ``*_without_a_conflict_*`` |
| Untracked files | kept on every path | ``*_untracked_*`` |
| Edits made while the replay is stopped or running | replay left as it is | ``*_stopped_*`` |
| Edits made after the replay, before its undo | replay not undone | ``*_not_undone_*`` |
| Same, without edits | replay undone, as before | ``*_is_undone_*`` |
| Edits made while the union tier works | kept | ``*_union_tier_*`` |

A conflict with a clean worktree behaves as before; ``test_work``, ``test_worktree`` and
``test_work_land_proof`` cover it.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import typer

from beadhive import config_store, host, work, worktree, worktree_merge
from test_work import CONFIG_YAML, _commit, _git, _set_line, _wt, fakebd, hive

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
    "deleted": (["L0\nmine\n"], [None]),
}


def _ready(hive, fakebd, scene: str) -> str:
    """Set ``scene`` up; return the commit approved for mr-11."""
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


EDITS = pytest.mark.parametrize("edit", [_unstaged, _staged, _both])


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

    work.merge(bead=BEAD, hive="myrepo", rm=True, molecule=False)  # --rm keeps it too

    assert _held(tree) == held
    assert _sha(hive, "main^2") == approved and fakebd.beads[BEAD]["status"] == "closed"


def test_a_conflict_without_a_worktree_is_bounced(hive, fakebd):
    """A reclaimed worktree holds no edits; the conflict is reported as such, as before."""
    approved = _ready(hive, fakebd, "divergent")
    _git("worktree", "remove", str(_wt(hive, BEAD)), cwd=hive.main)

    with pytest.raises(typer.Exit):
        _merge()

    assert _bounced(fakebd) and _sha(hive, BRANCH) == approved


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


# ---- work that arrives during the replay --------------------------------------------------------


def _in_the_conflict(tree):
    path = tree / "shared.txt"
    path.write_text(path.read_text() + "resolved by hand\n")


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
    [_unstaged, _staged, _both, _staged_only, _in_the_conflict, _untracked_in_the_way, _committed],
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
@pytest.mark.parametrize("act", [_unstaged, _staged, _both, _committed])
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

    if act is _unstaged:  # the printed way back keeps the edit
        command = err[err.index("git -C ") :].splitlines()[0]
        _git(*shlex.split(command)[1:], cwd=hive.main)
        assert _sha(hive, BRANCH) == approved
        assert (tree / "keep.txt").read_text() == "edited\n"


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
