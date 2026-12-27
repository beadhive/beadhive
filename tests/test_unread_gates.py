"""A gate list that cannot be read is not a bead without gates (bh-ya4lu5).

Each case puts a gate in the way, breaks the read, and expects a refusal that changes nothing. The
query (:mod:`beadhive_bd_cli.gates`) is unanswered by the fake ``bd``, so the read under test is
the listing it falls back to; the query's own doubts are ``tests/test_gate_lookup.py``'s.
"""

from __future__ import annotations

import functools

import pytest
import typer

from beadhive import plan, work, work_logic
from test_work import (
    _CP,
    _git,
    _land_two_bead_molecule,
    _minted_host_identity,
    _submit_and_approve_batch,
    _take_to_approved,
    fakebd,
    hive,
)

__all__ = ["_minted_host_identity", "fakebd", "hive"]

BEAD = "mr-3"

#: Every way a listing fails to be read. ``124`` is the transport's status for a timeout.
BROKEN = {
    "failed": _CP(1, "", "Error: connection refused"),
    "timeout": _CP(124, "", "timed out"),
    "empty": _CP(0, "", ""),
    "cut": _CP(0, '[{"id": "g0", "status": "op', ""),
    "not-json": _CP(0, "Notice: upgrading\n", ""),
    "error-object": _CP(0, '{"error": "boom"}', ""),
    "other-shape": _CP(0, '[{"gate": "g0", "state": "open"}]', ""),
}
ALWAYS = 1_000


def _break(monkeypatch, fakebd, how="failed", times=ALWAYS):
    """The next ``times`` gate listings answer ``BROKEN[how]``; later ones work."""
    dispatch = fakebd._dispatch
    left = [times]

    def broken(actor, args):
        if args[:2] == ["gate", "list"] and left[0]:
            left[0] -= 1
            return BROKEN[how]
        return dispatch(actor, args)

    monkeypatch.setattr(fakebd, "_dispatch", broken)


def _gate(fakebd, bead, reason="security: scan", **values):
    fakebd.gates.append(
        {"id": f"x{len(fakebd.gates)}", "status": "open"}
        | {"description": f"blocks {bead}\n\nReason: {reason}"}
        | values
    )


def _writes(fakebd):
    reads = (["show"], ["state"], ["list"], ["sql"], ["comments"], ["gate", "list"])
    reads += (["swarm"], ["config"], ["dep", "list"], ["dolt", "pull"])
    return [a for _actor, a in fakebd.calls if a[:1] not in reads and a[:2] not in reads]


def _refused(capsys, hive, fakebd, run, what="nothing was landed and no bead was changed"):
    before = _git("rev-parse", "HEAD", "--branches", cwd=hive.main).stdout
    statuses = {k: v.get("status") for k, v in fakebd.beads.items()}
    fakebd.calls.clear()
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        run()
    err = capsys.readouterr().err
    assert "could not read" in err and "retrying is safe" in err and what in err, err
    assert _git("rev-parse", "HEAD", "--branches", cwd=hive.main).stdout == before
    assert {k: v.get("status") for k, v in fakebd.beads.items()} == statuses
    assert not _writes(fakebd), _writes(fakebd)


def _merge(bead=BEAD, group=""):
    work.merge(bead=bead, group=group, hive="myrepo", rm=False, molecule=False)


def _finish():
    work.finish(epic="mr-1", hive="myrepo")


def _ready(how, hive, fakebd, monkeypatch, review):
    """An approved bead, batch or molecule with a gate that must stop its land; returns the
    land."""
    if how == "merge":
        fakebd.seed(BEAD, title="t")
        _take_to_approved(hive, fakebd, BEAD)
        _gate(fakebd, BEAD)
        run = _merge
    elif how == "group":
        _submit_and_approve_batch(hive, fakebd)
        _gate(fakebd, "mr-1.1")
        run = functools.partial(_merge, "", "mr-1.1,mr-1.2")
    else:  # a finish reads the review gates: here a reviewer's bounce is the only record
        _land_two_bead_molecule(hive, fakebd)
        fakebd.beads["mr-1"]["issue_type"] = "epic"
        _gate(
            fakebd,
            "mr-1",
            "bh:review abc1234",
            status="closed",
            close_reason="changes requested by rev/eve: not this",
            created_at="2026-12-26T00:00:00Z",
        )
        run = _finish
    if review != "human":  # no approved-head check stands behind the gate read
        text = hive.cfg_path.read_text()
        assert 'review_gate: "human"' in text
        hive.cfg_path.write_text(text.replace('review_gate: "human"', f'review_gate: "{review}"'))
    return run


@pytest.mark.parametrize("review", ["human", "gh:pr"])
@pytest.mark.parametrize("times", [1, 2, ALWAYS], ids=["once", "twice", "always"])
@pytest.mark.parametrize("how", ["merge", "group", "finish"])
def test_a_land_refuses_when_the_gates_cannot_be_read(
    hive, fakebd, capsys, monkeypatch, how, times, review
):
    run = _ready(how, hive, fakebd, monkeypatch, review)
    _break(monkeypatch, fakebd, times=times)

    _refused(capsys, hive, fakebd, run)


@pytest.mark.parametrize("broken", [k for k in BROKEN if k != "failed"])
def test_every_unreadable_answer_refuses_the_merge(hive, fakebd, capsys, monkeypatch, broken):
    run = _ready("merge", hive, fakebd, monkeypatch, "gh:pr")
    _break(monkeypatch, fakebd, broken)

    _refused(capsys, hive, fakebd, run)


def test_a_query_of_an_unknown_schema_and_an_unreadable_listing_refuse(
    hive, fakebd, capsys, monkeypatch
):
    run = _ready("merge", hive, fakebd, monkeypatch, "gh:pr")
    _break(monkeypatch, fakebd)
    dispatch = fakebd._dispatch

    def unknown(actor, args):
        if args[:1] == ["sql"]:
            return _CP(1, '{"error": "table not found: wisps"}', "")
        return dispatch(actor, args)

    monkeypatch.setattr(fakebd, "_dispatch", unknown)

    _refused(capsys, hive, fakebd, run)


@pytest.mark.parametrize("how", ["merge", "group"])
def test_a_land_with_no_gate_reads_them_once(hive, fakebd, how):
    if how == "merge":
        fakebd.seed(BEAD, title="t")
        _take_to_approved(hive, fakebd, BEAD)
    else:
        _submit_and_approve_batch(hive, fakebd)
    fakebd.calls.clear()

    group = "mr-1.1,mr-1.2" if how == "group" else ""
    _merge("" if group else BEAD, group)

    reads = [a[0] for _actor, a in fakebd.calls if a[:2] == ["gate", "list"] or a[:1] == ["sql"]]
    assert reads == (["gate"] if group else ["sql", "gate"])  # the fake leaves the query unanswered


def test_a_claim_is_refused_when_its_hold_gates_cannot_be_read(hive, fakebd, capsys, monkeypatch):
    fakebd.seed(BEAD, title="t")
    _gate(fakebd, BEAD, "intake-hold: bound report")
    _break(monkeypatch, fakebd)

    _refused(
        capsys,
        hive,
        fakebd,
        lambda: work.claim(bead=BEAD, as_="dev/a", hive="myrepo"),
        "nothing was claimed or changed",
    )


def test_reading_no_gates_and_not_reading_them_are_different_values(hive, fakebd, monkeypatch):
    fakebd.seed(BEAD, title="t")
    assert work_logic.read_bead_gates(BEAD, hive.main) == []
    assert work_logic.gate_listing(hive.main) == []
    _break(monkeypatch, fakebd)
    assert work_logic.read_bead_gates(BEAD, hive.main) is None
    assert work_logic.gate_listing(hive.main) is None
    assert work_logic.gate_listing(hive.main, BEAD) is None


@pytest.mark.parametrize("broken", list(BROKEN))
def test_plan_approve_does_not_take_an_unread_listing_for_no_gates(
    hive, fakebd, monkeypatch, broken
):
    """An empty answer read as ``[]`` approved the kickoff and left its gates open."""
    _break(monkeypatch, fakebd, broken)
    assert plan._gate_list(hive.main) is None


@pytest.mark.parametrize("answer", ["[]", "null\n"])
def test_both_spellings_of_no_gates_are_a_read(hive, fakebd, monkeypatch, answer):
    monkeypatch.setitem(BROKEN, "none", _CP(0, answer, ""))
    _break(monkeypatch, fakebd, "none")
    assert work_logic.gate_listing(hive.main) == []
    assert plan._gate_list(hive.main) == []
