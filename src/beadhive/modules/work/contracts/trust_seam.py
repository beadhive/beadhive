"""The trust seam: may a remote verdict count at a landing boundary? (trust ADR section 6).

The router (routing ADR D4, D10) and every boundary reader ask one question through one
protocol, :class:`TrustPolicy`, built per hive from that hive's effective config:

* ``counts(entry, key, boundary) -> bool`` -- the **static** check, used by the router's static
  route check and before a gate runs any key.  ``boundary`` is always
  :func:`~beadhive.modules.work.domain.landing_boundary.landing_boundary`'s answer, never a
  phase string.
* ``attest(entry, key, boundary, tree, cmd_hash, result) -> Accepted | Advisory`` -- at
  **return time**, after the client's route-ledger cross-check of ``producer.backend`` and
  ``producer.type``.  ``tree`` is the client's tree from the run's :class:`RunRef` (computed
  from local git when the request was built) and ``cmd_hash`` the hash of the key's command in
  the local catalog; neither is ever read from a verdict.  Only an :class:`Accepted` answer may
  be written to the attested store; :class:`Advisory` carries the reason.

The invariant every implementation keeps: ``counts`` is **true for every ``local`` entry at
every column in every hive** (with no trust entry: a ``local`` entry may not have one), so the
router's static check, which needs a ``local`` entry at ``finish``, holds under every trust
configuration.  The trust config, the section 2 acceptance table and condition 13 bound remote
types only.

:class:`AdvisoryOnly` answers ``counts`` with ``entry.type == "local"`` for every key and column,
and ``attest`` always with ``Advisory`` -- no remote verdict counts anywhere.  It stays the
answer of the real policy (``application.trust_policy.ConfiguredTrustPolicy``, bead
``bh-1f99cy``) under ``mode: off``, byte for byte.

Standard library and the work domain and contracts only.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from ..domain.landing_boundary import COLUMNS, Column, landing_boundary
from ..domain.remote_attestation import BACKEND_TYPES, REMOTE_BACKEND_TYPES, BackendType
from ..domain.remote_validation import is_name, is_object_id
from .remote_backend import RemoteVerdict, RunRef

__all__ = [
    "ADVISORY_ONLY_REASON",
    "BACKEND_TYPES",
    "COLUMNS",
    "DISPATCH_SHAPES",
    "IN_PROCESS",
    "REMOTE_BACKEND_TYPES",
    "REMOTE_DISPATCH_SHAPES",
    "Accepted",
    "Advisory",
    "AdvisoryOnly",
    "BackendEntry",
    "BackendType",
    "Column",
    "FinishCandidate",
    "LedgerFacts",
    "RemoteResult",
    "TrustDecision",
    "TrustPolicy",
    "check_identity",
    "landing_boundary",
]

#: A ``local`` entry's dispatch shape: the run happens in this host's broker.
IN_PROCESS = "in-process"
#: A remote entry's routing ``dispatch`` field (routing ADR D3): ``candidate-ref`` runs the
#: workflow from the candidate's ref (phase 1, never an attestation); ``main-with-input`` runs
#: it on the integration branch with the candidate as an input (phase 2).
REMOTE_DISPATCH_SHAPES = ("candidate-ref", "main-with-input")
DISPATCH_SHAPES = (IN_PROCESS, *REMOTE_DISPATCH_SHAPES)
#: The reason every :class:`AdvisoryOnly` ``attest`` answer carries.
ADVISORY_ONLY_REASON = "remote verdicts are advisory"

#: Types whose dispatch shape is fixed today; reserved types define their own shape later.
_SHAPED_REMOTE_TYPES = frozenset({"gh-actions", "gitea-act"})


@dataclass(frozen=True)
class BackendEntry:
    """What the router passes the seam, built from one routing entry (routing ADR D10).

    ``name`` is the routing entry's name (``work.validation_trust`` is keyed by it); ``type``
    one of :data:`BACKEND_TYPES`; ``dispatch_shape`` ``in-process`` for ``local``, the entry's
    ``dispatch`` (:data:`REMOTE_DISPATCH_SHAPES`) for ``gh-actions`` and ``gitea-act``.  The
    reserved types (``hyperqueue``, ``k8s-kueue``) bring their own shape name later.
    """

    name: str
    type: BackendType
    dispatch_shape: str

    def __post_init__(self) -> None:
        if not is_name(self.name):
            raise ValueError(f"BackendEntry name is not a name: {self.name!r}")
        if self.type not in BACKEND_TYPES:
            raise ValueError(f"BackendEntry type must be one of {BACKEND_TYPES}: {self.type!r}")
        if self.type == "local":
            if self.dispatch_shape != IN_PROCESS:
                raise ValueError(f"a local BackendEntry's dispatch_shape must be {IN_PROCESS!r}")
        elif self.type in _SHAPED_REMOTE_TYPES:
            if self.dispatch_shape not in REMOTE_DISPATCH_SHAPES:
                raise ValueError(
                    f"a {self.type} BackendEntry's dispatch_shape must be one of "
                    f"{REMOTE_DISPATCH_SHAPES}: {self.dispatch_shape!r}"
                )
        elif not is_name(self.dispatch_shape) or self.dispatch_shape == IN_PROCESS:
            raise ValueError(f"BackendEntry dispatch_shape is not a name: {self.dispatch_shape!r}")

    @classmethod
    def local(cls, name: str) -> BackendEntry:
        """A ``local`` entry named ``name`` (this host's broker)."""
        return cls(name=name, type="local", dispatch_shape=IN_PROCESS)

    @property
    def is_local(self) -> bool:
        return self.type == "local"


def _object_id_or_none(value: object) -> bool:
    return value is None or is_object_id(value)


@dataclass(frozen=True)
class FinishCandidate:
    """A finish candidate as the client built it (trust ADR Amendment S1B, "Terms added").

    ``epic`` is the top-level epic being finished, ``merge`` the commit id of M (the ``--no-ff``
    merge of ``container`` onto ``parent``), ``parent`` P (the integration branch's tip when the
    candidate was built) and ``container`` C (the container tip it lands).  Every value is
    computed from local git, never read from a verdict.
    """

    epic: str
    merge: str
    parent: str
    container: str

    def __post_init__(self) -> None:
        if not is_name(self.epic):
            raise ValueError(f"FinishCandidate epic is not a bead id: {self.epic!r}")
        if not all(is_object_id(v) for v in (self.merge, self.parent, self.container)):
            raise ValueError("FinishCandidate merge, parent and container must be object ids")


@dataclass(frozen=True)
class LedgerFacts:
    """What the client's route ledger recorded of a run's request (Amendment S1B, F1).

    ``boundary`` is the column the request was dispatched for (``None`` for an entry that
    predates it), ``purpose`` ``gate`` or ``shadow``, ``bead`` the request's bead, and
    ``merge`` / ``parent`` / ``container`` M, P and C for a ``finish-exact`` request (``None``
    otherwise).  The seam reads them only at ``finish-exact``.
    """

    boundary: str | None
    purpose: str
    bead: str
    merge: str | None = None
    parent: str | None = None
    container: str | None = None

    def __post_init__(self) -> None:
        if not all(_object_id_or_none(v) for v in (self.merge, self.parent, self.container)):
            raise ValueError("LedgerFacts merge, parent and container must be object ids or None")

    @property
    def candidate(self) -> FinishCandidate | None:
        """M, P and C with the bead as the epic, or ``None`` unless all three are recorded."""
        if self.merge is None or self.parent is None or self.container is None:
            return None
        if not is_name(self.bead):
            return None
        return FinishCandidate(self.bead, self.merge, self.parent, self.container)

    def to_json(self) -> dict:
        return {
            "boundary": self.boundary,
            "purpose": self.purpose,
            "bead": self.bead,
            "merge": self.merge,
            "parent": self.parent,
            "container": self.container,
        }

    @classmethod
    def from_json(cls, data: Mapping) -> LedgerFacts:
        values = {name: data.get(name) for name in ("merge", "parent", "container")}
        boundary = data.get("boundary")
        if not isinstance(boundary, str | None) or not all(
            isinstance(v, str | None) for v in values.values()
        ):
            raise ValueError("malformed ledger facts")
        return cls(
            boundary=boundary, purpose=str(data["purpose"]), bead=str(data["bead"]), **values
        )


@dataclass(frozen=True)
class RemoteResult:
    """What the router hands to ``attest``: the run and what ``fetch`` returned (routing D10).

    ``ref`` is the route ledger's :class:`RunRef`, whose ``tree`` and ``commit`` were computed
    from local git when the request was built.  ``verdicts`` are exactly what
    ``RemoteBackend.fetch(ref)`` returned: identity-checked, and for a sharded key reconciled or
    marked ``unreconciled``.  The signed shape adds the run's key ``attestation`` (the parsed
    ``remote-attestation-v1`` document) and the retained signature ``bundle`` file (trust ADR
    sections 5 and 6); both are ``None`` for an unsigned run.

    ``corr`` (added by ``bh-1f99cy``, additive: default ``None``) is the correlation id the
    client dispatched the run with (``dispatch_inputs``).  The real seam binds the signed
    ``request.corr`` to it, so a signed result without it never counts.  The exact signed bytes
    are the canonical text of ``attestation`` (``remote_attestation.attestation_text``, what the
    aggregate job writes) and the merged JUnit report is ``junit-<key>.xml`` beside ``bundle``
    in the downloaded ``attestation`` artifact (``application.trust_policy``).

    ``ledger`` (Amendment S1B, additive: default ``None``) is what the route ledger recorded of
    the request (:class:`LedgerFacts`).  The client's cross-check attaches it at
    ``finish-exact`` only, where F1 matches it; at every other column it stays ``None``.
    """

    ref: RunRef
    verdicts: tuple[RemoteVerdict, ...]
    attestation: Mapping | None = None
    bundle: Path | None = None
    corr: str | None = None
    ledger: LedgerFacts | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ref, RunRef):
            raise TypeError("RemoteResult ref must be a RunRef")
        if not isinstance(self.verdicts, tuple) or not all(
            isinstance(verdict, RemoteVerdict) for verdict in self.verdicts
        ):
            raise TypeError("RemoteResult verdicts must be a tuple of RemoteVerdict")
        if self.bundle is not None and self.attestation is None:
            raise ValueError("RemoteResult has a signature bundle but no attestation")
        if self.corr is not None and not isinstance(self.corr, str):
            raise TypeError("RemoteResult corr must be a string")
        if self.ledger is not None and not isinstance(self.ledger, LedgerFacts):
            raise TypeError("RemoteResult ledger must be LedgerFacts")

    @property
    def signed(self) -> bool:
        return self.attestation is not None and self.bundle is not None


def check_identity(key: str, boundary: str, tree: str, cmd_hash: str) -> None:
    """Raise ``ValueError`` unless ``key``, ``boundary``, ``tree`` and ``cmd_hash`` are the
    shapes an :class:`Accepted` names (every seam implementation checks them first)."""
    if not is_name(key):
        raise ValueError(f"attest key is not a key name: {key!r}")
    if boundary not in COLUMNS:
        raise ValueError(f"attest boundary must be one of {COLUMNS}: {boundary!r}")
    if not is_object_id(tree):
        raise ValueError(f"attest tree must be a 40/64-hex git object id: {tree!r}")
    if not (
        isinstance(cmd_hash, str)
        and len(cmd_hash) == 16
        and all(c in "0123456789abcdef" for c in cmd_hash)
    ):
        raise ValueError(f"attest cmd_hash must be 16 lowercase hex digits: {cmd_hash!r}")


@dataclass(frozen=True)
class Accepted:
    """``attest``'s answer when the run's verdict for ``key`` counts at ``boundary``.

    It names exactly what it vouches for: the client's ``tree`` and ``cmd_hash``, the ``entry``
    that ran the job, the ``key`` and the ``boundary``.  Only an ``Accepted`` result is written
    to the attested store, and a later reader re-checks ``counts`` and re-verifies at use.
    """

    entry: BackendEntry
    key: str
    boundary: Column
    tree: str
    cmd_hash: str

    def __post_init__(self) -> None:
        if self.entry.is_local:
            raise ValueError("a local entry's verdict is never an attestation of the seam")
        check_identity(self.key, self.boundary, self.tree, self.cmd_hash)

    @property
    def counts(self) -> bool:
        return True


@dataclass(frozen=True)
class Advisory:
    """``attest``'s answer when the run's verdict does not count; ``reason`` says why."""

    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("Advisory needs a non-empty reason")

    @property
    def counts(self) -> bool:
        return False


TrustDecision = Accepted | Advisory


@runtime_checkable
class TrustPolicy(Protocol):
    """The seam (module docstring).  Built per hive, from that hive's effective config."""

    def counts(self, entry: BackendEntry, key: str, boundary: Column) -> bool:
        """Static: may a gate verdict from ``entry`` for ``key`` count at ``boundary``?"""
        ...

    def attest(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
    ) -> TrustDecision:
        """At return time: does this run's result count?  ``Advisory`` carries the reason."""
        ...


class AdvisoryOnly:
    """The policy in force until the real one lands: no remote verdict counts, anywhere.

    ``counts`` is true for every ``local`` entry and false for every remote one, at every
    column and for every key; ``attest`` always answers ``Advisory(ADVISORY_ONLY_REASON)``.
    """

    def counts(self, entry: BackendEntry, key: str, boundary: Column) -> bool:
        if boundary not in COLUMNS:
            raise ValueError(f"counts boundary must be one of {COLUMNS}: {boundary!r}")
        return entry.type == "local"

    def attest(
        self,
        entry: BackendEntry,
        key: str,
        boundary: Column,
        tree: str,
        cmd_hash: str,
        result: RemoteResult,
    ) -> TrustDecision:
        check_identity(key, boundary, tree, cmd_hash)
        return Advisory(ADVISORY_ONLY_REASON)
