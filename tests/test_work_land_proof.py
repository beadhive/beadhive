"""A landed merge is closed only on a green verdict for the landed code (bh-fb9e9r).

Real git in a tmp hive plus the faked ``bd`` of ``test_work``. The validation command logs each
execution, so "did the owed validation run" is counted, never inferred. The disk floor is the
injected refusal: ``validation_admission._statvfs`` answers from :class:`Disk`, which a test fills
and frees at a chosen point. No sleeps, no clocks, no real disk.

| Case | Outcome | Tests |
|---|---|---|
| Admission refused before the merge | nothing changes; the rerun merges | ``test_a_refused_*`` |
| Refused after the merge, private base | rolled back, still approved | ``*_private_base_*`` |
| Refused after the merge, shared base | stands, marked, not closed | ``*_shared_base_*`` |
| Refused or red, others' work on the base or the branch | nothing dropped | ``*_never_drops_*`` |
| Interrupted after the merge | stands, not closed; the rerun validates | ``*_interrupted_*`` |
| Red owed validation | rolled back or kept, never closed | ``*_red_owed_*`` |
| The branch was moved onto a commit that is not its merge | kept, owed in full | ``*_moved_*`` |
| Landed by the union tier | the union run and the merge run are both owed | ``*_union_*`` |
| Already green (bh-lvqs) | closed; no run, no metric | ``*_already_green_*`` |
| A later green tree contains it | closed; no run | ``*_later_green_*`` |
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import typer

from beadhive import (
    config_store,
    host,
    otel,
    selective_validation,
    validation_admission,
    work,
    work_group,
    worktree,
)
from test_work import (
    CONFIG_YAML,
    CONFIG_YAML_WITH_UNION,
    _commit,
    _git,
    _mol_branch,
    _restored_two_bead_molecule,
    _set_line,
    _submit_and_approve_batch,
    _take_to_approved,
    _wt,
    _wt_of,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest

GIB = 1024**3
EPIC = "mr-1"
CONTAINER = f"wt/bead/epic/{EPIC}"


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """Merge-slot holder tokens key on ``host.host_id()``: mint it as ``bh config init`` does."""
    host.mint_if_needed()


class Disk:
    """The host's free space as admission sees it."""

    def __init__(self) -> None:
        self.full = False

    def __call__(self, _path: str):
        free = GIB if self.full else 500 * GIB
        return SimpleNamespace(f_blocks=1000 * GIB, f_bavail=free, f_frsize=1)


@pytest.fixture
def disk(monkeypatch) -> Disk:
    fake = Disk()
    monkeypatch.delenv("BH_VALIDATION_DISK_FLOOR", raising=False)
    monkeypatch.setenv("BH_VALIDATION_MEMORY_FLOOR", "0")
    monkeypatch.setattr(validation_admission, "_statvfs", fake)
    return fake


class Landing:
    """The command the landing boundaries run: it logs each execution and is red while its
    ``red`` file exists. Submit keeps the plain ``true``, so a landing never reuses submit's run."""

    def __init__(self, hive, *, extra: str = "", phases=("merge", "merge-main", "postland")):
        self.hive = hive
        self.log = hive.root / "landing.log"
        self.red_file = hive.root / "landing.red"
        script = hive.root / "landing.sh"
        script.write_text(f"echo ran >> {self.log}\ntest ! -e {self.red_file}\n")
        per_phase = ", ".join(f'{phase}: "sh {script}"' for phase in phases)
        hive.cfg_path.write_text(
            CONFIG_YAML.replace(
                'validate_cmd: "true"',
                f'validate_cmd: "true"\n  validate: {{{per_phase}}}{extra}',
            )
        )
        config_store.clear_load_cache()

    @property
    def runs(self) -> int:
        return len(self.log.read_text().splitlines()) if self.log.exists() else 0

    def forget(self) -> None:
        """The recorded verdicts no longer count, as when they expire: the command is a new one."""
        config = self.hive.cfg_path.read_text()
        self.hive.cfg_path.write_text(config.replace("landing.sh", "landing.sh again"))
        config_store.clear_load_cache()

    def turn_red(self) -> None:
        self.red_file.write_text("")


class Metrics:
    """The counters a rerun must not bump again."""

    def __init__(self, monkeypatch) -> None:
        self.seen: list[str] = []
        for name in ("count_validation", "count_merge_outcome", "count_bead_transition"):
            monkeypatch.setattr(otel, name, lambda *_a, _n=name, **_k: self.seen.append(_n))


def _sha(hive, ref="main") -> str:
    return _git("rev-parse", ref, cwd=hive.main).stdout.strip()


def _share(hive) -> None:
    """``main`` gets an upstream, as a real clone has: it is never rewritten."""
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)


def _merge(bead="mr-10") -> None:
    work.merge(bead=bead, hive="myrepo", rm=False, molecule=False)


def _refused(call, *args) -> int:
    with pytest.raises(typer.Exit) as stopped:
        call(*args)
    assert stopped.value.exit_code
    return stopped.value.exit_code


def _status(fakebd, bead="mr-10") -> str:
    return fakebd.beads[bead]["status"]


def _notes(fakebd, bead) -> str:
    return "\n".join(args[2] for _a, args in fakebd.calls if args[:2] == ["note", bead])


def _after_merge(monkeypatch, then) -> None:
    """Run ``then`` right after the merge commit exists, before anything validates it."""
    real = worktree.merge_no_ff

    def merge_no_ff(*args, **kwargs):
        done = real(*args, **kwargs)
        then()
        return done

    monkeypatch.setattr("beadhive.worktree_merge.merge_no_ff", merge_no_ff)
    monkeypatch.setattr(worktree, "merge_no_ff", merge_no_ff)


def _interrupt_validation(monkeypatch):
    """The next clean-checkout validation dies as an operator's Ctrl-C does; undo with the
    returned callable."""
    real = worktree.clean_checkout

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(worktree, "clean_checkout", interrupted)
    return lambda: monkeypatch.setattr(worktree, "clean_checkout", real)


# ---- a bead merge ------------------------------------------------------------------------------


@pytest.mark.parametrize("shared", [False, True])
def test_a_refused_merge_changes_nothing_and_the_rerun_validates(
    hive, fakebd, disk, capsys, shared
):
    """The bh-6eihwy incident: the disk floor refused the validation of a bead landing on main.
    The refusal now comes before the merge commit; the rerun merges and validates, then closes."""
    if shared:
        _share(hive)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    before = _sha(hive)
    disk.full = True

    assert _refused(_merge) == 2

    assert _sha(hive) == before and landing.runs == 0
    err = capsys.readouterr().err
    assert "validation not started" in err and "nothing landed" in err
    assert _status(fakebd) != "closed"
    assert fakebd.states["mr-10"]["review"] != "changes-requested"
    assert fakebd.did("merge-slot", "release")

    disk.full = False
    _merge()

    assert landing.runs == 1 and _status(fakebd) == "closed"
    assert _sha(hive, "main^1") == before


def test_a_refused_admission_does_not_stop_a_merge_that_needs_no_run(hive, fakebd, disk):
    """The merged tree already holds a green verdict (submit's, base unmoved): no run is needed,
    so a full disk refuses nothing, as before."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    disk.full = True
    _merge()
    assert _status(fakebd) == "closed"


def test_a_refusal_after_the_merge_on_a_private_base_is_rolled_back(
    hive, fakebd, disk, monkeypatch, capsys
):
    """The disk fills between the check and the validation: the merge is undone like a red one,
    but the work is not blamed for it, so the bead stays approved."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    before = _sha(hive)
    _after_merge(monkeypatch, lambda: setattr(disk, "full", True))

    _refused(_merge)

    assert _sha(hive) == before and landing.runs == 0
    assert _status(fakebd) != "closed"
    assert fakebd.states["mr-10"]["review"] != "changes-requested"
    assert "rolled main back" in capsys.readouterr().err


def test_a_refusal_after_the_merge_on_a_shared_base_is_marked_and_owed(
    hive, fakebd, disk, monkeypatch, capsys
):
    """A shared base is never rewritten: the merge stands, the bead says it is landed but not
    validated, a rerun that is refused again closes nothing, and one that runs closes it."""
    _share(hive)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    before = _sha(hive)
    with monkeypatch.context() as scoped:
        _after_merge(scoped, lambda: setattr(disk, "full", True))
        _refused(_merge)
    landed = _sha(hive)
    assert _sha(hive, "main^1") == before
    assert _status(fakebd) != "closed"
    assert "landed but NOT validated" in _notes(fakebd, "mr-10")
    assert "landed but NOT validated" in capsys.readouterr().err

    assert _refused(_merge) == 2  # still full

    assert _status(fakebd) != "closed" and landing.runs == 0
    assert "not closed" in capsys.readouterr().err

    disk.full = False
    _merge()

    assert landing.runs == 1 and _status(fakebd) == "closed"
    assert _sha(hive) == landed
    out = capsys.readouterr().out
    assert "already merged" in out and "owed validation" in out


@pytest.mark.parametrize("shared", [False, True])
def test_an_interrupted_validation_is_owed_on_the_rerun(hive, fakebd, monkeypatch, capsys, shared):
    if shared:
        _share(hive)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    landed = _sha(hive)
    assert _git("log", "-1", "--format=%s", "main", cwd=hive.main).stdout.strip() == (
        "chore(merge): bead mr-10"
    )
    assert _status(fakebd) != "closed" and landing.runs == 0

    _merge()

    assert landing.runs == 1 and _status(fakebd) == "closed"
    assert _sha(hive) == landed


@pytest.mark.parametrize("shared", [False, True])
def test_a_red_owed_validation_never_closes_the_bead(hive, fakebd, monkeypatch, capsys, shared):
    """Red on the rerun: a private base is rolled back and the bead bounced, exactly as on the
    first run; a shared base stands and the bead stays open until a green tree contains it."""
    if shared:
        _share(hive)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    before = _sha(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    landed = _sha(hive)
    landing.turn_red()

    _refused(_merge)

    assert landing.runs == 1 and _status(fakebd) != "closed"
    err = capsys.readouterr().err
    assert "RED" in err
    if shared:
        assert _sha(hive) == landed and "not closed" in err
    else:
        assert _sha(hive) == before
        assert fakebd.states["mr-10"]["review"] == "changes-requested"


def test_a_red_owed_validation_never_drops_later_work_from_a_private_base(
    hive, fakebd, monkeypatch, capsys
):
    """Something landed on top since: the base is not rolled back past it."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    _commit(hive.main, "feat: later work", fname="later.txt")
    tip = _sha(hive)
    landing.turn_red()

    _refused(_merge)

    assert _sha(hive) == tip and _status(fakebd) != "closed"


def test_a_red_owed_validation_keeps_an_operators_uncommitted_change(hive, fakebd, monkeypatch):
    """The rerun merges nothing, so nothing vouched for a clean clone: never reset over edits."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    landed = _sha(hive)
    (hive.main / "README.md").write_text("an operator's edit\n")
    landing.turn_red()

    _refused(_merge)

    assert _sha(hive) == landed and _status(fakebd) != "closed"
    assert (hive.main / "README.md").read_text() == "an operator's edit\n"


@pytest.mark.parametrize("on_top", ["operator", "sibling"])
def test_a_moved_branch_never_makes_another_commit_the_beads_merge(
    hive, fakebd, monkeypatch, on_top
):
    """mr-10 landed unvalidated, someone else's work landed on it, and mr-10's branch was then
    rebased onto ``main``, so it points at that work. A red owed validation must not undo it, and a
    green one closes mr-10, whose own merge that tree contains."""
    beads = ("mr-10", "mr-11") if on_top == "sibling" else ("mr-10",)
    for bead in beads:
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=f"{bead}.txt")
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    landing = Landing(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-10")
    resume()
    if on_top == "sibling":
        _merge("mr-11")
        assert _status(fakebd, "mr-11") == "closed"
        landing.forget()
    else:
        _commit(hive.main, "feat: an operator's work", fname="operator.txt")
    tip, runs = _sha(hive), landing.runs
    _git("rebase", "-q", "main", cwd=_wt(hive, "mr-10"))
    assert _sha(hive, "wt/bead/issue/mr-10") == tip
    landing.turn_red()

    _refused(_merge)

    assert _sha(hive) == tip and landing.runs == runs + 1
    assert _status(fakebd) != "closed"
    landing.red_file.unlink()

    _merge()

    assert _sha(hive) == tip and landing.runs == runs + 2
    assert _status(fakebd) == "closed"


def test_an_already_green_landing_closes_with_no_run_and_no_metric(
    hive, fakebd, disk, monkeypatch, capsys
):
    """bh-lvqs: validated, landed, died before the close. The disk is full too: nothing runs."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive)
    _merge()
    landed = _sha(hive)
    fakebd.beads["mr-10"]["status"] = "in_progress"
    metrics = Metrics(monkeypatch)
    disk.full = True
    capsys.readouterr()

    _merge()

    assert landing.runs == 1 and metrics.seen == []
    assert _status(fakebd) == "closed" and _sha(hive) == landed
    assert "already merged" in capsys.readouterr().out


@pytest.mark.parametrize("on_top", [False, True])
def test_a_later_green_tree_that_contains_the_landing_covers_it(hive, fakebd, monkeypatch, on_top):
    """mr-10 landed unvalidated; mr-11 landed on it and validated green. That verdict covers
    mr-10 too, also when a further unvalidated commit sits on top."""
    _share(hive)
    for bead, name in (("mr-10", "ten.txt"), ("mr-11", "eleven.txt")):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=name)
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    landing = Landing(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-10")
    resume()
    _merge("mr-11")
    assert landing.runs == 1 and _status(fakebd, "mr-11") == "closed"
    if on_top:
        _commit(hive.main, "feat: untested", fname="untested.txt")
    metrics = Metrics(monkeypatch)

    _merge("mr-10")

    assert landing.runs == 1 and metrics.seen == []
    assert _status(fakebd, "mr-10") == "closed"


def test_a_merge_that_owes_no_validation_still_reconciles_without_one(hive, fakebd):
    """relaxed: a merge into a container has no validation boundary; the finish validates it."""
    _mol_branch(hive, EPIC)
    fakebd.seed("mr-1.1", title="t")
    work.claim(bead="mr-1.1", as_="", hive="myrepo")
    _commit(_wt_of(hive, "mr-1.1"), "feat: the change")
    work.submit(bead="mr-1.1", hive="myrepo")
    fakebd.approve("mr-1.1")
    landing = Landing(hive)
    _merge("mr-1.1")
    fakebd.beads["mr-1.1"]["status"] = "in_progress"
    _merge("mr-1.1")
    assert landing.runs == 0 and _status(fakebd, "mr-1.1") == "closed"


def test_a_landing_that_goes_through_a_pr_owes_no_local_validation(hive, fakebd):
    """``work.landing: pr`` leaves the merged tip to the PR's checks; the re-run only reconciles."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    landing = Landing(hive, extra="\n  landing: pr")
    branch = "wt/bead/issue/mr-10"
    _git("merge", "-q", "--no-ff", branch, "-m", "chore(merge): bead mr-10", cwd=hive.main)
    _merge()
    assert landing.runs == 0 and _status(fakebd) == "closed"


def _ready_replayed(hive, fakebd) -> None:
    """mr-10 and mr-11 both add the same line; mr-10 has landed, so mr-11 lands only once the merge
    has replayed its branch."""
    _set_line(hive.main, "L0\n")
    for bead in ("mr-10", "mr-11"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=f"{bead}.txt")  # never one commit object
        _set_line(_wt(hive, bead), "L0\nsame\n")
        if bead == "mr-11":
            _set_line(_wt(hive, bead), "L0\nsame\nown\n")
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    _merge("mr-10")


def test_a_refused_replayed_merge_restores_the_approved_branch(hive, fakebd, disk, monkeypatch):
    """The merge replayed the branch, then its validation was refused and the merge undone. The
    bead is still approved, so its branch is the approved one again, not the replayed one."""
    _ready_replayed(hive, fakebd)
    landing = Landing(hive)
    before, approved = _sha(hive), _sha(hive, "wt/bead/issue/mr-11")
    replayed = []

    def fill():
        replayed.append(_sha(hive, "wt/bead/issue/mr-11"))
        disk.full = True

    with monkeypatch.context() as scoped:
        # the first try conflicts and lands nothing; only the second one fills the disk
        _after_merge(scoped, lambda: _sha(hive) != before and fill())
        _refused(_merge, "mr-11")

    assert len(replayed) == 1 and replayed[0] != approved
    assert _sha(hive) == before and landing.runs == 0
    assert _sha(hive, "wt/bead/issue/mr-11") == approved
    assert _git("status", "--porcelain", cwd=_wt(hive, "mr-11")).stdout == ""
    disk.full = False

    _merge("mr-11")

    assert landing.runs == 1 and _status(fakebd, "mr-11") == "closed"


def test_a_rollback_target_is_read_under_the_slot(hive, fakebd, monkeypatch):
    """Another merge lands while this one waits for the slot: a red combination rolls back only
    this bead's merge, never the other's."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    Landing(hive).turn_red()
    real_slot = work_group.merge_slot
    other = []

    def slot(*args, **kwargs):
        if not other:
            _commit(hive.main, "feat: landed while waiting", fname="other.txt")
            other.append(_sha(hive))
        return real_slot(*args, **kwargs)

    monkeypatch.setattr(work_group, "merge_slot", slot)

    _refused(_merge)

    assert _sha(hive) == other[0]


# ---- undoing a merge undoes that merge only -----------------------------------------------------


def _during_validation(monkeypatch, act, outcome) -> None:
    """``act`` happens while the post-merge validation is under way, which is then refused
    (``outcome`` is an exit to raise) or gives the exit code ``outcome``."""
    real = worktree.clean_checkout

    def validate(entry, branch, cmd, **kwargs):
        if kwargs.get("phase") == "molecule":
            return real(entry, branch, cmd, **kwargs)
        act()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(worktree, "clean_checkout", validate)


def _new_commit(where, fname="operator.txt") -> None:
    _commit(where, "feat: someone else's work", fname=fname)


def _new_edit(where) -> None:
    (where / "README.md").write_text("someone else's edit\n")


def _holds(where, act, ref="HEAD") -> bool:
    """Whether what ``act`` did in ``where`` is still there."""
    if act is _new_edit:
        return (where / "README.md").read_text() == "someone else's edit\n"
    subjects = _git("log", "--format=%s", ref, cwd=where).stdout.splitlines()
    return "feat: someone else's work" in subjects and (where / "operator.txt").exists()


REFUSED = typer.Exit(2)


@pytest.mark.parametrize("act", [_new_commit, _new_edit])
@pytest.mark.parametrize("outcome", [REFUSED, 1], ids=["refused", "red"])
@pytest.mark.parametrize("kind", ["bead", "molecule"])
def test_a_first_run_never_drops_others_work_from_a_private_base(
    hive, fakebd, monkeypatch, capsys, kind, outcome, act
):
    """An operator commits on ``main``, or edits a file there, while the validation of the merge
    runs. Refused or red, the merge stands then: undoing it would take that work along."""
    if kind == "bead":
        subject, land = "mr-10", _merge
        fakebd.seed(subject, title="t")
        _take_to_approved(hive, fakebd, subject)
        landing = Landing(hive)
    else:
        subject, land = EPIC, _finish
        landing = _ready_molecule(hive, fakebd)
    before = _sha(hive)
    with monkeypatch.context() as scoped:
        _during_validation(scoped, lambda: act(hive.main), outcome)
        assert _refused(land) == (2 if outcome is REFUSED else 1)

    assert _holds(hive.main, act)
    merge = "main" if act is _new_edit else "main^1"
    assert _sha(hive, f"{merge}^1") == before
    assert _status(fakebd, subject) != "closed"
    assert fakebd.states.get(subject, {}).get("review") != "changes-requested"
    said = "landed but NOT validated" if outcome is REFUSED else "RED"
    assert said in _notes(fakebd, subject) and "not undone" in _notes(fakebd, subject)
    assert "rolled main back" not in capsys.readouterr().err.lower()

    if act is _new_edit:  # a finish starts on a clean clone only: the operator commits the edit
        _git("commit", "-qam", "docs: the edit", cwd=hive.main)

    land()  # the owed validation runs, on the tip that holds both

    assert landing.runs == 1 and _status(fakebd, subject) == "closed"
    assert _holds(hive.main, act)


def test_a_first_run_never_drops_a_file_on_a_path_the_merge_removed(hive, fakebd, monkeypatch):
    """The merge deletes ``old.txt`` and an operator then makes an untracked file of that name: a
    reset would overwrite it."""
    _commit(hive.main, "feat: old", fname="old.txt")
    fakebd.seed("mr-10", title="t")
    work.claim(bead="mr-10", as_="", hive="myrepo")
    _git("rm", "-q", "old.txt", cwd=_wt(hive, "mr-10"))
    _git("commit", "-qm", "feat: drop old", cwd=_wt(hive, "mr-10"))
    work.submit(bead="mr-10", hive="myrepo")
    fakebd.approve("mr-10")
    Landing(hive)
    mine = hive.main / "old.txt"
    _during_validation(monkeypatch, lambda: mine.write_text("mine\n"), REFUSED)

    _refused(_merge)

    assert mine.read_text() == "mine\n"
    assert "landed but NOT validated" in _notes(fakebd, "mr-10")


def test_a_refused_clean_merge_never_drops_new_work_on_the_bead_branch(
    hive, fakebd, monkeypatch, capsys
):
    """The merge never moved the branch, so there is nothing to undo on it."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    Landing(hive)
    before, tree = _sha(hive), _wt(hive, "mr-10")

    def work_goes_on():
        _new_commit(tree)
        _new_edit(tree)

    _during_validation(monkeypatch, work_goes_on, REFUSED)

    _refused(_merge)

    assert _sha(hive) == before and _holds(tree, _new_commit) and _holds(tree, _new_edit)
    assert "is left at" in capsys.readouterr().err


@pytest.mark.parametrize("act", [_new_commit, _new_edit])
def test_a_refused_replayed_merge_never_drops_new_work_on_the_bead_branch(
    hive, fakebd, monkeypatch, capsys, act
):
    _ready_replayed(hive, fakebd)
    Landing(hive)
    before, tree = _sha(hive), _wt(hive, "mr-11")
    approved, replayed = _sha(hive, "wt/bead/issue/mr-11"), []

    def work_goes_on():
        replayed.append(_sha(hive, "wt/bead/issue/mr-11"))
        act(tree)

    _during_validation(monkeypatch, work_goes_on, REFUSED)

    _refused(_merge, "mr-11")

    assert _sha(hive) == before and replayed != [approved] and _holds(tree, act)
    left = _sha(hive, "wt/bead/issue/mr-11" + ("^" if act is _new_commit else ""))
    assert [left] == replayed
    err = capsys.readouterr().err
    assert "is left at" in err and approved[:12] in err


def test_a_commit_the_replay_carried_along_is_never_dropped(hive, fakebd, monkeypatch, capsys):
    """The commit came after the land read the approved tip and before the replay, so the replayed
    tip holds it too: going back to the approved tip would lose it."""
    _ready_replayed(hive, fakebd)
    Landing(hive)
    before, tree, real = _sha(hive), _wt(hive, "mr-11"), worktree.rebase_onto

    def rebase_onto(target, onto):
        _new_commit(tree)
        return real(target, onto)

    monkeypatch.setattr(worktree, "rebase_onto", rebase_onto)
    _during_validation(monkeypatch, lambda: None, REFUSED)

    _refused(_merge, "mr-11")

    assert _sha(hive) == before and _holds(tree, _new_commit)
    assert "is left at" in capsys.readouterr().err


# ---- the union tier: a conflict it resolved is always validated ---------------------------------


def _ready_union(hive, fakebd) -> Landing:
    """Two container children that both append to ``notes.txt``: mr-1.1 has landed, and mr-1.2
    lands through the union tier only."""
    (hive.main / "notes.txt").write_text("")
    _git("add", "-A", cwd=hive.main)
    _git("commit", "-qm", "chore: add notes.txt", cwd=hive.main)
    _mol_branch(hive, EPIC)
    hive.cfg_path.write_text(CONFIG_YAML_WITH_UNION)
    for bead, note in (("mr-1.1", "noteA\n"), ("mr-1.2", "noteB\n")):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _set_line(_wt_of(hive, bead), note, fname="notes.txt")
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    _merge("mr-1.1")
    landing = Landing(hive, phases=("union",))
    hive.cfg_path.write_text(
        hive.cfg_path.read_text().replace(
            "managed_repos:", '  conflict:\n    union_globs: ["notes.txt"]\nmanaged_repos:'
        )
    )
    config_store.clear_load_cache()
    return landing


def test_a_refused_union_validation_lands_nothing(hive, fakebd, disk, capsys):
    landing = _ready_union(hive, fakebd)
    before, branch = _sha(hive, CONTAINER), _sha(hive, "wt/bead/issue/mr-1.2")
    disk.full = True

    assert _refused(_merge, "mr-1.2") == 2

    assert _sha(hive, CONTAINER) == before and landing.runs == 0
    assert _sha(hive, "wt/bead/issue/mr-1.2") == branch
    assert _status(fakebd, "mr-1.2") != "closed"
    assert "nothing landed" in capsys.readouterr().err
    disk.full = False
    _merge("mr-1.2")
    assert landing.runs == 1 and _status(fakebd, "mr-1.2") == "closed"


def test_an_interrupted_union_validation_is_owed_even_into_a_container(hive, fakebd, monkeypatch):
    """relaxed owes a merge into a container nothing, but a union result was never reviewed."""
    landing = _ready_union(hive, fakebd)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-1.2")
    resume()
    assert _status(fakebd, "mr-1.2") != "closed" and landing.runs == 0

    _merge("mr-1.2")

    assert landing.runs == 1 and _status(fakebd, "mr-1.2") == "closed"


@pytest.mark.parametrize("act", [_new_commit, _new_edit])
@pytest.mark.parametrize("outcome", [REFUSED, 1], ids=["refused", "red"])
def test_an_undone_union_merge_never_drops_others_work(
    hive, fakebd, monkeypatch, capsys, outcome, act
):
    """Work on the container keeps the union merge, unproven or red, with the bead open. An edit in
    the bead's worktree is kept as well: the union tier never moved that branch."""
    landing = _ready_union(hive, fakebd)
    seat = worktree.clone_for_branch(
        worktree.locate(work.config.load(), "myrepo", "mr-1.2")[0], CONTAINER
    )
    before, tree = _sha(hive, CONTAINER), _wt_of(hive, "mr-1.2")

    def work_goes_on():
        act(seat)
        _new_edit(tree)

    with monkeypatch.context() as scoped:
        _during_validation(scoped, work_goes_on, outcome)
        assert _refused(_merge, "mr-1.2") == (2 if outcome is REFUSED else 1)

    assert _holds(seat, act) and _holds(tree, _new_edit)
    merge = CONTAINER if act is _new_edit else f"{CONTAINER}^1"
    assert _sha(hive, f"{merge}^1") == before
    assert _status(fakebd, "mr-1.2") != "closed"
    said = "landed but NOT validated" if outcome is REFUSED else "RED"
    assert said in _notes(fakebd, "mr-1.2") and "nothing landed" not in capsys.readouterr().err

    _merge("mr-1.2")

    assert landing.runs == 1 and _status(fakebd, "mr-1.2") == "closed"


@pytest.mark.parametrize("outcome", [REFUSED, 1], ids=["refused", "red"])
def test_an_undone_union_merge_leaves_the_bead_worktree_alone(hive, fakebd, monkeypatch, outcome):
    _ready_union(hive, fakebd)
    before, tree = _sha(hive, CONTAINER), _wt_of(hive, "mr-1.2")
    _during_validation(monkeypatch, lambda: _new_edit(tree), outcome)

    _refused(_merge, "mr-1.2")

    assert _sha(hive, CONTAINER) == before and _holds(tree, _new_edit)


# ---- attest keys: the evaluator decides what is proven ------------------------------------------


class Keys:
    """The key model: an optional precheck and two keys, each logging its runs. The
    ``merge-main`` profile needs only ``alpha``."""

    def __init__(self, hive, *, precheck: bool = False, profile="alpha", attest="", work=""):
        self.log = hive.root / "keys.log"
        self.red_file = hive.root / "beta.red"
        run = lambda name: json.dumps(  # noqa: E731
            f"sh -c 'echo {name} >> {self.log}; test ! -e {hive.root}/{name}.red'"
        )
        pre = f"  validate: {{precheck: {run('precheck')}}}\n" if precheck else ""
        block = (
            '  review_gate: "human"\n'
            f"  gate:\n    model: keys\n    profiles: {{merge-main: [{profile}]}}\n"
            f"  attest:\n    impact: {{backend: native-full}}\n{attest}"
            '    drift_check: "true"\n    keys:\n'
            f"      - {{name: alpha, cmd: {run('alpha')}}}\n"
            f"      - {{name: beta, cmd: {run('beta')}}}\n{pre}{work}"
        )
        hive.cfg_path.write_text(CONFIG_YAML.replace('  review_gate: "human"\n', block))
        config_store.clear_load_cache()

    @property
    def runs(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []


@pytest.mark.parametrize("precheck", [False, True])
def test_a_refused_key_gate_changes_nothing(hive, fakebd, disk, precheck):
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    keys = Keys(hive, precheck=precheck)
    before = _sha(hive)
    disk.full = True
    merges = []
    _after_merge(hive.monkeypatch, lambda: merges.append(1))

    assert _refused(_merge) == 2

    assert merges == [] and keys.runs == [] and _sha(hive) == before
    disk.full = False
    _merge()
    assert keys.runs == (["precheck"] if precheck else []) + ["alpha"]
    assert _status(fakebd) == "closed"


def test_an_interrupted_key_gate_is_owed_and_a_proven_one_is_not(hive, fakebd, monkeypatch):
    _share(hive)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    keys = Keys(hive, precheck=True)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    assert _status(fakebd) != "closed" and keys.runs == []

    _merge()

    # the merge-main profile's keys, not the whole catalog
    assert keys.runs == ["precheck", "alpha"] and _status(fakebd) == "closed"
    fakebd.beads["mr-10"]["status"] = "in_progress"
    metrics = Metrics(monkeypatch)
    _merge()
    assert keys.runs == ["precheck", "alpha"] and metrics.seen == []
    assert _status(fakebd) == "closed"


def test_a_later_green_key_gate_covers_an_unproven_landing(hive, fakebd, monkeypatch):
    _share(hive)
    for bead, name in (("mr-10", "ten.txt"), ("mr-11", "eleven.txt")):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=name)
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    keys = Keys(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-10")
    resume()
    _merge("mr-11")
    assert keys.runs == ["alpha"]
    _merge("mr-10")
    assert keys.runs == ["alpha"] and _status(fakebd, "mr-10") == "closed"


def test_a_moved_branch_still_owes_its_own_change_to_the_key_selection(hive, fakebd, monkeypatch):
    """Keys are selected by what changed since the base before the landing. mr-10's branch now
    points at an operator's docs commit, which alone needs only ``beta``; mr-10's own change is
    still unproven, so ``alpha`` is owed too before mr-10 is closed."""
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    keys = Keys(
        hive,
        profile="alpha, beta",
        attest='    trivial: {enabled: true, paths: ["*.md"], keys: [beta]}\n',
    )
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge()
    resume()
    _commit(hive.main, "docs: a note", fname="note.md")
    _git("rebase", "-q", "main", cwd=_wt(hive, "mr-10"))
    assert _sha(hive, "wt/bead/issue/mr-10") == _sha(hive)

    _merge()

    assert sorted(keys.runs) == ["alpha", "beta"] and _status(fakebd) == "closed"


def _ready_union_on_main(hive, fakebd) -> Keys:
    """mr-10 has landed on main and mr-11 lands there through the union tier only. Its union
    validation needs both keys, the post-merge one ``alpha`` only."""
    _set_line(hive.main, "", fname="notes.txt")
    for bead in ("mr-10", "mr-11"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _set_line(_wt(hive, bead), f"{bead}\n", fname="notes.txt")
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    _merge("mr-10")
    return Keys(hive, work='  conflict:\n    union_globs: ["notes.txt"]\n')


@pytest.mark.parametrize("red", [False, True])
def test_an_interrupted_union_merge_onto_main_owes_both_validations(hive, fakebd, monkeypatch, red):
    """The first run asks the union gate and then the post-merge gate; so does the rerun. A green
    post-merge gate alone never closes a union result."""
    keys = _ready_union_on_main(hive, fakebd)
    before = _sha(hive)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-11")
    resume()
    assert _sha(hive, "main^1") == before and keys.runs == []
    if red:
        keys.red_file.write_text("")
        _refused(_merge, "mr-11")
        assert sorted(keys.runs) == ["alpha", "beta"]
        assert _status(fakebd, "mr-11") != "closed" and _sha(hive) == before
        return

    _merge("mr-11")

    assert sorted(keys.runs) == ["alpha", "beta"]
    assert _status(fakebd, "mr-11") == "closed"


def test_a_union_merge_with_only_its_post_merge_gate_proven_is_not_closed(
    hive, fakebd, monkeypatch
):
    """``alpha`` is green for the landed tree and covers the whole post-merge gate. The union gate
    also needs ``beta``, so only ``beta`` runs; once both are green, nothing runs again."""
    keys = _ready_union_on_main(hive, fakebd)
    resume = _interrupt_validation(monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        _merge("mr-11")
    resume()
    keys.red_file.write_text("")
    _share(hive)  # the merge stands on red, so alpha's green verdict is kept with it
    _refused(_merge, "mr-11")
    assert keys.runs == ["alpha", "beta"] and _status(fakebd, "mr-11") != "closed"
    keys.red_file.unlink()

    _merge("mr-11")

    assert keys.runs == ["alpha", "beta", "beta"] and _status(fakebd, "mr-11") == "closed"
    fakebd.beads["mr-11"]["status"] = "in_progress"
    metrics = Metrics(monkeypatch)
    _merge("mr-11")
    assert keys.runs == ["alpha", "beta", "beta"] and metrics.seen == []
    assert _status(fakebd, "mr-11") == "closed"


@pytest.mark.parametrize(
    ("engine", "remote", "command", "certain"),
    [
        ("slots", None, "just alpha", True),
        ("slots", None, "just precheck", True),
        ("local", None, "just alpha", False),  # the local broker grants its own capacity
        ("local", None, "just precheck", True),  # never side by side: its own clean checkout
        ("slots", "gh-actions", "just alpha", False),  # may be placed remotely
        ("slots", "gh-actions", "just precheck", True),
    ],
)
def test_only_a_run_that_surely_needs_this_host_is_refused_up_front(
    monkeypatch, engine, remote, command, certain
):
    monkeypatch.delenv("BH_VALIDATION_BROKER_ENGINE", raising=False)
    monkeypatch.setattr(
        selective_validation, "_remote_entry_for", lambda *_a: lambda _key: (remote, "")
    )
    cfg = {
        "work": {
            "attest": {"keys": [{"name": "alpha", "cmd": "just alpha"}]},
            "validation_broker": {"engine": engine},
        }
    }
    assert selective_validation.takes_host_slot({}, cfg, command) is certain


# ---- a molecule finish -------------------------------------------------------------------------


def _ready_molecule(hive, fakebd, *, shared=False) -> Landing:
    """An assembled molecule whose target moved under it, so the land owes a post-land run."""
    _restored_two_bead_molecule(hive, fakebd, EPIC)
    _git("checkout", "-q", "main", cwd=hive.main)
    if shared:
        _share(hive)
    _commit(hive.main, "feat: concurrent", fname="main_advance.txt")
    return Landing(hive)


def _finish() -> None:
    work.merge(bead=EPIC, hive="myrepo", molecule=True)


def test_a_refused_finish_changes_nothing(hive, fakebd, disk, monkeypatch, capsys):
    """The pre-land run of the assembled branch is reused; the post-land one would be refused."""
    landing = _ready_molecule(hive, fakebd)
    before = _sha(hive)
    entry = worktree.locate(work.config.load(), "myrepo", EPIC)[0]
    assert worktree.clean_checkout(entry, CONTAINER, "true", phase="molecule") == 0
    disk.full = True

    _refused(_finish)

    assert _sha(hive) == before and landing.runs == 0
    assert _status(fakebd, EPIC) != "closed"
    assert "nothing landed" in capsys.readouterr().err

    disk.full = False
    _finish()

    assert landing.runs == 1 and _status(fakebd, EPIC) == "closed"


@pytest.mark.parametrize("shared", [False, True])
def test_a_finish_refused_after_the_merge_is_undone_or_owed(
    hive, fakebd, disk, monkeypatch, capsys, shared
):
    landing = _ready_molecule(hive, fakebd, shared=shared)
    before = _sha(hive)
    with monkeypatch.context() as scoped:
        _after_merge(scoped, lambda: setattr(disk, "full", True))
        _refused(_finish)
    assert _status(fakebd, EPIC) != "closed" and landing.runs == 0
    assert worktree._branch_exists(hive.main, CONTAINER)
    if not shared:
        assert _sha(hive) == before
        return
    assert "landed but NOT validated" in _notes(fakebd, EPIC)
    disk.full = False

    _finish()

    assert landing.runs == 1 and _status(fakebd, EPIC) == "closed"
    assert _sha(hive, "main^1") == before
    assert "owed validation" in capsys.readouterr().out


def test_an_interrupted_finish_owes_its_validation(hive, fakebd, monkeypatch):
    landing = _ready_molecule(hive, fakebd)
    real = worktree.clean_checkout

    def interrupted(entry, branch, cmd, **kwargs):
        if kwargs.get("phase") == "postland":
            raise KeyboardInterrupt
        return real(entry, branch, cmd, **kwargs)

    monkeypatch.setattr(worktree, "clean_checkout", interrupted)
    with pytest.raises(KeyboardInterrupt):
        _finish()
    monkeypatch.setattr(worktree, "clean_checkout", real)
    assert _status(fakebd, EPIC) != "closed" and landing.runs == 0
    landing.turn_red()

    _refused(_finish)

    assert landing.runs == 1 and _status(fakebd, EPIC) != "closed"
    landing.red_file.unlink()

    _finish()  # the red one rolled the private base back: this lands and validates it again

    assert landing.runs == 2 and _status(fakebd, EPIC) == "closed"


@pytest.mark.parametrize("moved", [False, True])
def test_an_already_green_finish_closes_with_no_run_and_no_metric(
    hive, fakebd, disk, monkeypatch, moved
):
    """bh-lvqs for a molecule, whether its target moved (post-land run) or not (pre-land run)."""
    if moved:
        landing = _ready_molecule(hive, fakebd)
    else:
        _restored_two_bead_molecule(hive, fakebd, EPIC)
        landing = Landing(hive, phases=("molecule", "postland"))
    real_close = work.work_logic.close_merged_outcome

    def died(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(work.work_logic, "close_merged_outcome", died)
    with pytest.raises(KeyboardInterrupt):
        _finish()
    monkeypatch.setattr(work.work_logic, "close_merged_outcome", real_close)
    assert landing.runs == 1 and _status(fakebd, EPIC) != "closed"
    metrics = Metrics(monkeypatch)
    disk.full = True

    _finish()

    assert landing.runs == 1 and metrics.seen == []
    assert _status(fakebd, EPIC) == "closed"


def test_a_red_post_land_run_is_not_excused_by_the_green_pre_land_one(hive, fakebd, monkeypatch):
    """The target moved, so the merge tree is new. Its red stands on the shared base; the green
    of the container's own tree before the merge says nothing about it."""
    landing = _ready_molecule(hive, fakebd, shared=True)
    landing.turn_red()
    _refused(_finish)
    assert landing.runs == 1 and _status(fakebd, EPIC) != "closed"

    _refused(_finish)

    assert landing.runs == 2 and _status(fakebd, EPIC) != "closed"
    landing.red_file.unlink()
    _finish()
    assert landing.runs == 3 and _status(fakebd, EPIC) == "closed"


# ---- a batch merge: unaffected, pinned ---------------------------------------------------------


def test_a_refused_batch_merge_has_not_merged_anything(hive, fakebd, disk):
    """A batch validates its pinned head BEFORE its merge, and the merge tree is that head's tree
    (the base must be its ancestor): a refusal cannot leave an unvalidated merge behind."""
    _submit_and_approve_batch(hive, fakebd)
    landing = Landing(hive)
    before = _sha(hive, CONTAINER)
    disk.full = True

    _refused(lambda: work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo"))

    assert _sha(hive, CONTAINER) == before and landing.runs == 0
    assert all(_status(fakebd, m) != "closed" for m in ("mr-1.1", "mr-1.2"))
    disk.full = False

    work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert landing.runs == 1
    assert all(_status(fakebd, m) == "closed" for m in ("mr-1.1", "mr-1.2"))
    assert _sha(hive, f"{CONTAINER}^{{tree}}") == _sha(hive, "wt/batch/samefile^{tree}")
