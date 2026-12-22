"""A decided remote red (trust ADR Amendment RR, "Terms added"): items 3-9, pure.

A gate's remote red is **decided** only when it passes every check a green would need except the
outcome, and when the gate can see the whole signed shard set and every failure in it is a test
result, not a host condition.  Items 1 (the run is the gate's own) and 2 (the trust report fails
only on the outcome) are the router's, which holds the route ledger and the trust seam; this
module checks items 3-9 from the verified document and the material read for each fetched shard
of the key, in order, and stops at the first that fails.  Every item can only send a red to
``local``: none can make a red decided.

* **3** the signed document is ``fail`` with no ``problems`` and a decided exit code;
* **4** the fetched shards are exactly 1..N, each planned for N, none unreconciled, and each
  shard's ``remote-verdict-v2`` bytes hash to the i-th signed digest and agree with the fetched
  verdict's outcome and exit code;
* **5** every shard is ``pass`` with exit 0 or ``fail`` with a decided exit code, one at least
  ``fail``;
* **6** a key whose signed ``junit.expected`` is false is a declared non-pytest key;
* **7** (JUnit keys) each shard's reports are the files its ``verdict-v2`` names, each matching
  its digest;
* **8** (JUnit keys) the merged report, and every failing shard's own reports, have a failed or
  errored test case;
* **9** (JUnit keys) no failing test case is pytest-xdist's crashed-worker report.

**A leg-split key is never decided** (:data:`LEG_SPLIT_KEYS`): its one verdict is folded from
its legs and drops their problems and exits, so the gate cannot see them.  The list is pinned by
a test to the workflow's ``LEG_KEYS``.

This module is not part of the validator digest: it is the client's reading of a red, never the
validator's.  Standard library and :mod:`.advisory_verdict` only; no I/O.
"""

from __future__ import annotations

import hashlib
import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field

from .advisory_verdict import (
    ADVISORY_MAX_JUNIT_BYTES,
    NON_PYTEST_KEYS,
    AdvisoryInputError,
    _refuse_junit_doctype,
)

__all__ = [
    "LEG_SPLIT_KEYS",
    "MAX_TEST_NAME",
    "MAX_TEST_NAMES",
    "UNDECIDED_EXITS",
    "RedReading",
    "ShardMaterial",
    "clean_test_name",
    "decide",
    "is_decided_exit",
    "failing_tests_line",
]

#: The keys the validator splits into parallel legs and folds back into one verdict
#: (``validate-dispatch.yml``'s ``LEG_KEYS``; pinned by ``tests/test_remote_red_decided.py``).  A
#: red of one is never decided until a leg condition is built (Amendment RR, "Terms added").
LEG_SPLIT_KEYS: frozenset[str] = frozenset({"rust"})

#: Exit codes in 1..127 whose cause the verdict cannot tell apart from the host: UNKNOWN (75),
#: the test watchdog's timeout (124), and the shell's cannot-execute and not-found (126, 127).
UNDECIDED_EXITS: frozenset[int] = frozenset({75, 124, 126, 127})

#: The gate line's bound on each failing test name, and on how many it prints (RR.2).
MAX_TEST_NAME = 200
MAX_TEST_NAMES = 10

#: pytest-xdist's report of a worker that died while running a test (``handle_crashitem``).
_CRASHED_WORKER = re.compile(r"worker '[^']*' crashed while running")
#: ANSI CSI / OSC escape sequences, then every other control character.
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def is_decided_exit(code: object) -> bool:
    """Whether ``code`` is a decided exit code: an integer 1..127 not in :data:`UNDECIDED_EXITS`
    (a pass, a signal death, ``None`` and any non-integer are not)."""
    return type(code) is int and 1 <= code <= 127 and code not in UNDECIDED_EXITS


def clean_test_name(name: str) -> str:
    """A failing test's name as the gate line prints it: ANSI escape sequences and control
    characters removed (candidate code wrote it), cut to :data:`MAX_TEST_NAME` characters."""
    text = _CONTROL.sub("", _ANSI.sub("", name))
    return text if len(text) <= MAX_TEST_NAME else f"{text[: MAX_TEST_NAME - 3]}..."


def failing_tests_line(names: Sequence[str]) -> str:
    """At most :data:`MAX_TEST_NAMES` cleaned names, with a count of the rest."""
    shown = [clean_test_name(name) for name in names[:MAX_TEST_NAMES]]
    rest = len(names) - len(shown)
    return ", ".join(shown) + (f" and {rest} more" if rest > 0 else "")


@dataclass(frozen=True)
class ShardMaterial:
    """What the client read for one fetched shard verdict of the key.

    ``verdict`` is the fetched (v1 wire) verdict and ``problems`` what ``fetch`` attached when the
    key did not reconcile; ``verdict_v2`` the bytes of the ``verdict-v2-<label>.json`` in the
    same downloaded ``verdict-<label>`` artifact (``None``: absent or unreadable); ``reports`` the
    bytes of each JUnit report found in the shard's ``junit-<label>`` artifact, by file name.
    """

    label: str
    index: int
    count: int
    verdict: Mapping
    problems: tuple[str, ...] = ()
    verdict_v2: bytes | None = None
    reports: Mapping[str, bytes] = field(default_factory=dict)


@dataclass(frozen=True)
class RedReading:
    """The answer for one red: ``decided``, or the first item that failed (``item``, ``why``).

    A decided red carries the signed ``exit_code`` (always a decided exit code), the labels of
    its failing shards and, where the reports name them, its failing tests (``classname::name``,
    raw: :func:`failing_tests_line` cleans them for printing)."""

    decided: bool
    item: str = ""
    why: str = ""
    exit_code: int | None = None
    failing_shards: tuple[str, ...] = ()
    failing_tests: tuple[str, ...] = ()

    @classmethod
    def no(cls, item: str, why: str) -> RedReading:
        return cls(False, item, why)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class _Case:
    name: str
    failed: bool
    crashed: bool


def _cases(data: bytes, name: str) -> list[_Case]:
    """Every test case of one JUnit report; raises :class:`AdvisoryInputError` on a report that
    is oversized, declares a DOCTYPE or entity, is not XML or is not JUnit."""
    if len(data) > ADVISORY_MAX_JUNIT_BYTES:
        raise AdvisoryInputError(f"JUnit report {name} exceeds the size limit")
    _refuse_junit_doctype(data, name)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise AdvisoryInputError(f"JUnit report {name} is not XML: {exc}") from None
    if root.tag not in ("testsuites", "testsuite"):
        raise AdvisoryInputError(f"JUnit report {name} is not a JUnit report")
    out: list[_Case] = []
    for case in root.iter("testcase"):
        failures = [child for child in case if child.tag in ("failure", "error")]
        text = " ".join(f"{child.get('message') or ''} {child.text or ''}" for child in failures)
        out.append(
            _Case(
                name=f"{case.get('classname') or ''}::{case.get('name') or ''}",
                failed=bool(failures),
                crashed=bool(failures) and _CRASHED_WORKER.search(text) is not None,
            )
        )
    return out


def decide(
    document: Mapping,
    key: str,
    shards: Sequence[ShardMaterial],
    *,
    non_pytest_keys: Collection[str] = NON_PYTEST_KEYS,
) -> RedReading:
    """Items 3-9 of a decided red for ``key``'s verified ``document`` (module docstring), in
    order; the first that fails is the answer.  ``shards`` is what was read for every fetched
    verdict of the key.  Never raises on malformed material: it is not decided."""
    try:
        return _decide(document, key, shards, non_pytest_keys)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        return RedReading.no("3", f"the signed material is malformed ({type(exc).__name__})")


def _decide(
    document: Mapping,
    key: str,
    shards: Sequence[ShardMaterial],
    non_pytest_keys: Collection[str],
) -> RedReading:
    # Item 3: a red with nothing missing.
    if document["outcome"] != "fail":
        return RedReading.no("3", f"the signed outcome is {document['outcome']!r}, not fail")
    if document["problems"]:
        return RedReading.no("3", f"the signed document has {len(document['problems'])} problem(s)")
    signed_exit = document["exit_code"]
    if not is_decided_exit(signed_exit):
        return RedReading.no("3", f"the signed exit code {signed_exit!r} is not a decided exit")
    count = document["shards"]["count"]
    digests = document["shards"]["verdict_sha256"]
    # Item 4: the fetched shard set is complete, and it is the signed one.
    by_index: dict[int, ShardMaterial] = {}
    for shard in shards:
        if shard.count != count:
            return RedReading.no("4", f"{shard.label} was planned for {shard.count} shards")
        if shard.index in by_index:
            return RedReading.no("4", f"shard {shard.index} was fetched twice")
        if shard.problems:
            return RedReading.no("4", f"{shard.label} is unreconciled: {shard.problems[0]}"[:300])
        by_index[shard.index] = shard
    absent = [index for index in range(1, count + 1) if index not in by_index]
    if absent:
        return RedReading.no("4", f"shard(s) {', '.join(map(str, absent))} were not fetched")
    if len(digests) != count:
        return RedReading.no("4", f"{len(digests)} signed shard digests, not {count}")
    v2: dict[int, Mapping] = {}
    for index in range(1, count + 1):
        shard = by_index[index]
        if shard.verdict_v2 is None:
            return RedReading.no("4", f"{shard.label}: its remote-verdict-v2 cannot be read")
        if _sha256(shard.verdict_v2) != digests[index - 1]:
            return RedReading.no("4", f"{shard.label}: its remote-verdict-v2 is not the signed one")
        parsed = json.loads(shard.verdict_v2)
        if not isinstance(parsed, Mapping):
            return RedReading.no("4", f"{shard.label}: its remote-verdict-v2 is not an object")
        if (parsed.get("outcome"), parsed.get("exit_code")) != (
            shard.verdict.get("outcome"),
            shard.verdict.get("exit_code"),
        ):
            return RedReading.no(
                "4", f"{shard.label}: the fetched verdict is not its signed remote-verdict-v2"
            )
        v2[index] = parsed
    # Item 5: every shard passed or failed, and nothing else.
    failing: list[int] = []
    for index in range(1, count + 1):
        shard = by_index[index]
        outcome, code = shard.verdict.get("outcome"), shard.verdict.get("exit_code")
        if outcome == "pass" and type(code) is int and code == 0:
            continue
        if outcome == "fail" and is_decided_exit(code):
            failing.append(index)
            continue
        return RedReading.no("5", f"{shard.label} is {outcome!r} with exit {code!r}")
    if not failing:
        return RedReading.no("5", "no shard failed")
    labels = tuple(by_index[index].label for index in failing)
    junit = document["junit"]
    # Item 6: a key without JUnit is a declared non-pytest key.
    if not junit["expected"]:
        if key not in non_pytest_keys:
            return RedReading.no(
                "6", f"{key} runs pytest but its signed verdict expects no JUnit report"
            )
        return RedReading(True, exit_code=signed_exit, failing_shards=labels)
    # Item 7: each shard's reports are its signed ones.
    cases: dict[int, list[_Case]] = {}
    for index in range(1, count + 1):
        shard, signed = by_index[index], v2[index]
        named = signed.get("junit") or []
        sums = signed.get("junit_sha256") or {}
        found: list[_Case] = []
        for name in named:
            data = shard.reports.get(name)
            if data is None:
                return RedReading.no("7", f"{shard.label}: JUnit report {name} is missing")
            if _sha256(data) != sums.get(name):
                return RedReading.no(
                    "7", f"{shard.label}: JUnit report {name} does not match its digest"
                )
            try:
                found.extend(_cases(data, name))
            except AdvisoryInputError as exc:
                return RedReading.no("7", f"{shard.label}: {exc}"[:300])
        cases[index] = found
    # Item 8: every failing shard names a failing test case.
    if junit["failed"] + junit["errors"] < 1:
        return RedReading.no("8", "the signed merged report has no failed or errored test case")
    for index in failing:
        if not any(case.failed for case in cases[index]):
            return RedReading.no(
                "8", f"{by_index[index].label} failed with no failed or errored test case"
            )
    # Item 9: no failing test case is a crashed worker.
    for index in range(1, count + 1):
        crashed = next((case for case in cases[index] if case.crashed), None)
        if crashed is not None:
            return RedReading.no(
                "9",
                f"{by_index[index].label}: {clean_test_name(crashed.name)} is a crashed xdist "
                "worker",
            )
    tests = tuple(case.name for index in failing for case in cases[index] if case.failed)
    return RedReading(True, exit_code=signed_exit, failing_shards=labels, failing_tests=tests)
