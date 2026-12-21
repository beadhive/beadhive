"""``landing_boundary`` row 1c and the ``release-exact`` column set (bh-0bawn4; trust ADR
Amendment RX, RX.1).  Pure: no I/O.

| Check | Expected | Tests |
|---|---|---|
| ``landing_boundary("release", main, main, candidate=<oid>)`` | release-exact |
  ``test_a_release_candidate_onto_the_integration_branch_is_release_exact`` |
| Phase push-main, or a non-object candidate | finish |
  ``test_every_other_phase_with_a_candidate_stays_finish``,
  ``test_a_candidate_that_is_not_an_object_id_stays_finish`` |
| Another target with a release candidate | finish |
  ``test_a_release_candidate_onto_another_target_stays_finish`` |
| No candidate | unchanged (finish) | ``test_no_candidate_is_unchanged_at_release`` |
| Column set | release-exact in Column, COLUMNS, LANDING_COLUMNS, TRUST_ACCEPT_COLUMNS and the
  router order | ``test_the_column_sets_agree`` |
"""

from __future__ import annotations

import typing

import pytest

from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.work.application import validation_routing
from beadhive.modules.work.domain import landing_boundary as lb

OID = "a" * 40
OID64 = "b" * 64
EXACT = "release-exact"
TARGETS = ("main", "refs/heads/main")


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("integration", TARGETS)
@pytest.mark.parametrize("candidate", [OID, OID64])
def test_a_release_candidate_onto_the_integration_branch_is_release_exact(
    target, integration, candidate
):
    assert lb.landing_boundary("release", target, integration, candidate=candidate) == EXACT


@pytest.mark.parametrize(
    "phase",
    ["push-main", "merge", "merge-main", "check", "submit", "review", "union", "postland", "x", ""],
)
def test_every_other_phase_with_a_candidate_stays_finish(phase):
    assert lb.landing_boundary(phase, "main", "main", candidate=OID) == "finish"


def test_the_molecule_candidate_row_is_still_finish_exact():
    assert lb.landing_boundary("molecule", "main", "main", candidate=OID) == "finish-exact"


@pytest.mark.parametrize(
    "target",
    [
        "refs/heads/wt/bead/epic/bh-e",
        "refs/heads/wt/bead/issue/bh-x",
        "refs/heads/wt/batch/g",
        "refs/heads/other",
        "refs/tags/v1",
        "release",
        OID,
        None,
        "",
    ],
)
def test_a_release_candidate_onto_another_target_stays_finish(target):
    assert lb.landing_boundary("release", target, "main", candidate=OID) == "finish"


@pytest.mark.parametrize(
    "candidate",
    [
        "",
        "abc",
        "A" * 40,
        "a" * 39,
        "a" * 41,
        "a" * 63,
        "g" * 40,
        " " + OID,
        OID + "\n",
        5,
        b"a",
        [],
    ],
)
def test_a_candidate_that_is_not_an_object_id_stays_finish(candidate):
    assert lb.landing_boundary("release", "main", "main", candidate=candidate) == "finish"


@pytest.mark.parametrize("integration", ["", "refs/tags/v1", "bad name", OID, None])
def test_an_integration_branch_that_cannot_be_established_stays_finish(integration):
    assert lb.landing_boundary("release", "main", integration, candidate=OID) == "finish"


def test_no_candidate_is_unchanged_at_release():
    # ``release`` with no candidate is today's answer for every target: the integration branch
    # (row 2) and every other pair (row 7) are ``finish``.
    for target in (*TARGETS, "refs/heads/wt/bead/epic/bh-e", "refs/heads/other", None):
        assert lb.landing_boundary("release", target, "main") == "finish"
        assert lb.landing_boundary("release", target, "main", candidate=None) == "finish"


def test_release_exact_is_never_reached_without_a_candidate_for_any_phase_or_target():
    phases = ("check", "review", "submit", "merge", "molecule", "union", "postland", "release", "x")
    targets = (
        *TARGETS,
        "refs/heads/wt/bead/epic/bh-e",
        "refs/heads/wt/bead/issue/bh-x",
        "refs/heads/wt/batch/g",
        "refs/heads/other",
        None,
    )
    for phase in phases:
        for target in targets:
            assert lb.landing_boundary(phase, target, "main") != EXACT


def test_the_column_sets_agree():
    assert typing.get_args(lb.Column) == lb.COLUMNS
    assert EXACT in lb.COLUMNS
    assert tuple(config_contracts.LANDING_COLUMNS) == tuple(lb.COLUMNS)
    assert EXACT in config_contracts.TRUST_ACCEPT_COLUMNS
    assert tuple(validation_routing.COLUMN_ORDER) == tuple(lb.COLUMNS)
    assert lb.COLUMNS[-1] == EXACT and lb.COLUMNS.index("finish-exact") < lb.COLUMNS.index(EXACT)


def test_reachable_columns_of_release_include_release_exact_and_no_other_phase_does():
    assert validation_routing.reachable_columns("release") == ("finish", EXACT)
    for phase in ("check", "submit", "merge", "molecule", "union", "postland", "push-main", "x"):
        assert EXACT not in validation_routing.reachable_columns(phase)


def test_the_release_label_is_release_and_the_first_12_hex():
    assert lb.release_label(OID) == "release-" + "a" * 12
    assert lb.release_label("0123456789abcdef" * 4) == "release-0123456789ab"
    assert lb.release_label(OID) != lb.release_label("b" * 40)
    for bad in ("", "abc", "A" * 40, 5, None):
        with pytest.raises(ValueError):
            lb.release_label(bad)
