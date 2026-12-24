"""Real bd: a bead merge compares the branch with the commit its approval names (bh-ayaytq).

``test_work_approved_head`` covers the outcomes over a fake ``bd``. This drives the gates bd itself
writes, reads back and orders, and the commands the refusal prints.
"""

from __future__ import annotations

import pytest
import typer

from beadhive import work, worktree
from harness.beads import bd, skip_if_no_bd, status
from harness.hive import server_hives
from harness.world import git

pytestmark = [pytest.mark.integration, skip_if_no_bd]


@pytest.fixture
def server_hive(world, tmp_path_factory, tmp_path):
    """A server-mode hive builder (bh-9u3pu8): bead CRUD over the hive's own ``bd serve``."""
    with server_hives(world, tmp_path_factory, tmp_path) as build:
        yield build


def _commit(tree, name: str) -> str:
    (tree / name).write_text(name)
    git("add", "-A", cwd=tree)
    git("commit", "-qm", f"feat: {name}", cwd=tree)
    return git("rev-parse", "HEAD", cwd=tree).stdout.strip()


def test_a_commit_added_after_the_approval_lands_only_after_another_review(server_hive, capsys):
    hive = server_hive()
    res = bd("create", "a change", "--type", "task", "--silent", cwd=hive.main, capture=True)
    bead = res.stdout.strip().splitlines()[-1]
    work.claim(bead=bead, as_="dev/author", hive=hive.repo)
    tree = worktree.locate(worktree.config.load(), hive.repo, bead)[2]
    approved = _commit(tree, "reviewed.txt")
    work.submit(bead=bead, as_="dev/author", hive=hive.repo)
    work.approve(bead=bead, as_="rev/reader", hive=hive.repo)
    before = git("rev-parse", "main", cwd=hive.main).stdout
    added = _commit(tree, "added.txt")
    capsys.readouterr()

    with pytest.raises(typer.Exit):
        work.merge(bead=bead, hive=hive.repo, rm=False, molecule=False)

    err = capsys.readouterr().err
    assert approved in err and added in err
    assert f"work submit {bead} --as dev/author" in err
    assert git("rev-parse", "main", cwd=hive.main).stdout == before

    work.submit(bead=bead, as_="dev/author", hive=hive.repo)
    work.approve(bead=bead, as_="rev/reader", hive=hive.repo)
    work.merge(bead=bead, hive=hive.repo, rm=False, molecule=False)

    assert git("rev-parse", "main^2", cwd=hive.main).stdout.strip() == added
    assert status(hive.main, bead)["status"] == "closed"
