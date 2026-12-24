"""A single-bead merge lands the commit its review approved, or nothing (bh-ayaytq).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``; ``submit``, ``approve`` and
``merge`` are the real verbs. No sleeps and no clocks: what happens "meanwhile" happens at an
injected point.

| Case (human review) | Outcome | Tests |
|---|---|---|
| Branch unchanged since the approval | merges the approved commit | ``*_unchanged_*`` |
| Commit added, rewritten, rebased by hand, rewound | refused; nothing changes | ``*_moved_*`` |
| Rewound to a version an older approval named | refused | ``*_older_approval_*`` |
| Rewound to a commit without work of its own | refused; says how to put it back | ``*_no_work_*`` |
| Refreshed from its container by bh | merges | ``*_refreshed_*`` |
| Refreshed, but resolved by hand | refused | ``*_hand_resolved_*`` |
| Replayed by a merge that was then interrupted | the rerun merges | ``*_replay_*`` |
| Replayed by a merge, then a commit added | refused | ``*_replay_*`` |
| Already landed | the rerun reconciles | ``*_already_landed_*`` |
| Approval that records no commit; no approval | refused, and says so | ``*_records_no_*`` |
| Moved between the check and the merge commit | refused, nothing lands | ``*_while_*`` |
| Shared land that lost a push race | lands what was approved | ``*_lost_race_*`` |
| Landing through a pull request | refused before the push | ``*_pull_request_*`` |
| Review not human | merges the branch as it is | ``*_review_off_*`` |

Batch merges and molecule finishes do not run this check; ``test_work`` covers them.
"""

from __future__ import annotations

import copy
import shlex

import pytest
import typer

from beadhive import config_store, host, work, work_backup, work_group, work_logic, worktree
from test_work import (
    CONFIG_YAML,
    CONFIG_YAML_PR,
    _commit,
    _git,
    _mol_branch,
    _set_line,
    _take_to_approved,
    _wt,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

BEAD = "mr-10"
BRANCH = f"wt/bead/issue/{BEAD}"
OTHER = "wt/bead/issue/mr-11"


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """Merge-slot holder tokens key on ``host.host_id()``: mint it as ``bh config init`` does."""
    host.mint_if_needed()


def _sha(hive, ref="main") -> str:
    return _git("rev-parse", ref, cwd=hive.main).stdout.strip()


def _merge(bead=BEAD) -> None:
    work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)


def _status(fakebd, bead=BEAD) -> str:
    return fakebd.beads[bead]["status"]


def _approved(hive, fakebd, bead=BEAD) -> str:
    """Take ``bead`` to approved; return the approved commit."""
    fakebd.seed(bead, title="t")
    _take_to_approved(hive, fakebd, bead)
    return _sha(hive, f"wt/bead/issue/{bead}")


def _state(hive, fakebd, bead=BEAD) -> tuple:
    """Every ref, both checkouts and all bead state: what a refusal must leave alone."""
    trees = [hive.main, _wt(hive, bead)]
    return (
        _git("for-each-ref", "--format=%(refname) %(objectname)", cwd=hive.main).stdout,
        [_git("status", "--porcelain", "--branch", cwd=t).stdout for t in trees],
        copy.deepcopy((fakebd.beads, fakebd.states, fakebd.gates)),
    )


def _refused(capsys, bead=BEAD) -> str:
    capsys.readouterr()
    with pytest.raises(typer.Exit) as stopped:
        _merge(bead)
    assert stopped.value.exit_code == 1
    return capsys.readouterr().err


def _refused_unchanged(hive, fakebd, capsys, bead=BEAD) -> str:
    before = _state(hive, fakebd, bead)
    err = _refused(capsys, bead)
    assert _state(hive, fakebd, bead) == before
    assert "Nothing was merged or changed" in err
    return err


def _follow(err: str) -> None:
    """Run the commands a refusal prints, one after the other, exactly as printed."""
    ran = []
    for line in err.splitlines():
        words = shlex.split(line, comments=True) if line.startswith("      ") else []
        if not words:
            continue
        ran.append(words[2] if words[0] == "bh" else words[0])
        if words[0] == "git":
            _git(*words[1:], cwd=".")
        elif words[2] == "submit":
            assert words[4] == "--as"
            work.submit(bead=words[3], as_=words[5], hive="myrepo")
        elif words[2] == "approve":
            work.approve(bead=words[3], as_="rev/other", hive="myrepo")
        else:
            assert words[:3] == ["bh", "work", "merge"]
            _merge(words[3])
    assert ran in (["submit", "approve", "merge"], ["git", "merge"])


# ---- the branch is what was approved ------------------------------------------------------------


def test_an_unchanged_branch_merges_the_approved_commit(hive, fakebd):
    approved = _approved(hive, fakebd)
    _merge()
    assert _sha(hive, "main^2") == approved and _status(fakebd) == "closed"


# ---- the branch moved ---------------------------------------------------------------------------


def _add(hive):
    _commit(_wt(hive, BEAD), "feat: never reviewed", fname="extra.txt")


def _amend(hive):
    (_wt(hive, BEAD) / "change.txt").write_text("never reviewed\n")
    _git("commit", "-qa", "--amend", "-m", "feat: the change", cwd=_wt(hive, BEAD))


def _reword(hive):
    """The tree is the approved one; the commit is not."""
    _git("commit", "-q", "--amend", "-m", "feat: another message", cwd=_wt(hive, BEAD))


def _rebase_by_hand(hive):
    _commit(hive.main, "chore: main moves", fname="main.txt")
    _git("rebase", "-q", "main", cwd=_wt(hive, BEAD))


@pytest.mark.parametrize("shared", [False, True], ids=["private-main", "shared-main"])
@pytest.mark.parametrize("move", [_add, _amend, _reword, _rebase_by_hand])
def test_a_moved_branch_is_refused_and_lands_once_reviewed_again(
    hive, fakebd, capsys, move, shared
):
    """The refusal names both commits, changes nothing, and the commands it prints work."""
    if shared:
        _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    approved = _approved(hive, fakebd)
    move(hive)
    head = _sha(hive, BRANCH)

    err = _refused_unchanged(hive, fakebd, capsys)

    assert approved in err and head in err and approved != head
    assert not fakebd.did("merge-slot", "acquire")

    _follow(err)

    assert _sha(hive, "main^2") == head and _status(fakebd) == "closed"


def test_the_refusal_does_not_send_an_approved_bead_to_resume(hive, fakebd, capsys):
    """``resume`` takes only a bead that review sent back, so it is not a way forward here."""
    _approved(hive, fakebd)
    _add(hive)
    assert "work resume" not in _refused(capsys)
    fakebd.states[BEAD]["review"] = ""  # a real approve drops the review label
    with pytest.raises(typer.Exit):
        work.resume(bead=BEAD, as_="", hive="myrepo")


def test_a_branch_moved_back_to_an_older_approval_is_refused(hive, fakebd, capsys):
    """Only the newest approval stands: a later submit replaced what the older one approved."""
    older = _approved(hive, fakebd)
    _add(hive)
    work.submit(bead=BEAD, hive="myrepo")
    fakebd.approve(BEAD)
    newer = _sha(hive, BRANCH)
    _git("reset", "-q", "--hard", older, cwd=_wt(hive, BEAD))

    err = _refused_unchanged(hive, fakebd, capsys)

    assert newer in err and older in err


@pytest.mark.parametrize("where", ["fork-point", "sibling"])
def test_a_branch_moved_to_no_work_of_its_own_is_refused_and_can_be_put_back(
    hive, fakebd, capsys, where
):
    """Rewound to where it forked, or onto a commit another bead landed: there is nothing to
    resubmit, so the way on is the approved commit itself."""
    approved = _approved(hive, fakebd)
    to = _sha(hive)
    if where == "sibling":
        fakebd.seed("mr-11", title="t")
        work.claim(bead="mr-11", as_="", hive="myrepo")
        _commit(_wt(hive, "mr-11"), "feat: a sibling", fname="sibling.txt")
        work.submit(bead="mr-11", hive="myrepo")
        fakebd.approve("mr-11")
        to = _sha(hive, OTHER)
        _merge("mr-11")
    _git("reset", "-q", "--hard", to, cwd=_wt(hive, BEAD))

    err = _refused_unchanged(hive, fakebd, capsys)

    assert approved in err and to in err and "nothing to resubmit" in err

    _follow(err)

    assert _sha(hive, "main^2") == approved and _status(fakebd) == "closed"


def test_an_approved_commit_this_clone_does_not_hold_is_refused(hive, fakebd, capsys):
    _approved(hive, fakebd)
    gate = fakebd.gates[-1]
    gate["description"] = f"blocks {BEAD}\n\nReason: bh:review {'d' * 40}"
    err = _refused_unchanged(hive, fakebd, capsys)
    assert "d" * 40 in err and "not found in this clone" in err


# ---- the branch moved, but only by bh -----------------------------------------------------------


def _nested_epic(hive, fakebd) -> tuple[str, str, str]:
    """An approved epic nested in a container that has moved on: ``(epic, branch, container)``."""
    _mol_branch(hive, "mr-1", "feat: the container's own work")
    fakebd.seed("mr-1", title="outer", issue_type="epic")
    fakebd.seed("mr-1.1", title="inner", issue_type="epic", parent="mr-1")
    branch, container = "wt/bead/epic/mr-1.1", "wt/bead/epic/mr-1"
    _git("branch", branch, container, cwd=hive.main)
    _entry, tree, _branch = worktree.ensure(
        worktree.config.load(), "myrepo", bead="mr-1.1", kind="epic"
    )
    _commit(tree, "feat: the inner epic", fname="inner.txt")
    reason = f"bh:review {_sha(hive, branch)}"
    fakebd(["bd", "gate", "create", "--type", "human", "--blocks", "mr-1.1", "--reason", reason])
    fakebd.approve("mr-1.1")
    return branch, container, tree


def _advance_container(hive, container, fname="late.txt") -> None:
    _git("checkout", "-q", container, cwd=hive.main)
    _commit(hive.main, "feat: the container moves", fname=fname)
    _git("checkout", "-q", "main", cwd=hive.main)


def test_a_branch_refreshed_from_its_container_still_merges(hive, fakebd):
    """``bh work refresh`` and the refresh ``assign`` / ``claim`` run move a nested epic's branch
    after its approval; they add nothing that was not reviewed."""
    branch, container, _tree = _nested_epic(hive, fakebd)
    approved = _sha(hive, branch)
    _advance_container(hive, container)
    entry = worktree.locate(worktree.config.load(), "myrepo", "mr-1.1", kind="epic")[0]
    assert worktree.refresh_container(entry, branch, container).status == "refreshed"
    refreshed = _sha(hive, branch)
    assert refreshed != approved

    _merge("mr-1.1")

    assert _sha(hive, f"{container}^2") == refreshed and _status(fakebd, "mr-1.1") == "closed"


def test_a_refresh_with_a_hand_resolved_conflict_is_refused(hive, fakebd, capsys):
    """The refresh's own subject does not make a hand-written resolution reviewed."""
    branch, container, tree = _nested_epic(hive, fakebd)
    _advance_container(hive, container)
    _git("merge", "-q", "--no-commit", "--no-ff", container, cwd=tree)
    (tree / "inner.txt").write_text("written during the merge\n")
    _git("add", "-A", cwd=tree)
    _git("commit", "-qm", worktree.refresh_subject(branch, container), cwd=tree)
    before = _sha(hive, container)

    err = _refused(capsys, "mr-1.1")

    assert "Nothing was merged or changed" in err and _sha(hive, container) == before


def _ready_replayed(hive, fakebd) -> str:
    """mr-10 and mr-11 add the same line and mr-10 has landed, so the merge of mr-11 has to replay
    its branch first. Returns the commit approved for mr-11."""
    _set_line(hive.main, "L0\n")
    for bead in ("mr-10", "mr-11"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=f"{bead}.txt")
        _set_line(_wt(hive, bead), "L0\nsame\n")
        if bead == "mr-11":
            _set_line(_wt(hive, bead), "L0\nsame\nown\n")
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    _merge("mr-10")
    return _sha(hive, OTHER)


def _interrupt_after_replay(monkeypatch) -> None:
    """The operator's Ctrl-C arrives when the branch is replayed and nothing is merged yet."""
    real = worktree.merge_no_ff
    calls = []

    def merge_no_ff(*args, **kwargs):
        calls.append(args)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    monkeypatch.setattr("beadhive.worktree_merge.merge_no_ff", merge_no_ff)


@pytest.mark.parametrize("then_added", [False, True])
def test_a_replay_left_by_an_interrupted_merge_is_the_approved_work(
    hive, fakebd, monkeypatch, capsys, then_added
):
    """The rerun knows the replay for the merge's own and lands it. A commit on top of it is not."""
    approved, before = _ready_replayed(hive, fakebd), _sha(hive)
    with monkeypatch.context() as scoped:
        _interrupt_after_replay(scoped)
        with pytest.raises(KeyboardInterrupt):
            _merge("mr-11")
    replayed = _sha(hive, OTHER)
    assert replayed != approved and _sha(hive) == before

    if then_added:
        _commit(_wt(hive, "mr-11"), "feat: never reviewed", fname="extra.txt")
        err = _refused_unchanged(hive, fakebd, capsys, "mr-11")
        assert approved in err and _sha(hive, OTHER) in err
        return
    _merge("mr-11")

    assert _sha(hive, "main^2") == replayed and _status(fakebd, "mr-11") == "closed"


# ---- the branch moves while the merge is under way ----------------------------------------------


def _new_work(tree) -> None:
    _commit(tree, "feat: never reviewed", fname="extra.txt")


def test_a_branch_that_moves_while_the_merge_waits_lands_nothing(hive, fakebd, monkeypatch, capsys):
    """The check passed, then a commit arrived while the merge waited for the slot."""
    approved, before = _approved(hive, fakebd), _sha(hive)
    real_slot = work_group.merge_slot

    def slot(*args, **kwargs):
        _new_work(_wt(hive, BEAD))
        return real_slot(*args, **kwargs)

    monkeypatch.setattr(work_group, "merge_slot", slot)

    err = _refused(capsys)

    head = _sha(hive, BRANCH)
    assert _sha(hive) == before and _status(fakebd) != "closed"
    assert approved in err and head in err and _sha(hive, f"{BRANCH}^") == approved
    assert fakebd.states[BEAD]["review"] != "changes-requested"
    assert fakebd.did("merge-slot", "release")


def test_a_commit_made_while_the_merge_starts_does_not_land(hive, fakebd, monkeypatch):
    """The last moment: the merge command itself names the approved commit, not the branch."""
    approved = _approved(hive, fakebd)
    real = worktree.merge_no_ff

    def merge_no_ff(*args, **kwargs):
        _new_work(_wt(hive, BEAD))
        return real(*args, **kwargs)

    monkeypatch.setattr("beadhive.worktree_merge.merge_no_ff", merge_no_ff)

    _merge()

    assert _sha(hive, "main^2") == approved and not (hive.main / "extra.txt").exists()
    assert _sha(hive, f"{BRANCH}^") == approved  # the new commit is still on the branch


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_commit_made_while_the_merge_replays_lands_nothing(
    hive, fakebd, monkeypatch, capsys, when
):
    """The replay moves the whole branch, so it carries along a commit that just arrived: made
    before git starts, or in the bead's worktree while git replays there."""
    approved, before, tree = _ready_replayed(hive, fakebd), _sha(hive), _wt(hive, "mr-11")
    if when == "before":
        real = worktree.rebase_onto

        def rebase_onto(target, onto):
            _new_work(tree)
            return real(target, onto)

        monkeypatch.setattr(worktree, "rebase_onto", rebase_onto)
    else:
        real, once = worktree.run, hive.root / "once"
        commit = (
            f"test -e {once} || {{ : > {once}; echo x > extra.txt; git add extra.txt; "
            "git commit -qm 'feat: never reviewed'; }"
        )

        def run(cmd, **kwargs):
            replaying = "rebase" in cmd and "--abort" not in cmd
            return real([*cmd, "--exec", commit] if replaying else cmd, **kwargs)

        monkeypatch.setattr(worktree, "run", run)

    err = _refused(capsys, "mr-11")

    assert _sha(hive) == before and _status(fakebd, "mr-11") != "closed"
    assert (tree / "extra.txt").exists() and "is left at" in err
    assert fakebd.states["mr-11"]["review"] != "changes-requested"

    err = _refused_unchanged(hive, fakebd, capsys, "mr-11")  # the rerun is not fooled either

    assert approved in err and _sha(hive, OTHER) in err


# ---- already landed -----------------------------------------------------------------------------


def test_an_already_landed_bead_is_reconciled(hive, fakebd):
    """The merge landed and its close failed. Whatever the gates say now, the code is on main."""
    _approved(hive, fakebd)
    fakebd.close_failures[BEAD] = 9
    with pytest.raises(typer.Exit):
        _merge()
    landed = _sha(hive)
    fakebd.close_failures.clear()
    fakebd.gates.clear()

    _merge()

    assert _sha(hive) == landed and _status(fakebd) == "closed"


def test_a_commit_added_to_an_already_landed_branch_is_refused(hive, fakebd, capsys):
    approved = _approved(hive, fakebd)
    fakebd.close_failures[BEAD] = 9
    with pytest.raises(typer.Exit):
        _merge()
    fakebd.close_failures.clear()
    _add(hive)

    err = _refused_unchanged(hive, fakebd, capsys)

    assert approved in err and _sha(hive, BRANCH) in err


# ---- approvals without a commit -----------------------------------------------------------------


@pytest.mark.parametrize("gate", ["no-commit", "no-gate", "not-approved"])
def test_an_approval_that_records_no_commit_is_refused_and_says_so(hive, fakebd, capsys, gate):
    """Older gates, opened by hand, say ``bh:review`` and no commit. Nothing then shows what was
    reviewed, so the bead needs one more review."""
    head = _approved(hive, fakebd)
    if gate == "no-commit":
        fakebd.gates[-1]["description"] = f"blocks {BEAD}\n\nReason: bh:review "
    elif gate == "not-approved":
        fakebd.gates[-1]["close_reason"] = "superseded by resubmit 1234567"
    else:
        fakebd.gates.clear()

    err = _refused_unchanged(hive, fakebd, capsys)

    assert "no approved review gate records which commit was reviewed" in err and head in err

    _follow(err)

    assert _status(fakebd) == "closed"


# ---- the other ways to land ---------------------------------------------------------------------


@pytest.mark.parametrize("moves", [False, True])
def test_a_shared_land_that_lost_race_after_race_lands_only_the_approved_work(
    hive, fakebd, monkeypatch, capsys, moves
):
    """Each retry merges what the attempt before it merged (here the merge's own replay); when the
    pushes run out the branch stays replayed, and the rerun still knows it. A commit that arrives
    between two attempts stops the land."""
    approved = _ready_replayed(hive, fakebd)
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
    monkeypatch.setattr(work_backup, "secret_scan", lambda *_a: (True, ""))
    before, real = _sha(hive), worktree.shared_push
    offered = []

    def lost(cfg, entry, sha, expected):
        offered.append(_sha(hive, f"{sha}^2"))
        if moves:
            _new_work(_wt(hive, "mr-11"))
        return worktree.SharedPush(worktree.SHARED_STALE, "origin", "stale info")

    with monkeypatch.context() as scoped:
        scoped.setattr(worktree, "shared_push", lost)
        err = _refused(capsys, "mr-11")
    assert _sha(hive) == before and approved not in offered and len(set(offered)) == 1

    if moves:
        assert len(offered) == 1 and "moved from" in err
        assert _sha(hive, f"{OTHER}^") == offered[0]
        return
    assert len(offered) == 4 and worktree.shared_push is real

    _merge("mr-11")

    assert _sha(hive, "main^2") == offered[0] and _status(fakebd, "mr-11") == "closed"
    assert _git("rev-parse", "main", cwd=hive.remote).stdout.strip() == _sha(hive)


def test_a_moved_branch_opens_no_pull_request(hive, fakebd, monkeypatch, capsys):
    hive.cfg_path.write_text(CONFIG_YAML_PR)
    config_store.clear_load_cache()
    approved = _approved(hive, fakebd)
    _add(hive)
    pushed = []
    monkeypatch.setattr(worktree, "push_branch", lambda *a: pushed.append(a) or 0)

    err = _refused_unchanged(hive, fakebd, capsys)

    assert approved in err and pushed == []


@pytest.mark.parametrize("meanwhile", [False, True])
def test_with_review_off_the_branch_merges_as_it_is(hive, fakebd, monkeypatch, meanwhile):
    """Another review gate decides there (CI, a pull request), so no approval is compared."""
    _approved(hive, fakebd)
    hive.cfg_path.write_text(CONFIG_YAML.replace('review_gate: "human"', 'review_gate: "gh:run"'))
    config_store.clear_load_cache()
    if meanwhile:
        real_slot = work_group.merge_slot

        def slot(*args, **kwargs):
            _add(hive)
            return real_slot(*args, **kwargs)

        monkeypatch.setattr(work_group, "merge_slot", slot)
    else:
        _add(hive)

    _merge()

    assert _sha(hive, "main^2") == _sha(hive, BRANCH) and (hive.main / "extra.txt").exists()
    assert _status(fakebd) == "closed"


def test_the_standing_approval_is_the_newest_approved_gate():
    """Chosen by time, whatever order bd lists the gates in; a gate closed otherwise never is."""
    gates = [
        {"id": "g-b", "close_reason": "approved by rev/a", "created_at": "2026-12-24T10:00:00Z"},
        {"id": "g-c", "close_reason": "changes requested", "created_at": "2026-12-24T12:00:00Z"},
        {"id": "g-a", "close_reason": "approved by rev/a", "created_at": "2026-12-24T11:00:00Z"},
        {"id": "g-d", "close_reason": None, "created_at": "2026-12-24T13:00:00Z"},
    ]
    assert work_logic.standing_approval(gates)["id"] == "g-a"
    assert work_logic.standing_approval(gates[::-1])["id"] == "g-a"
    assert work_logic.standing_approval(gates[1::2]) == {}
