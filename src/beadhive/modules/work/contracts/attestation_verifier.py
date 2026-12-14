"""The offline verifier port: is this signed key attestation genuine? (trust ADR section 5).

The trust seam (``contracts.trust_seam``) asks one question of a signed run's retained material,
at ingest and again at every use: does the bundle verify offline under the entry's pins, does the
signed ``remote-attestation-v1`` document agree with its certificate and name exactly what the
client asked for, and is its validator one the operator allow-listed?
:class:`AttestationVerifier` is that question.  It answers :class:`VerifiedAttestation` or a
:class:`~..domain.keyless_policy.Refusal` naming one
:data:`~..domain.keyless_policy.REFUSAL_REASONS` code; it never raises on bad material.

A verification is not an acceptance.  A verified attestation may still be red, unfenced, stale
against a stricter column or outside ``accept_keys``: those are the seam's section 1 conditions.
The verifier answers only for authenticity, identity, freshness under the TTL it is given, and
the validator.

Adapters: ``application.keyless_verifier.KeylessVerifier`` (``gh-actions``, Sigstore keyless).
The pinned-key adapter (``gitea-act``) is a later molecule.

Standard library and the work domain only.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from ..domain.keyless_policy import REFUSAL_REASONS, CertificateClaims, Refusal
from ..domain.remote_validation import is_name, is_object_id
from ..domain.validator_digest import ValidatorDigest

__all__ = [
    "FUTURE_SKEW",
    "REFUSAL_REASONS",
    "AttestationVerifier",
    "Refusal",
    "RefusingVerifier",
    "VerificationRequest",
    "VerificationResult",
    "VerifiedAttestation",
]

#: How far in the future a signed time may be before it is refused (trust ADR condition 10).
FUTURE_SKEW = dt.timedelta(minutes=5)

_CMD_HASH_CHARS = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class VerificationRequest:
    """One verification: the retained material and the client's own expectations.

    ``attestation`` is the exact signed file's bytes (its sha256 must be a subject of the
    signed statement) and ``bundle`` the retained Sigstore bundle's bytes.  ``tree`` is the
    client's tree from the run's ``RunRef``, ``key`` the attest key and ``cmd_hash`` the hash
    of its command in the local catalog: none of them is ever read from the document.  ``now``
    is the caller's clock (timezone-aware) and ``max_age`` the TTL already shortened by the
    entry's ``max_age``; the signed time is the transparency log's, never ``created_at``.
    """

    attestation: bytes
    bundle: bytes
    tree: str
    key: str
    cmd_hash: str
    now: dt.datetime
    max_age: dt.timedelta

    def __post_init__(self) -> None:
        if not isinstance(self.attestation, bytes) or not isinstance(self.bundle, bytes):
            raise TypeError("VerificationRequest attestation and bundle must be bytes")
        if not is_object_id(self.tree):
            raise ValueError(f"VerificationRequest tree is not a git object id: {self.tree!r}")
        if not is_name(self.key):
            raise ValueError(f"VerificationRequest key is not a key name: {self.key!r}")
        if not (
            isinstance(self.cmd_hash, str)
            and len(self.cmd_hash) == 16
            and set(self.cmd_hash) <= _CMD_HASH_CHARS
        ):
            raise ValueError("VerificationRequest cmd_hash must be 16 lowercase hex digits")
        if not isinstance(self.now, dt.datetime) or self.now.tzinfo is None:
            raise ValueError("VerificationRequest now must be a timezone-aware datetime")
        if not isinstance(self.max_age, dt.timedelta) or self.max_age <= dt.timedelta(0):
            raise ValueError("VerificationRequest max_age must be a positive timedelta")


@dataclass(frozen=True)
class VerifiedAttestation:
    """A verified key attestation and what the attested record keeps (trust ADR section 6c).

    ``attestation`` is the parsed ``remote-attestation-v1`` document; ``certificate`` the
    signer's Fulcio claims; ``validator`` the digest recomputed from local git at
    ``buildSignerDigest``.  ``signature_format``, ``bundle_sha256``, ``rekor_log_index``,
    ``trusted_root_sha256`` and ``signed_at`` fill the record's ``signature`` object;
    ``verifier``, ``verifier_version`` and ``pins_digest`` its ``verification`` object
    (``verifier_version`` is the version of the code that verified, not a record schema).
    """

    attestation: Mapping
    certificate: CertificateClaims
    validator: ValidatorDigest
    signed_at: dt.datetime
    rekor_log_index: int
    bundle_sha256: str
    trusted_root_sha256: str
    pins_digest: str
    verifier: str
    signature_format: str = "sigstore-bundle"
    verifier_version: str = ""

    @property
    def verified(self) -> bool:
        return True


VerificationResult = VerifiedAttestation | Refusal


@runtime_checkable
class AttestationVerifier(Protocol):
    """The port (module docstring).  One instance verifies for one trust entry's pins."""

    def verify(self, request: VerificationRequest) -> VerificationResult:
        """Verify ``request`` offline; a :class:`Refusal` names the first failing check."""
        ...


@dataclass(frozen=True)
class RefusingVerifier:
    """A verifier that refuses everything with one ``refusal``: what a trust entry whose pins
    are incomplete builds, so an unset pin fails every verification instead of passing."""

    refusal: Refusal

    def verify(self, request: VerificationRequest) -> VerificationResult:
        return self.refusal
