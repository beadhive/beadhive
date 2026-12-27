"""Real bd: a bead that is deferred is never reported claimed (bh-nbzifo).

``claim_won`` took any status but open and closed for a held claim, so a bead assigned to the
caller and deferred printed "claimed" with no claim made and no lease written.
"""

from __future__ import annotations

import pytest
import typer

from beadhive import work, worktree
from harness.beads import bd, skip_if_no_bd, status
from harness.hive import server_hives
from harness.world import git

pytestmark = [pytest.mark.integration, skip_if_no_bd]

ME = "dev/me"
#: ``bd defer`` arguments, and what the refusal says of the date
LASTING = {"a-date": (("--until", "2099-01-01"), "until 2099-01-01"), "no-date": ((), "no date")}


@pytest.fixture
def hive(world, tmp_path_factory, tmp_path):
    with server_hives(world, tmp_path_factory, tmp_path) as build:
        yield build()


def _new(hive, *extra: str) -> str:
    args = ("create", "a change", "--type", "task", "--silent", *extra)
    return bd(*args, cwd=hive.main, capture=True).stdout.strip().splitlines()[-1]


def _mine(hive, bead: str, *defer: str) -> None:
    bd("update", bead, "--assignee", ME, cwd=hive.main)
    bd("defer", bead, *defer, cwd=hive.main)


def _claim(hive, bead: str) -> None:
    work.claim(bead=bead, as_=ME, hive=hive.repo)


def _tree(hive, bead: str):
    return worktree.locate(worktree.config.load(), hive.repo, bead)[2]


def _refused(capsys, hive, bead: str, verb, said: str) -> None:
    before = status(hive.main, bead)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        verb()

    seen = capsys.readouterr()
    assert said in seen.err and f"bd undefer {bead}" in seen.err, seen.err
    assert "✓" not in seen.out + seen.err
    after = status(hive.main, bead)
    assert after["status"] == "deferred" and after["revision"] == before["revision"]


@pytest.mark.parametrize("how", list(LASTING))
def test_claim_refuses_a_deferred_bead_until_it_is_lifted(hive, capsys, how):
    args, said = LASTING[how]
    bead = _new(hive)
    _mine(hive, bead, *args)

    _refused(capsys, hive, bead, lambda: _claim(hive, bead), said)
    assert not _tree(hive, bead).exists()

    bd("undefer", bead, cwd=hive.main)
    _claim(hive, bead)

    row = status(hive.main, bead)
    assert row["status"] == "in_progress" and row["lease_expires_at"]


@pytest.mark.parametrize("how", list(LASTING))
def test_assign_then_claim_refuses_a_deferred_bead(hive, capsys, how):
    args, said = LASTING[how]
    bead = _new(hive)
    bd("defer", bead, *args, cwd=hive.main)
    work.assign(bead=bead, to=ME, as_="disp/me", hive=hive.repo)

    _refused(capsys, hive, bead, lambda: _claim(hive, bead), said)


@pytest.mark.parametrize("how", list(LASTING))
def test_resume_refuses_a_deferred_bead(hive, capsys, how):
    args, said = LASTING[how]
    bead = _new(hive)
    _claim(hive, bead)
    tree = _tree(hive, bead)
    (tree / "f.txt").write_text("x")
    git("add", "-A", cwd=tree)
    git("commit", "-qm", "feat: f", cwd=tree)
    work.submit(bead=bead, as_=ME, hive=hive.repo)
    work.bounce(bead=bead, message="no", as_="rev/reader", hive=hive.repo)
    bd("defer", bead, *args, cwd=hive.main, actor=ME)

    _refused(capsys, hive, bead, lambda: work.resume(bead=bead, as_=ME, hive=hive.repo), said)


@pytest.mark.parametrize("how", list(LASTING))
def test_claim_group_refuses_before_any_member_is_claimed(hive, capsys, how):
    args, said = LASTING[how]
    first, second = (_new(hive, "--labels", "batch:g") for _ in range(2))
    _mine(hive, second, *args)

    _refused(
        capsys,
        hive,
        second,
        lambda: work.claim(bead="", group=f"{first},{second}", as_=ME, hive=hive.repo),
        said,
    )
    assert status(hive.main, first)["status"] == "open"


@pytest.mark.parametrize("verb", ["claim", "assign-then-claim", "group"])
def test_a_defer_that_ran_out_is_claimed(hive, verb):
    labels = ("--labels", "batch:g") if verb == "group" else ()
    bead = _new(hive, *labels)
    other = _new(hive, *labels) if verb == "group" else ""
    if verb == "assign-then-claim":
        bd("defer", bead, "--until", "2000-01-01", cwd=hive.main)
        work.assign(bead=bead, to=ME, as_="disp/me", hive=hive.repo)
    else:
        _mine(hive, bead, "--until", "2000-01-01")

    if verb == "group":
        work.claim(bead="", group=f"{other},{bead}", as_=ME, hive=hive.repo)
    else:
        _claim(hive, bead)

    row = status(hive.main, bead)
    assert row["status"] == "in_progress" and row["lease_expires_at"]


@pytest.mark.parametrize("held", ["blocked", "hooked", "pinned"])
def test_the_way_out_of_another_unclaimable_status_leads_to_a_claim(hive, capsys, held):
    bead = _new(hive)
    bd("update", bead, "--assignee", ME, "--status", held, cwd=hive.main)
    before = status(hive.main, bead)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _claim(hive, bead)

    assert f"bd update {bead} --status open" in capsys.readouterr().err
    assert status(hive.main, bead)["revision"] == before["revision"]

    bd("update", bead, "--status", "open", cwd=hive.main)
    _claim(hive, bead)

    assert status(hive.main, bead)["status"] == "in_progress"


def test_a_custom_status_beads_will_not_claim_is_named(hive, capsys):
    bd("config", "set", "status.custom", "waiting:frozen", cwd=hive.main)
    bead = _new(hive)
    bd("update", bead, "--assignee", ME, "--status", "waiting", cwd=hive.main)
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        _claim(hive, bead)

    seen = capsys.readouterr()
    assert "in status waiting" in seen.err and f"bd update {bead} --status open" in seen.err
    bd("update", bead, "--status", "open", cwd=hive.main)
    _claim(hive, bead)
    assert status(hive.main, bead)["status"] == "in_progress"
