"""The advisory verdict JSON's parser and the JUnit summary it is checked against (bh-euyxw3).

Moved here from ``beadhive.validation_records`` by bh-ggzzgt.3, and extended in place while
verdict schema 1 is still unreleased (``junit``/``counts`` cross-checks, ``sha`` required, the
optional ``run_attempt``), so that the remote-validation runner
(``beadhive.bootstrap.remote_validation``) and the advisory store share ONE parser without the
runner importing the store: ``validation_records`` re-exports every public
name (``AdvisoryInputError``, ``parse_advisory_verdict``, ``summarize_junit``,
``ADVISORY_MAX_JUNIT_BYTES``) and keeps the record model, its fail-closed outcome and the store.
The verdict's field set, patterns and bounds are :mod:`.remote_validation`'s; the published JSON
Schema is rendered from them.  Standard library only.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from . import remote_validation as contract

__all__ = [
    "ADVISORY_MAX_JUNIT_BYTES",
    "AdvisoryInputError",
    "NON_PYTEST_KEYS",
    "counts_problem",
    "cross_check_junit",
    "parse_advisory_verdict",
    "summarize_junit",
]

_REPORTED = frozenset(contract.VERDICT_OUTCOMES)
#: A JUnit report larger than this is refused rather than parsed.
ADVISORY_MAX_JUNIT_BYTES = 64 * 1024 * 1024
_JUNIT_ROOTS = frozenset({"testsuites", "testsuite"})


#: The attest keys the validator's own catalog declares as running no pytest (``just attest-<key>``
#: is lint, a cargo gate or a demo script): only these may report ``junit_expected: false`` and
#: carry no JUnit counts.  A declaration here, never a verdict's claim: a pytest key whose verdict
#: says ``junit_expected: false`` still has no counts and is refused.  This module is in the
#: validator digest, so the set changes only with a new allow-listed digest.
NON_PYTEST_KEYS = frozenset({"docs", "rust", "demos", "unit", "architecture-contracts"})


class AdvisoryInputError(ValueError):
    """A verdict JSON or JUnit report that cannot become an advisory record."""


def parse_advisory_verdict(value: object) -> dict:
    """Validate one schema-1 verdict JSON object; return its normalized fields.

    Raises :class:`AdvisoryInputError` naming the first problem.  A ``pass`` outcome with a
    nonzero or missing exit code is contradictory and refused, as is a missing exit code on
    anything but ``error``.
    """
    if not isinstance(value, dict):
        raise AdvisoryInputError("advisory verdict must be a JSON object")
    unknown = sorted(
        set(value) - contract.VERDICT_REQUIRED_FIELDS - contract.VERDICT_OPTIONAL_FIELDS
    )
    if unknown:
        raise AdvisoryInputError(f"advisory verdict has unknown field(s): {', '.join(unknown)}")
    missing = sorted(contract.VERDICT_REQUIRED_FIELDS - set(value))
    if missing:
        raise AdvisoryInputError(f"advisory verdict is missing field(s): {', '.join(missing)}")
    schema = value["schema"]
    if type(schema) is not int or schema != contract.VERDICT_SCHEMA_VERSION:
        raise AdvisoryInputError(
            f"advisory verdict schema must be {contract.VERDICT_SCHEMA_VERSION}, got {schema!r}"
        )
    if not contract.is_object_id(value["tree"]):
        raise AdvisoryInputError("advisory verdict tree must be a 40/64-hex git object id")
    if not contract.is_object_id(value["sha"]):
        raise AdvisoryInputError("advisory verdict sha must be a 40/64-hex commit id")
    if not contract.is_name(value["key"]):
        raise AdvisoryInputError(f"advisory verdict key is not a valid key name: {value['key']!r}")
    if not contract.is_name(value["backend"]):
        raise AdvisoryInputError("advisory verdict backend must be a non-empty name")
    if not contract.is_https_url(value["run_url"]):
        raise AdvisoryInputError("advisory verdict run_url must be an https URL")
    job_url = value.get("job_url")
    if job_url is not None and not contract.is_https_url(job_url):
        raise AdvisoryInputError("advisory verdict job_url must be an https URL or null")
    run_attempt = value.get("run_attempt")
    if "run_attempt" in value and (type(run_attempt) is not int or run_attempt < 1):
        raise AdvisoryInputError(
            "advisory verdict run_attempt, when given, must be an integer >= 1"
        )
    wall = value["wall_seconds"]
    if isinstance(wall, bool) or not isinstance(wall, int | float) or not 0 <= wall < float("inf"):
        raise AdvisoryInputError("advisory verdict wall_seconds must be a number >= 0")
    outcome = value["outcome"]
    if outcome not in _REPORTED:
        raise AdvisoryInputError(f"advisory verdict outcome must be pass|fail|error: {outcome!r}")
    exit_code = value["exit_code"]
    if exit_code is not None and type(exit_code) is not int:
        raise AdvisoryInputError("advisory verdict exit_code must be an integer or null")
    if exit_code is None and outcome != "error":
        raise AdvisoryInputError("advisory verdict exit_code may be null only for outcome error")
    if outcome == "pass" and exit_code != 0:
        raise AdvisoryInputError("advisory verdict outcome pass contradicts a nonzero exit_code")
    shard = value.get("shard", {"index": 1, "count": 1})
    if (
        not isinstance(shard, dict)
        or set(shard) != {"index", "count"}
        or type(shard["index"]) is not int
        or type(shard["count"]) is not int
        or not 1 <= shard["index"] <= shard["count"] <= contract.MAX_SHARDS
    ):
        raise AdvisoryInputError(
            "advisory verdict shard must be {index, count}, 1 <= index <= count <= "
            f"{contract.MAX_SHARDS}"
        )
    junit_expected = value.get("junit_expected", True)
    if type(junit_expected) is not bool:
        raise AdvisoryInputError("advisory verdict junit_expected must be a boolean")
    junit_names = _verdict_junit_names(value, junit_expected)
    counts = _verdict_counts(value, junit_expected)
    bead = value.get("bead")
    if bead is not None and not contract.is_name(bead):
        raise AdvisoryInputError("advisory verdict bead must be a bead id or null")
    return {
        "tree": value["tree"],
        "key": value["key"],
        "shard": {"index": shard["index"], "count": shard["count"]},
        "backend": value["backend"],
        "run_url": value["run_url"],
        "run_attempt": run_attempt,
        "job_url": job_url,
        "wall_seconds": float(wall),
        "reported_outcome": outcome,
        "exit_code": exit_code,
        "junit_expected": junit_expected,
        "bead": bead,
        "sha": value["sha"],
        "junit_files": junit_names,
        "counts": counts,
    }


def _verdict_junit_names(value: dict, junit_expected: bool) -> list[str] | None:
    if "junit" not in value:
        return None
    if not junit_expected:
        raise AdvisoryInputError(
            "advisory verdict junit is not allowed when junit_expected is false"
        )
    names = value["junit"]
    if (
        not isinstance(names, list)
        or len(names) > contract.MAX_JUNIT_FILES
        or not all(contract.is_junit_file(name) for name in names)
        or len(set(names)) != len(names)
    ):
        raise AdvisoryInputError(
            "advisory verdict junit must be a list of distinct JUnit .xml file names "
            f"(at most {contract.MAX_JUNIT_FILES})"
        )
    return list(names)


def _verdict_counts(value: dict, junit_expected: bool) -> dict | None:
    if "counts" not in value:
        return None
    if not junit_expected:
        raise AdvisoryInputError(
            "advisory verdict counts are not allowed when junit_expected is false"
        )
    counts = value["counts"]
    fields = contract.VERDICT_COUNT_FIELDS
    if (
        not isinstance(counts, dict)
        or set(counts) != set(fields)
        or any(type(counts[field]) is not int or counts[field] < 0 for field in fields)
    ):
        raise AdvisoryInputError(
            f"advisory verdict counts must be {{{', '.join(fields)}}}, each an integer >= 0"
        )
    return {field: counts[field] for field in fields}


def counts_problem(parsed: dict, key: str) -> str | None:
    """Why a parsed verdict's missing or empty JUnit counts cannot count; ``None`` if they can.

    ``key`` is the key being judged (the request's, never the verdict body's claim).  A pytest
    key needs counts and at least one test.  A key in :data:`NON_PYTEST_KEYS` that
    reports ``junit_expected: false`` has none and is judged by its outcome and exit code alone
    (the caller still requires ``pass``); every other shape is held to the pytest rule.
    """
    counts = parsed["counts"]
    if counts is None:
        if key == parsed["key"] and key in NON_PYTEST_KEYS and parsed["junit_expected"] is False:
            return None
        return "has no JUnit counts"
    if sum(counts[field] for field in contract.VERDICT_COUNT_FIELDS) == 0:
        return "ran no tests (vacuous)"
    return None


def cross_check_junit(parsed: dict, paths: list[Path], junit: dict) -> None:
    """Refuse a verdict whose ``junit`` names or ``counts`` disagree with the supplied reports."""
    names = parsed["junit_files"]
    if names is not None:
        supplied = {path.name for path in paths}
        absent = [name for name in names if name not in supplied]
        if absent:
            raise AdvisoryInputError(
                f"advisory verdict names JUnit report(s) not supplied: {', '.join(absent)}"
            )
    counts = parsed["counts"]
    if counts is not None:
        differing = [
            f"{field} {counts[field]} != {junit[field]}"
            for field in contract.VERDICT_COUNT_FIELDS
            if counts[field] != junit[field]
        ]
        if differing:
            raise AdvisoryInputError(
                "advisory verdict counts disagree with the JUnit report(s): " + ", ".join(differing)
            )


def summarize_junit(paths: Iterable[str | Path]) -> dict:
    """Fold JUnit XML reports into ``{reports, tests, passed, failed, errors, skipped}``.

    Each ``<testcase>`` counts once, by its most severe child: ``error`` > ``failure`` >
    ``skipped`` > none (passed) -- pytest writes ``<skipped>`` then ``<error>`` when a skipped
    test's teardown fails, so child order must not decide.  A missing, oversized, unparsable,
    or non-JUnit report, or one declaring a DOCTYPE/entity in any encoding, raises
    :class:`AdvisoryInputError` -- never a partial count.
    """
    import xml.etree.ElementTree as ET

    counts = {"reports": 0, "tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    severity = ("errors", "failed", "skipped")  # most severe first
    outcome_field = {"error": "errors", "failure": "failed", "skipped": "skipped"}
    for raw in paths:
        path = Path(raw)
        try:
            if path.stat().st_size > ADVISORY_MAX_JUNIT_BYTES:
                raise AdvisoryInputError(f"JUnit report {path.name} exceeds the size limit")
            data = path.read_bytes()
        except OSError as exc:
            raise AdvisoryInputError(f"cannot read JUnit report {path.name}: {exc}") from None
        _refuse_junit_doctype(data, path.name)
        try:
            root = ET.fromstring(data)
        except ET.ParseError as exc:
            raise AdvisoryInputError(f"JUnit report {path.name} is not XML: {exc}") from None
        if root.tag not in _JUNIT_ROOTS:
            raise AdvisoryInputError(
                f"JUnit report {path.name} root is <{root.tag}>, not <testsuites>/<testsuite>"
            )
        counts["reports"] += 1
        for case in root.iter("testcase"):
            counts["tests"] += 1
            seen = {outcome_field[child.tag] for child in case if child.tag in outcome_field}
            counts[next((field for field in severity if field in seen), "passed")] += 1
    return counts


def _refuse_junit_doctype(data: bytes, name: str) -> None:
    """Refuse a report declaring a DOCTYPE or entity, decided by expat itself.

    A raw byte search misses a UTF-16 (or otherwise re-encoded) declaration, so the check runs
    the same expat parser ``ElementTree`` uses, with its encoding detection, and aborts at the
    declaration -- before any entity is defined or expanded (defusedxml-style).
    """
    from xml.parsers import expat

    def refuse(*_args: object) -> None:
        raise AdvisoryInputError(f"JUnit report {name} declares a DOCTYPE or entity")

    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.UnparsedEntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, ValueError, LookupError) as exc:
        # ValueError: a multi-byte declared encoding expat cannot decode (UTF-7);
        # LookupError: an encoding name Python does not know.
        raise AdvisoryInputError(f"JUnit report {name} is not XML: {exc}") from None
