"""A decided remote red, items 3-9, and the ``on_remote_red`` config (trust ADR Amendment RR).

Pure fixtures: a verified document and the material read for each fetched shard, built here as
the attestation writer and the shard job would write them.  Every digest is computed from the
planted bytes; nothing reads a real run.

| Case | Outcome | Tests |
|---|---|---|
| One failing shard (exit 1) beside passing shards (exit 0), every item holding | decided |
  ``test_the_bh_ecvn5w_shape_is_decided``, ``test_a_single_shard_red_is_decided``,
  ``test_a_declared_non_pytest_key_is_decided_on_its_exit_codes`` |
| Every row of RR.3 | not decided, the first failing item named | ``test_rr3_row_is_not_decided`` |
| A leg-split key | pinned to the workflow's ``LEG_KEYS`` | ``test_the_leg_split_keys_*`` |
| Setting absent, ``local``, ``fail``, ``reproduce``, per-key override | defaults and refusals |
  ``test_the_setting_*`` |
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application.trust_policy import inert_remote_red_notes
from beadhive.modules.work.domain import remote_red as rr
from beadhive.modules.work.domain.advisory_verdict import NON_PYTEST_KEYS

WORKFLOW = ".github/workflows/validate-dispatch.yml"
CRASH = "worker 'gw3' crashed while running 'tests/test_x.py::test_y'"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _junit(cases: list[tuple[str, str | None, str]]) -> bytes:
    """A JUnit report of ``(name, failure kind or None, failure text)`` cases."""
    body = "".join(
        f'<testcase classname="tests.test_k" name="{name}">'
        + (f'<{kind} message="{text}"/>' if kind else "")
        + "</testcase>"
        for name, kind, text in cases
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<testsuites><testsuite name="pytest" tests="{len(cases)}">{body}</testsuite>'
        "</testsuites>\n"
    ).encode()


@dataclass
class Shard:
    """One planted shard: its fetched outcome and exit code, its JUnit cases, and the knobs that
    break one item each."""

    index: int
    count: int
    outcome: str = "pass"
    exit_code: int | None = 0
    cases: list = field(default_factory=lambda: [("test_ok", None, "")])
    key: str = "stateful"
    junit_expected: bool = True
    problems: tuple[str, ...] = ()
    v2_outcome: str | None = None  # the signed verdict-v2 says another outcome
    v2_missing: bool = False
    report_missing: bool = False
    report_tampered: bool = False

    @property
    def label(self) -> str:
        return f"{self.key}-{self.index}-of-{self.count}" if self.count > 1 else self.key

    def report(self) -> bytes:
        return _junit(self.cases)

    def v2(self) -> bytes:
        name = f"pytest-{self.index}.xml"
        junit = [name] if self.junit_expected else []
        body = {
            "outcome": self.v2_outcome or self.outcome,
            "exit_code": self.exit_code,
            "junit": junit,
            "junit_sha256": {name: _sha(self.report())} if self.junit_expected else {},
            "junit_expected": self.junit_expected,
        }
        return (json.dumps(body, sort_keys=True, indent=2) + "\n").encode()

    def material(self) -> rr.ShardMaterial:
        name = f"pytest-{self.index}.xml"
        reports = {}
        if self.junit_expected and not self.report_missing:
            reports[name] = self.report() + (b"<!-- x -->" if self.report_tampered else b"")
        return rr.ShardMaterial(
            label=self.label,
            index=self.index,
            count=self.count,
            verdict={"outcome": self.outcome, "exit_code": self.exit_code},
            problems=self.problems,
            verdict_v2=None if self.v2_missing else self.v2(),
            reports=reports,
        )


def document(shards: list[Shard], **override) -> dict:
    """The verified attestation the writer would sign for ``shards``."""
    failing = [s for s in shards if s.outcome == "fail"]
    cases = [c for s in shards for c in s.cases]
    doc = {
        "outcome": "fail" if failing else "pass",
        "exit_code": failing[0].exit_code if failing else 0,
        "problems": [],
        "shards": {"count": shards[0].count, "verdict_sha256": [_sha(s.v2()) for s in shards]},
        "junit": {
            "expected": shards[0].junit_expected,
            "tests": len(cases) if shards[0].junit_expected else 0,
            "failed": sum(1 for c in cases if c[1] == "failure") if shards[0].junit_expected else 0,
            "errors": sum(1 for c in cases if c[1] == "error") if shards[0].junit_expected else 0,
        },
    }
    for name, value in override.items():
        if name in ("tests", "failed", "errors", "expected"):
            doc["junit"][name] = value
        elif name == "verdict_sha256":
            doc["shards"]["verdict_sha256"] = value
        else:
            doc[name] = value
    return doc


def ecvn5w(**shard4) -> list[Shard]:
    """The bh-ecvn5w shape: six shards, shard 4 failing on one errored teardown."""
    shards = [Shard(i, 6) for i in range(1, 7)]
    failing = {
        "outcome": "fail",
        "exit_code": 1,
        "cases": [("test_recover_apply_ends_the_lane", "error", "data-read guard: unmarked read")],
    }
    shards[3] = Shard(4, 6, **{**failing, **shard4})
    return shards


def decide(shards, doc=None, key="stateful", fetched=None):
    materials = [s.material() for s in (fetched if fetched is not None else shards)]
    return rr.decide(doc if doc is not None else document(shards), key, materials)


# ---- decided, the positive cases --------------------------------------------------------------


def test_the_bh_ecvn5w_shape_is_decided():
    reading = decide(ecvn5w())
    assert reading.decided and reading.exit_code == 1
    assert reading.failing_shards == ("stateful-4-of-6",)
    assert reading.failing_tests == ("tests.test_k::test_recover_apply_ends_the_lane",)


def test_a_single_shard_red_is_decided():
    shard = Shard(1, 1, outcome="fail", exit_code=1, cases=[("test_a", "failure", "assert")])
    reading = decide([shard])
    assert reading.decided and reading.failing_shards == ("stateful",)


def test_a_declared_non_pytest_key_is_decided_on_its_exit_codes():
    assert "docs" in NON_PYTEST_KEYS
    shard = Shard(1, 1, outcome="fail", exit_code=1, cases=[], key="docs", junit_expected=False)
    reading = decide([shard], key="docs")
    assert reading.decided and reading.exit_code == 1 and reading.failing_tests == ()


# ---- not decided: every row of RR.3 ------------------------------------------------------------


def _exit(code):
    """A red whose failing shard, and so its signed exit code, is ``code``."""
    shards = ecvn5w()
    shards[3].exit_code = code
    return shards, None


def _second_exit(code):
    """A red whose lowest failing shard exits a decided 1 (the signed exit code) beside a later
    failing shard that exits ``code``: the writer signs only the first one's."""
    shards = ecvn5w()
    shards[4] = Shard(5, 6, outcome="fail", exit_code=code, cases=[("test_z", "failure", "x")])
    return shards, None


def _signed_exit(code):
    """A red whose signed exit code alone is ``code`` (the shard's is a decided 1)."""
    shards = ecvn5w()
    return shards, document(shards, exit_code=code)


def _beside(**other):
    shards = ecvn5w()
    shards[0] = Shard(1, 6, **other)
    return shards, None


def _non_pytest_beside_error():
    shards = [
        Shard(1, 2, outcome="fail", exit_code=1, cases=[], key="docs", junit_expected=False),
        Shard(2, 2, outcome="error", exit_code=None, cases=[], key="docs", junit_expected=False),
    ]
    return shards, None


def _pytest_claims_no_junit(count):
    shards = [
        Shard(i, count, outcome="fail" if i == 1 else "pass", exit_code=1 if i == 1 else 0)
        for i in range(1, count + 1)
    ]
    for shard in shards:
        shard.junit_expected = False
        shard.cases = []
    return shards, None


def _no_case_of_its_own():
    shards = ecvn5w()
    shards[2] = Shard(3, 6, outcome="fail", exit_code=1, cases=[("test_ok", None, "")])
    return shards, None


ROWS = {
    # item 3
    "outcome error": (lambda: (ecvn5w(), document(ecvn5w(), outcome="error")), "3"),
    "outcome vacuous": (lambda: (ecvn5w(), document(ecvn5w(), outcome="vacuous")), "3"),
    "problems non-empty": (
        lambda: (ecvn5w(), document(ecvn5w(), problems=["stateful-2-of-6: missing"])),
        "3",
    ),
    # the decided exit code, as a failing shard's and as the signed one
    **{f"shard exit {code}": (lambda code=code: _exit(code), "3") for code in (75, -9, 137)},
    **{f"shard exit {code}": (lambda code=code: _exit(code), "3") for code in (124, 126, 127)},
    **{
        f"a later failing shard's exit {code}": (lambda code=code: _second_exit(code), "5")
        for code in (75, -9, 137, 124, 126, 127)
    },
    **{f"signed exit {code}": (lambda code=code: _signed_exit(code), "3") for code in (75, -9)},
    **{
        f"signed exit {code}": (lambda code=code: _signed_exit(code), "3")
        for code in (137, 124, 126, 127, 0, None)
    },
    # item 4
    "a shard not fetched (or refused)": (
        lambda: (ecvn5w(), document(ecvn5w())),
        "4",
    ),
    "a shard marked unreconciled": (lambda: _beside(problems=("counts do not sum",)), "4"),
    "a verdict-v2 that is not the signed digest": (
        lambda: (ecvn5w(), document(ecvn5w(), verdict_sha256=["0" * 64] * 6)),
        "4",
    ),
    "a verdict-v2 that does not match the fetched verdict": (
        lambda: _beside(v2_outcome="fail"),
        "4",
    ),
    "a verdict-v2 that cannot be read": (lambda: _beside(v2_missing=True), "4"),
    # item 5
    "beside an error shard (pytest key)": (
        lambda: _beside(outcome="error", exit_code=None),
        "5",
    ),
    "beside an error shard (non-pytest key)": (_non_pytest_beside_error, "5"),
    "beside a vacuous shard": (lambda: _beside(outcome="vacuous", exit_code=0), "5"),
    "a pass with a non-zero exit": (lambda: _beside(outcome="pass", exit_code=1), "5"),
    # item 6
    "a pytest key of one shard claiming no JUnit": (lambda: _pytest_claims_no_junit(1), "6"),
    "a pytest key of several shards claiming no JUnit": (lambda: _pytest_claims_no_junit(3), "6"),
    # item 7
    "a shard report that does not hash to its digest": (
        lambda: _beside(report_tampered=True),
        "7",
    ),
    "a shard report named but missing": (lambda: _beside(report_missing=True), "7"),
    # item 8
    "the merged report has no failing case": (
        lambda: (ecvn5w(), document(ecvn5w(), failed=0, errors=0)),
        "8",
    ),
    "a failing shard with no failing case of its own": (_no_case_of_its_own, "8"),
    # item 9
    "an xdist crashed worker": (
        lambda: (
            ecvn5w(cases=[("test_y", "failure", CRASH)]),
            None,
        ),
        "9",
    ),
}


@pytest.mark.parametrize("row", sorted(ROWS))
def test_rr3_row_is_not_decided(row):
    build, item = ROWS[row]
    shards, doc = build()
    fetched = shards
    if row == "a shard not fetched (or refused)":
        fetched = [s for s in shards if s.index != 2]
    key = shards[0].key
    reading = rr.decide(doc or document(shards), key, [s.material() for s in fetched])
    assert not reading.decided, row
    assert reading.item == item, (row, reading)
    assert reading.why


def test_a_shard_fetched_twice_or_for_another_count_is_not_decided():
    shards = ecvn5w()
    twice = rr.decide(document(shards), "stateful", [s.material() for s in [*shards, shards[0]]])
    assert (twice.decided, twice.item) == (False, "4")
    other = [*shards[:5], Shard(6, 7)]
    assert rr.decide(document(shards), "stateful", [s.material() for s in other]).item == "4"


def test_malformed_signed_material_is_not_decided_and_never_raises():
    reading = rr.decide({"outcome": "fail"}, "stateful", [])
    assert not reading.decided and reading.item == "3"


# ---- the decided exit code ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "decided"),
    [(1, True), (2, True), (101, True), (123, True), (125, True)]
    + [(c, False) for c in (0, 75, 124, 126, 127, 128, 137, 255, -9, -1, None, True, "1")],
)
def test_the_decided_exit_codes(code, decided):
    assert rr.is_decided_exit(code) is decided


# ---- the gate line's test names ----------------------------------------------------------------


def test_a_test_name_with_ansi_escapes_or_over_200_characters_is_cleaned():
    assert rr.clean_test_name("t::\x1b[31mred\x1b[0m\x07\nname") == "t::redname"
    assert rr.clean_test_name("\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\") == "link"
    long = rr.clean_test_name("t::" + "x" * 500)
    assert len(long) == rr.MAX_TEST_NAME and long.endswith("...")
    names = [f"t::n{i}" for i in range(14)]
    line = rr.failing_tests_line(names)
    assert line.count("t::n") == rr.MAX_TEST_NAMES and line.endswith("and 4 more")
    assert rr.failing_tests_line(["a", "b"]) == "a, b"


# ---- the leg-split keys, pinned to the workflow ------------------------------------------------


@pytest.mark.reads_repo(paths=[WORKFLOW])
def test_the_leg_split_keys_are_the_workflows_leg_keys():
    from beadhive.bootstrap.remote_attestation_writer import parse_leg_keys

    root = Path(__file__).resolve().parents[1]
    env = yaml.safe_load((root / WORKFLOW).read_text(encoding="utf-8"))["env"]
    # Fails when the workflow names a key the client's list does not (or the reverse).
    assert set(parse_leg_keys(env["LEG_KEYS"])) == rr.LEG_SPLIT_KEYS


# ---- the setting (RR.1, RR.7) ------------------------------------------------------------------

BASE = {"type": "gh-actions"}


def test_the_setting_absent_is_local_with_no_override():
    rule = ValidationTrustConfig.model_validate(BASE)
    assert rule.on_remote_red == "local" and rule.on_remote_red_keys == {}
    assert rule.remote_red_policy("stateful") == "local"


def test_the_setting_per_key_override_applies_to_that_key_only():
    rule = ValidationTrustConfig.model_validate(
        {**BASE, "on_remote_red": "local", "on_remote_red_keys": {"stateful": "fail"}}
    )
    assert rule.remote_red_policy("stateful") == "fail"
    assert rule.remote_red_policy("unit") == "local"
    flipped = ValidationTrustConfig.model_validate(
        {**BASE, "on_remote_red": "fail", "on_remote_red_keys": {"unit": "local"}}
    )
    assert (flipped.remote_red_policy("unit"), flipped.remote_red_policy("docs")) == (
        "local",
        "fail",
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"on_remote_red": "reproduce"},  # reserved until it is built (RR.6)
        {"on_remote_red": "block"},
        {"on_remote_red_keys": {"stateful": "reproduce"}},
        {"on_remote_red_keys": {"Not A Key!": "fail"}},
    ],
)
def test_the_setting_refuses_a_value_outside_the_enum_and_a_bad_key_name(bad):
    with pytest.raises(ValidationError):
        ValidationTrustConfig.model_validate({**BASE, **bad})


def _rule(**kw) -> ValidationTrustConfig:
    return ValidationTrustConfig.model_validate({**BASE, **kw})


def test_the_setting_inert_notes():
    accepting = {"mode": "accept", "accept_at": ["submit"], "accept_keys": ["stateful", "rust"]}
    notes = inert_remote_red_notes(
        {
            "off": _rule(on_remote_red="fail"),
            "release-only": _rule(
                mode="accept",
                accept_at=["submit", "release-exact"],
                accept_keys=["stateful"],
                on_remote_red_keys={"stateful": "fail", "docs": "fail"},
            ),
            "legs": _rule(**accepting, on_remote_red="fail"),
            "quiet": _rule(**accepting),
        }
    )
    text = "\n".join(notes)
    assert "work.validation_trust.off sets on_remote_red fail but accepts at no gate" in text
    assert "release-only.on_remote_red_keys names ['docs'], not in accept_keys" in text
    assert "legs: on_remote_red fail for the leg-split key(s) ['rust'] is inert" in text
    assert "quiet" not in text
    assert inert_remote_red_notes({"quiet": _rule(**accepting)}) == []
