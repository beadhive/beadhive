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
  of the same tree, key, entry name AND run -- the record's ``run_url`` is the report binding's
  -- has outcome ``fail``) or ``unverified`` (anything else: an unsigned run, a failed pin, an
  unfenced run, an ``error`` or ``vacuous`` outcome).  An ``unverified`` result never counts for
  or against anything.  The match is by run (trust ADR Amendment RR, delta 3): an earlier run's
  ``fail`` record of the same tree never makes a later run's report red.  The advisory store
  keeps one record per (tree, key, shard), so a later run's records replace an earlier run's,
  and that earlier report is then ``unverified``: the loss errs toward ``unverified``, and no
  red is ever invented.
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
  ``refused_under_fail``      the remote result is red, its report was recorded when the gate
                              refused it under ``on_remote_red: fail`` (the report's
                              ``remote_red_policy``), and no executed local verdict exists for
                              (tree, ``cmd_hash``): for a true red none ever follows, so it is
                              never ``pending``.  Once one exists it pairs as any other report
                              (Amendment RR.5)
  ==========================  ============================================================

Files that do not parse, or whose own fields disagree with their path, are skipped and counted
(``skipped``), never guessed at.  No value from a report is echoed beyond names, hashes and
the first failed check's name.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..domain.remote_validation import is_name, is_object_id
from . import release_bar, shadow_bar
from .attested_store import ATTESTED_DIR, ATTESTED_KIND, TRUST_REPORT_KIND, TRUST_REPORTS_DIR
from .finish_exact import FINISH_EXACT, REPRODUCTION_DIR
from .trust_policy import expected_checks

__all__ = [
    "POLICY_CHECKS",
    "REFUSED_UNDER_FAIL",
    "STATUSES",
    "KeyTally",
    "LocalVerdict",
    "ShadowPair",
    "ShadowReport",
    "build_report",
    "classify",
    "read_attested_release_exact",
    "read_attested_submit_first",
    "read_finish_records",
    "read_refused_runs",
    "read_remote_reds",
    "read_trust_reports",
]

#: The checks that only say whether the operator opted a key in (module docstring).
POLICY_CHECKS: frozenset[str] = frozenset({"mode", "accept-at", "accept-keys"})

#: The five pair statuses, in the order a report prints them.
STATUSES: tuple[str, ...] = ("agree", "disagree", "contradicted_green", "unverified", "pending")
#: Amendment RR, delta 3: a red the gate refused under ``fail`` with no local verdict on its tree
#: yet.  Its own column, printed and serialised only when non-zero, so a hive with no key under
#: ``fail`` reports exactly what it did before.
REFUSED_UNDER_FAIL = "refused_under_fail"

#: ``local_verdict(tree, cmd_hash)``: ``"green"``, ``"red"`` or ``None`` (no executed verdict).
LocalVerdict = Callable[[str, str], str | None]

_ADVISORY_DIR = "advisory"
_RELEASE_EXACT = release_bar.RELEASE_EXACT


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
    #: ``finish-exact`` only (from the report's ledger facts and shadow facts): M, the epic,
    #: when the run completed (the TTL's as-of), the ingest lag, and whether a run-binding or
    #: request-binding check refused the run (an identity refusal).  ``None`` elsewhere.
    merge: str | None = None
    epic: str | None = None
    completed_at: str | None = None
    lag_seconds: float | None = None
    identity_refused: bool = False
    #: ``release-exact`` only: R, the commit the run was dispatched for (the report's binding).
    commit: str | None = None

    def to_json(self) -> dict:
        extra: dict = {}
        if self.boundary == FINISH_EXACT:
            extra = {
                "merge": self.merge,
                "epic": self.epic,
                "completed_at": self.completed_at,
                "ingest_lag_seconds": self.lag_seconds,
            }
        if self.boundary == _RELEASE_EXACT:
            extra = {
                "commit": self.commit,
                "completed_at": self.completed_at,
                "ingest_lag_seconds": self.lag_seconds,
            }
        return {
            **extra,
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
        refused = self.counts.get(REFUSED_UNDER_FAIL, 0)
        return {
            "entry": self.entry,
            "key": self.key,
            **{s: self.counts.get(s, 0) for s in STATUSES},
            **({REFUSED_UNDER_FAIL: refused} if refused else {}),
            "unverified_by": dict(sorted(self.unverified_by.items())),
        }


@dataclass(frozen=True)
class ShadowReport:
    """Every pair of one hive, the per-key tallies and the files it could not read."""

    pairs: tuple[ShadowPair, ...] = ()
    skipped: int = 0
    keys: tuple[KeyTally, ...] = field(default=())
    #: The S1-S8 bar (:mod:`.shadow_bar`); ``None`` unless there is ``finish-exact`` evidence,
    #: so a hive without it prints and serialises exactly what it did before.
    bar: dict | None = None
    #: The X1-X10 bar (:mod:`.release_bar`); ``None`` unless there is ``release-exact``
    #: evidence, for the same reason.
    release_bar: dict | None = None

    @property
    def contradicted(self) -> tuple[ShadowPair, ...]:
        return tuple(pair for pair in self.pairs if pair.status == "contradicted_green")

    def to_json(self) -> dict:
        out = {
            "keys": [tally.to_json() for tally in self.keys],
            "contradicted_green": [pair.to_json() for pair in self.contradicted],
            "pairs": len(self.pairs),
            "skipped": self.skipped,
        }
        if self.bar is not None:
            out["bar"] = self.bar
        if self.release_bar is not None:
            out["release_bar"] = self.release_bar
        return out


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


RedKey = tuple[str, str, str, str]


def read_remote_reds(validation_root: Path) -> set[RedKey]:
    """``{(tree, key, entry name, run url)}`` for every stored shard record whose outcome is
    ``fail``: keyed by run as well (module docstring; Amendment RR, delta 3)."""
    base = Path(validation_root) / _ADVISORY_DIR
    if not base.is_dir():
        return set()
    reds: set[RedKey] = set()
    for path in sorted(base.glob("*/*.json")):
        record = _load(path)
        if (
            record is not None
            and record.get("kind") == "advisory"
            and record.get("outcome") == "fail"
            and record.get("tree") == path.parent.name
            and is_name(record.get("key"))
            and is_name(record.get("backend_name"))
            and isinstance(record.get("run_url"), str)
        ):
            reds.add((record["tree"], record["key"], record["backend_name"], record["run_url"]))
    return reds


def _run_url(report: Mapping) -> str | None:
    """The run a trust report names: its binding's ``run_url`` (the route ledger's run)."""
    binding = report.get("binding")
    url = binding.get("run_url") if isinstance(binding, Mapping) else None
    return url if isinstance(url, str) else None


def read_refused_runs(validation_root: Path, tree: str | None = None) -> set[str]:
    """The run URLs of every red a gate refused under ``on_remote_red: fail`` (the trust reports
    that record ``remote_red_policy``), of ``tree`` only when given (Amendment RR.2)."""
    base = Path(validation_root) / TRUST_REPORTS_DIR
    if tree is not None and not is_object_id(tree):
        return set()
    found: set[str] = set()
    for path in sorted(base.glob(f"{tree or '*'}/*/*.json")) if base.is_dir() else ():
        report = _load(path)
        if (
            _report_ok(report, tree=path.parent.parent.name, cmd_hash=path.parent.name)
            and report is not None
            and report.get("remote_red_policy") == "fail"
            and (url := _run_url(report)) is not None
        ):
            found.add(url)
    return found


def read_finish_records(validation_root: Path) -> list[dict]:
    """The shadow finishes' S5 records under ``<validation_root>/finish-exact/`` (written by
    ``finish_exact.record_reproduction``): one per finish, keyed by M.  An unreadable or
    malformed file is skipped; the newest per M wins."""
    base = Path(validation_root) / REPRODUCTION_DIR
    if not base.is_dir():
        return []
    chosen: dict[str, dict] = {}
    for path in sorted(base.glob("*.json")):
        record = _load(path)
        if (
            record is not None
            and record.get("kind") == "finish-exact-reproduction"
            and is_name(record.get("epic"))
            and is_object_id(record.get("merge"))
            and isinstance(record.get("recorded_at"), str)
            and isinstance(record.get("equal"), bool)
            and isinstance(record.get("base_moved"), bool)
        ):
            held = chosen.get(record["merge"])
            if held is None or record["recorded_at"] >= held["recorded_at"]:
                chosen[record["merge"]] = record
    return [chosen[merge] for merge in sorted(chosen)]


def read_attested_submit_first(validation_root: Path) -> str | None:
    """The earliest ``signed_at`` (ISO) among attested records accepted at ``submit``, or
    ``None``: when stage 1 started accepting (S1).  Unreadable or naive-timestamp records are
    skipped."""
    import datetime as dt

    base = Path(validation_root) / ATTESTED_DIR
    if not base.is_dir():
        return None
    first: dt.datetime | None = None
    for path in sorted(base.glob("*/*/*.json")):
        record = _load(path)
        if record is None or record.get("kind") != ATTESTED_KIND:
            continue
        if record.get("boundary") != "submit":
            continue
        signature = record.get("signature")
        raw = signature.get("signed_at") if isinstance(signature, dict) else None
        try:
            moment = dt.datetime.fromisoformat(raw) if isinstance(raw, str) else None
        except ValueError:
            continue
        if moment is None or moment.tzinfo is None:
            continue
        if first is None or moment < first:
            first = moment
    return first.isoformat() if first is not None else None


def read_attested_release_exact(validation_root: Path) -> list[dict]:
    """``[{"commit", "signed_at"}]`` for every attested record accepted at ``release-exact``
    (X8, X9): R from the record's binding, the signing time from its signature.  Unreadable
    records, a commit that is not an object id and naive timestamps are skipped."""
    import datetime as dt

    base = Path(validation_root) / ATTESTED_DIR
    if not base.is_dir():
        return []
    found: list[dict] = []
    for path in sorted(base.glob("*/*/*.json")):
        record = _load(path)
        if record is None or record.get("kind") != ATTESTED_KIND:
            continue
        if record.get("boundary") != _RELEASE_EXACT:
            continue
        binding, signature = record.get("binding"), record.get("signature")
        commit = binding.get("commit") if isinstance(binding, dict) else None
        raw = signature.get("signed_at") if isinstance(signature, dict) else None
        try:
            moment = dt.datetime.fromisoformat(raw) if isinstance(raw, str) else None
        except ValueError:
            continue
        if not is_object_id(commit) or moment is None or moment.tzinfo is None:
            continue
        found.append({"commit": commit, "signed_at": moment.isoformat()})
    return found


# ---- classifying ----------------------------------------------------------------------------


def _clean(checks: list[dict], boundary: str = "submit") -> bool:
    ok = {c["name"]: c.get("ok") is True for c in checks}
    return all(ok.get(name) is True for name in _required(boundary)) and all(
        value for name, value in ok.items() if name not in POLICY_CHECKS
    )


def _first_failed(checks: list[dict], boundary: str = "submit") -> str | None:
    failed = [
        c["name"] for c in checks if c.get("ok") is not True and c["name"] not in POLICY_CHECKS
    ]
    if failed:
        return failed[0]
    # A required check the report does not carry was never evaluated, which is never a pass.
    present = {c["name"] for c in checks}
    absent = [name for name in _required(boundary) if name not in present]
    return f"{absent[0]} (missing)" if absent else None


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
    """One report per (entry, tree, cmd_hash, key, boundary): the newest by ``recorded_at``."""
    chosen: dict[tuple[str, str, str, str, str], dict] = {}
    for report in reports:
        ident = (report["entry"]["name"], report["tree"], report["cmd_hash"], report["key"])
        ident = (*ident, str(report.get("boundary")))
        held = chosen.get(ident)
        if held is None or report["recorded_at"] >= held["recorded_at"]:
            chosen[ident] = report
    return [chosen[ident] for ident in sorted(chosen)]


def _finish_exact_facts(report: dict, checks: list[dict]) -> dict:
    """The ``finish-exact`` fields of a pair: M and the epic from the report's ledger facts, the
    run's completion and the ingest lag from its shadow facts, and whether the run was refused
    on identity (``run-binding`` or ``request-binding`` failed).  Empty below ``finish-exact``."""
    if report.get("boundary") not in (FINISH_EXACT, _RELEASE_EXACT):
        return {}
    ledger = report.get("ledger") if isinstance(report.get("ledger"), dict) else {}
    shadow = report.get("shadow") if isinstance(report.get("shadow"), dict) else {}
    merge = ledger.get("merge")
    lag = shadow.get("ingest_lag_seconds")
    completed = shadow.get("ttl_as_of")
    refused = any(
        c.get("ok") is not True and c["name"] in ("run-binding", "request-binding") for c in checks
    )
    binding = report.get("binding") if isinstance(report.get("binding"), dict) else {}
    commit = binding.get("commit") if report.get("boundary") == _RELEASE_EXACT else None
    return {
        "commit": commit if is_object_id(commit) else None,
        "merge": merge if is_object_id(merge) else None,
        "epic": ledger.get("bead") if is_name(ledger.get("bead")) else None,
        "completed_at": completed if isinstance(completed, str) else None,
        "lag_seconds": float(lag) if isinstance(lag, int | float) else None,
        "identity_refused": refused,
    }


def build_report(
    reports: Iterable[dict],
    reds: set[RedKey],
    local_verdict: LocalVerdict,
    *,
    skipped: int = 0,
    finishes: Iterable[dict] = (),
    stage1_first_accept: str | None = None,
    now: str | None = None,
    release_accepts: Iterable[dict] = (),
    release_bumps: Callable[[], Mapping[str, str]] | None = None,
) -> ShadowReport:
    """Pair every report with its local verdict (module docstring for the definitions).

    ``finishes`` are the S5 records of the shadow finishes (:func:`read_finish_records`),
    ``stage1_first_accept`` when stage 1 first accepted at ``submit``
    (:func:`read_attested_submit_first`) and ``now`` the clock for S1 (ISO, injected).  The S1-S8
    bar (:mod:`.shadow_bar`) is built only when there is ``finish-exact`` evidence, from the
    pairs below ``release-exact``; the X1-X10 bar (:mod:`.release_bar`) only when there is
    ``release-exact`` evidence: a pair, or an attested record in ``release_accepts``
    (:func:`read_attested_release_exact`).  ``release_bumps`` reads the real bumps (R to B)."""
    pairs = []
    for report in _newest(reports):
        checks = report["checks"]
        name, tree, key = report["entry"]["name"], report["tree"], report["key"]
        if _clean(checks, str(report.get("boundary"))):
            remote = "green"
        elif (tree, key, name, _run_url(report)) in reds:
            remote = "red"
        else:
            remote = "unverified"
        local = local_verdict(tree, report["cmd_hash"]) if remote != "unverified" else None
        status = classify(remote, local)
        if status == "pending" and remote == "red" and report.get("remote_red_policy") == "fail":
            status = REFUSED_UNDER_FAIL
        boundary = str(report.get("boundary"))
        pairs.append(
            ShadowPair(
                entry=name,
                key=key,
                tree=tree,
                cmd_hash=report["cmd_hash"],
                mode=str(report.get("mode")),
                boundary=boundary,
                remote=remote,
                local=local,
                status=status,
                first_failed=_first_failed(checks, boundary) if remote == "unverified" else None,
                recorded_at=report["recorded_at"],
                **_finish_exact_facts(report, checks),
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
    finishes = list(finishes)
    bar = None
    if finishes or any(pair.boundary == FINISH_EXACT for pair in pairs):
        bar = shadow_bar.build_bar(
            tuple(p for p in pairs if p.boundary != _RELEASE_EXACT),
            finishes,
            stage1_first_accept=stage1_first_accept,
            now=now,
        )
    accepts = list(release_accepts)
    release = None
    if accepts or any(pair.boundary == _RELEASE_EXACT for pair in pairs):
        release = release_bar.build_bar(
            tuple(pairs),
            accepts,
            bumps=release_bumps or dict,
            stage1_first_accept=stage1_first_accept,
            now=now,
        )
    return ShadowReport(
        pairs=tuple(pairs), skipped=skipped, keys=tallies, bar=bar, release_bar=release
    )
