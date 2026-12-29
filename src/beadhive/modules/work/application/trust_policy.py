"""The real trust seam: ``counts``, ``attest`` and re-verification at use (trust ADR 1, 2, 5, 6).

:class:`ConfiguredTrustPolicy` replaces :class:`~..contracts.trust_seam.AdvisoryOnly` behind
``work.validation_trust``.  It is built per hive from plain values (the edge,
``beadhive.bootstrap.attested_validation``, reads the config; nothing here reads a config file,
the environment or a clock of its own):

* ``trust`` -- the GLOBAL layer's ``work.validation_trust`` entries, already validated;
* ``routed`` -- this hive's enabled routing entries, as :class:`BackendEntry` values by name;
* ``landing`` / ``validation`` -- the hive's effective ``work.landing`` and ``work.validation``
  (condition 13);
* ``problems`` -- every refusal of the trust section for this hive (a per-hive trust layer, a
  retyped name, an invalid entry): any problem turns every remote entry off;
* ``ttl`` -- the global verdict TTL (Attested Green Decision 3), which an entry's ``max_age``
  may only shorten;
* ``material`` -- how the seam reads the retained bytes and the pinned trusted root
  (:class:`TrustMaterial`); ``verifier_factory`` -- the offline verifier per entry;
  ``recorder`` -- where ``attest`` writes what it evaluated (:class:`AttestationRecorder`).

**counts** (static; conditions 1, 2, 3 except the ledger cross-check, 12 and 13).  ``True`` for
every ``local`` entry at every column.  For a remote entry, true only when no trust problem
holds, the entry is this hive's routed entry of that name, a trust entry of the same ``type``
exists in ``mode: accept`` with the column in ``accept_at`` and the key in ``accept_keys``, the
type and dispatch shape have an accepting cell for the column (:func:`accepting_columns`), and
the hive lands locally and does not run ``loose``.

**attest** (return time).  ``off`` (and an entry with no trust config) answers ``Advisory`` at
once and writes nothing: today's behaviour byte for byte.  ``shadow`` and ``accept`` evaluate
every check of :data:`CHECKS` -- the static ones above, then the signed material, the offline
verification (conditions 4, 5, 6, 10, 11), the run and request binding, green and complete
(7), the fetched shard verdicts, JUnit, the fence (8), the cache (9) and the runner -- and hand
the :class:`TrustReport` to the recorder.  Only an ``accept``-mode report whose every check
holds is :class:`Accepted`; ``shadow`` never satisfies a gate.

**Re-verification at use** (:meth:`ConfiguredTrustPolicy.reverify`).  A stored attested record
is re-checked with the reader's own boundary, key, locally computed tree and the local
catalog's ``cmd_hash``: ``counts`` first, then the retained bytes against the record's digests,
the offline verification under the pins and trusted root configured NOW, and every document
check under the allow-lists configured now.  A pin or allow-list entry removed since ingest
therefore stops the record counting.

**The exact bytes** (requirement of trust ADR 5).  The verifier needs the signed attestation's
exact bytes: they are :func:`~..domain.remote_attestation.attestation_text` of
``RemoteResult.attestation``, the canonical text the aggregate job writes
(``remote_attestation_writer``: ``attestation-<key>.json``).  A mapping that does not reproduce
(not JSON, or not equal to its own round trip) is refused before any verification, and bytes
that reproduce but are not a signed subject are the verifier's ``subject-digest`` refusal.  The
bundle bytes are ``RemoteResult.bundle``'s file, and the merged JUnit report is
``junit-<key>.xml`` beside it (:func:`retained_junit_path`, the same artifact).  The trusted
root is :meth:`TrustMaterial.trusted_root` of the entry's pinned sha256; the verifier refuses a
file whose digest is not the pin.

**Run binding.**  The signed ``workflow.run_id`` / ``run_attempt`` / ``run_url`` /
``repository`` must equal the route ledger's :class:`RunRef` (``RemoteResult.ref``), and
``request.corr`` / ``bead`` / ``wrapper`` and ``candidate.commit`` / ``tree`` must equal the
client's dispatch (``RemoteResult.corr``, the ref's bead, wrapper ``head_sha``, commit and
tree).  A genuine attestation of the same tree replayed from another run -- for example
copied into an artifact a candidate shard pre-claimed under the name ``attestation`` -- names
another run and is refused: the Fulcio certificate cannot name the job, but it binds the run,
and in this run only the attest job holds ``id-token: write``.

**finish-exact** (trust ADR Amendment S1B, 1b.2).  The seventh column has its own cell and
three checks no other column evaluates, so every other column's ``counts``, ``attest`` report
and re-verification is exactly what it was (:func:`expected_checks`):

* **F5** (``finish-landing``, static): the hive lands locally, its effective
  ``work.validation`` is ``relaxed`` and the land is not a shared land.  ``conservative``,
  ``pr``, ``loose`` and shared-land hives never count at ``finish-exact``; an unknown
  shared-land state (``shared_land=None``) is refused.
* **F1** (``candidate``): the route ledger's facts for the run (``RemoteResult.ledger``,
  attached by ``route_ledger.attest_checked``) say boundary ``finish-exact``, the purpose the
  caller requires (``gate`` for ``attest``), and name M, P and C; M is the run's candidate
  commit, the run's bead is the epic, and the signed ``candidate.commit`` / ``request.bead``
  equal M and the epic.  At use the record's stored facts are checked the same way and must
  equal the reader's own :class:`FinishCandidate`.
* **F2** (``column``, at use): a record attested at ``finish-exact`` counts nowhere else and a
  record attested elsewhere never counts at ``finish-exact`` (the attested store's read filter
  skips them first; ``reverify`` refuses them when handed one anyway).

**release-exact** (trust ADR Amendment RX, RX.2).  The eighth column is the second exact column
and takes the same three checks, so its cell is F5/R5 (``finish-landing``: local, relaxed, not
a shared land), R1 and R2.  **R1** (``candidate``): the route ledger entry's boundary is
``release-exact`` and its purpose the caller's (``gate`` for ``attest``); the run's commit
(``Binding.commit``, from the ledger's RunRef) is R, and the run's bead and the signed
``request.bead`` are R's release label (``release_label``); the signed ``candidate.commit`` is R
(the tree match is the document checks').  At use the reader names its own R and the record's
commit must be it.  **R2** (``column``): a record counts at ``release-exact`` only if it was
accepted there, and a ``release-exact`` record counts at no other column, ``finish-exact``
included.  R3: no pin set, identity or allow-list is added.

``shadow_at`` columns never count: their ``accept-at`` check fails with that reason.
:meth:`ConfiguredTrustPolicy.shadow_evaluate` is the shadow evaluation of 1b.3 ("In
``shadow``"): the same check list, F1 with the purpose the caller names, the TTL as of the
run's completion (the signed ``created_at``, which verification then authenticates) with the
lag to evaluation recorded beside it, and no decision.  F3: no pin set, identity or allow-list
is added; ``finish-exact`` verifies under the entry's one ``pins`` and ``validator_digests``.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import TypeAdapter, ValidationError

from beadhive.modules.config import contracts as config_contracts
from beadhive.modules.config.contracts import ValidationTrustConfig

from ..contracts.attestation_verifier import (
    AttestationVerifier,
    VerificationRequest,
    VerifiedAttestation,
)
from ..contracts.remote_backend import RunRef
from ..contracts.trust_seam import (
    COLUMNS,
    Accepted,
    Advisory,
    BackendEntry,
    Column,
    FinishCandidate,
    LedgerFacts,
    RemoteResult,
    TrustDecision,
    check_identity,
)
from ..domain import remote_red
from ..domain.keyless_policy import GITHUB_HOSTED, Refusal
from ..domain.landing_boundary import release_label
from ..domain.remote_attestation import (
    RemoteAttestationError,
    attestation_text,
    parse_remote_attestation,
)
from ..domain.remote_validation import KeyRequest, is_object_id, run_url
from .keyless_verifier import KeylessVerifier
from .validation_routing import aggregate_key

__all__ = [
    "ACCEPTING_SHAPES",
    "AT_USE_CHECKS",
    "CHECKS",
    "EXACT_COLUMNS",
    "FINISH_EXACT",
    "FINISH_EXACT_CHECKS",
    "RELEASE_EXACT",
    "REMOTE_RED_COLUMNS",
    "RETURN_TIME_CHECKS",
    "STATIC_CHECKS",
    "AttestationRecorder",
    "Binding",
    "ConfiguredTrustPolicy",
    "RetainedMaterial",
    "ShadowFacts",
    "TrustCheck",
    "TrustMaterial",
    "TrustReport",
    "VerifierFactory",
    "accepting_columns",
    "expected_checks",
    "inert_remote_red_notes",
    "keyless_factory",
    "retained_junit_path",
]

#: The integration-branch column (Amendment PE.4: the merge of one bead only).
FINISH: Column = "finish"
#: The exact-tree finish column (Amendment S1B, 1b.1).
FINISH_EXACT: Column = "finish-exact"
#: The release-exact column (Amendment RX, RX.1): the bump preflight's read of R.
RELEASE_EXACT: Column = "release-exact"
#: The two exact columns.  Each has its own cell and the three checks no other column evaluates
#: (:data:`FINISH_EXACT_CHECKS`); the ``candidate`` check is F1 at one and R1 at the other, and
#: ``column`` keeps each one's records apart from every other column's, and from each other.
EXACT_COLUMNS: tuple[Column, ...] = (FINISH_EXACT, RELEASE_EXACT)

#: The remote ``(type, dispatch shape)`` rows of the trust ADR section 2 table that may accept
#: at all.  Which columns they accept at is :func:`accepting_columns`.
ACCEPTING_SHAPES: frozenset[tuple[str, str]] = frozenset({("gh-actions", "main-with-input")})

#: Every check ``attest`` evaluates, in order, with the trust ADR condition it implements.
CHECKS: tuple[tuple[str, str], ...] = (
    ("trust-config", "8"),  # no trust problem in this hive; a trust entry of this type exists
    ("routed", "1.3"),  # the entry is this hive's routed entry of that name
    ("dispatch-shape", "2"),  # the type and shape have an accepting cell for the column
    ("mode", "1.2"),  # mode accept (shadow never satisfies a gate)
    ("accept-at", "1.2"),  # the column is in accept_at
    ("accept-keys", "1.12"),  # the key is in accept_keys
    ("local-landing", "1.13"),  # the hive lands locally and is not loose
    ("finish-landing", "S1B.F5"),  # finish-exact only: local, relaxed, not a shared land
    ("signed", "1.4"),  # signed shape, bytes reproduce exactly
    ("trusted-root", "5"),  # the pinned trusted root is available
    ("verified", "1.4"),  # offline verification (1.4, 1.5, 1.6, 1.10, 1.11)
    ("run-binding", "1.3"),  # the signed run is the route ledger's run
    ("request-binding", "1.6"),  # corr, bead, wrapper, candidate, producer, key, cmd_hash
    ("candidate", "S1B.F1"),  # finish-exact only: the ledger's finish run for M, P, C and epic
    ("green", "1.7"),  # pass, exit 0, no problems
    ("shards", "1.7"),  # every shard 1..N exactly once in every per-shard list
    ("shard-verdicts", "1.7"),  # the fetched shard verdicts pass (return time only)
    ("junit", "1.7"),  # digest of the retained merged report; not vacuous
    ("fence", "1.8"),  # fenced under the allow-list, or exempt
    ("cache", "1.9"),  # no cache candidate code could have written
    ("runner", "6b"),  # every environment github-hosted
    ("stored-material", "5"),  # at use: the retained bytes are the record's
    ("column", "S1B.F2"),  # at use: no verdict moves into or out of finish-exact
)
#: The checks evaluated only when ``finish-exact`` is involved (module docstring): F5, F1, F2.
FINISH_EXACT_CHECKS: tuple[str, ...] = ("finish-landing", "candidate", "column")
#: The checks ``counts`` is: the static part of ``attest`` (``finish-landing`` at
#: ``finish-exact`` only).
STATIC_CHECKS: tuple[str, ...] = (
    "trust-config",
    "routed",
    "dispatch-shape",
    "mode",
    "accept-at",
    "accept-keys",
    "local-landing",
    "finish-landing",
)
_CONDITION = dict(CHECKS)
#: The checks an accepted report must carry, by when it was evaluated: at return time
#: (``attest``) every check but ``stored-material`` and ``column``; at use (``reverify``)
#: every check but ``shard-verdicts`` (the shard verdicts were fetched at return time only).
#: Below ``finish-exact`` the :data:`FINISH_EXACT_CHECKS` are not expected
#: (:func:`expected_checks`).
RETURN_TIME_CHECKS: tuple[str, ...] = tuple(
    name for name, _condition in CHECKS if name not in ("stored-material", "column")
)
AT_USE_CHECKS: tuple[str, ...] = tuple(
    name for name, _condition in CHECKS if name != "shard-verdicts"
)


def expected_checks(boundary: str, *, at_use: bool = False) -> tuple[str, ...]:
    """The checks an accepted report at ``boundary`` must carry: :data:`RETURN_TIME_CHECKS`
    (or :data:`AT_USE_CHECKS` ``at_use``), without :data:`FINISH_EXACT_CHECKS` at every column
    but ``finish-exact`` -- so those columns expect exactly what they expected before S1B."""
    names = AT_USE_CHECKS if at_use else RETURN_TIME_CHECKS
    if boundary in EXACT_COLUMNS:
        return names
    return tuple(name for name in names if name not in FINISH_EXACT_CHECKS)


#: ``work.landing`` / ``work.validation`` values under which a local run still stands before
#: the integration branch (condition 13): a positive list, so an unknown value fails closed.
_LOCAL_LANDING = frozenset({"local"})
_NOT_LOOSE = frozenset({"relaxed", "conservative"})
#: F5: the only ``work.validation`` under which ``finish-exact`` may count (a ``conservative``
#: hive re-runs every key at ``postland``, so it would save nothing).
_FINISH_EXACT_VALIDATION = frozenset({"relaxed"})
_TIMEDELTA = TypeAdapter(dt.timedelta)
#: The reader columns a shared result may count at (Amendment PE.3, step 1): the two before the
#: integration branch.  ``finish-exact`` and ``release-exact`` are never here, and ``finish``
#: only for the merge of one bead (PE.4, :meth:`ConfiguredTrustPolicy.shares`).
SHARE_COLUMNS: tuple[str, ...] = ("submit", "merge")


def accepting_columns(entry_type: str, dispatch_shape: str) -> tuple[str, ...]:
    """The columns the section 2 table lets ``(type, shape)`` accept at (opt-in).

    THE one definition is ``config.contracts.TRUST_ACCEPT_COLUMNS``, read at call time: the
    config refuses an ``accept_at`` column outside it, and the seam counts at no column outside
    it, so an amendment that opens a column changes that one constant.  Every other cell is
    advisory (``candidate-ref``, ``local`` rows are not this function's: local always counts).
    """
    if (entry_type, dispatch_shape) not in ACCEPTING_SHAPES:
        return ()
    # ``finish-exact`` is one of them (Amendment S1B); its extra conditions (F1, F2, F5) are
    # the ``finish-landing``, ``candidate`` and ``column`` checks.
    return tuple(config_contracts.TRUST_ACCEPT_COLUMNS)


def retained_junit_path(bundle: Path, key: str) -> Path:
    """The merged JUnit report the aggregate job digests, beside the bundle in its artifact."""
    return Path(bundle).parent / f"junit-{key}.xml"


@dataclass(frozen=True)
class TrustCheck:
    """One check's result: its ``name`` (:data:`CHECKS`), condition, outcome and why."""

    name: str
    ok: bool
    detail: str

    @property
    def condition(self) -> str:
        return _CONDITION[self.name]

    def to_json(self) -> dict:
        return {
            "name": self.name,
            "condition": self.condition,
            "ok": self.ok,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class Binding:
    """What the client itself knows about the run: the route ledger's ref and its dispatch.

    At return time it comes from ``RemoteResult`` (``ref`` and ``corr``); at use from the stored
    record, which kept it at ingest.  Never read from the attestation.
    """

    repository: str
    run_id: int | None
    run_attempt: int | None
    corr: str | None
    bead: str
    wrapper: str
    commit: str
    tree: str

    @classmethod
    def of(cls, ref: RunRef, corr: str | None) -> Binding:
        return cls(
            repository=ref.repository,
            run_id=ref.run_id,
            run_attempt=ref.run_attempt,
            corr=corr,
            bead=ref.bead,
            wrapper=ref.head_sha,
            commit=ref.commit,
            tree=ref.tree,
        )

    def to_json(self) -> dict:
        return {
            "repository": self.repository,
            "run_id": self.run_id,
            "run_attempt": self.run_attempt,
            "run_url": run_url(self.repository, self.run_id) if self.run_id else None,
            "corr": self.corr,
            "bead": self.bead,
            "wrapper": self.wrapper,
            "commit": self.commit,
            "tree": self.tree,
        }

    @classmethod
    def from_json(cls, data: Mapping) -> Binding:
        return cls(
            repository=str(data["repository"]),
            run_id=data["run_id"],
            run_attempt=data["run_attempt"],
            corr=data["corr"],
            bead=str(data["bead"]),
            wrapper=str(data["wrapper"]),
            commit=str(data["commit"]),
            tree=str(data["tree"]),
        )


@dataclass(frozen=True)
class RetainedMaterial:
    """The exact bytes a verification read: kept beside an attested record."""

    attestation: bytes
    bundle: bytes
    junit: bytes | None


@dataclass(frozen=True)
class ShadowFacts:
    """What a shadow evaluation adds to its report (Amendment S1B, 1b.3 "In ``shadow``").

    ``purpose`` is the ledger purpose F1 required; ``as_of`` the instant the TTL was checked at
    (the run's completion: the signed ``created_at``, or the evaluation time when it cannot be
    read, ``as_of_source`` says which); ``lag_seconds`` the evaluation time minus ``as_of``,
    recorded beside the TTL result and never counted as a check failure.
    """

    purpose: str
    as_of: dt.datetime
    as_of_source: str
    lag_seconds: float

    def to_json(self) -> dict:
        return {
            "decision": None,
            "purpose": self.purpose,
            "ttl_as_of": self.as_of.isoformat(),
            "ttl_as_of_source": self.as_of_source,
            "ingest_lag_seconds": self.lag_seconds,
        }


@dataclass(frozen=True)
class TrustReport:
    """Every check ``attest`` (or :meth:`ConfiguredTrustPolicy.reverify`) evaluated.

    ``accepted`` only when the mode is ``accept``, the report decides (a shadow evaluation,
    ``shadow`` set, never does), every check holds and every ``expected`` check name is among
    them (``None``: :func:`expected_checks` of the boundary at return time): a check that was
    never evaluated is never a pass.  ``verified`` and ``material`` are set when the offline
    verification passed.  ``ledger`` is the route ledger's facts F1 read (``finish-exact``
    only).
    """

    entry: BackendEntry
    key: str
    boundary: Column
    tree: str
    cmd_hash: str
    mode: str
    checks: tuple[TrustCheck, ...]
    binding: Binding | None = None
    verified: VerifiedAttestation | None = None
    material: RetainedMaterial | None = field(default=None, repr=False)
    expected: tuple[str, ...] | None = None
    ledger: LedgerFacts | None = None
    shadow: ShadowFacts | None = None
    #: Amendment RR: the remote-red policy that was applied (``fail``), set only on the report
    #: of a decided red the gate refused; never on a green's, never under ``local``.
    remote_red_policy: str | None = None

    @property
    def expected_names(self) -> tuple[str, ...]:
        return expected_checks(self.boundary) if self.expected is None else self.expected

    @property
    def failed(self) -> tuple[TrustCheck, ...]:
        return tuple(check for check in self.checks if not check.ok)

    @property
    def missing(self) -> tuple[str, ...]:
        """The ``expected`` check names this report does not carry."""
        present = {check.name for check in self.checks}
        return tuple(name for name in self.expected_names if name not in present)

    @property
    def accepted(self) -> bool:
        return (
            self.mode == "accept"
            and self.shadow is None
            and bool(self.expected_names)
            and not self.failed
            and not self.missing
        )

    @property
    def reason(self) -> str:
        failed = self.failed
        if not failed:
            if self.shadow is not None:
                return "shadow evaluation: every check holds; it decides nothing"
            if self.mode == "accept" and self.missing:
                return f"checks not evaluated: {', '.join(self.missing)}"
            return "accepted" if self.accepted else f"trust mode is {self.mode}"
        first = failed[0]
        return f"condition {first.condition} ({first.name}): {first.detail}"

    @property
    def decision(self) -> TrustDecision:
        if self.accepted:
            return Accepted(self.entry, self.key, self.boundary, self.tree, self.cmd_hash)
        return Advisory(self.reason)

    def check(self, name: str) -> TrustCheck | None:
        return next((check for check in self.checks if check.name == name), None)


class TrustMaterial(Protocol):
    """Where the seam reads bytes (the edge's adapter; a fake in tests)."""

    def trusted_root(self, sha256: str) -> bytes | None:
        """The trusted root whose pinned sha256 is ``sha256``, or ``None`` if not installed."""
        ...

    def read(self, path: Path) -> bytes | None:
        """``path``'s bytes, or ``None`` when it cannot be read."""
        ...


class AttestationRecorder(Protocol):
    """Where ``attest`` hands what it evaluated in ``shadow`` / ``accept`` mode."""

    def record(self, report: TrustReport) -> None: ...


#: Builds the offline verifier of one trust entry from its config and its trusted root bytes.
VerifierFactory = Callable[[str, ValidationTrustConfig, bytes], AttestationVerifier]


def _ok(name: str, detail: str = "holds") -> TrustCheck:
    return TrustCheck(name, True, detail)


def _no(name: str, detail: str) -> TrustCheck:
    return TrustCheck(name, False, detail)


def _not_evaluated(name: str, why: str) -> TrustCheck:
    return _no(name, f"cannot be evaluated: {why}")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _exact_bytes(attestation: Mapping) -> bytes | None:
    """The canonical bytes the writer wrote for ``attestation``, or ``None`` if they cannot be
    reproduced exactly (not JSON, or the mapping is not its own JSON round trip)."""
    try:
        text = attestation_text(dict(attestation))
        if json.loads(text) != attestation:
            return None
    except (TypeError, ValueError, RecursionError):
        return None
    return text.encode("utf-8")


class ConfiguredTrustPolicy:
    """The trust seam built from config (module docstring).  Satisfies ``TrustPolicy``."""

    def __init__(
        self,
        trust: Mapping[str, ValidationTrustConfig],
        *,
        routed: Mapping[str, BackendEntry],
        landing: str,
        validation: str,
        ttl: dt.timedelta,
        material: TrustMaterial,
        verifier_factory: VerifierFactory,
        problems: Sequence[str] = (),
        clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.UTC),
        recorder: AttestationRecorder | None = None,
        shared_land: bool | None = None,
        lands_one_bead: bool = False,
    ) -> None:
        self.trust = dict(trust)
        self.routed = dict(routed)
        self.landing = landing
        self.validation = validation
        self.ttl = ttl
        self.material = material
        self.verifier_factory = verifier_factory
        self.problems = tuple(problems)
        self.clock = clock
        self.recorder = recorder
        #: F5: whether this hive's land onto the integration branch is a shared land; ``None``
        #: (unknown) refuses ``finish-exact`` and touches no other column.
        self.shared_land = shared_land
        #: Amendment PE.4: whether this policy serves the merge of one bead onto the
        #: integration branch, the only gate that counts anything at ``finish``.
        self.lands_one_bead = lands_one_bead

    def merge_wait_seconds(self, name: str) -> int | None:
        """``merge_wait_seconds`` of entry ``name`` (Amendment PE.4), or ``None`` without a
        trust entry."""
        rule = self.trust.get(name)
        return None if rule is None else rule.merge_wait_seconds

    def finish_exact_configured(self, name: str) -> bool:
        """Whether entry ``name``'s trust entry lists ``finish-exact`` in ``shadow_at`` or
        ``accept_at`` under a live mode (the second half of the shadow-suppression rule,
        Amendment S1B 1b.3 step 3; the first is ``RouteLedger.finish_exact_entries``)."""
        rule = self.trust.get(name)
        if self.problems or rule is None or rule.mode not in ("shadow", "accept"):
            return False
        return FINISH_EXACT in rule.shadow_at or FINISH_EXACT in rule.accept_at

    def remote_red_policy(self, name: str, key: str) -> str:
        """The resolved remote-red policy of ``key`` on entry ``name`` (Amendment RR.1): its
        ``on_remote_red_keys`` override, else the entry's ``on_remote_red``; ``local`` whenever
        the trust section has a problem or the entry has no trust config.  Whether the policy
        can take effect (a gate placement, a decided red) is the router's."""
        rule = self.trust.get(name)
        if self.problems or rule is None:
            return "local"
        return rule.remote_red_policy(key)

    # ---- counts --------------------------------------------------------------------------

    def static_checks(self, entry: BackendEntry, key: str, boundary: Column) -> tuple:
        """The static checks for a remote ``entry`` (:data:`STATIC_CHECKS`), all evaluated."""
        rule = self.trust.get(entry.name)
        checks = []
        if self.problems:
            checks.append(_no("trust-config", f"the trust config is refused: {self.problems[0]}"))
        elif rule is None:
            checks.append(_no("trust-config", f"no work.validation_trust.{entry.name} entry"))
        elif rule.type != entry.type:
            checks.append(
                _no("trust-config", f"the trust entry is type {rule.type!r}, not {entry.type!r}")
            )
        else:
            checks.append(_ok("trust-config"))
        routed = self.routed.get(entry.name)
        checks.append(
            _ok("routed")
            if routed == entry
            else _no("routed", f"{entry.name!r} is not an enabled routing entry of this hive")
        )
        columns = accepting_columns(entry.type, entry.dispatch_shape)
        checks.append(
            _ok("dispatch-shape")
            if boundary in columns
            else _no(
                "dispatch-shape",
                f"{entry.type} with dispatch {entry.dispatch_shape} is advisory at {boundary}",
            )
        )
        mode = rule.mode if rule is not None else "off"
        checks.append(_ok("mode") if mode == "accept" else _no("mode", f"the trust mode is {mode}"))
        accept_at = rule.accept_at if rule is not None else []
        shadow_at = rule.shadow_at if rule is not None else []
        if boundary in shadow_at:
            checks.append(
                _no("accept-at", f"{boundary} is in shadow_at: verified and recorded, never counts")
            )
        elif boundary == FINISH and not (self.lands_one_bead and self.shared_land is False):
            checks.append(
                _no(
                    "accept-at",
                    "finish counts only for the merge of one bead onto the integration "
                    "branch, landing locally and not shared",
                )
            )
        else:
            checks.append(
                _ok("accept-at")
                if boundary in accept_at and boundary in columns
                else _no("accept-at", f"{boundary} is not in accept_at")
            )
        accept_keys = rule.accept_keys if rule is not None else []
        checks.append(
            _ok("accept-keys")
            if key in accept_keys
            else _no("accept-keys", f"key {key!r} is not in accept_keys")
        )
        if self.landing in _LOCAL_LANDING and self.validation in _NOT_LOOSE:
            checks.append(_ok("local-landing"))
        else:
            checks.append(
                _no(
                    "local-landing",
                    f"this hive's work.landing is {self.landing!r} and work.validation "
                    f"{self.validation!r}: no local finish run stands before the integration "
                    "branch",
                )
            )
        if boundary in EXACT_COLUMNS:
            checks.append(self._finish_landing(boundary))
        return tuple(checks)

    def _finish_landing(self, boundary: Column = FINISH_EXACT) -> TrustCheck:
        """F5 (and R5 at ``release-exact``): a local land, ``relaxed`` validation, and not a
        shared land (known false)."""
        if (
            self.landing in _LOCAL_LANDING
            and self.validation in _FINISH_EXACT_VALIDATION
            and self.shared_land is False
        ):
            return _ok("finish-landing")
        shared = {True: "a shared land", False: "no shared land", None: "an unknown shared land"}
        return _no(
            "finish-landing",
            f"{boundary} needs work.landing 'local', work.validation 'relaxed' and no shared "
            f"land; this hive has {self.landing!r}, {self.validation!r} and "
            f"{shared.get(self.shared_land, 'an unknown shared land')}",
        )

    def shares(self, entry: BackendEntry, boundary: str) -> bool:
        """Amendment PE.3: may a reader at ``boundary`` take ``entry``'s results whatever gate
        recorded them, and carry them?  Only ``share: true`` under ``mode: accept``, before the
        integration branch or at the merge of one bead onto it (PE.4, where ``accept_at`` must
        also list ``finish``).  It widens no other check."""
        rule = self.trust.get(entry.name)
        return (
            (boundary in SHARE_COLUMNS or (boundary == FINISH and self.lands_one_bead))
            and not entry.is_local
            and self._mode(entry) == "accept"
            and rule is not None
            and rule.share is True
        )

    def counts(self, entry: BackendEntry, key: str, boundary: Column) -> bool:
        if boundary not in COLUMNS:
            raise ValueError(f"counts boundary must be one of {COLUMNS}: {boundary!r}")
        if entry.is_local:
            return True
        return all(check.ok for check in self.static_checks(entry, key, boundary))

    # ---- attest --------------------------------------------------------------------------

    def _mode(self, entry: BackendEntry) -> str:
        rule = self.trust.get(entry.name)
        if self.problems or rule is None or rule.type != entry.type:
            return "off"
        if self.routed.get(entry.name) != entry:
            return "off"  # never dispatched by this hive's router: never consulted
        return rule.mode

    def attest(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
    ) -> TrustDecision:
        report = self.evaluate(entry, key, boundary, tree, cmd_hash, result)
        if report is None:
            return Advisory(f"trust mode is off for {entry.name}")
        if self.recorder is not None:
            try:
                self.recorder.record(report)
            except OSError as exc:  # an acceptance that cannot be kept is not given
                return Advisory(f"the trust record could not be written: {type(exc).__name__}")
        return report.decision

    def evaluate(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
    ) -> TrustReport | None:
        """Every check for one returned run, or ``None`` when the entry's mode is ``off`` (or
        it has no trust config, or is local): nothing to evaluate, nothing to record.  At
        ``finish-exact`` F1 requires a ``gate`` ledger entry."""
        return self._evaluate(entry, key, boundary, tree, cmd_hash, result, purpose="gate")

    def shadow_evaluate(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
        *,
        purpose: str,
    ) -> TrustReport | None:
        """The shadow evaluation (Amendment S1B, 1b.3 "In ``shadow``"): every check of
        ``attest`` -- F1 requiring the ledger ``purpose`` given (``shadow`` for a shadow M run
        at ingest, ``gate`` for an ``accept``-mode M run's evidence keys at return time) -- with
        the TTL as of the run's completion, recording each result and deciding nothing: the
        report is never accepted, so a recorder writes it as a trust report.  ``None`` when the
        entry's mode is ``off`` (nothing to evaluate)."""
        if purpose not in ("gate", "shadow"):
            raise ValueError(f"shadow evaluation purpose must be gate or shadow: {purpose!r}")
        return self._evaluate(
            entry, key, boundary, tree, cmd_hash, result, purpose=purpose, shadow=True
        )

    def _evaluate(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
        *,
        purpose: str,
        shadow: bool = False,
    ) -> TrustReport | None:
        check_identity(key, boundary, tree, cmd_hash)
        if not isinstance(result, RemoteResult):
            raise TypeError("attest result must be a RemoteResult")
        if entry.is_local or self._mode(entry) == "off":
            return None
        rule = self.trust[entry.name]
        facts: ShadowFacts | None = None
        verify_at: dt.datetime | None = None
        if shadow:
            evaluated = self.clock()
            completed = _completed_at(result.attestation)
            verify_at = completed or evaluated
            facts = ShadowFacts(
                purpose=purpose,
                as_of=verify_at,
                as_of_source="created_at" if completed is not None else "evaluation",
                lag_seconds=(evaluated - verify_at).total_seconds(),
            )
        static = self.static_checks(entry, key, boundary)
        binding = Binding.of(result.ref, result.corr)
        checks: list[TrustCheck] = list(static)
        verified: VerifiedAttestation | None = None
        material: RetainedMaterial | None = None
        document: Mapping | None = None
        if not result.signed:
            checks.append(_no("signed", "the run is not signed (no attestation or bundle)"))
        else:
            assert result.attestation is not None and result.bundle is not None
            exact = _exact_bytes(result.attestation)
            bundle = self.material.read(result.bundle)
            if exact is None:
                checks.append(
                    _no("signed", "the attestation's exact signed bytes cannot be reproduced")
                )
            elif bundle is None:
                checks.append(_no("signed", "the retained bundle cannot be read"))
            else:
                checks.append(_ok("signed"))
                junit = self.material.read(retained_junit_path(result.bundle, key))
                material = RetainedMaterial(attestation=exact, bundle=bundle, junit=junit)
            document = _parsed(result.attestation)
        if material is None:
            checks.append(_not_evaluated("trusted-root", "no signed material"))
            checks.append(_not_evaluated("verified", "no signed material"))
        else:
            verified, more = self._verify(entry, rule, key, tree, cmd_hash, material, now=verify_at)
            checks.extend(more)
            if verified is not None:
                document = verified.attestation
        if boundary == FINISH_EXACT:
            checks.append(_candidate_check(document, result.ledger, binding, purpose=purpose))
        elif boundary == RELEASE_EXACT:
            checks.append(_release_check(document, result.ledger, binding, purpose=purpose))
        checks.extend(
            _document_checks(
                document,
                entry=entry,
                rule=rule,
                key=key,
                tree=tree,
                cmd_hash=cmd_hash,
                binding=binding,
                junit=material.junit if material is not None else None,
            )
        )
        checks.append(_shard_verdicts_check(document, key, result))
        return TrustReport(
            entry=entry,
            key=key,
            boundary=boundary,
            tree=tree,
            cmd_hash=cmd_hash,
            mode=rule.mode,
            checks=_ordered(checks),
            binding=binding,
            verified=verified,
            material=material if verified is not None else None,
            ledger=result.ledger if boundary in EXACT_COLUMNS else None,
            shadow=facts,
        )

    # ---- re-verification at use ----------------------------------------------------------

    def reverify(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        *,
        binding: Binding,
        material: RetainedMaterial,
        digests: Mapping[str, str | None],
        recorded_boundary: str | None = None,
        ledger: LedgerFacts | None = None,
        candidate: FinishCandidate | None = None,
        release_commit: str | None = None,
    ) -> TrustReport:
        """Re-check a stored attested record at use (module docstring).

        ``binding`` and ``digests`` (``attestation``, ``bundle``, ``junit`` sha256) are what the
        record kept at ingest; ``material`` the retained bytes read now.  Static checks with
        the reader's boundary first: a record that cannot count is not re-verified.

        ``finish-exact`` (Amendment S1B): ``recorded_boundary`` is the column the record was
        accepted at (F2: ``column``, evaluated whenever either side is ``finish-exact``),
        ``ledger`` the route ledger facts it kept and ``candidate`` the READER's own finish
        candidate (F1 at use: without one nothing counts at ``finish-exact``).

        ``release-exact`` (Amendment RX): the same ``recorded_boundary`` / ``ledger`` (R2 and
        R1), and ``release_commit`` the READER's own R (R1 at use: without one nothing counts at
        ``release-exact``).

        **Shared** (Amendment PE.3, :meth:`shares`): at ``submit`` and ``merge`` a record
        accepted at an exact column is read too, so ``column`` is not evaluated there.
        """
        check_identity(key, boundary, tree, cmd_hash)
        static = self.static_checks(entry, key, boundary) if not entry.is_local else ()
        rule = self.trust.get(entry.name)
        checks = list(static)
        exact = boundary in EXACT_COLUMNS or recorded_boundary in EXACT_COLUMNS
        if exact and not entry.is_local and not self.shares(entry, boundary):
            checks.append(_column_check(boundary, recorded_boundary))
        expected = expected_checks(boundary, at_use=True)
        if entry.is_local or rule is None or not all(check.ok for check in checks):
            return TrustReport(
                entry=entry,
                key=key,
                boundary=boundary,
                tree=tree,
                cmd_hash=cmd_hash,
                mode=rule.mode if rule is not None else "off",
                checks=_ordered(checks or [_no("trust-config", "a local record never counts")]),
                binding=binding,
                expected=expected,
            )
        stored = [
            name
            for name, data in (
                ("attestation", material.attestation),
                ("bundle", material.bundle),
                ("junit", material.junit),
            )
            if (None if data is None else _sha256(data)) != digests.get(name)
        ]
        checks.append(
            _no("stored-material", f"the retained {', '.join(stored)} is not the record's")
            if stored
            else _ok("stored-material")
        )
        checks.append(_ok("signed"))
        verified, more = self._verify(entry, rule, key, tree, cmd_hash, material)
        checks.extend(more)
        document = verified.attestation if verified is not None else _loads(material.attestation)
        if boundary == FINISH_EXACT:
            checks.append(
                _candidate_check(document, ledger, binding, purpose="gate", expect=candidate)
                if candidate is not None
                else _no("candidate", "the reader named no finish candidate (M, P, C, epic)")
            )
        elif boundary == RELEASE_EXACT:
            checks.append(
                _release_check(document, ledger, binding, purpose="gate", expect=release_commit)
                if release_commit is not None
                else _no("candidate", "the reader named no release commit (R)")
            )
        checks.extend(
            _document_checks(
                document,
                entry=entry,
                rule=rule,
                key=key,
                tree=tree,
                cmd_hash=cmd_hash,
                binding=binding,
                junit=material.junit,
            )
        )
        return TrustReport(
            entry=entry,
            key=key,
            boundary=boundary,
            tree=tree,
            cmd_hash=cmd_hash,
            mode=rule.mode,
            checks=_ordered(checks),
            binding=binding,
            verified=verified,
            material=material if verified is not None else None,
            expected=expected,
            ledger=ledger if boundary in EXACT_COLUMNS else None,
        )

    # ---- the offline verification --------------------------------------------------------

    def max_age(self, rule: ValidationTrustConfig) -> dt.timedelta:
        """The global TTL, shortened (never lengthened) by the entry's ``max_age``."""
        if rule.max_age is None:
            return self.ttl
        try:
            own = _TIMEDELTA.validate_python(rule.max_age)
        except ValidationError:
            return dt.timedelta(0)
        return min(self.ttl, own)

    def _verify(
        self,
        entry: BackendEntry,
        rule: ValidationTrustConfig,
        key: str,
        tree: str,
        cmd_hash: str,
        material: RetainedMaterial,
        *,
        now: dt.datetime | None = None,
    ) -> tuple[VerifiedAttestation | None, list[TrustCheck]]:
        pinned = rule.pins.trusted_root_sha256
        root = self.material.trusted_root(pinned) if pinned else None
        if root is None:
            return None, [
                _no("trusted-root", "the pinned trusted root is not installed"),
                _not_evaluated("verified", "no trusted root"),
            ]
        max_age = self.max_age(rule)
        if max_age <= dt.timedelta(0):
            return None, [
                _ok("trusted-root"),
                _no("verified", "the entry's max_age leaves no acceptance window"),
            ]
        verifier = self.verifier_factory(entry.name, rule, root)
        result = verifier.verify(
            VerificationRequest(
                attestation=material.attestation,
                bundle=material.bundle,
                tree=tree,
                key=key,
                cmd_hash=cmd_hash,
                now=now if now is not None else self.clock(),
                max_age=max_age,
            )
        )
        if isinstance(result, Refusal):
            return None, [_ok("trusted-root"), _no("verified", f"{result.reason}: {result.detail}")]
        if not isinstance(result, VerifiedAttestation):
            return None, [_ok("trusted-root"), _no("verified", "the verifier answered nothing")]
        if result.attestation != _loads(material.attestation):
            return None, [
                _ok("trusted-root"),
                _no("verified", "the verified document is not the retained one"),
            ]
        return result, [_ok("trusted-root"), _ok("verified", f"signed at {result.signed_at}")]

    def with_recorder(self, recorder: AttestationRecorder | None) -> ConfiguredTrustPolicy:
        """This policy writing to ``recorder`` (``None``: record nothing)."""
        twin = copy.copy(self)
        twin.recorder = recorder
        return twin


#: The columns where a remote-red policy can take effect: the gate placements (Amendment RR.4).
#: ``release-exact`` never reruns a red locally, so the policy is never consulted there.
REMOTE_RED_COLUMNS: tuple[str, ...] = ("submit", "merge", FINISH_EXACT)


def inert_remote_red_notes(trust: Mapping[str, ValidationTrustConfig]) -> list[str]:
    """``bh doctor``'s notes for a remote-red policy that can never take effect (Amendment
    RR.1): ``fail`` on an entry that is not in ``mode: accept`` or accepts at none of
    ``submit``, ``merge`` and ``finish-exact``; an ``on_remote_red_keys`` override for a key not
    in ``accept_keys``; and ``fail`` for a leg-split key, which is never decided.  Inert, never
    refused: section 8's rollbacks must stay valid config whatever these fields say."""
    notes: list[str] = []
    for name in sorted(trust):
        rule = trust[name]
        safe = name if config_contracts.routing_name_is_safe(name) else "<name>"
        where = f"work.validation_trust.{safe}"
        failing = sorted(
            key
            for key in {*rule.accept_keys, *rule.on_remote_red_keys}
            if rule.remote_red_policy(key) == "fail"
        )
        if not failing and rule.on_remote_red != "fail":
            continue
        columns = [column for column in rule.accept_at if column in REMOTE_RED_COLUMNS]
        if rule.mode != "accept" or not columns:
            notes.append(
                f"{where} sets on_remote_red fail but accepts at no gate column (mode "
                f"{rule.mode}, accept_at {list(rule.accept_at)}): no remote red reaches a gate "
                "there, so the policy is never consulted (trust ADR Amendment RR.1; inert, not "
                "refused)"
            )
            continue
        outside = sorted(key for key in rule.on_remote_red_keys if key not in rule.accept_keys)
        if outside:
            notes.append(
                f"{where}.on_remote_red_keys names {outside}, not in accept_keys: those keys "
                "never reach a gate on this entry (trust ADR Amendment RR.1; inert, not refused)"
            )
        legs = sorted(key for key in failing if key in remote_red.LEG_SPLIT_KEYS)
        if legs:
            notes.append(
                f"{where}: on_remote_red fail for the leg-split key(s) {legs} is inert: a "
                "leg-split key's red is never decided, so it always reruns locally (trust ADR "
                'Amendment RR, "Terms added"; inert, not refused)'
            )
    return notes


def keyless_factory(*, repo: str | Path, integration_branch: str) -> VerifierFactory:
    """The production :data:`VerifierFactory`: :class:`KeylessVerifier` with config pins."""

    def build(name: str, rule: ValidationTrustConfig, trusted_root: bytes) -> AttestationVerifier:
        return KeylessVerifier.from_trust_config(
            name,
            rule,
            trusted_root=trusted_root,
            repo=repo,
            integration_branch=integration_branch,
        )

    return build


# ---- the document checks ----------------------------------------------------------------------


def _parsed(value: object) -> dict | None:
    try:
        return parse_remote_attestation(value)
    except (RemoteAttestationError, TypeError, KeyError):
        return None


def _loads(data: bytes) -> dict | None:
    try:
        return _parsed(json.loads(data))
    except (ValueError, RecursionError):
        return None


_DOCUMENT_CHECKS = (
    "run-binding",
    "request-binding",
    "green",
    "shards",
    "junit",
    "fence",
    "cache",
    "runner",
)


def _document_checks(
    document: Mapping | None,
    *,
    entry: BackendEntry,
    rule: ValidationTrustConfig,
    key: str,
    tree: str,
    cmd_hash: str,
    binding: Binding,
    junit: bytes | None,
) -> list[TrustCheck]:
    """The conditions read from the (verified) document, every one evaluated."""
    if document is None:
        return [_not_evaluated(name, "no valid attestation") for name in _DOCUMENT_CHECKS]
    try:
        return [
            _run_binding(document, binding),
            _request_binding(document, entry, key, tree, cmd_hash, binding),
            _green(document),
            _shards(document),
            _junit(document, junit),
            _fence(document, rule, key),
            _cache(document, rule),
            _runner(document),
        ]
    except (KeyError, TypeError, AttributeError):  # a document the schema did not vouch for
        return [_not_evaluated(name, "the attestation is malformed") for name in _DOCUMENT_CHECKS]


def _run_binding(document: Mapping, binding: Binding) -> TrustCheck:
    workflow = document["workflow"]
    if binding.run_id is None or binding.run_attempt is None:
        return _no("run-binding", "the route ledger's run has no run id")
    expected = (
        binding.repository,
        binding.run_id,
        binding.run_attempt,
        run_url(binding.repository, binding.run_id),
    )
    signed = (
        workflow["repository"],
        workflow["run_id"],
        workflow["run_attempt"],
        workflow["run_url"],
    )
    if signed != expected:
        return _no(
            "run-binding",
            f"the attestation was signed by run {workflow['run_id']} attempt "
            f"{workflow['run_attempt']}, not the route ledger's run {binding.run_id} attempt "
            f"{binding.run_attempt}",
        )
    return _ok("run-binding")


def _request_binding(
    document: Mapping, entry: BackendEntry, key: str, tree: str, cmd_hash: str, binding: Binding
) -> TrustCheck:
    request, candidate, producer = document["request"], document["candidate"], document["producer"]
    for name, signed, expected in (
        ("producer.backend", producer["backend"], entry.name),
        ("producer.type", producer["type"], entry.type),
        ("candidate.tree", candidate["tree"], tree),
        ("candidate.tree (run ref)", candidate["tree"], binding.tree),
        ("candidate.commit", candidate["commit"], binding.commit),
        ("request.bead", request["bead"], binding.bead),
        ("request.wrapper", request["wrapper"], binding.wrapper),
        ("request.corr", request["corr"], binding.corr),
        ("key", document["key"], key),
        ("cmd_hash", document["cmd_hash"], cmd_hash),
    ):
        if expected is None or signed != expected:
            return _no("request-binding", f"{name} is not the client's dispatch")
    if not is_object_id(binding.wrapper):
        return _no("request-binding", "the dispatch has no wrapper commit")
    return _ok("request-binding")


def _green(document: Mapping) -> TrustCheck:
    if document["outcome"] != "pass" or document["exit_code"] != 0 or document["problems"]:
        return _no(
            "green",
            f"outcome {document['outcome']!r}, exit {document['exit_code']!r}, "
            f"{len(document['problems'])} problem(s): a remote red never counts and never blocks",
        )
    return _ok("green")


def _indexes_exact(items: Iterable[Mapping], count: int) -> bool:
    return sorted(item["index"] for item in items) == list(range(1, count + 1))


def _shards(document: Mapping) -> TrustCheck:
    shards = document["shards"]
    count = shards["count"]
    if not shards["reconciled"]:
        return _no("shards", "the shards did not reconcile")
    if count > 1 and not shards["disjoint"]:
        return _no("shards", "the shards are not disjoint")
    if len(shards["verdict_sha256"]) != count:
        return _no("shards", f"{len(shards['verdict_sha256'])} shard verdict digests, not {count}")
    for section in ("fence", "runner", "cache"):
        if not _indexes_exact(document[section]["shards"], count):
            return _no("shards", f"{section}.shards does not name every shard 1..{count} once")
    return _ok("shards", f"{count} shard(s)")


def _junit(document: Mapping, report: bytes | None) -> TrustCheck:
    junit = document["junit"]
    if not junit["expected"]:
        return _ok("junit", "no JUnit report expected")
    if junit["sha256"] is None:
        return _no("junit", "a JUnit report was expected but the attestation has no digest")
    if junit["tests"] < 1 or junit["skipped"] >= junit["tests"]:
        return _no("junit", "the key is vacuous: no test ran, or every test was skipped")
    if report is None:
        return _no("junit", "the retained merged JUnit report cannot be read")
    if _sha256(report) != junit["sha256"]:
        return _no("junit", "the retained merged JUnit report is not the signed digest")
    return _ok("junit", f"{junit['tests']} test(s)")


def _fence(document: Mapping, rule: ValidationTrustConfig, key: str) -> TrustCheck:
    fence = document["fence"]
    allowed = set(rule.fence_mechanisms)
    state = fence["state"]
    if state == "fenced":
        mechanisms = set(fence["mechanisms"])
        bad = [
            shard["index"]
            for shard in fence["shards"]
            if shard["state"] != "fenced" or shard["mechanism"] not in allowed
        ]
        if not mechanisms or not mechanisms <= allowed or bad:
            return _no(
                "fence",
                "a fence mechanism is not in fence_mechanisms, or a shard is not fenced",
            )
        return _ok("fence", f"fenced by {', '.join(sorted(mechanisms))}")
    if state == "not-applicable":
        if key not in rule.fence_exempt_keys:
            return _no("fence", f"key {key!r} reports no fenced leg but is not fence-exempt")
        if any(shard["state"] != "not-applicable" for shard in fence["shards"]):
            return _no("fence", "a shard of a fence-exempt key reports another state")
        return _ok("fence", "fence-exempt key")
    return _no("fence", f"the run was {state}: an unfenced remote run is advisory, always")


#: The shard cache modes that count (condition 9; trust ADR Amendment LC, LC.3).  ``save`` and
#: ``restore-unverified`` stay advisory, under every authority mode.
COUNTING_CACHE_MODES = ("none", "restore-verified")


def _cache(document: Mapping, rule: ValidationTrustConfig) -> TrustCheck:
    """Condition 9 with Amendment LC (LC.3): every shard ``none``, or ``restore-verified``
    with at least one recorded seed manifest digest, and the latter only while the entry pins a
    ``seed_identity``.

    The manifest digests are recorded by the validator's own leg step
    (``scripts/validate_leg_seed.py``), which verified each seed's signature under the pinned
    trusted root and ``seed_identity`` and recomputed the restored content's digest BEFORE the
    leg ran candidate code; the validator digest is allow-listed and the attestation is signed,
    so the record is the validator's, not the candidate's.  Removing ``seed_identity`` (LC.5)
    stops every ``restore-verified`` record counting, at ingest and at every re-verification."""
    cache = document["cache"]
    if cache["signer"] != "none":
        return _no("cache", f"the signing job's cache mode is {cache['signer']!r}, not none")
    modes = {shard["mode"] for shard in cache["shards"]}
    advisory = sorted(modes - set(COUNTING_CACHE_MODES))
    if advisory:
        return _no(
            "cache",
            f"a shard's cache mode is {advisory}: only none and restore-verified count (LC.3)",
        )
    if "restore-verified" in modes:
        if not rule.pins.seed_identity:
            return _no(
                "cache",
                "a shard restored a seed but no seed_identity is pinned: only none counts (LC.5)",
            )
        if any(
            shard["mode"] == "restore-verified" and not shard["manifests"]
            for shard in cache["shards"]
        ):
            return _no("cache", "a restore-verified shard records no seed manifest digest")
        return _ok("cache", "none, or a restore verified against a signed seed manifest")
    return _ok("cache")


def _runner(document: Mapping) -> TrustCheck:
    runner = document["runner"]
    environments = [runner["signer"]["environment"]] + [
        shard["environment"] for shard in runner["shards"]
    ]
    if any(environment != GITHUB_HOSTED for environment in environments):
        return _no("runner", "a job did not run on a GitHub-hosted runner")
    return _ok("runner")


def _shard_verdicts_check(document: Mapping | None, key: str, result: RemoteResult) -> TrustCheck:
    """The fetched shard verdicts of ``key`` pass and are exactly the attestation's shards."""
    if document is None:
        return _not_evaluated("shard-verdicts", "no valid attestation")
    try:
        count = document["shards"]["count"]
    except (KeyError, TypeError):
        return _not_evaluated("shard-verdicts", "the attestation is malformed")
    mine = [verdict for verdict in result.verdicts if verdict.shard.key == key]
    if not mine:
        return _no("shard-verdicts", "no shard verdict of the key was fetched")
    if any(verdict.shard.count != count for verdict in mine):
        return _no("shard-verdicts", f"a fetched shard was planned for another count than {count}")
    aggregate = aggregate_key(result.ref, KeyRequest(key, count), mine)
    if aggregate.outcome != "pass":
        reasons = "; ".join(aggregate.reasons) or aggregate.outcome
        return _no("shard-verdicts", f"the fetched shards are {aggregate.outcome}: {reasons}"[:500])
    return _ok("shard-verdicts")


# ---- finish-exact (Amendment S1B) ------------------------------------------------------------


def _completed_at(attestation: Mapping | None) -> dt.datetime | None:
    """The run's completion as the signing job wrote it (``created_at``, written just before
    it signs), or ``None`` when it cannot be read.  Read before verification; the same bytes
    are then verified at this instant, so a shadow evaluation that passes ``verified`` has an
    authenticated anchor."""
    if not isinstance(attestation, Mapping):
        return None
    value = attestation.get("created_at")
    if not isinstance(value, str):
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(dt.UTC)


def _column_check(boundary: str, recorded: str | None) -> TrustCheck:
    """F2 / R2 at use: only an exact-column record counts at that same column, and it counts
    nowhere else: a ``finish-exact`` record never counts at ``release-exact`` or the reverse."""
    if boundary in EXACT_COLUMNS and recorded == boundary:
        return _ok("column", f"attested at {boundary}")
    return _no(
        "column",
        f"a record attested at {recorded or 'an unknown column'} never counts at {boundary}: "
        f"no verdict moves into or out of {FINISH_EXACT} or {RELEASE_EXACT}",
    )


def _candidate_check(
    document: Mapping | None,
    ledger: LedgerFacts | None,
    binding: Binding,
    *,
    purpose: str,
    expect: FinishCandidate | None = None,
) -> TrustCheck:
    """F1: the run is the finish's own run for its M (module docstring).  ``expect`` is a
    reader's own candidate at use (``None`` at return time, where the ledger is the client's
    own record of the finish it is running)."""
    if ledger is None:
        return _no("candidate", "no route ledger entry facts for the run")
    if ledger.boundary != FINISH_EXACT:
        return _no("candidate", f"the route ledger entry's boundary is {ledger.boundary!r}")
    if ledger.purpose != purpose:
        return _no(
            "candidate", f"the route ledger entry's purpose is {ledger.purpose!r}, not {purpose!r}"
        )
    found = ledger.candidate
    if found is None:
        return _no("candidate", "the route ledger entry does not name M, P and C")
    if found.merge != binding.commit:
        return _no("candidate", "the run's candidate commit is not the finish's M")
    if found.epic != binding.bead:
        return _no("candidate", "the run's bead is not the epic the finish lands")
    if expect is not None and expect != found:
        return _no("candidate", "the record names another finish candidate than this finish")
    if document is None:
        return _not_evaluated("candidate", "no valid attestation")
    try:
        signed_commit = document["candidate"]["commit"]
        signed_bead = document["request"]["bead"]
    except (KeyError, TypeError):
        return _not_evaluated("candidate", "the attestation is malformed")
    if signed_commit != found.merge:
        return _no("candidate", "the signed candidate.commit is not M")
    if signed_bead != found.epic:
        return _no("candidate", "the signed request.bead is not the epic")
    return _ok("candidate", f"M {found.merge[:12]} of {found.epic}")


def _release_check(
    document: Mapping | None,
    ledger: LedgerFacts | None,
    binding: Binding,
    *,
    purpose: str,
    expect: str | None = None,
) -> TrustCheck:
    """R1: the run is the release preflight's own run for its R (module docstring).  The route
    ledger entry's boundary is ``release-exact`` and its purpose the caller's; the run's commit
    (the ledger's :class:`RunRef`, computed from local git) is R, and the run's bead and the
    signed ``request.bead`` are R's release label.  ``expect`` is the reader's own R at use
    (``None`` at return time, where the ledger is the client's own record of the run)."""
    if ledger is None:
        return _no("candidate", "no route ledger entry facts for the run")
    if ledger.boundary != RELEASE_EXACT:
        return _no("candidate", f"the route ledger entry's boundary is {ledger.boundary!r}")
    if ledger.purpose != purpose:
        return _no(
            "candidate", f"the route ledger entry's purpose is {ledger.purpose!r}, not {purpose!r}"
        )
    if not is_object_id(binding.commit):
        return _no("candidate", "the run's candidate commit is not an object id")
    label = release_label(binding.commit)
    if ledger.bead != label or binding.bead != label:
        return _no("candidate", "the run's bead is not the release label of its commit")
    if expect is not None and expect != binding.commit:
        return _no("candidate", "the record names another commit than the release R")
    if document is None:
        return _not_evaluated("candidate", "no valid attestation")
    try:
        signed_commit = document["candidate"]["commit"]
        signed_bead = document["request"]["bead"]
    except (KeyError, TypeError):
        return _not_evaluated("candidate", "the attestation is malformed")
    if signed_commit != binding.commit:
        return _no("candidate", "the signed candidate.commit is not R")
    if signed_bead != label:
        return _no("candidate", "the signed request.bead is not R's release label")
    return _ok("candidate", f"R {binding.commit[:12]} ({label})")


def _ordered(checks: Iterable[TrustCheck]) -> tuple[TrustCheck, ...]:
    order = {name: index for index, (name, _condition) in enumerate(CHECKS)}
    return tuple(sorted(checks, key=lambda check: order[check.name]))
