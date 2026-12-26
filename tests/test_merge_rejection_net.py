"""Merge trusts the review history, not only the label (bh-dglmiz).

Each case leaves the bead reading approved while its latest review result is a rejection, as an
overwrite by an older ``bh`` would, and expects the merge to refuse and name the rejection. A bead
approved in the normal way, and a resubmit after a bounce, still merge.
"""

from __future__ import annotations

import json

import pytest
import typer

from beadhive import work
from test_work import (
    _CP,
    _land_two_bead_molecule,
    _minted_host_identity,
    _submit_and_approve_batch,
    _take_to_approved,
    fakebd,
    hive,
)

__all__ = ["_minted_host_identity", "fakebd", "hive"]

BEAD = "mr-3"
REJECTION = "changes requested by rev/eve: not this"


def _event(fakebd, bead, n, value, reason):
    fakebd.seed(
        f"{bead}.{900 + n}",
        parent=bead,
        issue_type="event",
        status="closed",
        title=f"State change: review → {value}",
        description=f"Set review to {value}\n\nReason: {reason}",
        created_at=f"2026-12-26T00:00:{n:02d}Z",
    )


def _overwritten(fakebd, bead, reason=REJECTION):
    """The history of race A on 0.54.x: submitted, rejected, then "approved" over it."""
    _event(fakebd, bead, 1, "pending", "submitted abc1234")
    _event(fakebd, bead, 2, "changes-requested", reason)
    _event(fakebd, bead, 3, "approved", "approved by rev/bob (clears stale changes-requested)")
    fakebd.states.setdefault(bead, {})["review"] = "approved"


def _refused(capsys, fakebd, bead, run):
    capsys.readouterr()
    with pytest.raises(typer.Exit):
        run()
    err = capsys.readouterr().err
    assert "latest review result is a rejection" in err and "rev/eve" in err, err
    assert fakebd.beads[bead]["status"] != "closed"


def _approved(hive, fakebd):
    fakebd.seed(BEAD, title="t")
    _take_to_approved(hive, fakebd, BEAD)


def _whole_molecule(hive, fakebd):
    _land_two_bead_molecule(hive, fakebd)
    fakebd.beads["mr-1"]["issue_type"] = "epic"


def _merge(bead=BEAD, group=""):
    work.merge(bead=bead, group=group, hive="myrepo", rm=False, molecule=False)


def test_merge_refuses_a_rejection_recorded_under_an_approved_label(hive, fakebd, capsys):
    _approved(hive, fakebd)
    _overwritten(fakebd, BEAD)

    _refused(capsys, fakebd, BEAD, _merge)


def test_merge_refuses_when_the_review_gate_was_closed_by_a_bounce(hive, fakebd, capsys):
    _approved(hive, fakebd)
    for gate in fakebd.gates:
        gate["close_reason"] = REJECTION
    fakebd.states[BEAD] = {"review": "approved"}

    _refused(capsys, fakebd, BEAD, _merge)


def test_merge_lands_a_resubmit_that_was_approved_after_a_bounce(hive, fakebd):
    _approved(hive, fakebd)
    _event(fakebd, BEAD, 1, "changes-requested", REJECTION)
    _event(fakebd, BEAD, 2, "pending", "submitted def5678")

    _merge()

    assert fakebd.beads[BEAD]["status"] == "closed"


def test_group_merge_refuses_a_member_with_a_rejection(hive, fakebd, capsys):
    _submit_and_approve_batch(hive, fakebd)
    _overwritten(fakebd, "mr-1.2")

    _refused(capsys, fakebd, "mr-1.1", lambda: _merge("", "mr-1.1,mr-1.2"))


@pytest.mark.parametrize("recorded", ["event", "comment"])
def test_finish_refuses_a_molecule_a_reviewer_rejected(hive, fakebd, capsys, monkeypatch, recorded):
    _whole_molecule(hive, fakebd)
    if recorded == "event":
        _overwritten(fakebd, "mr-1")
    else:  # a bounce after a merge conflict: set-state changes nothing, only the comment says it
        _event(fakebd, "mr-1", 1, "changes-requested", "molecule land conflict onto main")
        rows = [{"text": REJECTION, "created_at": "2026-12-26T00:00:30Z"}]
        dispatch = fakebd._dispatch

        def with_comments(actor, args):
            if args[:2] == ["comments", "mr-1"]:
                return _CP(0, json.dumps(rows), "")
            return dispatch(actor, args)

        monkeypatch.setattr(fakebd, "_dispatch", with_comments)

    _refused(capsys, fakebd, "mr-1", lambda: work.finish(epic="mr-1", hive="myrepo"))


def test_finish_still_lands_a_molecule_after_its_merge_conflict_bounce(hive, fakebd):
    _whole_molecule(hive, fakebd)
    _event(fakebd, "mr-1", 1, "changes-requested", "molecule land conflict onto main")

    work.finish(epic="mr-1", hive="myrepo")

    assert fakebd.beads["mr-1"]["status"] == "closed"
