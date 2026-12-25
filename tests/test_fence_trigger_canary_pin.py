"""Fast-gate tripwire for the Dolt/bd trigger-semantics canary (bh-p07dv, bh-vb3yf; ADR cond. 9).

Pure Python, no ``dolt`` / ``bd`` needed: checks that the pins in ``flake.nix`` and
``docker/toolchain-metadata.json`` lie inside the configured ranges
(:func:`harness.trigger_canary.canary_ranges`: defaults ``dolt ===2.3.5 || ===2.7.7`` / ``bd
>=1.3.0,<1.4 || ===1.4.0 || ===1.4.2``, overridable by ``BH_FENCE_CANARY_DOLT_RANGE`` /
``BH_FENCE_CANARY_BD_RANGE``). A bump inside a range
needs no test edit (the integration canary still runs on every land and proves it); a pin outside
fails here, in ``just check``, so the range is widened deliberately after ``just fence-canary``.
A Dolt pin must also have a profile measured on exactly that version (bh-i9pfdm, fail-closed), so
an unrun Dolt patch release inside the range fails here too.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet

from harness import trigger_canary as tc
from harness import write_guard as wg

ROOT = Path(__file__).resolve().parents[1]


def _outside(pins, ranges):
    return [
        f"{source}: {violation}"
        for source, versions in pins.items()
        for violation in tc.range_violations(versions, ranges)
    ]


def _tripwire_message(outside):
    return (
        f"{tc.CONDITION}: a Dolt/bd pin is outside the trigger-canary range: "
        + "; ".join(outside)
        + ". Install the new pin, run `just fence-canary` until green, then widen the range "
        "deliberately (BH_FENCE_CANARY_*_RANGE / DEFAULT_RANGES in "
        "tests/harness/trigger_canary.py)."
    )


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json", "flake.nix"])
def test_every_pin_source_is_inside_the_configured_ranges():
    outside = _outside(tc.pinned_versions(ROOT), tc.canary_ranges())
    assert not outside, _tripwire_message(outside)


def test_the_default_ranges_are_pinned_and_admit_todays_pins():
    # bh-e11pm: the Dolt pin is 2.7.7 and 2.3.5 stays accepted as best effort; the range names
    # exactly those two strings, the only versions the canary has been run on.
    assert tc.DEFAULT_RANGES == {
        "dolt": "===2.3.5 || ===2.7.7",
        "bd": ">=1.3.0,<1.4 || ===1.4.0 || ===1.4.2",
    }
    assert tc.canary_ranges({}) == {
        "dolt": tc.CanaryRange((SpecifierSet("===2.3.5"), SpecifierSet("===2.7.7"))),
        "bd": tc.CanaryRange(
            (SpecifierSet(">=1.3.0,<1.4"), SpecifierSet("===1.4.0"), SpecifierSet("===1.4.2"))
        ),
    }
    for dolt in ("2.7.7", "2.3.5"):
        assert not _outside({"today": {"dolt": dolt, "bd": "1.3.4"}}, tc.canary_ranges({}))


@pytest.mark.parametrize(
    "version",
    # unrun patches and lines, other builds and spellings of a run version, the excluded 2.4.x
    [
        "2.3.4",
        "2.3.6",
        "2.3.9",
        "2.4.0",
        "2.4.2",
        "2.5.0",
        "2.6.2",
        "2.7.0",
        "2.7.6",
        "2.7.8",
        "2.8.0",
        "3.0.0",
        "2.3.5+local",
        "2.7.7+local",
        "2.3.5.0",
        "2.7.7.0",
        "2.7.7.post1",
        "2.7.7rc1",
        "2.7.7-rc1",
        "v2.7.7",
        "02.7.7",
        "2.7",
        "",
        "x",
        None,
    ],
)
def test_the_default_dolt_range_admits_only_the_two_versions_anybody_ran(version):
    """bh-e11pm: a union of bands (``>=2.3.5,<2.4 || >=2.7.7,<2.8``) would let 2.3.6 or 2.7.8
    through the range gate (the profile would still refuse them); the default does not."""
    assert not tc.version_in_range(version, tc.canary_ranges({})["dolt"])


def test_a_range_union_admits_a_version_in_any_alternative():
    union = tc.canary_ranges({"BH_FENCE_CANARY_DOLT_RANGE": ">=2.3.5,<2.4 || >=2.7.7,<2.8"})["dolt"]
    assert str(union) == "<2.4,>=2.3.5 || <2.8,>=2.7.7"
    assert all(tc.version_in_range(v, union) for v in ("2.3.5", "2.3.9", "2.7.7", "2.7.8"))
    assert not any(tc.version_in_range(v, union) for v in ("2.3.4", "2.4.0", "2.7.6", "2.8.0"))


def test_every_default_is_configurable_through_its_environment_variable():
    ranges = tc.canary_ranges({"BH_FENCE_CANARY_DOLT_RANGE": ">=3,<4"})
    assert str(ranges["dolt"]) == "<4,>=3"
    assert str(ranges["bd"]) == "<1.4,>=1.3.0 || ===1.4.0 || ===1.4.2"  # untouched default
    assert set(tc.RANGE_ENV) == set(tc.DEFAULT_RANGES)


@pytest.mark.parametrize("tool", sorted(tc.DEFAULT_RANGES))
@pytest.mark.parametrize(
    "bad",
    [
        "",
        "  ",
        "not-a-range",
        ">=2.3.5;<2.4",
        "2.3.x",
        "~~1",
        "||",
        "===2.7.7 ||",
        "|| ===2.7.7",
        "===2.3.5 || || ===2.7.7",
        "===2.7.7 | ===2.3.5",
    ],
)
def test_a_malformed_range_is_refused_never_ignored_or_clamped(tool, bad):
    with pytest.raises(tc.CanaryRangeError, match=tc.RANGE_ENV[tool]):
        tc.canary_ranges({tc.RANGE_ENV[tool]: bad})


@pytest.mark.parametrize(
    ("pins", "inside"),
    [
        ({"dolt": "2.7.7", "bd": "1.3.0"}, True),
        ({"dolt": "2.3.5", "bd": "1.3.4"}, True),
        ({"dolt": "2.7.7", "bd": "1.3.9"}, True),  # a bd bump inside its band needs no edit
        ({"dolt": "2.7.8", "bd": "1.3.4"}, False),  # an unrun Dolt patch (exact range, bh-e11pm)
        ({"dolt": "2.3.9", "bd": "1.3.4"}, False),
        ({"dolt": "2.4.0", "bd": "1.3.0"}, False),
        ({"dolt": "2.3.4", "bd": "1.3.0"}, False),
        ({"dolt": "2.7.7", "bd": "1.4.0"}, True),  # existing hosts (bh-2jtgy2)
        ({"dolt": "2.7.7", "bd": "1.4.2"}, True),  # the latest pin (bh-jwmdl7)
        ({"dolt": "2.7.7", "bd": "1.4.1"}, False),  # unrun
        ({"dolt": "2.7.7", "bd": "1.4.1"}, False),  # an unrun 1.4 patch
        ({"dolt": "2.7.7", "bd": "1.5.0"}, False),
        ({"dolt": None, "bd": "1.3.0"}, False),  # an unreadable pin cannot be vouched for
        ({"dolt": "2.3.5", "bd": "garbage"}, False),
    ],
)
def test_the_tripwire_fires_only_when_a_pin_is_outside_the_range(pins, inside):
    outside = _outside({"flake.nix": pins}, tc.canary_ranges({}))
    assert (not outside) is inside
    if not inside:
        message = _tripwire_message(outside)
        assert "just fence-canary" in message and "widen" in message


def test_the_proof_line_names_the_exact_versions():
    line = tc.proof_line({"dolt": "2.7.7", "bd": "1.4.0"}, tc.canary_ranges({}))
    bd = "bd 1.4.0 (in <1.4,>=1.3.0 || ===1.4.0 || ===1.4.2)"
    assert line == f"{bd}, dolt 2.7.7 (in ===2.3.5 || ===2.7.7)"


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json", "flake.nix"])
def test_a_dolt_other_than_the_pin_is_named_as_not_the_pin():
    """bh-e11pm: the gate takes whatever ``dolt`` is on PATH. A run on another accepted version
    says so instead of passing as evidence for the pin."""
    pin = tc.pinned_versions(ROOT)["flake.nix"]["dolt"]
    assert pin == "2.7.7"
    assert tc.pin_mismatch({"dolt": pin, "bd": "1.3.4"}, ROOT) is None
    for other in ("2.3.5", None):
        message = tc.pin_mismatch({"dolt": other, "bd": "1.3.4"}, ROOT)
        assert message and f"({other})" in message and "not the toolchain pin (2.7.7)" in message
    assert issubclass(tc.ToolchainPinMismatch, UserWarning)


@pytest.mark.reads_repo(paths=["flake.nix"])
def test_the_canary_wiring_is_documented_beside_the_pins():
    flake = (ROOT / "flake.nix").read_text()
    for release in ("beadsReleases = {", "doltRelease = pkgs:"):
        head = flake[: flake.index(release)]
        comment = head[head.rindex("\n\n") :]
        assert "just fence-canary" in comment and "BH_FENCE_CANARY" in comment, (
            f"the comment above `{release}` in flake.nix must name the condition-9 canary"
        )


@pytest.mark.reads_repo(paths=["justfile", "pyproject.toml"])
def test_the_fence_canary_recipe_selects_the_marker():
    justfile = (ROOT / "justfile").read_text()
    match = re.search(r"^fence-canary:\n((?:    .*\n)+)", justfile, re.MULTILINE)
    assert match and "fence_canary" in match.group(1)
    markers = (ROOT / "pyproject.toml").read_text()
    assert '"fence_canary:' in markers


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json"])
def test_the_generated_metadata_still_names_both_tools():
    names = {
        row["name"] for row in json.loads((ROOT / "docker/toolchain-metadata.json").read_text())
    }
    assert {"dolt", "bd"} <= names


@pytest.mark.reads_repo(paths=["docker/toolchain-metadata.json", "flake.nix"])
def test_every_dolt_pin_has_a_measured_trigger_profile():
    """bh-rvznw: the engine canary asserts per measured Dolt band, so a pin with no band fails
    here (fast gate) as well as in the canary, whatever the range says."""
    for source, versions in tc.pinned_versions(ROOT).items():
        profile = tc.dolt_profile(versions["dolt"])
        assert profile.spec.contains(versions["dolt"]), source


@pytest.mark.parametrize(
    ("version", "band"), [("2.3.5", ">=2.3.5,<2.4"), ("2.7.7", ">=2.7.7,<2.8")]
)
def test_a_measured_version_selects_its_profile(version, band):
    assert tc.dolt_profile(version).band == band


@pytest.mark.parametrize(
    "version",
    ["2.3.4", "2.4.2", "2.5.0", "2.6.2", "2.7.6", "2.8.0", None, "x"],
)
def test_an_unmeasured_dolt_has_no_profile_and_is_refused(version):
    """2.4.x to 2.6.x and 2.7.0 to 2.7.6 were never measured (2.4.x is also unsafe for bd,
    dolthub/dolt#12093): no neighbour's expectations are lent to them."""
    with pytest.raises(tc.AssumptionBroken, match="no measured trigger-semantics profile"):
        tc.dolt_profile(version)


@pytest.mark.parametrize(
    "version",
    # unrun patch releases inside a band, local and post builds, other spellings of a measured one
    ["2.3.6", "2.3.9", "2.7.8", "2.7.12", "2.7.7+local", "2.7.7.post1", "2.7.7.0", "v2.7.7"],
)
def test_an_unrun_version_inside_a_band_is_refused_fail_closed(version):
    """bh-i9pfdm decision: only versions a profile was measured on select it. A patch release
    nobody ran is refused, not held to its neighbour's expectations; the message says it lies
    in a family but is unmeasured, and how to add it."""
    with pytest.raises(tc.AssumptionBroken, match="no measured trigger-semantics profile") as exc:
        tc.dolt_profile(version)
    if not version.startswith("v"):
        assert "family, but only its measured versions are accepted" in str(exc.value)
    assert "just fence-canary" in str(exc.value)


def test_the_profiles_are_consistent_and_differ_only_where_measured():
    assert [p.band for p in tc.DOLT_PROFILES] == [">=2.3.5,<2.4", ">=2.7.7,<2.8"]
    assert tc.profile_problems(tc.DOLT_PROFILES) == []
    old, new = tc.DOLT_PROFILES
    assert old.first_row_only and old.after_call_skipped and old.proc_dml_dropped_in_txn
    assert not (new.first_row_only or new.after_call_skipped or new.proc_dml_dropped_in_txn)


def _profile(band, *measured):
    return dataclasses.replace(tc.DOLT_PROFILES[0], band=band, measured=measured)


@pytest.mark.parametrize(
    ("profiles", "problem"),
    [
        # bands overlap although their measured versions do not (first-match would hide it)
        ((_profile(">=2.3.5,<2.8", "2.3.5"), _profile(">=2.7.7,<2.8", "2.7.7")), "overlap"),
        ((_profile(">=2.7.0,<2.8", "2.7.7"), _profile(">=2.7.7,<2.7.8", "2.7.7")), "overlap"),
        ((_profile(">=2.3,<2.4", "2.3.5"), _profile(">=2.3.9,<2.5", "2.4.0")), "overlap"),
        # the same version claimed twice
        ((_profile(">=2.3,<2.4", "2.3.5"), _profile(">=2.4,<2.5", "2.3.5")), "measured by both"),
        # a measured version outside its own band, a band overlap cannot be decided on, none
        ((_profile(">=2.3,<2.4", "2.7.7"),), "outside its own band"),
        ((_profile(">=2.3,!=2.3.6,<2.4", "2.3.5"),), "not of the form"),
        ((_profile("~=2.3.5", "2.3.5"),), "not of the form"),
        ((_profile(">=2.4,<2.4", "2.4"),), "empty"),
        ((_profile(">=2.3,<2.4"),), "no measured version"),
    ],
)
def test_overlapping_or_inconsistent_profiles_are_detected_and_refused(profiles, problem):
    """bh-i9pfdm: two bands that overlap anywhere (not only at a measured version) are a
    failure here, and :func:`dolt_profile` refuses every lookup rather than return the first
    match."""
    problems = tc.profile_problems(profiles)
    assert any(problem in p for p in problems), problems
    with pytest.raises(tc.AssumptionBroken, match="profiles are inconsistent"):
        tc.dolt_profile("2.3.5", profiles)


def test_adjacent_bands_do_not_overlap():
    profiles = (_profile(">=2.3.5,<2.4", "2.3.5"), _profile(">=2.4,<2.5", "2.4.9"))
    assert tc.profile_problems(profiles) == []
    assert tc.dolt_profile("2.4.9", profiles) is profiles[1]


def test_the_contrary_profile_flips_every_behaviour():
    for profile in tc.DOLT_PROFILES:
        contrary = tc.contrary_profile(profile)
        fields = [f.name for f in dataclasses.fields(profile) if f.type in ("bool", bool)]
        assert fields and all(getattr(contrary, f) is not getattr(profile, f) for f in fields)


@pytest.mark.parametrize(("rows", "statement", "row"), [(0, 0, 0), (1, 1, 1), (3, 1, 3)])
def test_expected_marks_follow_the_profile(rows, statement, row):
    old, new = tc.DOLT_PROFILES
    assert tc.expected_marks(old, rows) == statement
    assert tc.expected_marks(new, rows) == row


def test_the_static_guard_shape_and_trigger_count_hold():
    """The engine-free half of the canary also runs in the fast gate."""
    assert tc.guard_shape_violations(wg.guard_ddl()) == []
    assert tc.composed_trigger_total() == tc.COMPOSED_TRIGGER_COUNT
