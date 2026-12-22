"""`bh work refresh <epic>`: the explicit lifecycle refresh of an epic container (bh-d7bncq).

Every case runs real git in a scratch hive under pytest's tmp_path with the FakeBd bead store
from ``test_work``; nothing touches a real container, config, remote or HQ.
"""

from __future__ import annotations

import shutil
import sys

import pytest
import typer
import yaml

from beadhive import work_logic, worktree
from beadhive.run import run as real_run
from test_work import (
    _CLEAN_ENV,
    _TEMPLATE_EPIC,
    CONFIG_YAML,
    _commit,
    _git,
    _minted_host_identity,
    _restored_landed_children,
    _wt,
    _wt_of,
    fakebd,
    hive,
    work,
)

pytestmark = pytest.mark.reads_host(kinds=["proc", "sys", "git-global"])

__all__ = ["_minted_host_identity", "fakebd", "hive"]

EPIC = _TEMPLATE_EPIC
BRANCH = f"wt/bead/epic/{EPIC}"
SUBJECT = f"chore(merge): refresh {BRANCH} from main"


def _try_git(*args, cwd):
    return real_run(["git", *args], cwd=str(cwd), check=False, capture=True, env=_CLEAN_ENV)


def _rev(hive, ref: str) -> str:
    return _git("rev-parse", ref, cwd=hive.main).stdout.strip()


def _subject(hive, ref: str) -> str:
    return _git("log", "-1", "--format=%s", ref, cwd=hive.main).stdout.strip()


def _parents(hive, ref: str) -> list[str]:
    return _git("show", "-s", "--format=%P", ref, cwd=hive.main).stdout.split()


def _refresh(capsys, *, as_="disp/lead"):
    capsys.readouterr()
    work.refresh(epic=EPIC, as_=as_, hive="myrepo")
    return capsys.readouterr()


def _refused(capsys, *, epic=EPIC, as_="disp/lead") -> str:
    capsys.readouterr()
    with pytest.raises(typer.Exit) as exc:
        work.refresh(epic=epic, as_=as_, hive="myrepo")
    assert exc.value.exit_code == 1
    return capsys.readouterr().err


def _finish(hive, fakebd) -> None:
    work.submit(bead=EPIC, as_="disp/lead", hive="myrepo")
    fakebd.resolve_review(EPIC)
    work.finish(epic=EPIC, hive="myrepo")
    assert fakebd.beads[EPIC]["status"] == "closed"


def _conflicting_main(hive) -> None:
    """Main rewrites the file the first landed child added: the container refresh conflicts."""
    _commit(hive.main, "fix: main rewrites child one", fname="child-1.txt")


def test_refresh_writes_canonical_bubble_and_finish_accepts_the_spine(hive, fakebd, capsys):
    _restored_landed_children(hive, fakebd, EPIC, count=1)
    prior = _rev(hive, BRANCH)
    _commit(hive.main, "fix: integration advanced", fname="main-advance.txt")

    out = _refresh(capsys).out

    assert f"✓ refreshed container {BRANCH} from main (1 commit(s))" in out
    assert _subject(hive, BRANCH) == SUBJECT
    assert _parents(hive, BRANCH) == [prior, _rev(hive, "main")]
    _finish(hive, fakebd)


def test_refresh_is_a_no_op_when_its_own_refresh_history_is_current(hive, fakebd, capsys):
    _restored_landed_children(hive, fakebd, EPIC, count=1)
    _commit(hive.main, "fix: integration advanced", fname="main-advance.txt")
    _refresh(capsys)
    refreshed = _rev(hive, BRANCH)

    out = _refresh(capsys).out

    assert f"✓ container {BRANCH} is up to date with main — nothing to refresh" in out
    assert _rev(hive, BRANCH) == refreshed  # no commit


def test_refresh_conflict_refuses_aborts_and_lists_paths(hive, fakebd, capsys):
    seat = _restored_landed_children(hive, fakebd, EPIC, count=1)
    prior = _rev(hive, BRANCH)
    _conflicting_main(hive)

    err = _refused(capsys)

    assert f"refreshing {BRANCH} from main CONFLICTS" in err
    assert "Conflicted paths:\n    child-1.txt\n" in err
    assert f"then run `bh work refresh {EPIC}`" in err
    assert _rev(hive, BRANCH) == prior  # container unchanged
    assert worktree.is_clean(seat)  # merge aborted, seat clean
    merge_head = _try_git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=seat)
    assert merge_head.returncode != 0


def test_dispatch_refresh_conflict_warning_names_the_refresh_verb(hive, fakebd, capsys):
    _restored_landed_children(hive, fakebd, EPIC, count=1)
    _conflicting_main(hive)
    fakebd.seed(f"{EPIC}.2", title="child 2", parent=EPIC)
    capsys.readouterr()

    work.claim(bead=f"{EPIC}.2", as_="dev/child", hive="myrepo")  # warn-and-proceed

    err = capsys.readouterr().err
    assert "CONFLICTS (child-1.txt) — provisioning from the stale base" in err
    assert f"then run `bh work refresh {EPIC}`" in err


def _absorbing_reconcile_child(hive, fakebd, capsys) -> str:
    """The bh-aeyuyi shape: the refresh conflicted, so a reviewed reconcile child absorbed main
    and landed; the container holds main's tip only through that child's merge."""
    _restored_landed_children(hive, fakebd, EPIC, count=1)
    _conflicting_main(hive)
    child = f"{EPIC}.2"
    fakebd.seed(child, title="reconcile", parent=EPIC)
    work.claim(bead=child, as_="dev/child", hive="myrepo")  # refresh skipped (conflict)
    wt = _wt_of(hive, child)
    absorbed = _try_git("merge", "main", "-m", "fix: absorb main", cwd=wt)
    assert absorbed.returncode != 0
    (wt / "child-1.txt").write_text("reconciled\n")
    _git("add", "-A", cwd=wt)
    _git("commit", "-qm", "fix(reconcile): absorb main and reconcile child one", cwd=wt)
    work.submit(bead=child, as_="dev/child", hive="myrepo")
    fakebd.resolve_review(child)
    work.merge(bead=child, hive="myrepo", rm=False, molecule=False)
    capsys.readouterr()
    git_contains = _try_git("merge-base", "--is-ancestor", "main", BRANCH, cwd=hive.main)
    assert git_contains.returncode == 0
    return child


def test_finish_refusal_on_absorbed_container_names_the_refresh_verb(hive, fakebd, capsys):
    _absorbing_reconcile_child(hive, fakebd, capsys)

    refusals = []
    with pytest.raises(typer.Exit):
        work.submit(bead=EPIC, as_="disp/lead", hive="myrepo")
    refusals.append(capsys.readouterr().err)
    with pytest.raises(typer.Exit):
        work.finish(epic=EPIC, hive="myrepo")
    refusals.append(capsys.readouterr().err)

    for err in refusals:
        assert work_logic.SPINE_LEAVES_RANGE in err
        assert f"Next step: run `bh work refresh {EPIC}`" in err


def test_refresh_records_bubble_for_absorbed_container_decision_a(hive, fakebd, capsys):
    """Decision (a): the container already holds main's tip through a reviewed child's merge and
    has no refresh bubble; `git merge` is a no-op, so the verb records the canonical bubble over
    the container's own tree (first parent = prior tip, second = main tip) and finish lands."""
    _absorbing_reconcile_child(hive, fakebd, capsys)
    prior = _rev(hive, BRANCH)

    out = _refresh(capsys).out

    assert "recorded the canonical refresh bubble" in out
    assert _subject(hive, BRANCH) == SUBJECT
    assert _parents(hive, BRANCH) == [prior, _rev(hive, "main")]
    assert _rev(hive, f"{BRANCH}^{{tree}}") == _rev(hive, f"{prior}^{{tree}}")  # no content
    assert worktree.is_clean(_wt(hive, EPIC))
    entry = worktree.locate(work.config.load(), "myrepo", EPIC, kind="epic")[0]
    work_logic.guard_container_refresh(entry, BRANCH, "main", action="merge")
    assert _refresh(capsys).out.startswith(f"✓ container {BRANCH} is up to date")
    _finish(hive, fakebd)


def _signed(hive, ref: str) -> bool:
    raw = _git("cat-file", "commit", ref, cwd=hive.main).stdout
    return any(line.startswith("gpgsig") for line in raw.split("\n\n", 1)[0].splitlines())


def test_absorbed_refresh_bubble_is_unsigned_without_commit_gpgsign(hive, fakebd, capsys):
    """Without commit.gpgsign no `-S` is passed: the bubble carries no signature header."""
    _absorbing_reconcile_child(hive, fakebd, capsys)

    _refresh(capsys)

    assert _subject(hive, BRANCH) == SUBJECT
    assert not _signed(hive, BRANCH)


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")
def test_absorbed_refresh_bubble_is_signed_when_commit_gpgsign_is_set(
    hive, fakebd, capsys, tmp_path
):
    """`git commit-tree` ignores commit.gpgsign, unlike the merging refresh's `git merge`; with
    agent SSH signing configured the recorded bubble must be signed like any other refresh
    bubble. The key is a throwaway dummy generated under tmp_path, never a real one; the config is
    written worktree-scoped on the seat, the way `identity` stamps agent signing."""
    _absorbing_reconcile_child(hive, fakebd, capsys)
    key = tmp_path / "dummy-signing-key"
    real_run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "dummy", "-f", str(key)],
        check=True,
        capture=True,
        env=_CLEAN_ENV,
    )
    seat = _wt(hive, EPIC)
    for name, value in (
        ("gpg.format", "ssh"),
        ("user.signingkey", str(key)),
        ("commit.gpgsign", "true"),
    ):
        _git("config", "--worktree", name, value, cwd=seat)  # where agent identity stamps it
    prior = _rev(hive, BRANCH)

    out = _refresh(capsys).out

    assert "recorded the canonical refresh bubble" in out
    assert _parents(hive, BRANCH) == [prior, _rev(hive, "main")]
    assert _signed(hive, BRANCH)


def test_refresh_refuses_a_hand_made_refresh_and_leaves_it_unchanged(hive, fakebd, capsys):
    seat = _restored_landed_children(hive, fakebd, EPIC, count=1)
    _commit(hive.main, "fix(up): upstream advance", fname="upstream-advance.txt")
    _git("merge", "--no-ff", "main", "-m", f"chore(merge): refresh {EPIC} from main", cwd=seat)
    _commit(hive.main, "fix(up): second advance", fname="upstream-advance-2.txt")
    hand_made = _rev(hive, BRANCH)

    err = _refused(capsys)

    assert "refusing to refresh the container with an unsafe container refresh" in err
    assert _rev(hive, BRANCH) == hand_made


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("developer", "may only be refreshed by a dispatcher (disp/<name>), not 'dev/x'"),
        ("unapproved", "is not kicked off — run `bh plan approve mr-refresh-g` first"),
        ("closed", "bead mr-refresh-g is closed"),
        ("leaf", "is not an epic — use `bh work claim` for a leaf bead"),
    ],
)
def test_refresh_refuses_like_start(hive, fakebd, capsys, case, message):
    epic = "mr-refresh-g"
    fakebd.seed(epic, title="epic", issue_type="task" if case == "leaf" else "epic")
    fakebd.states[epic] = {} if case == "unapproved" else {"kickoff": "approved"}
    if case == "closed":
        fakebd.beads[epic]["status"] = "closed"

    err = _refused(capsys, epic=epic, as_="dev/x" if case == "developer" else "disp/lead")

    assert message in err
    assert not _git("branch", "--list", f"wt/bead/epic/{epic}", cwd=hive.main).stdout.strip()


# ---- the regenerate tier through the verb (generated-artifacts ADR A1.4, A1.11; bh-eceyr0) -----


def _regenerate(hive, **overrides) -> None:
    """Give the hive one per-hive regenerate entry (the global value is never read, A1.7)."""
    entry = {
        "name": "gen",
        "kind": "generator",
        "paths": ["gen/*"],
        "run": [sys.executable, "-c", "pass"],
        "check": [sys.executable, "-c", "pass"],
        **overrides,
    }
    cfg = yaml.safe_load(CONFIG_YAML)
    cfg["managed_repos"][0]["work"] = {"conflict": {"regenerate": [entry]}}
    hive.cfg_path.write_text(yaml.safe_dump(cfg))


def test_refresh_refuses_a_conflict_the_tier_cannot_take_and_prints_its_reason(
    hive, fakebd, capsys
):
    seat = _restored_landed_children(hive, fakebd, EPIC, count=1)
    _regenerate(hive)
    prior = _rev(hive, BRANCH)
    _conflicting_main(hive)

    err = _refused(capsys)

    assert f"refreshing {BRANCH} from main CONFLICTS — merge aborted, seat left clean" in err
    assert (
        "Regenerate tier: not eligible (child-1.txt: no regenerate entry covers it (hand-written))"
        in err
    )
    assert _rev(hive, BRANCH) == prior
    assert worktree.is_clean(seat)


def test_refresh_exits_zero_with_a_warning_when_the_tier_leaves_a_stale_entry(hive, fakebd, capsys):
    _restored_landed_children(hive, fakebd, EPIC, count=1)
    _regenerate(hive, check=[sys.executable, "-c", "raise SystemExit(1)"])
    prior = _rev(hive, BRANCH)
    _commit(hive.main, "fix: integration advanced", fname="main-advance.txt")

    captured = _refresh(capsys)

    assert f"✓ refreshed container {BRANCH} from main (1 commit(s))" in captured.out
    assert "WARNING: refreshed" in captured.err
    assert "regenerate entry gen is STALE" in captured.err
    assert _subject(hive, BRANCH) == SUBJECT  # today's plain merge commit
    assert _parents(hive, BRANCH) == [prior, _rev(hive, "main")]
    _finish(hive, fakebd)


def test_refresh_refuses_a_hand_resolved_conflict_under_the_canonical_subject(hive, fakebd, capsys):
    """A1.11: the subject and parents are canonical, but the bubble resolves a conflict no
    trailer names, so the tree audit refuses it; only a reviewed reconcile child may."""
    seat = _restored_landed_children(hive, fakebd, EPIC, count=1)
    _conflicting_main(hive)
    assert _try_git("merge", "--no-ff", "main", "-m", SUBJECT, cwd=seat).returncode != 0
    (seat / "child-1.txt").write_text("resolved by hand\n")
    _git("add", "-A", cwd=seat)
    _git("commit", "-q", "-m", SUBJECT, cwd=seat)
    hand_resolved = _rev(hive, BRANCH)
    _commit(hive.main, "fix(up): later advance", fname="later-advance.txt")

    err = _refused(capsys)

    assert "refusing to refresh the container with an unsafe container refresh" in err
    short = _git("rev-parse", "--short", hand_resolved, cwd=hive.main).stdout.strip()
    assert f"unsafe container refresh {short} differs from the clean re-merge" in err
    assert "child-1.txt, which no trailer names" in err
    assert _rev(hive, BRANCH) == hand_resolved
