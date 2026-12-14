"""landing_boundary's allow-list contract (trust ADR "Terms"; routing ADR D4 rows 1-7).

Every row of the allow-list is a case here, including the ADR's named ones: ``main`` versus
``refs/heads/main`` as the target and as the integration branch, ``merge`` onto a non-container
ref, a ``None`` target (each -> ``finish``) and a non-normalisable integration branch.
"""

from __future__ import annotations

import pytest

from beadhive.modules.work.domain.landing_boundary import (
    COLUMNS,
    is_batch_branch,
    is_bead_branch,
    is_container,
    landing_boundary,
    normalise_branch_ref,
)

CONTAINER = "refs/heads/wt/bead/epic/bh-6l46wa"
BEAD = "refs/heads/wt/bead/issue/bh-enme9i"
BATCH = "refs/heads/wt/batch/grp-1"
ALL_PHASES = ("check", "review", "submit", "merge", "molecule", "union", "postland")
MAIN_SPELLINGS = ("main", "refs/heads/main")
#: Targets that can never be established: a tag, a remote-tracking ref, another namespace, a
#: full sha (SHA-1 and SHA-256), and names git check-ref-format --branch refuses.
UNESTABLISHED = (
    "refs/tags/v1.0.0",
    "refs/remotes/origin/main",
    "refs/notes/commits",
    "refs/pull/1/head",
    "a" * 40,
    "b" * 64,
    "",
    "HEAD",
    "@",
    "-main",
    "main..x",
    "feature/.hidden",
    "feature/x.lock",
    "trailing/",
    "/leading",
    "double//slash",
    "dot.",
    "has space",
    "tilde~1",
    "caret^",
    "colon:x",
    "q?",
    "star*",
    "br[acket",
    "back\\slash",
    "at@{1}",
    "ctl\x01",
    "refs/heads/",
    "refs/heads/bad..name",
)


# ---- row 1: no target, or one that cannot be established -> finish --------------------------


@pytest.mark.parametrize("phase", ALL_PHASES)
@pytest.mark.parametrize("integration", MAIN_SPELLINGS)
def test_row1_a_none_target_is_finish(phase, integration):
    assert landing_boundary(phase, None, integration) == "finish"


@pytest.mark.parametrize("target", UNESTABLISHED)
@pytest.mark.parametrize("phase", ALL_PHASES)
def test_row1_an_unestablished_target_is_finish(phase, target):
    assert normalise_branch_ref(target) is None
    assert landing_boundary(phase, target, "main") == "finish"


@pytest.mark.parametrize("integration", UNESTABLISHED)
@pytest.mark.parametrize(
    ("phase", "target"),
    [("submit", BEAD), ("check", BATCH), ("merge", CONTAINER), ("molecule", CONTAINER)],
)
def test_row1_a_non_normalisable_integration_branch_makes_every_target_finish(
    phase, target, integration
):
    # Each pair below is a non-finish column under a good integration branch.
    assert landing_boundary(phase, target, "main") != "finish"
    assert landing_boundary(phase, target, integration) == "finish"


# ---- row 2: the target is the integration branch -> finish, whatever the phase -------------


@pytest.mark.parametrize("phase", (*ALL_PHASES, "push-main", "release", "no-such-phase"))
@pytest.mark.parametrize("target", MAIN_SPELLINGS)
@pytest.mark.parametrize("integration", MAIN_SPELLINGS)
def test_row2_main_and_refs_heads_main_are_one_target(phase, target, integration):
    assert landing_boundary(phase, target, integration) == "finish"


@pytest.mark.parametrize("target", MAIN_SPELLINGS)
@pytest.mark.parametrize("integration", MAIN_SPELLINGS)
def test_row2_merge_onto_main_is_finish_both_spellings(target, integration):
    # Failure-mode row 4: a standalone bead's merge, and a batch merge --group, onto main.
    assert landing_boundary("merge", target, integration) == "finish"


def test_row2_molecule_onto_the_integration_branch_is_finish():
    assert landing_boundary("molecule", "main", "main") == "finish"
    assert landing_boundary("molecule", "refs/heads/main", "main") == "finish"


def test_row2_a_container_that_is_the_integration_branch_is_finish():
    # An integration branch is never a container column, even if it has a container's shape.
    assert landing_boundary("merge", CONTAINER, CONTAINER) == "finish"
    assert landing_boundary("merge", CONTAINER, CONTAINER.removeprefix("refs/heads/")) == "finish"


# ---- row 3: check / review / submit onto a bead or batch branch -> submit -------------------


@pytest.mark.parametrize("phase", ("check", "review", "submit"))
@pytest.mark.parametrize("target", (BEAD, BATCH, BEAD.removeprefix("refs/heads/")))
@pytest.mark.parametrize("integration", MAIN_SPELLINGS)
def test_row3_submit_phases_onto_own_branch_are_submit(phase, target, integration):
    assert landing_boundary(phase, target, integration) == "submit"


# ---- rows 4-6: a phase onto a container -> its own column -----------------------------------


@pytest.mark.parametrize(
    ("phase", "column"),
    [("merge", "merge"), ("molecule", "molecule"), ("union", "union"), ("postland", "postland")],
)
@pytest.mark.parametrize("target", (CONTAINER, CONTAINER.removeprefix("refs/heads/")))
def test_rows4_to_6_container_phases_onto_a_container(phase, column, target):
    assert landing_boundary(phase, target, "main") == column


# ---- row 7: everything else -> finish -------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    (BEAD, BATCH, "refs/heads/feature/x", "develop", "wt/bead/epic", "wt/bead/epic/a/b"),
)
def test_row7_merge_onto_a_non_container_ref_is_finish(target):
    assert landing_boundary("merge", target, "main") == "finish"


@pytest.mark.parametrize("phase", ("molecule", "union", "postland"))
@pytest.mark.parametrize("target", (BEAD, BATCH, "refs/heads/feature/x"))
def test_row7_container_phases_onto_a_non_container_are_finish(phase, target):
    assert landing_boundary(phase, target, "main") == "finish"


@pytest.mark.parametrize("phase", ("check", "review", "submit"))
@pytest.mark.parametrize("target", (CONTAINER, "refs/heads/feature/x", "wt/bead/issue/a/b"))
def test_row7_submit_phases_onto_anything_but_own_branch_are_finish(phase, target):
    # e.g. review of an epic container, submit onto a container.
    assert landing_boundary(phase, target, "main") == "finish"


@pytest.mark.parametrize("phase", ("push-main", "release", "merge-main", "", "MERGE", "unknown"))
@pytest.mark.parametrize("target", (BEAD, BATCH, CONTAINER))
def test_row7_unknown_phase_strings_are_finish(phase, target):
    # merge-main is a profile lookup key, never a runtime phase.
    assert landing_boundary(phase, target, "main") == "finish"


@pytest.mark.parametrize("phase", (None, 42, ["merge"], {"merge": 1}, {"submit"}))
@pytest.mark.parametrize("target", (BEAD, BATCH, CONTAINER))
def test_row7_a_non_string_phase_is_finish_even_when_unhashable(phase, target):
    assert landing_boundary(phase, target, "main") == "finish"


def test_the_container_is_recognised_positively_not_by_not_being_main():
    # A ref that is merely "not the integration branch" never reaches the merge column.
    assert landing_boundary("merge", "refs/heads/release/1.0", "main") == "finish"
    assert landing_boundary("merge", "wt/bead/epicx/bh-1", "main") == "finish"


# ---- the pieces -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("main", "refs/heads/main"),
        ("refs/heads/main", "refs/heads/main"),
        ("wt/bead/epic/bh-1", "refs/heads/wt/bead/epic/bh-1"),
        ("feature/a.b-c_d", "refs/heads/feature/a.b-c_d"),
        ("abc1234", "refs/heads/abc1234"),  # a short hex name is a valid branch name
        (None, None),
        (42, None),
    ],
)
def test_normalise_branch_ref(value, expected):
    assert normalise_branch_ref(value) == expected


def test_shape_recognisers_take_normalised_refs_only():
    assert is_container(CONTAINER) and not is_container("wt/bead/epic/bh-1")
    assert is_bead_branch(BEAD) and not is_bead_branch(CONTAINER)
    assert is_batch_branch(BATCH) and not is_batch_branch(BEAD)
    assert not is_container("refs/heads/wt/bead/epic/")
    assert not is_container(None)


def test_every_answer_is_a_column():
    targets = (None, "main", BEAD, BATCH, CONTAINER, "refs/tags/x")
    for phase in (*ALL_PHASES, "x"):
        for target in targets:
            assert landing_boundary(phase, target, "main") in COLUMNS
