"""Real bd: only the reason ``work submit`` writes makes a gate a review gate (bh-ngsnbe).

The gates are the ones bd itself writes, and the verbs are bh's. A gate that only reads like a
review gate blocks as any hand-made gate does; it neither counts as a review nor stands in for one.
"""

from __future__ import annotations

import json

import pytest
import typer
import yaml

from beadhive import work, worktree
from harness.beads import bd, skip_if_no_bd, status
from harness.hive import server_hives
from harness.world import git

pytestmark = [pytest.mark.integration, skip_if_no_bd]

AUTHOR, REVIEWER = "dev/author", "rev/reader"


@pytest.fixture
def hive(world, tmp_path_factory, tmp_path):
    with server_hives(world, tmp_path_factory, tmp_path) as build:
        yield build()


def _new(hive) -> str:
    args = ("create", "a change", "--type", "task", "--silent")
    return bd(*args, cwd=hive.main, capture=True).stdout.strip().splitlines()[-1]


def _batch(hive) -> list[str]:
    beads = [_new(hive), _new(hive)]
    for bead in beads:
        bd("update", bead, "--add-label", "batch:wave", cwd=hive.main)
    return beads


def _batch_tree(hive):
    return worktree.locate(worktree.config.load(), hive.repo, branch="wt/batch/wave")[2]


def _commit(tree, name: str) -> str:
    (tree / name).write_text(name)
    git("add", "-A", cwd=tree)
    git("commit", "-qm", f"feat: {name}", cwd=tree)
    return git("rev-parse", "HEAD", cwd=tree).stdout.strip()


def _claimed(hive) -> tuple[str, object, str]:
    bead = _new(hive)
    work.claim(bead=bead, as_=AUTHOR, hive=hive.repo)
    tree = worktree.locate(worktree.config.load(), hive.repo, bead)[2]
    return bead, tree, _commit(tree, "work.txt")


def _rows(hive) -> list[dict]:
    res = bd("gate", "list", "--all", "--limit", "0", "--json", cwd=hive.main, capture=True)
    return json.loads(res.stdout) or []


def _row(hive, gate_id: str) -> dict:
    (row,) = [g for g in _rows(hive) if g["id"] == gate_id]
    return row


def _gate(hive, bead: str, reason: str, kind: str = "human") -> str:
    before = {g["id"] for g in _rows(hive)}
    args = ("gate", "create", "--blocks", bead, "--type", kind, "--reason", reason)
    bd(*args, cwd=hive.main, check=False)
    (made,) = [g["id"] for g in _rows(hive) if g["id"] not in before]
    return made


def _close(hive, gate_id: str, reason: str) -> None:
    bd("gate", "resolve", gate_id, "--reason", reason, cwd=hive.main)


def _open(hive, bead: str) -> list[dict]:
    return [g for g in _rows(hive) if g["status"] == "open" and bead in g["description"]]


def _main(hive) -> str:
    return git("rev-parse", "main", cwd=hive.main).stdout.strip()


def _merge(hive, bead: str) -> None:
    work.merge(bead=bead, hive=hive.repo, rm=False, molecule=False)


def _refused(call, capsys) -> str:
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        call()
    return capsys.readouterr().err


LOOSE = [
    ("human", "review {sha} with ops before friday", "approved by ops"),
    ("gh:run", "review {sha} and run 5", "approved: run 5 green"),
    # Forms bh never wrote, each close to one it did.
    ("human", "review {sha} batch rollout", "approved by ops"),
    ("human", "bh:review {sha} batch the rollout with ops: alice", "approved by ops"),
    ("human", "review {sha} PR", "approved by ops"),
    ("human", "review {sha} PR #5", "approved by ops"),
    ("human", "bh:review {sha} PR #5", "approved by ops"),
]


@pytest.mark.parametrize("kind, reason, closed", LOOSE)
def test_a_never_submitted_bead_does_not_land_on_a_loose_gate(hive, capsys, kind, reason, closed):
    bead, _tree, sha = _claimed(hive)
    _close(hive, _gate(hive, bead, reason.format(sha=sha), kind), closed)
    before = _main(hive)

    err = _refused(lambda: _merge(hive, bead), capsys)

    assert "no approved review gate" in err, err
    assert _main(hive) == before and status(hive.main, bead)["status"] != "closed"


def test_a_later_loose_gate_does_not_approve_an_added_commit(hive, capsys):
    bead, tree, approved = _claimed(hive)
    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)
    work.approve(bead=bead, as_=REVIEWER, hive=hive.repo)
    added = _commit(tree, "added.txt")
    _close(hive, _gate(hive, bead, f"review {added} with ops"), "approved by ops")
    before = _main(hive)

    err = _refused(lambda: _merge(hive, bead), capsys)

    assert approved[:7] in err and added in err, err
    assert _main(hive) == before


def test_a_never_submitted_batch_does_not_land_on_a_loose_gate(hive, capsys):
    first, second = _batch(hive)
    group = f"{first},{second}"
    work.claim(bead="", group=group, as_=AUTHOR, hive=hive.repo)
    tree = _batch_tree(hive)
    sha = _commit(tree, "batch.txt")
    _close(hive, _gate(hive, first, f"review {sha} with ops"), "approved by ops")
    before = _main(hive)

    err = _refused(
        lambda: work.merge(bead="", group=group, hive=hive.repo, rm=False, molecule=False), capsys
    )

    assert "no resolved review gate" in err, err
    assert _main(hive) == before


def test_a_batch_submits_approves_and_merges(hive):
    first, second = _batch(hive)
    group = f"{first},{second}"
    work.claim(bead="", group=group, as_=AUTHOR, hive=hive.repo)
    tree = _batch_tree(hive)
    sha = _commit(tree, "batch.txt")

    work.submit(bead="", group=group, as_=AUTHOR, hive=hive.repo)
    (gate,) = _open(hive, first)
    assert work.work_logic.gate_class(gate) == "review", gate
    assert work.work_logic.review_gate_sha(gate["description"]) == sha
    work.approve(bead=first, as_=REVIEWER, hive=hive.repo)
    work.merge(bead="", group=group, hive=hive.repo, rm=False, molecule=False)

    assert git("rev-parse", "main^2", cwd=hive.main).stdout.strip() == sha
    assert {status(hive.main, b)["status"] for b in (first, second)} == {"closed"}


def test_submit_resubmit_bounce_approve_and_merge(hive):
    bead, tree, _sha = _claimed(hive)
    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)
    (first,) = _open(hive, bead)
    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)
    assert [g["id"] for g in _open(hive, bead)] == [first["id"]]
    work.bounce(bead=bead, as_=REVIEWER, message="more", hive=hive.repo)
    assert not _open(hive, bead)

    work.resume(bead=bead, as_=AUTHOR, hive=hive.repo)
    added = _commit(tree, "more.txt")
    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)
    work.approve(bead=bead, as_=REVIEWER, hive=hive.repo)
    _merge(hive, bead)

    assert git("rev-parse", "main^2", cwd=hive.main).stdout.strip() == added
    assert status(hive.main, bead)["status"] == "closed"


@pytest.mark.parametrize(
    "kind, reason",
    [
        ("timer", "review {short}"),  # bh's words, not the configured type
        ("human", "review {short} with ops before friday"),
        ("human", "review {short} batch rollout"),
    ],
)
def test_submit_opens_a_real_review_gate_beside_one_it_cannot_reuse(hive, kind, reason):
    bead, _tree, sha = _claimed(hive)
    other = _gate(hive, bead, reason.format(short=sha[:9]), kind)

    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)

    real = [
        g
        for g in _open(hive, bead)
        if g["await_type"] == "human" and work.work_logic.gate_class(g) == "review"
    ]
    assert len(real) == 1 and real[0]["id"] != other
    # An exact gate of another type is superseded; one that only reads like it is left alone.
    assert _row(hive, other)["status"] == ("closed" if kind == "timer" else "open")


def test_approve_names_a_gate_that_only_reads_like_a_review_gate(hive, capsys):
    bead, _tree, sha = _claimed(hive)
    loose = _gate(hive, bead, f"review {sha} with ops")

    err = _refused(lambda: work.approve(bead=bead, as_=REVIEWER, hive=hive.repo), capsys)

    assert (
        loose in err and "read like review gates but are not" in err and "bd gate resolve" in err
    ), err
    (line,) = work.work_logic.open_gate_lines(bead, hive.main)
    assert "not a review gate" in line and f"gate resolve {loose}" in line
    _close(hive, loose, "done")
    assert work.work_logic.open_gate_lines(bead, hive.main) == []


@pytest.mark.parametrize("marker, seat", [("security:", "warden"), ("release-hold:", "releaser")])
def test_a_hold_that_quotes_a_review_reason_is_only_the_hold(hive, capsys, marker, seat):
    bead, _tree, sha = _claimed(hive)
    hold = _gate(hive, bead, f"{marker} leak, reason: review {'0' * 7}")

    work.submit(bead=bead, as_=AUTHOR, hive=hive.repo)
    assert _row(hive, hold)["status"] == "open"
    work.approve(bead=bead, as_=REVIEWER, hive=hive.repo)
    assert _row(hive, hold)["status"] == "open"
    before = _main(hive)

    err = _refused(lambda: _merge(hive, bead), capsys)

    assert hold in err and f"--as {seat}/<name>" in err and _main(hive) == before, err
    work.approve(bead=bead, as_=f"{seat}/w", hive=hive.repo)
    assert _row(hive, hold)["status"] == "closed"
    _merge(hive, bead)
    assert git("rev-parse", "main^2", cwd=hive.main).stdout.strip() == sha


@pytest.mark.parametrize(
    "kind, reason",
    [
        ("human", "review 0ddba11"),
        ("human", "bh:review 0ddba11"),
        ("human", "bh:review 0ddba11 batch mr-1: {bead}, mr-1.2"),
        ("human", "bh:review " + "a" * 40 + " batch a1,b2: a1, {bead}"),
        ("timer", "bh:review 0ddba11"),
        ("gh:run", "bh:review 0ddba11"),
        ("gh:pr", "bh:review 0ddba11 PR #12 https://example.test/pull/12"),
        ("gh:pr", "bh:review 0ddba11 PR #12"),
    ],
)
def test_every_form_bh_has_written_is_a_review_gate(hive, kind, reason):
    bead = _new(hive)
    made = _gate(hive, bead, reason.format(bead=bead), kind)

    assert work.work_logic.gate_class(_row(hive, made)) == "review", _row(hive, made)
    opened, _resolved = work.work_logic.review_gates(bead, hive.main)
    assert [g["id"] for g in opened] == [made]


@pytest.mark.parametrize("broken", ["no-commit", "no-gates"])
@pytest.mark.parametrize("batch", [False, True])
def test_submit_refuses_before_it_changes_anything(hive, capsys, monkeypatch, batch, broken):
    beads = _batch(hive) if batch else [_new(hive)]
    group = ",".join(beads) if batch else ""
    work.claim(bead="" if batch else beads[0], group=group, as_=AUTHOR, hive=hive.repo)
    tree = (
        _batch_tree(hive)
        if batch
        else worktree.locate(worktree.config.load(), hive.repo, beads[0])[2]
    )
    _commit(tree, "work.txt")
    old = _gate(hive, beads[0], "bh:review 0000000")
    labels = [status(hive.main, b).get("labels") for b in beads]
    if broken == "no-gates":
        monkeypatch.setattr(work.work_logic, "read_bead_gates", lambda *a, **k: None)
    elif batch:
        monkeypatch.setattr(worktree, "head_full_sha", lambda *a, **k: "")
    else:
        monkeypatch.setattr(worktree, "head_sha", lambda *a, **k: "")

    err = _refused(
        lambda: work.submit(
            bead="" if batch else beads[0], group=group, as_=AUTHOR, hive=hive.repo
        ),
        capsys,
    )

    assert "nothing" in err or "could not pin" in err, err
    assert [g["id"] for g in _rows(hive)] == [old] and _row(hive, old)["status"] == "open"
    assert [status(hive.main, b).get("labels") for b in beads] == labels


@pytest.mark.parametrize(
    "reason, security",
    [
        ("security review wanted before this ships", True),
        ("wait for https://example.test/org/security-tools/issues/4", False),
    ],
)
def test_an_unmarked_security_gate_says_how_a_warden_clears_it(hive, reason, security):
    bead = _new(hive)
    made = _gate(hive, bead, reason)

    (line,) = work.work_logic.open_gate_lines(bead, hive.main)

    assert ("lacks the `security:` marker" in line) is security, line
    assert (f"gate resolve {made}" in line) is not security, line
    _close(hive, made, "read and cleared")
    assert work.work_logic.open_gate_lines(bead, hive.main) == []


def test_a_molecule_review_gate_is_opened_once(hive):
    """bd opens an epic's gate and then refuses the blocking edge: it is still found and reused."""
    args = ("create", "a molecule", "--type", "epic", "--silent")
    epic = bd(*args, cwd=hive.main, capture=True).stdout.strip().splitlines()[-1]
    sha = git("rev-parse", "--short", "HEAD", cwd=hive.main).stdout.strip()

    assert work.work_logic.ensure_review_gate(hive.main, epic, sha, "human") is False
    assert work.work_logic.ensure_review_gate(hive.main, epic, sha, "human") is True

    (gate,) = _open(hive, epic)
    assert work.work_logic.gate_class(gate) == "review", gate


@pytest.mark.parametrize("batch", [False, True])
def test_submit_refuses_a_gate_type_that_never_counts(hive, capsys, batch):
    beads = _batch(hive) if batch else [_new(hive)]
    group = ",".join(beads) if batch else ""
    work.claim(bead="" if batch else beads[0], group=group, as_=AUTHOR, hive=hive.repo)
    tree = (
        _batch_tree(hive)
        if batch
        else worktree.locate(worktree.config.load(), hive.repo, beads[0])[2]
    )
    _commit(tree, "work.txt")
    cfg = yaml.safe_load(hive.world.cfg_path.read_text())
    cfg["managed_repos"][-1].setdefault("work", {})["review_gate"] = "mail"
    hive.world.cfg_path.write_text(yaml.safe_dump(cfg))

    err = _refused(
        lambda: work.submit(
            bead="" if batch else beads[0], group=group, as_=AUTHOR, hive=hive.repo
        ),
        capsys,
    )

    assert "human, timer, gh:run, gh:pr" in err and "nothing was submitted" in err, err
    assert _rows(hive) == []


def test_the_gates_are_decided_on_the_read_that_was_checked(hive, monkeypatch):
    bead, _tree, sha = _claimed(hive)
    short = sha[:9]
    work.work_logic.ensure_review_gate(hive.main, bead, short, "human")
    real = work.work_logic._bead_gates

    def only_the_checked_read(*args, rows=None, **kwargs):
        return real(*args, rows=rows, **kwargs) if rows is not None else []

    monkeypatch.setattr(work.work_logic, "_bead_gates", only_the_checked_read)

    assert work.work_logic.ensure_review_gate(hive.main, bead, short, "human") is True
    assert len(_open(hive, bead)) == 1


def test_a_late_unread_refusal_says_what_already_happened(hive, capsys, monkeypatch):
    bead, _tree, _sha = _claimed(hive)
    real = work.work_logic.read_bead_gates
    reads = []

    def once(*args, **kwargs):
        reads.append(args)
        return real(*args, **kwargs) if len(reads) == 1 else None

    monkeypatch.setattr(work.work_logic, "read_bead_gates", once)

    err = _refused(lambda: work.submit(bead=bead, as_=AUTHOR, hive=hive.repo), capsys)

    assert "nothing was submitted or changed" not in err, err
    assert "no review gate was opened or closed" in err and "validation ran" in err, err
    assert _rows(hive) == []


def test_merge_and_approve_give_one_advice_on_a_security_lookalike(hive, capsys):
    bead, _tree, sha = _claimed(hive)
    made = _gate(hive, bead, f"review {sha} for security sign-off")

    refused = _refused(lambda: work.approve(bead=bead, as_=REVIEWER, hive=hive.repo), capsys)
    (line,) = work.work_logic.open_gate_lines(bead, hive.main)

    for said in (refused, line):
        assert made in said and "lacks the `security:` marker" in said, said
        assert "warden" in said and "gate resolve" not in said, said
