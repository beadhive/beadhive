"""Shared-mode land (bh-4nozqp): ``work merge`` / ``finish`` onto the fetched integration tip,
a lease push, a bounded retry on a lost race, a bounce on a conflict.

Real git in a tmp hive plus the faked ``bd`` of ``test_work``. Every remote is the hive's own
scratch bare repo under ``tmp_path`` (``hive.remote``); "frame B" is a second clone of that bare
repo that lands on it at a chosen point of frame A's land, so the race is deterministic: no
sleeps, no clocks. Nothing here touches a real origin. The secret scan is replaced by a recorder
(its own behaviour is pinned in ``tests/test_work_pairing.py``).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import typer

from beadhive import (
    bd_cli,
    config_store,
    git_linkage,
    host,
    registry,
    work,
    work_backup,
    worktree,
    write_policy,
)
from test_work import (
    CONFIG_YAML,
    _commit,
    _git,
    _land_two_bead_molecule,
    _set_line,
    _submit_and_approve_batch,
    _take_to_approved,
    _wt,
    fakebd,
    hive,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["fakebd", "hive"]  # the shared fixtures, re-exported for pytest


@pytest.fixture(autouse=True)
def _minted_host_identity():
    """Merge-slot holder tokens key on ``host.host_id()``: mint it as ``bh config init`` does."""
    host.mint_if_needed()


def _sha(cwd, ref="main") -> str:
    return _git("rev-parse", ref, cwd=cwd).stdout.strip()


def _is_ancestor(cwd, a, b) -> bool:
    from beadhive.run import run

    res = run(["git", "merge-base", "--is-ancestor", a, b], cwd=str(cwd), check=False)
    return res.returncode == 0


def _configure(hive, extra_work: str = "", validate_cmd: str = '"true"') -> None:
    text = CONFIG_YAML.replace('validate_cmd: "true"', f"validate_cmd: {validate_cmd}")
    if extra_work:
        text = text.replace("work:\n", "work:\n" + extra_work, 1)
    hive.cfg_path.write_text(text)
    config_store.clear_load_cache()


class Scans:
    """A recorder in place of ``work_backup.secret_scan``."""

    def __init__(self, finding: str = "") -> None:
        self.ranges: list[str] = []
        self.finding = finding

    def __call__(self, policy, cwd, rng):
        self.ranges.append(rng)
        return (False, self.finding) if self.finding else (True, "")


def _share(hive, monkeypatch) -> SimpleNamespace:
    """Publish main to the scratch bare remote (tracking it, as a real clone does) and switch the
    hive to shared integration."""
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)
    scans = Scans()
    monkeypatch.setattr(work_backup, "secret_scan", scans)
    return SimpleNamespace(scans=scans)


class FrameB:
    """A second frame: its own clone of the shared bare remote, landing work on it."""

    def __init__(self, hive) -> None:
        self.dir = hive.root / "frame-b"
        self.remote = hive.remote
        _git("clone", "-q", "-b", "main", str(hive.remote), str(self.dir), cwd=hive.root)
        _git("config", "user.email", "b@example.com", cwd=self.dir)
        _git("config", "user.name", "frame-b", cwd=self.dir)
        self.landed: list[str] = []

    def land(self, fname: str, content: str = "frame b work\n") -> str:
        _git("pull", "-q", "--ff-only", "origin", "main", cwd=self.dir)
        (self.dir / fname).write_text(content)
        _git("add", "-A", cwd=self.dir)
        _git("commit", "-qm", f"feat: frame b lands {fname}", cwd=self.dir)
        _git("push", "-q", "origin", "main", cwd=self.dir)
        tip = _sha(self.dir)
        self.landed.append(tip)
        return tip


class Race:
    """In place of ``worktree.shared_push``: frame B lands just before each of frame A's first
    `times` pushes, then the real lease push runs. Records each push's status and the bead's
    status at that moment (it must still be open: state is written only after the push)."""

    def __init__(self, hive, fakebd, bead: str, times: int = 1, files=None, content=None):
        self.real = worktree.shared_push
        self.frame_b = FrameB(hive)
        self.fakebd = fakebd
        self.bead = bead
        self.times = times
        self.files = list(files or [f"b{n}.txt" for n in range(times)])
        self.content = content
        self.pushes: list[tuple[str, str]] = []
        #: Whether the pushed merge sha was already in the bead's commit linkage at each push.
        self.linked_at_push: list[bool] = []

    def __call__(self, cfg, entry, sha, expected):
        if len(self.pushes) < self.times:
            fname = self.files[len(self.pushes)]
            if self.content is None:
                self.frame_b.land(fname)
            else:
                self.frame_b.land(fname, self.content)
        result = self.real(cfg, entry, sha, expected)
        self.pushes.append((result.status, self.fakebd.beads[self.bead]["status"]))
        linkage = (self.fakebd.beads[self.bead].get("metadata") or {}).get("git.commits", "")
        self.linked_at_push.append(sha in linkage)
        return result


def _forbid_close(fakebd, bead):
    return not any(args[:2] == ["close", bead] for _actor, args in fakebd.calls)


# ---- the race ----------------------------------------------------------------------------------


def test_two_frames_one_push_wins_the_other_refetches_remerges_and_lands(
    hive, fakebd, monkeypatch, capsys
):
    share = _share(hive, monkeypatch)
    fakebd.seed("mr-10", title="t")
    _take_to_approved(hive, fakebd, "mr-10")
    race = Race(hive, fakebd, "mr-10")
    monkeypatch.setattr(worktree, "shared_push", race)
    capsys.readouterr()

    work.merge(bead="mr-10", hive="myrepo", rm=False, molecule=False)

    # frame B won the first push; frame A lost the lease, then landed on retry
    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE, worktree.SHARED_PUSHED]
    # the bead was still open at both pushes and closed only after the confirmed one
    assert [state for _, state in race.pushes] == ["in_progress", "in_progress"]
    assert fakebd.beads["mr-10"]["status"] == "closed"
    remote_tip = _sha(hive.remote)
    # the merge commit entered the linkage only after its push was confirmed
    assert race.linked_at_push == [False, False]
    assert remote_tip in fakebd.beads["mr-10"]["metadata"]["git.commits"]
    assert remote_tip == _sha(hive.main)  # the local integration branch is the pushed tip
    (b_tip,) = race.frame_b.landed
    # no force push: frame B's land is still on the remote, and the bubble sits on top of it
    assert _is_ancestor(hive.main, b_tip, remote_tip)
    assert _sha(hive.main, f"{remote_tip}^1") == b_tip
    subject = _git("log", "-1", "--format=%s", remote_tip, cwd=hive.main).stdout.strip()
    assert subject == "chore(merge): bead mr-10"
    assert (hive.main / "b0.txt").exists() and (hive.main / "change.txt").exists()
    err = capsys.readouterr().err
    assert "lost the push race for main" in err and "retry 1/3" in err
    # every attempt scanned exactly the commits new to the remote
    assert len(share.scans.ranges) == 2
    assert share.scans.ranges[1].startswith(f"{b_tip}..")
    assert share.scans.ranges[1].endswith(remote_tip)


def test_a_textual_conflict_on_re_merge_bounces_with_the_paths_and_leaves_the_remote(
    hive, fakebd, monkeypatch, capsys
):
    _share(hive, monkeypatch)
    fakebd.seed("mr-11", title="t")
    _take_to_approved(hive, fakebd, "mr-11")  # writes change.txt
    race = Race(hive, fakebd, "mr-11", files=["change.txt"], content="frame b disagrees\n")
    monkeypatch.setattr(worktree, "shared_push", race)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)

    (b_tip,) = race.frame_b.landed
    assert _sha(hive.remote) == b_tip  # frame A pushed nothing after losing the race
    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE]
    assert fakebd.beads["mr-11"]["status"] != "closed" and _forbid_close(fakebd, "mr-11")
    assert fakebd.states["mr-11"]["review"] == "changes-requested"
    assert fakebd.did("set-state", "mr-11", "review=changes-requested")
    reasons = [args for _actor, args in fakebd.calls if args[:2] == ["set-state", "mr-11"]]
    assert any("change.txt" in " ".join(args) for args in reasons)  # the conflicting path
    assert "change.txt" in capsys.readouterr().err


def _non_writer(monkeypatch) -> None:
    """The frame records review state as a label swap + comment (open + shared non-writer)."""
    monkeypatch.setattr(write_policy, "records_state_as_comment", lambda *_a, **_k: True)


def _assert_recorded_as_comment(fakebd, bead: str) -> None:
    labels = fakebd.beads[bead]["labels"]
    assert "review:changes-requested" in labels and "review:approved" not in labels
    assert not fakebd.did("set-state", bead, "review=changes-requested")
    assert any(
        args[:3] == ["comments", "add", bead]
        and "bh:state-event review=changes-requested" in args[3]
        for _actor, args in fakebd.calls
    )


def _approved_with_label(hive, fakebd, bead: str) -> None:
    _take_to_approved(hive, fakebd, bead)
    fakebd.states.setdefault(bead, {})["review"] = "approved"
    fakebd.beads[bead].setdefault("labels", []).append("review:approved")


def test_a_non_writer_conflict_bounce_is_a_label_swap_and_comment_with_the_paths(
    hive, fakebd, monkeypatch, capsys
):
    """Row: open + shared non-writer, merge conflict (`work merge`) -> label swap + comment event,
    approved removed, the conflict paths still printed (bh-vx6qni.7)."""
    _share(hive, monkeypatch)
    _non_writer(monkeypatch)
    fakebd.seed("mr-11", title="t")
    _approved_with_label(hive, fakebd, "mr-11")
    race = Race(hive, fakebd, "mr-11", files=["change.txt"], content="frame b disagrees\n")
    monkeypatch.setattr(worktree, "shared_push", race)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)

    _assert_recorded_as_comment(fakebd, "mr-11")
    assert "change.txt" in capsys.readouterr().err


def test_a_non_writer_red_after_the_fetched_tip_bounces_as_a_label_swap_and_comment(
    hive, fakebd, monkeypatch, capsys
):
    """Row: open + shared non-writer, combined-state red after the fetched-tip revalidation
    (`on_red`) -> label swap + comment, nothing pushed."""
    _configure(hive, validate_cmd="\"sh -c 'test ! -f b0.txt'\"")
    _share(hive, monkeypatch)
    _non_writer(monkeypatch)
    fakebd.seed("mr-22", title="t")
    _approved_with_label(hive, fakebd, "mr-22")
    race = Race(hive, fakebd, "mr-22")
    monkeypatch.setattr(worktree, "shared_push", race)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-22", hive="myrepo", rm=False, molecule=False)

    _assert_recorded_as_comment(fakebd, "mr-22")
    assert "nothing pushed; reset main" in capsys.readouterr().err


def test_a_failed_state_write_on_a_conflict_bounce_warns_and_keeps_the_merge_failure(
    hive, fakebd, monkeypatch, capsys
):
    """Row: the state write itself fails -> the merge still fails with its own message and exit
    code, plus a warning naming the bead, saying it is still approved, giving `work bounce`."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-11", title="t")
    _approved_with_label(hive, fakebd, "mr-11")
    race = Race(hive, fakebd, "mr-11", files=["change.txt"], content="frame b disagrees\n")
    monkeypatch.setattr(worktree, "shared_push", race)

    def refused(_main):
        raise RuntimeError("replica refused the write")

    monkeypatch.setattr(bd_cli, "state_operations", refused)
    with pytest.raises(typer.Exit) as exc:
        work.merge(bead="mr-11", hive="myrepo", rm=False, molecule=False)

    assert exc.value.exit_code != 0
    err = capsys.readouterr().err
    assert "change.txt" in err  # the merge's own conflict message
    assert "⚠" in err and "mr-11" in err and "STILL marked approved" in err
    assert "work bounce mr-11" in err
    assert fakebd.states["mr-11"]["review"] == "approved"


def test_a_refused_validation_drops_the_unpushed_merge_and_the_rerun_lands(
    hive, fakebd, monkeypatch, capsys
):
    """bh-fb9e9r: admission refuses the run after the local merge. Nothing is pushed and nothing
    is left for the next fetch to trip over; the bead stays approved and a re-run lands it."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    before = _sha(hive.remote)
    real = worktree.clean_checkout

    def refused(*_args, **_kwargs):
        raise typer.Exit(2)

    monkeypatch.setattr(worktree, "clean_checkout", refused)
    with pytest.raises(typer.Exit) as exc:
        work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert exc.value.exit_code == 2
    assert _sha(hive.remote) == before and _sha(hive.main) == before
    assert fakebd.beads["mr-12"]["status"] != "closed"
    assert fakebd.states["mr-12"].get("review") != "changes-requested"
    assert "gave no verdict" in capsys.readouterr().err
    monkeypatch.setattr(worktree, "clean_checkout", real)

    work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == _sha(hive.main) != before
    assert fakebd.beads["mr-12"]["status"] == "closed"


def test_a_refused_validation_restores_a_branch_the_merge_replayed(hive, fakebd, monkeypatch):
    """bh-fb9e9r: the bead stays approved, so its branch goes back to the approved tip."""
    _set_line(hive.main, "L0\n")
    _share(hive, monkeypatch)
    for bead in ("mr-24", "mr-25"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=f"{bead}.txt")  # never one commit object
        _set_line(_wt(hive, bead), "L0\nsame\n")
    _set_line(_wt(hive, "mr-25"), "L0\nsame\nown\n")
    for bead in ("mr-24", "mr-25"):
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    work.merge(bead="mr-24", hive="myrepo", rm=False, molecule=False)
    before = _sha(hive.remote)
    branch = "wt/bead/issue/mr-25"
    approved = _git("rev-parse", branch, cwd=hive.main).stdout.strip()
    replayed = []
    real = worktree.clean_checkout

    def refused(*_args, **_kwargs):
        replayed.append(_git("rev-parse", branch, cwd=hive.main).stdout.strip())
        raise typer.Exit(2)

    monkeypatch.setattr(worktree, "clean_checkout", refused)
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-25", hive="myrepo", rm=False, molecule=False)
    monkeypatch.setattr(worktree, "clean_checkout", real)

    assert replayed and replayed[0] != approved
    assert _git("rev-parse", branch, cwd=hive.main).stdout.strip() == approved
    assert _sha(hive.remote) == before and _sha(hive.main) == before

    work.merge(bead="mr-25", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == _sha(hive.main) != before
    assert fakebd.beads["mr-25"]["status"] == "closed"


def _others_work(where, edit: bool) -> None:
    """Someone else commits in ``where`` or edits a file there."""
    if edit:
        (where / "README.md").write_text("someone else's edit\n")
    else:
        _commit(where, "feat: someone else's work", fname="operator.txt")


def _keeps(where, edit: bool) -> bool:
    if edit:
        return (where / "README.md").read_text() == "someone else's edit\n"
    subjects = _git("log", "--format=%s", "HEAD", cwd=where).stdout
    return "feat: someone else's work" in subjects and (where / "operator.txt").exists()


def _approved_pair(hive, fakebd, *, replayed: bool) -> None:
    """mr-24 has landed and mr-25 is approved; ``replayed`` makes them add the same line, so mr-25
    lands only once the merge has replayed its branch."""
    _set_line(hive.main, "L0\n")
    _git("push", "-q", "origin", "main", cwd=hive.main)
    for bead in ("mr-24", "mr-25"):
        fakebd.seed(bead, title="t")
        work.claim(bead=bead, as_="", hive="myrepo")
        _commit(_wt(hive, bead), f"feat: {bead}", fname=f"{bead}.txt")  # never one commit object
        if replayed:
            _set_line(_wt(hive, bead), "L0\nsame\n")
    if replayed:
        _set_line(_wt(hive, "mr-25"), "L0\nsame\nown\n")
    for bead in ("mr-24", "mr-25"):
        work.submit(bead=bead, hive="myrepo")
        fakebd.approve(bead)
    work.merge(bead="mr-24", hive="myrepo", rm=False, molecule=False)


@pytest.mark.parametrize("edit", [False, True], ids=["commit", "edit"])
@pytest.mark.parametrize("replayed", [False, True], ids=["clean", "replayed"])
def test_a_refused_validation_never_drops_new_work_on_the_bead_branch(
    hive, fakebd, monkeypatch, capsys, replayed, edit
):
    """bh-fb9e9r: work goes on in the bead's worktree while the validation starts. Undoing the
    merge undoes its own replay only, and none at all when that would take the work along."""
    _share(hive, monkeypatch)
    _approved_pair(hive, fakebd, replayed=replayed)
    before, tree, branch = _sha(hive.remote), _wt(hive, "mr-25"), "wt/bead/issue/mr-25"
    seen = []

    def refused(*_args, **_kwargs):
        seen.append(_sha(hive.main, branch))
        _others_work(tree, edit)
        raise typer.Exit(2)

    monkeypatch.setattr(worktree, "clean_checkout", refused)
    with pytest.raises(typer.Exit):
        work.merge(bead="mr-25", hive="myrepo", rm=False, molecule=False)

    assert _keeps(tree, edit)
    assert [_sha(hive.main, branch if edit else f"{branch}^")] == seen
    assert _sha(hive.remote) == before == _sha(hive.main)
    # a clean merge moved nothing: with only an edit there, the branch is still the approved one
    assert ("is left at" in capsys.readouterr().err) is (replayed or not edit)


@pytest.mark.parametrize("edit", [False, True], ids=["commit", "edit"])
@pytest.mark.parametrize("stop", ["refused", "red", "push", "scan", "race"])
def test_dropping_the_unpushed_merge_never_drops_others_work(
    hive, fakebd, monkeypatch, capsys, stop, edit
):
    """bh-fb9e9r: an operator commits on the local ``main``, or edits a file there, while the land
    runs. Whatever stops the land, that work stays, nothing is pushed and the bead is open."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    before = _sha(hive.remote)

    def validate(*_args, **_kwargs):
        _others_work(hive.main, edit)
        if stop == "refused":
            raise typer.Exit(2)
        return 1 if stop == "red" else 0

    monkeypatch.setattr(worktree, "clean_checkout", validate)
    _configure(hive, validate_cmd='"true again"')  # submit's verdict does not count
    if stop == "scan":
        monkeypatch.setattr(work_backup, "secret_scan", Scans(finding="leak at change.txt:1"))
    status = worktree.SHARED_STALE if stop == "race" else worktree.SHARED_REFUSED
    monkeypatch.setattr(
        worktree, "shared_push", lambda *_a: worktree.SharedPush(status, "origin", "no")
    )

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert _keeps(hive.main, edit) and _sha(hive.remote) == before
    assert _sha(hive.main, "main^1" if edit else "main^1^1") == before
    assert fakebd.beads["mr-12"]["status"] != "closed"
    err = capsys.readouterr().err
    assert stop == "race" or "left the unpushed merge on main" in err


def test_a_land_pushes_its_own_merge_and_not_a_commit_made_meanwhile(hive, fakebd, monkeypatch):
    """bh-fb9e9r: the pushed tip is the validated merge, the one a refused push would drop."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    _configure(hive, validate_cmd='"true again"')  # submit's verdict does not count
    before = _sha(hive.remote)

    def validate(*_args, **_kwargs):
        _others_work(hive.main, edit=False)
        return 0

    monkeypatch.setattr(worktree, "clean_checkout", validate)

    work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote, "main^1") == before
    assert _sha(hive.remote) == _sha(hive.main, "main^1") and _keeps(hive.main, edit=False)
    assert _sha(hive.remote) in fakebd.beads["mr-12"]["metadata"]["git.commits"]
    assert fakebd.beads["mr-12"]["status"] == "closed"


def test_a_refused_push_leaves_the_bead_unclosed_and_the_remote_untouched(
    hive, fakebd, monkeypatch, capsys
):
    _share(hive, monkeypatch)
    fakebd.seed("mr-12", title="t")
    _take_to_approved(hive, fakebd, "mr-12")
    before = _sha(hive.remote)
    linkage = dict(fakebd.beads["mr-12"].get("metadata") or {})
    hook = hive.remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'main is protected' >&2\nexit 1\n")
    hook.chmod(0o755)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-12", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == before
    assert _sha(hive.main) == before  # the unpushed merge was dropped
    assert fakebd.beads["mr-12"]["status"] != "closed" and _forbid_close(fakebd, "mr-12")
    assert fakebd.states["mr-12"].get("review") != "changes-requested"  # still approved
    # no merge sha entered the commit linkage: it is written only after a confirmed push
    assert (fakebd.beads["mr-12"].get("metadata") or {}) == linkage
    err = capsys.readouterr().err
    assert "pushing main to origin refused" in err
    assert "mr-12 stays approved and unlanded" in err


def test_retry_exhaustion_leaves_the_bead_approved_and_unlanded(hive, fakebd, monkeypatch, capsys):
    _configure(hive, extra_work="  integration: {max_retries: 1}\n")
    _share(hive, monkeypatch)
    fakebd.seed("mr-13", title="t")
    _take_to_approved(hive, fakebd, "mr-13")
    race = Race(hive, fakebd, "mr-13", times=5)
    monkeypatch.setattr(worktree, "shared_push", race)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-13", hive="myrepo", rm=False, molecule=False)

    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE] * 2
    assert _sha(hive.remote) == race.frame_b.landed[-1]
    assert _sha(hive.main) == race.frame_b.landed[-2]  # reset to the last fetched tip
    assert fakebd.beads["mr-13"]["status"] != "closed" and _forbid_close(fakebd, "mr-13")
    assert fakebd.states["mr-13"].get("review") != "changes-requested"
    err = capsys.readouterr().err
    assert "lost the push race for main 2 time(s) (work.integration.max_retries=1)" in err
    assert "mr-13 stays approved and unlanded" in err


def test_a_secret_scan_finding_pushes_nothing(hive, fakebd, monkeypatch, capsys):
    _share(hive, monkeypatch)
    monkeypatch.setattr(work_backup, "secret_scan", Scans(finding="leak at change.txt:1"))
    fakebd.seed("mr-14", title="t")
    _take_to_approved(hive, fakebd, "mr-14")
    before = _sha(hive.remote)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-14", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == before == _sha(hive.main)
    assert fakebd.beads["mr-14"]["status"] != "closed"
    assert "secret scan refused publishing mr-14 onto main: leak at change.txt:1" in (
        capsys.readouterr().err
    )


def test_local_main_ahead_of_the_remote_refuses_before_merging(hive, fakebd, monkeypatch, capsys):
    _share(hive, monkeypatch)
    fakebd.seed("mr-15", title="t")
    _take_to_approved(hive, fakebd, "mr-15")
    _commit(hive.main, "chore: unpublished local commit", fname="local.txt")
    local = _sha(hive.main)
    before = _sha(hive.remote)
    monkeypatch.setattr(
        worktree, "shared_push", lambda *a, **k: pytest.fail("refused land must not push")
    )

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-15", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == before and _sha(hive.main) == local
    assert fakebd.beads["mr-15"]["status"] != "closed"
    err = capsys.readouterr().err
    assert "local main has 1 commit(s) that origin/main does not" in err
    assert "Publish or drop them" in err and "reset --keep" not in err


def test_local_main_ahead_by_only_a_land_bubble_hints_how_to_drop_it(
    hive, fakebd, monkeypatch, capsys
):
    """A local land made before the switch to shared mode: the hint names the exact drop."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-17", title="t")
    _take_to_approved(hive, fakebd, "mr-17")
    _git("checkout", "-q", "-b", "side", cwd=hive.main)
    _commit(hive.main, "feat: landed locally only", fname="local.txt")
    _git("checkout", "-q", "main", cwd=hive.main)
    _git("merge", "-q", "--no-ff", "-m", "chore(merge): bead mr-99", "side", cwd=hive.main)
    local = _sha(hive.main)
    before = _sha(hive.remote)
    monkeypatch.setattr(
        worktree, "shared_push", lambda *a, **k: pytest.fail("refused land must not push")
    )

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-17", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == before and _sha(hive.main) == local
    err = capsys.readouterr().err
    assert "local main has 2 commit(s) that origin/main does not" in err
    assert "only unpublished local land bubble(s) (chore(merge): bead mr-99)" in err
    assert f"git -C {hive.main} reset --keep origin/main" in err
    assert "Publish or drop them" not in err


def test_a_failed_fetch_refuses_before_merging(hive, fakebd, monkeypatch, capsys):
    """Outcome row "shared / fetch fails": nothing merged, nothing pushed, the bead unchanged."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-18", title="t")
    _take_to_approved(hive, fakebd, "mr-18")
    local = _sha(hive.main)
    _git("remote", "set-url", "origin", str(hive.root / "missing.git"), cwd=hive.main)
    monkeypatch.setattr(
        worktree, "shared_push", lambda *a, **k: pytest.fail("a failed fetch must not push")
    )
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-18", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.main) == local
    assert fakebd.beads["mr-18"]["status"] != "closed" and _forbid_close(fakebd, "mr-18")
    assert fakebd.states["mr-18"].get("review") != "changes-requested"
    assert "fetching origin/main failed" in capsys.readouterr().err


def test_a_stale_local_main_is_fast_forwarded_before_the_land_guards(hive, fakebd, monkeypatch):
    """Frame B landed before frame A even started: A's history budget, merge and push all see
    the fetched tip, not its stale local main."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-16", title="t")
    _take_to_approved(hive, fakebd, "mr-16")
    b_tip = FrameB(hive).land("b.txt")
    assert _sha(hive.main) != b_tip

    work.merge(bead="mr-16", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == _sha(hive.main)
    assert _sha(hive.main, "main^1") == b_tip
    assert fakebd.beads["mr-16"]["status"] == "closed"


def test_a_push_with_no_verdict_is_unknown_and_a_re_run_reconciles_it(
    hive, fakebd, monkeypatch, capsys
):
    """The push reached the remote but its verdict was lost: the bead stays unclosed with an
    "outcome unknown" message, and re-running the verb records the land without a second merge."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-19", title="t")
    _take_to_approved(hive, fakebd, "mr-19")
    real = worktree.shared_push

    def ghost(cfg, entry, sha, expected):
        assert real(cfg, entry, sha, expected).ok
        return worktree.SharedPush(worktree.SHARED_UNREACHABLE, "origin", "connection reset")

    monkeypatch.setattr(worktree, "shared_push", ghost)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-19", hive="myrepo", rm=False, molecule=False)

    pushed = _sha(hive.remote)
    assert fakebd.beads["mr-19"]["status"] != "closed" and _forbid_close(fakebd, "mr-19")
    err = capsys.readouterr().err
    assert "push outcome unknown" in err and "to reconcile" in err
    assert "nothing landed" not in err

    monkeypatch.setattr(worktree, "shared_push", real)
    work.merge(bead="mr-19", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == pushed == _sha(hive.main)  # no second bubble
    assert fakebd.beads["mr-19"]["status"] == "closed"


def test_rebased_stays_sticky_across_a_lost_race(hive, fakebd, monkeypatch, capsys):
    """An attempt that replayed the bead rewrote its branch: a clean retry still lands it as
    ``rebased``, so the replayed SHAs (over the final fetched tip) enter the linkage."""
    _share(hive, monkeypatch)
    fakebd.seed("mr-23", title="t")
    _take_to_approved(hive, fakebd, "mr-23")
    race = Race(hive, fakebd, "mr-23")
    monkeypatch.setattr(worktree, "shared_push", race)
    real_merge = work._merge_bead_no_ff
    hows: list[str] = []

    def merge(*args, **kwargs):
        how = real_merge(*args, **kwargs)
        hows.append(how)
        return "rebased" if len(hows) == 1 else how  # attempt 1 replayed, attempt 2 is clean

    monkeypatch.setattr(work, "_merge_bead_no_ff", merge)
    recorded: list[list[str]] = []
    real_record = git_linkage.record_commits

    def record(bead, main, shas, *args, **kwargs):
        recorded.append(list(shas))
        return real_record(bead, main, shas, *args, **kwargs)

    monkeypatch.setattr(git_linkage, "record_commits", record)
    capsys.readouterr()

    work.merge(bead="mr-23", hive="myrepo", rm=False, molecule=False)

    assert hows[1] != "rebased"  # the retry itself merged clean
    (b_tip,) = race.frame_b.landed
    replayed = _git("rev-list", f"{b_tip}..wt/bead/issue/mr-23", cwd=hive.main).stdout.split()
    assert replayed and replayed in recorded
    assert "(rebased onto a newer base first)" in capsys.readouterr().out


# ---- shared_push: the lease push itself --------------------------------------------------------


def _cfg_entry():
    """The hive's (cfg, entry), read through ``worktree``'s own config seam (no direct
    ``beadhive.config`` import: the config dependency ledger pins its test importers)."""
    cfg = worktree.config.load()
    return cfg, registry.resolve_hive(cfg, "myrepo")


def _commit_tree(cwd, *parents) -> str:
    args = ["commit-tree", "HEAD^{tree}", "-m", "probe"]
    for parent in parents:
        args += ["-p", parent]
    return _git(*args, cwd=cwd).stdout.strip()


def test_shared_push_refuses_a_commit_that_does_not_descend_from_the_lease(hive, monkeypatch):
    _share(hive, monkeypatch)
    _commit(hive.main, "chore: second", fname="second.txt")
    _git("push", "-q", "origin", "main", cwd=hive.main)
    before = _sha(hive.remote)
    orphan = _commit_tree(hive.main)  # no parent: never descends from the leased tip

    pushed = worktree.shared_push(*_cfg_entry(), orphan, before)

    assert pushed.status == worktree.SHARED_REFUSED and not pushed.ok
    assert "does not descend from the leased tip" in pushed.detail
    assert _sha(hive.remote) == before


def test_shared_push_reports_a_lost_lease_as_stale(hive, monkeypatch):
    _share(hive, monkeypatch)
    leased = _sha(hive.remote)
    b_tip = FrameB(hive).land("b.txt")
    candidate = _commit_tree(hive.main, leased)

    pushed = worktree.shared_push(*_cfg_entry(), candidate, leased)

    assert pushed.status == worktree.SHARED_STALE
    assert _sha(hive.remote) == b_tip  # frame B's land stands: never forced


def test_shared_push_to_a_missing_remote_is_unreachable(hive, monkeypatch):
    _share(hive, monkeypatch)
    leased = _sha(hive.remote)
    candidate = _commit_tree(hive.main, leased)
    _git("remote", "set-url", "origin", str(hive.root / "missing.git"), cwd=hive.main)

    pushed = worktree.shared_push(*_cfg_entry(), candidate, leased)

    assert pushed.status == worktree.SHARED_UNREACHABLE


def test_shared_integration_refuses_upstream_for_fetch_and_push(hive, monkeypatch):
    _share(hive, monkeypatch)
    _configure(hive, extra_work='  push_remote: "upstream"\n')
    leased = _sha(hive.remote)
    candidate = _commit_tree(hive.main, leased)
    cfg, entry = _cfg_entry()

    pushed = worktree.shared_push(cfg, entry, candidate, leased)
    fetched = worktree.shared_fetch(cfg, entry)

    assert pushed.status == worktree.SHARED_REFUSED and "pull-only" in pushed.detail
    assert not fetched.ok and fetched.ref == "upstream/main" and "pull-only" in fetched.detail
    assert _sha(hive.remote) == leased


def test_a_land_with_push_remote_upstream_refuses_before_merging(hive, fakebd, monkeypatch, capsys):
    _share(hive, monkeypatch)
    fakebd.seed("mr-24", title="t")
    _take_to_approved(hive, fakebd, "mr-24")
    _configure(hive, extra_work='  push_remote: "upstream"\n')
    local, before = _sha(hive.main), _sha(hive.remote)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-24", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.main) == local and _sha(hive.remote) == before
    assert fakebd.beads["mr-24"]["status"] != "closed"
    err = capsys.readouterr().err
    assert "fetching upstream/main failed" in err and "pull-only" in err


@pytest.mark.parametrize(
    ("summary", "lost"),
    [
        ("[rejected] (stale info)", True),
        ("[rejected] (fetch first)", True),
        ("[rejected] (non-fast-forward)", True),
        (
            "[remote rejected] (cannot lock ref 'refs/heads/main': is at "
            "1111111111111111111111111111111111111111 but expected "
            "2222222222222222222222222222222222222222)",
            True,
        ),
        ("[remote rejected] (failed to update ref)", True),
        ("[remote rejected] (pre-receive hook declined)", False),
        ("[remote rejected] (protected branch hook declined)", False),
        (
            "[remote rejected] (cannot lock ref 'refs/heads/main': Unable to create "
            "'refs/heads/main.lock': File exists.)",
            False,
        ),
        ("[remote rejected] (stale info)", False),  # a client-side reason only counts as such
        ("[rejected] (failed to update ref)", False),
        ("[remote failure] (remote failed to report status)", False),
    ],
)
def test_lost_race_reasons_match_only_their_own_rejection_tag(summary, lost):
    assert worktree._lost_race(summary) is lost


def test_a_land_goes_to_the_configured_fork_and_leaves_origin_untouched(hive, fakebd, monkeypatch):
    """``work.push_remote: fork``: the one shared remote is the fork for fetch AND push."""
    fork = hive.root / "fork.git"
    _git("init", "-q", "--bare", str(fork), cwd=hive.root)
    _git("remote", "add", "fork", str(fork), cwd=hive.main)
    _git("push", "-q", "fork", "main", cwd=hive.main)
    _share(hive, monkeypatch)
    _configure(hive, extra_work='  push_remote: "fork"\n')
    fakebd.seed("mr-25", title="t")
    _take_to_approved(hive, fakebd, "mr-25")
    origin_before = _sha(hive.remote)

    work.merge(bead="mr-25", hive="myrepo", rm=False, molecule=False)

    assert _sha(hive.remote) == origin_before
    assert _sha(fork) == _sha(hive.main)
    subject = _git("log", "-1", "--format=%s", "main", cwd=fork).stdout.strip()
    assert subject == "chore(merge): bead mr-25"
    assert fakebd.beads["mr-25"]["status"] == "closed"


# ---- revalidation after a moved target follows work.validation -------------------------------

#: Merge-time validation runs for a bead land onto main whose target moved after submit: the
#: same under shared mode (moved by a lost race) as under local mode (moved by a local land).
MOVED_TARGET_RUNS = {"relaxed": 1, "conservative": 1, "loose": 0}


def _counting(hive, mode):
    log = hive.root / "validation.log"
    _configure(
        hive, extra_work=f"  validation: {mode}\n", validate_cmd=f"\"sh -c 'echo run >> {log}'\""
    )
    return log


def _runs(log) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


@pytest.mark.parametrize("mode", sorted(MOVED_TARGET_RUNS))
def test_shared_revalidation_after_a_lost_race_follows_work_validation(
    hive, fakebd, monkeypatch, mode
):
    log = _counting(hive, mode)
    _share(hive, monkeypatch)
    fakebd.seed("mr-20", title="t")
    _take_to_approved(hive, fakebd, "mr-20")
    race = Race(hive, fakebd, "mr-20")
    monkeypatch.setattr(worktree, "shared_push", race)
    submitted = _runs(log)

    work.merge(bead="mr-20", hive="myrepo", rm=False, molecule=False)

    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE, worktree.SHARED_PUSHED]
    # the unmoved first attempt reuses submit's exact-tree verdict; the moved retry runs
    assert _runs(log) - submitted == MOVED_TARGET_RUNS[mode]
    assert fakebd.beads["mr-20"]["status"] == "closed"


@pytest.mark.parametrize("mode", sorted(MOVED_TARGET_RUNS))
def test_local_revalidation_after_a_moved_target_is_the_same_table(hive, fakebd, mode):
    log = _counting(hive, mode)
    fakebd.seed("mr-21", title="t")
    _take_to_approved(hive, fakebd, "mr-21")
    _commit(hive.main, "chore: main moves", fname="moved.txt")
    submitted = _runs(log)

    work.merge(bead="mr-21", hive="myrepo", rm=False, molecule=False)

    assert _runs(log) - submitted == MOVED_TARGET_RUNS[mode]


def test_a_red_combination_after_the_race_resets_bounces_and_pushes_nothing(
    hive, fakebd, monkeypatch, capsys
):
    """Green at submit; frame B's land makes the combination red: nothing is pushed, the
    unpushed merge is reset and the bead bounces, exactly as a rewritable local tip would."""
    _configure(hive, validate_cmd="\"sh -c 'test ! -f b0.txt'\"")
    _share(hive, monkeypatch)
    fakebd.seed("mr-22", title="t")
    _take_to_approved(hive, fakebd, "mr-22")
    race = Race(hive, fakebd, "mr-22")
    monkeypatch.setattr(worktree, "shared_push", race)

    with pytest.raises(typer.Exit):
        work.merge(bead="mr-22", hive="myrepo", rm=False, molecule=False)

    (b_tip,) = race.frame_b.landed
    assert _sha(hive.remote) == b_tip == _sha(hive.main)
    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE]
    assert fakebd.beads["mr-22"]["status"] != "closed"
    assert fakebd.states["mr-22"]["review"] == "changes-requested"
    assert "nothing pushed; reset main" in capsys.readouterr().err


# ---- finish ------------------------------------------------------------------------------------


def test_finish_lands_the_molecule_through_the_race_and_closes_the_epic_after_the_push(
    hive, fakebd, monkeypatch, capsys
):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    _share(hive, monkeypatch)
    race = Race(hive, fakebd, "mr-1")
    monkeypatch.setattr(worktree, "shared_push", race)
    capsys.readouterr()

    work.finish(epic="mr-1", hive="myrepo")

    assert [status for status, _ in race.pushes] == [worktree.SHARED_STALE, worktree.SHARED_PUSHED]
    assert [state for _, state in race.pushes] == ["open", "open"]
    assert fakebd.beads["mr-1"]["status"] == "closed"
    remote_tip = _sha(hive.remote)
    (b_tip,) = race.frame_b.landed
    assert remote_tip == _sha(hive.main) and _sha(hive.main, f"{remote_tip}^1") == b_tip
    subject = _git("log", "-1", "--format=%s", remote_tip, cwd=hive.main).stdout.strip()
    assert subject == "chore(merge): molecule mr-1"
    assert "lost the push race for main" in capsys.readouterr().err


def test_finish_conflict_on_re_merge_bounces_the_epic_and_leaves_the_remote(
    hive, fakebd, monkeypatch
):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    _share(hive, monkeypatch)
    race = Race(hive, fakebd, "mr-1", files=["change.txt"], content="frame b disagrees\n")
    monkeypatch.setattr(worktree, "shared_push", race)

    with pytest.raises(typer.Exit):
        work.finish(epic="mr-1", hive="myrepo")

    assert _sha(hive.remote) == race.frame_b.landed[0]
    assert fakebd.beads["mr-1"]["status"] != "closed"
    assert fakebd.states["mr-1"]["review"] == "changes-requested"


def test_a_gate_opened_during_validation_lands_and_pushes_nothing_in_shared_mode(
    hive, fakebd, monkeypatch, capsys
):
    _land_two_bead_molecule(hive, fakebd, "mr-1")
    fakebd.beads["mr-1"]["issue_type"] = "epic"
    _share(hive, monkeypatch)
    before = _sha(hive.main), _sha(hive.remote)
    validate = work._validate_molecule_checkout

    def validating(*args, **kwargs):
        fakebd.gates.append(
            {
                "id": "late",
                "status": "open",
                "description": "Ad-hoc gate blocking mr-1\n\nReason: security: scan",
            }
        )
        return validate(*args, **kwargs)

    monkeypatch.setattr(work, "_validate_molecule_checkout", validating)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.finish(epic="mr-1", hive="myrepo")

    assert "security gate late" in capsys.readouterr().err
    assert (_sha(hive.main), _sha(hive.remote)) == before
    assert fakebd.beads["mr-1"]["status"] != "closed"


# ---- local mode and the group boundary --------------------------------------------------------


def test_local_mode_never_fetches_or_pushes_the_integration_branch(hive, fakebd, monkeypatch):
    _git("push", "-q", "-u", "origin", "main", cwd=hive.main)
    before = _sha(hive.remote)
    for name in ("shared_fetch", "shared_push"):
        monkeypatch.setattr(worktree, name, lambda *a, **k: pytest.fail("local mode published"))
    fakebd.seed("mr-30", title="t")
    _take_to_approved(hive, fakebd, "mr-30")

    work.merge(bead="mr-30", hive="myrepo", rm=False, molecule=False)

    assert fakebd.beads["mr-30"]["status"] == "closed"
    assert _sha(hive.remote) == before != _sha(hive.main)


def test_a_group_merge_onto_the_integration_branch_is_refused_in_shared_mode(
    hive, fakebd, monkeypatch, capsys
):
    _configure(hive, extra_work="  integration_branch: wt/bead/epic/mr-1\n")
    _submit_and_approve_batch(hive, fakebd)
    before = _sha(hive.main, "wt/bead/epic/mr-1")
    monkeypatch.setattr(worktree, "shared_integration_active", lambda cfg, entry: True)

    with pytest.raises(typer.Exit):
        work.merge(bead="", group="mr-1.1,mr-1.2", hive="myrepo")

    assert _sha(hive.main, "wt/bead/epic/mr-1") == before
    assert fakebd.beads["mr-1.1"]["status"] != "closed"
    assert "`merge --group` onto wt/bead/epic/mr-1 is not supported" in capsys.readouterr().err
