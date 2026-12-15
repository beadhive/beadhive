"""The shadow agreement report: remote shadow results against executed local verdicts.

Trust ADR section 8 ("`shadow`: the report shows agreements and disagreements per key") and
routing ADR item 7.  Read-only and offline: it reads what the trust seam and the ingest pass
already wrote under a hive's ``<git-private>/validation`` and asks a local reader (injected) for
the local verdict of each (tree, ``cmd_hash``).  Nothing here writes, dispatches or decides a
gate.

**What is read**

* ``trust-reports/<tree>/<cmd_hash>/<entry>-<run>.json``: the seam's result of every check for
  one returned run of a ``shadow`` or ``accept`` entry (``attested_store``).  A run the seam
  ACCEPTED is an attested record, not a report, and is not a pair: nothing ran locally for it.
* ``advisory/<tree>/<key>.shard-<i>-of-<n>.json``: the shard records the ingest pass stores,
  each carrying ``backend_name``.  They are the only place a remote RED is recorded when the
  run was unsigned or unverified, so they decide ``red`` below.

**The definitions** (every count in the report follows from these, and nothing else)

* A report is **clean** when every check outside :data:`POLICY_CHECKS` holds and every expected
  return-time check is present.  Clean is "passed every check but the mode" (trust ADR 1b.6, S3):
  the three policy checks (``mode``, ``accept-at``, ``accept-keys``) only say whether the
  OPERATOR has opted this key in, which a key cannot have before its agreement is shown, so
  they are not held against the verdict.  A clean report is a **verified green**: ``green``
  holds, so the signed outcome is ``pass``, exit 0, with no problems.
* The remote result of a report is ``green`` (clean), ``red`` (not clean, and a shard record
  of the same tree, key and entry name has outcome ``fail``) or ``unverified`` (anything else:
  an unsigned run, a failed pin, an unfenced run, an ``error`` or ``vacuous`` outcome).  An
  ``unverified`` result never counts for or against anything.
* The local result of (tree, ``cmd_hash``) is the newest EXECUTED completed run: ``green`` when
  it is a qualifying green, ``red`` when its verdict is red and its reason is not an
  infrastructure one, else none.  A carried verdict is not a run and is never read; an imported
  legacy run is skipped; a run whose verdict is ``none`` is no result.
* A pair is one report newest-per (entry, tree, ``cmd_hash``, key).  Its status is:

  ==========================  ============================================================
  ``agree``                   remote green and local green, or remote red and local red
  ``contradicted_green``      remote GREEN and local RED: the remote said yes where the
                              executed local run said no.  The case that stops moving a key to
                              ``accept``; a flaky local test counts, the flake is the bug
  ``disagree``                remote RED and local green (the remote was stricter); this is
                              not a contradicted green
  ``unverified``              the remote result is unverified: no verdict either way
  ``pending``                 the remote result is green or red and no executed local verdict
                              exists yet for (tree, ``cmd_hash``) -- a carried or reused
                              verdict, a running run and a ``none`` run all leave it pending
  ==========================  ============================================================

Files that do not parse, or whose own fields disagree with their path, are skipped and counted
(``skipped``), never guessed at.  No value from a report is echoed beyond names, hashes and
the first failed check's name.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from ..domain.remote_validation import is_name, is_object_id
from .attested_store import TRUST_REPORT_KIND, TRUST_REPORTS_DIR
from .trust_policy import expected_checks

__all__ = [
    "POLICY_CHECKS",
    "STATUSES",
    "KeyTally",
    "LocalVerdict",
    "ShadowPair",
    "ShadowReport",
    "build_report",
    "classify",
    "read_remote_reds",
    "read_trust_reports",
]

#: The checks that only say whether the operator opted a key in (module docstring).
POLICY_CHECKS: frozenset[str] = frozenset({"mode", "accept-at", "accept-keys"})

#: The five pair statuses, in the order a report prints them.
STATUSES: tuple[str, ...] = ("agree", "disagree", "contradicted_green", "unverified", "pending")

#: ``local_verdict(tree, cmd_hash)``: ``"green"``, ``"red"`` or ``None`` (no executed verdict).
LocalVerdict = Callable[[str, str], str | None]

_ADVISORY_DIR = "advisory"


def _required(boundary: str) -> tuple[str, ...]:
    """The return-time checks a clean report at ``boundary`` carries (the ``finish-exact``
    checks only at ``finish-exact``, trust ADR Amendment S1B), the policy checks aside."""
    return tuple(name for name in expected_checks(boundary) if name not in POLICY_CHECKS)


@dataclass(frozen=True)
class ShadowPair:
    """One shadow report paired with the local verdict of its (tree, ``cmd_hash``)."""

    entry: str
    key: str
    tree: str
    cmd_hash: str
    mode: str
    boundary: str
    remote: str
    local: str | None
    status: str
    first_failed: str | None
    recorded_at: str

    def to_json(self) -> dict:
        return {
            "entry": self.entry,
            "key": self.key,
            "tree": self.tree,
            "cmd_hash": self.cmd_hash,
            "mode": self.mode,
            "boundary": self.boundary,
            "remote": self.remote,
            "local": self.local,
            "status": self.status,
            "first_failed_check": self.first_failed,
            "recorded_at": self.recorded_at,
        }


@dataclass(frozen=True)
class KeyTally:
    """The status counts of one (entry, key)."""

    entry: str
    key: str
    counts: dict[str, int]
    #: For the ``unverified`` pairs: how many first failed which check (``{"fence": 3}``).
    unverified_by: dict[str, int] = field(default_factory=dict)

    @property
    def agree(self) -> int:
        return self.counts.get("agree", 0)

    @property
    def contradicted_green(self) -> int:
        return self.counts.get("contradicted_green", 0)

    def to_json(self) -> dict:
        return {
            "entry": self.entry,
            "key": self.key,
            **{s: self.counts.get(s, 0) for s in STATUSES},
            "unverified_by": dict(sorted(self.unverified_by.items())),
        }


@dataclass(frozen=True)
class ShadowReport:
    """Every pair of one hive, the per-key tallies and the files it could not read."""

    pairs: tuple[ShadowPair, ...] = ()
    skipped: int = 0
    keys: tuple[KeyTally, ...] = field(default=())

    @property
    def contradicted(self) -> tuple[ShadowPair, ...]:
        return tuple(pair for pair in self.pairs if pair.status == "contradicted_green")

    def to_json(self) -> dict:
        return {
            "keys": [tally.to_json() for tally in self.keys],
            "contradicted_green": [pair.to_json() for pair in self.contradicted],
            "pairs": len(self.pairs),
            "skipped": self.skipped,
        }


# ---- reading --------------------------------------------------------------------------------


def _load(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def read_trust_reports(validation_root: Path) -> tuple[list[dict], int]:
    """Every readable trust report under ``validation_root`` and the count of unreadable files.

    A report is kept only when its kind and schema are the store's and its ``tree`` and
    ``cmd_hash`` equal the folders it sits in, so a misplaced file never pairs with another
    tree's verdict."""
    base = Path(validation_root) / TRUST_REPORTS_DIR
    if not base.is_dir():
        return [], 0
    found: list[dict] = []
    skipped = 0
    for path in sorted(base.glob("*/*/*.json")):
        report = _load(path)
        if not _report_ok(report, tree=path.parent.parent.name, cmd_hash=path.parent.name):
            skipped += 1
            continue
        assert report is not None
        found.append(report)
    return found, skipped


def _report_ok(report: dict | None, *, tree: str, cmd_hash: str) -> bool:
    if report is None:
        return False
    entry = report.get("entry")
    checks = report.get("checks")
    return (
        report.get("kind") == TRUST_REPORT_KIND
        and report.get("tree") == tree
        and report.get("cmd_hash") == cmd_hash
        and is_object_id(tree)
        and is_name(report.get("key"))
        and isinstance(entry, dict)
        and is_name(entry.get("name"))
        and isinstance(checks, list)
        and all(isinstance(c, dict) and isinstance(c.get("name"), str) for c in checks)
        and isinstance(report.get("recorded_at"), str)
    )


def read_remote_reds(validation_root: Path) -> set[tuple[str, str, str]]:
    """``{(tree, key, entry name)}`` for every stored shard record whose outcome is ``fail``."""
    base = Path(validation_root) / _ADVISORY_DIR
    if not base.is_dir():
        return set()
    reds: set[tuple[str, str, str]] = set()
    for path in sorted(base.glob("*/*.json")):
        record = _load(path)
        if (
            record is not None
            and record.get("kind") == "advisory"
            and record.get("outcome") == "fail"
            and record.get("tree") == path.parent.name
            and is_name(record.get("key"))
            and is_name(record.get("backend_name"))
        ):
            reds.add((record["tree"], record["key"], record["backend_name"]))
    return reds


# ---- classifying ----------------------------------------------------------------------------


def _clean(checks: list[dict], boundary: str = "submit") -> bool:
    ok = {c["name"]: c.get("ok") is True for c in checks}
    return all(ok.get(name) is True for name in _required(boundary)) and all(
        value for name, value in ok.items() if name not in POLICY_CHECKS
    )


def _first_failed(checks: list[dict]) -> str | None:
    failed = [
        c["name"] for c in checks if c.get("ok") is not True and c["name"] not in POLICY_CHECKS
    ]
    return failed[0] if failed else None


def classify(remote: str, local: str | None) -> str:
    """The status of a pair (module docstring table)."""
    if remote == "unverified":
        return "unverified"
    if local is None:
        return "pending"
    if remote == local:
        return "agree"
    return "contradicted_green" if remote == "green" else "disagree"


def _newest(reports: Iterable[dict]) -> list[dict]:
    """One report per (entry, tree, cmd_hash, key): the newest by ``recorded_at``."""
    chosen: dict[tuple[str, str, str, str], dict] = {}
    for report in reports:
        ident = (report["entry"]["name"], report["tree"], report["cmd_hash"], report["key"])
        held = chosen.get(ident)
        if held is None or report["recorded_at"] >= held["recorded_at"]:
            chosen[ident] = report
    return [chosen[ident] for ident in sorted(chosen)]


def build_report(
    reports: Iterable[dict],
    reds: set[tuple[str, str, str]],
    local_verdict: LocalVerdict,
    *,
    skipped: int = 0,
) -> ShadowReport:
    """Pair every report with its local verdict (module docstring for the definitions)."""
    pairs = []
    for report in _newest(reports):
        checks = report["checks"]
        name, tree, key = report["entry"]["name"], report["tree"], report["key"]
        if _clean(checks, str(report.get("boundary"))):
            remote = "green"
        elif (tree, key, name) in reds:
            remote = "red"
        else:
            remote = "unverified"
        local = local_verdict(tree, report["cmd_hash"]) if remote != "unverified" else None
        pairs.append(
            ShadowPair(
                entry=name,
                key=key,
                tree=tree,
                cmd_hash=report["cmd_hash"],
                mode=str(report.get("mode")),
                boundary=str(report.get("boundary")),
                remote=remote,
                local=local,
                status=classify(remote, local),
                first_failed=_first_failed(checks) if remote == "unverified" else None,
                recorded_at=report["recorded_at"],
            )
        )
    counts: dict[tuple[str, str], Counter] = {}
    for pair in pairs:
        counts.setdefault((pair.entry, pair.key), Counter())[pair.status] += 1
    why: dict[tuple[str, str], Counter] = {}
    for pair in pairs:
        if pair.first_failed is not None:
            why.setdefault((pair.entry, pair.key), Counter())[pair.first_failed] += 1
    tallies = tuple(
        KeyTally(entry, key, dict(counter), dict(why.get((entry, key), {})))
        for (entry, key), counter in sorted(counts.items())
    )
    return ShadowReport(pairs=tuple(pairs), skipped=skipped, keys=tallies)
