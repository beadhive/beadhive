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
    RemoteResult,
    TrustDecision,
    check_identity,
)
from ..domain.keyless_policy import GITHUB_HOSTED, Refusal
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
    "RETURN_TIME_CHECKS",
    "STATIC_CHECKS",
    "AttestationRecorder",
    "Binding",
    "ConfiguredTrustPolicy",
    "RetainedMaterial",
    "TrustCheck",
    "TrustMaterial",
    "TrustReport",
    "VerifierFactory",
    "accepting_columns",
    "keyless_factory",
    "retained_junit_path",
]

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
    ("signed", "1.4"),  # signed shape, bytes reproduce exactly
    ("trusted-root", "5"),  # the pinned trusted root is available
    ("verified", "1.4"),  # offline verification (1.4, 1.5, 1.6, 1.10, 1.11)
    ("run-binding", "1.3"),  # the signed run is the route ledger's run
    ("request-binding", "1.6"),  # corr, bead, wrapper, candidate, producer, key, cmd_hash
    ("green", "1.7"),  # pass, exit 0, no problems
    ("shards", "1.7"),  # every shard 1..N exactly once in every per-shard list
    ("shard-verdicts", "1.7"),  # the fetched shard verdicts pass (return time only)
    ("junit", "1.7"),  # digest of the retained merged report; not vacuous
    ("fence", "1.8"),  # fenced under the allow-list, or exempt
    ("cache", "1.9"),  # no cache candidate code could have written
    ("runner", "6b"),  # every environment github-hosted
    ("stored-material", "5"),  # at use: the retained bytes are the record's
)
#: The checks ``counts`` is: the static part of ``attest``.
STATIC_CHECKS: tuple[str, ...] = (
    "trust-config",
    "routed",
    "dispatch-shape",
    "mode",
    "accept-at",
    "accept-keys",
    "local-landing",
)
_CONDITION = dict(CHECKS)
#: The checks an accepted report must carry, by when it was evaluated: at return time
#: (``attest``) every check but ``stored-material``; at use (``reverify``) every check but
#: ``shard-verdicts`` (the shard verdicts were fetched at return time only).
RETURN_TIME_CHECKS: tuple[str, ...] = tuple(
    name for name, _condition in CHECKS if name != "stored-material"
)
AT_USE_CHECKS: tuple[str, ...] = tuple(
    name for name, _condition in CHECKS if name != "shard-verdicts"
)

#: ``work.landing`` / ``work.validation`` values under which a local run still stands before
#: the integration branch (condition 13): a positive list, so an unknown value fails closed.
_LOCAL_LANDING = frozenset({"local"})
_NOT_LOOSE = frozenset({"relaxed", "conservative"})
_TIMEDELTA = TypeAdapter(dt.timedelta)


def accepting_columns(entry_type: str, dispatch_shape: str) -> tuple[str, ...]:
    """The columns the section 2 table lets ``(type, shape)`` accept at (opt-in).

    THE one definition is ``config.contracts.TRUST_ACCEPT_COLUMNS``, read at call time: the
    config refuses an ``accept_at`` column outside it, and the seam counts at no column outside
    it, so an amendment that opens a column changes that one constant.  Every other cell is
    advisory (``candidate-ref``, ``local`` rows are not this function's: local always counts).
    """
    if (entry_type, dispatch_shape) not in ACCEPTING_SHAPES:
        return ()
    # ``finish-exact`` is configurable (Amendment S1B) but the seam counts nowhere at it until
    # the F1-F5 conditions are implemented (bh-1f99cy): an unimplemented column never counts.
    return tuple(c for c in config_contracts.TRUST_ACCEPT_COLUMNS if c != "finish-exact")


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
class TrustReport:
    """Every check ``attest`` (or :meth:`ConfiguredTrustPolicy.reverify`) evaluated.

    ``accepted`` only when the mode is ``accept``, every check holds and every ``expected``
    check name (:data:`RETURN_TIME_CHECKS` or :data:`AT_USE_CHECKS`) is among them: a check
    that was never evaluated is never a pass.  ``verified`` and ``material`` are set when the
    offline verification passed.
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
    expected: tuple[str, ...] = RETURN_TIME_CHECKS

    @property
    def failed(self) -> tuple[TrustCheck, ...]:
        return tuple(check for check in self.checks if not check.ok)

    @property
    def missing(self) -> tuple[str, ...]:
        """The ``expected`` check names this report does not carry."""
        present = {check.name for check in self.checks}
        return tuple(name for name in self.expected if name not in present)

    @property
    def accepted(self) -> bool:
        return (
            self.mode == "accept" and bool(self.expected) and not self.failed and not self.missing
        )

    @property
    def reason(self) -> str:
        failed = self.failed
        if not failed:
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
        return tuple(checks)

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
        it has no trust config, or is local): nothing to evaluate, nothing to record."""
        check_identity(key, boundary, tree, cmd_hash)
        if not isinstance(result, RemoteResult):
            raise TypeError("attest result must be a RemoteResult")
        if entry.is_local or self._mode(entry) == "off":
            return None
        rule = self.trust[entry.name]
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
            verified, more = self._verify(entry, rule, key, tree, cmd_hash, material)
            checks.extend(more)
            if verified is not None:
                document = verified.attestation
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
    ) -> TrustReport:
        """Re-check a stored attested record at use (module docstring).

        ``binding`` and ``digests`` (``attestation``, ``bundle``, ``junit`` sha256) are what the
        record kept at ingest; ``material`` the retained bytes read now.  Static checks with
        the reader's boundary first: a record that cannot count is not re-verified.
        """
        check_identity(key, boundary, tree, cmd_hash)
        static = self.static_checks(entry, key, boundary) if not entry.is_local else ()
        rule = self.trust.get(entry.name)
        checks = list(static)
        if entry.is_local or rule is None or not all(check.ok for check in static):
            return TrustReport(
                entry=entry,
                key=key,
                boundary=boundary,
                tree=tree,
                cmd_hash=cmd_hash,
                mode=rule.mode if rule is not None else "off",
                checks=_ordered(checks or [_no("trust-config", "a local record never counts")]),
                binding=binding,
                expected=AT_USE_CHECKS,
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
            expected=AT_USE_CHECKS,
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
                now=self.clock(),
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
            _cache(document),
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


def _cache(document: Mapping) -> TrustCheck:
    cache = document["cache"]
    if cache["signer"] != "none":
        return _no("cache", f"the signing job's cache mode is {cache['signer']!r}, not none")
    modes = {shard["mode"] for shard in cache["shards"]}
    if modes - {"none"}:
        # restore-verified needs a signed seed manifest; none exists yet (condition 9).
        return _no("cache", f"a shard's cache mode is {sorted(modes - {'none'})}: only none counts")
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


def _ordered(checks: Iterable[TrustCheck]) -> tuple[TrustCheck, ...]:
    order = {name: index for index, (name, _condition) in enumerate(CHECKS)}
    return tuple(sorted(checks, key=lambda check: order[check.name]))
