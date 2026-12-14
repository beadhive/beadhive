"""Offline Sigstore bundle verification against a pinned trusted root (trust ADR section 5).

The keyless adapter's cryptography, with ``cryptography`` (a core dependency) and the standard
library only: no ``sigstore`` package, no TUF refresh, no Rekor or Fulcio call, and no network
module imported at all.  Everything it trusts comes from the caller's pinned
``trusted_root.jsonl`` bytes (``gh attestation trusted-root``; the pin is its sha256 in config),
so it gives the same answer on an air-gapped host as on a connected one.

For one ``application/vnd.dev.sigstore.bundle.v0.3+json`` bundle holding a DSSE envelope (what
``actions/attest-build-provenance`` writes), :func:`verify_bundle` checks, failing closed at the
first problem with its own :data:`~..domain.keyless_policy.REFUSAL_REASONS` code:

1. **The transparency-log entry** (exactly one; ``tlog-*``): a ``dsse`` ``0.0.1`` entry from a
   log the root trusts, valid at its integrated time; the log's signed entry timestamp over
   ``{body, integratedTime, logID, logIndex}`` (so the integrated time is the log's, not the
   signer's); the RFC 9162 inclusion proof from the entry's leaf hash to the proof's root; the
   checkpoint, signed by the same log key, naming that root and tree size; and the entry body
   bound to this bundle: its payload hash and its one signature and verifier certificate equal
   the envelope's.
2. **The certificate** (``certificate-chain``, ``certificate-usage``, ``certificate-sct``): the
   leaf chains to a Fulcio authority of the root valid at the integrated time, the whole chain
   valid at that instant; it is an end-entity code-signing certificate; and at least one
   embedded signed certificate timestamp verifies against a CT log of the root.
3. **The signature** (``signature``): the envelope's one DSSE signature verifies, over the
   pre-authentication encoding, with the leaf's key.
4. **The statement** (``statement``): an in-toto v1 statement.

The answer, :class:`VerifiedBundle`, carries the statement, the leaf's Fulcio claims and the
log's integrated time.  Pins, subjects and freshness are the caller's
(``application.keyless_verifier``).

Malformed material never raises anything but :class:`VerificationRefusal`: every field is
type-checked before it is read, integers are ASCII digits within bounds, and
:func:`verify_bundle` and :func:`parse_trusted_root` turn anything left over into
``bundle-malformed`` / ``trusted-root-malformed`` without echoing the input.

Residual: Rekor v2 entries (``dsse`` ``0.0.2``, no signed entry timestamp, the signing time
from an RFC 3161 timestamp authority) are not verified here; such a bundle refuses with
``tlog-entry`` until a later adapter reads them, so it fails closed rather than passing.
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.certificate_transparency import Version as SctVersion
from cryptography.x509.oid import ExtendedKeyUsageOID
from cryptography.x509.verification import (
    Criticality,
    ExtensionPolicy,
    PolicyBuilder,
    Store,
    VerificationError,
)

from ..domain.keyless_policy import (
    IN_TOTO_PAYLOAD_TYPE,
    IN_TOTO_STATEMENT_V1,
    CertificateClaims,
    VerificationRefusal,
)

__all__ = [
    "BUNDLE_MEDIA_TYPES",
    "TRUSTED_ROOT_MEDIA_TYPE",
    "LogKey",
    "TrustedRoot",
    "VerifiedBundle",
    "certificate_claims",
    "parse_trusted_root",
    "verify_bundle",
]

#: The bundle media types accepted: v0.3 only (a single leaf certificate, not a chain).
BUNDLE_MEDIA_TYPES = frozenset(
    {
        "application/vnd.dev.sigstore.bundle.v0.3+json",
        "application/vnd.dev.sigstore.bundle+json;version=0.3",
    }
)
TRUSTED_ROOT_MEDIA_TYPE = "application/vnd.dev.sigstore.trustedroot+json;version=0.1"

_FULCIO_OID = "1.3.6.1.4.1.57264.1."
_CLAIM_OIDS = {
    "issuer": "8",
    "build_signer_uri": "9",
    "build_signer_digest": "10",
    "runner_environment": "11",
    "source_repository_uri": "12",
    "source_repository_digest": "13",
    "source_repository_ref": "14",
    "source_repository_identifier": "15",
    "build_trigger": "20",
    "run_invocation_uri": "21",
}
_DSSE_KIND = ("dsse", "0.0.1")
_MAX_BUNDLE_BYTES = 1 << 20
_MAX_PROOF_HASHES = 64
#: Rekor's integers are int64; the integrated time must also be a representable instant.
_MAX_INT64 = (1 << 63) - 1
_MAX_INTEGRATED_TIME = 253402300799  # 9999-12-31T23:59:59Z
_MAX_INT_DIGITS = 19
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


# ---- the trusted root ------------------------------------------------------------------------


@dataclass(frozen=True)
class LogKey:
    """A transparency or CT log's public key, valid from ``start`` to ``end`` (open if None)."""

    key_id: bytes
    public_key: object
    start: dt.datetime
    end: dt.datetime | None

    def valid_at(self, when: dt.datetime) -> bool:
        return self.start <= when and (self.end is None or when <= self.end)


@dataclass(frozen=True)
class _Authority:
    chain: tuple[x509.Certificate, ...]  # leaf-side first, the self-signed root last
    start: dt.datetime
    end: dt.datetime | None

    def valid_at(self, when: dt.datetime) -> bool:
        return self.start <= when and (self.end is None or when <= self.end)


@dataclass(frozen=True)
class TrustedRoot:
    """The Fulcio authorities, Rekor logs and CT logs of a pinned ``trusted_root.jsonl``."""

    authorities: tuple[_Authority, ...]
    tlogs: Mapping[bytes, LogKey]
    ctlogs: Mapping[bytes, LogKey]


def _refuse(reason: str, detail: str) -> VerificationRefusal:
    return VerificationRefusal(reason, detail)


def _mapping(value: object) -> Mapping:
    """``value`` when it is a JSON object, else an empty one (so a lookup finds nothing)."""
    return value if isinstance(value, Mapping) else {}


def _time(value: object, what: str) -> dt.datetime:
    if not isinstance(value, str):
        raise _refuse("trusted-root-malformed", f"{what} is not an RFC 3339 time")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise _refuse("trusted-root-malformed", f"{what} is not an RFC 3339 time") from None
    if parsed.tzinfo is None:
        raise _refuse("trusted-root-malformed", f"{what} has no time zone")
    return parsed.astimezone(dt.UTC)


def _window(item: Mapping, what: str) -> tuple[dt.datetime, dt.datetime | None]:
    window = item.get("validFor")
    if not isinstance(window, Mapping) or "start" not in window:
        raise _refuse("trusted-root-malformed", f"{what} has no validFor.start")
    end = window.get("end")
    return _time(window["start"], what), None if end is None else _time(end, what)


def _b64(value: object, reason: str, what: str) -> bytes:
    if not isinstance(value, str):
        raise _refuse(reason, f"{what} is not base64 text")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise _refuse(reason, f"{what} is not base64") from None


def _log_keys(items: object, what: str) -> dict[bytes, LogKey]:
    keys: dict[bytes, LogKey] = {}
    if not isinstance(items, list):
        return keys
    for item in items:
        if not isinstance(item, Mapping):
            raise _refuse("trusted-root-malformed", f"a {what} entry is not an object")
        key_id = _b64(
            _mapping(item.get("logId")).get("keyId"), "trusted-root-malformed", f"{what} id"
        )
        public = item.get("publicKey")
        if not isinstance(public, Mapping):
            raise _refuse("trusted-root-malformed", f"a {what} entry has no publicKey")
        raw = _b64(public.get("rawBytes"), "trusted-root-malformed", f"{what} key")
        try:
            key = serialization.load_der_public_key(raw)
        except (ValueError, UnsupportedAlgorithm):
            raise _refuse("trusted-root-malformed", f"a {what} key is not DER") from None
        start, end = _window(public, f"{what} key")
        keys[key_id] = LogKey(key_id=key_id, public_key=key, start=start, end=end)
    return keys


def parse_trusted_root(data: bytes) -> TrustedRoot:
    """Parse ``trusted_root.jsonl`` (one trusted-root JSON document per line, or a single one).

    Every document's authorities and logs are trusted together, as ``gh attestation verify
    --custom-trusted-root`` does.  Raises :class:`VerificationRefusal` with
    ``trusted-root-malformed`` on anything it cannot read, and nothing else.
    """
    try:
        return _parse_trusted_root(data)
    except VerificationRefusal:
        raise
    except Exception:  # malformed material must refuse, never raise
        raise _refuse("trusted-root-malformed", "the trusted root could not be read") from None


def _parse_trusted_root(data: bytes) -> TrustedRoot:
    if not isinstance(data, bytes):
        raise _refuse("trusted-root-malformed", "the trusted root is not bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _refuse("trusted-root-malformed", "the trusted root is not UTF-8") from None
    documents = []
    for line in text.splitlines():
        if line.strip():
            try:
                documents.append(json.loads(line))
            except (ValueError, RecursionError):
                raise _refuse("trusted-root-malformed", "a trusted root line is not JSON") from None
    if not documents:
        raise _refuse("trusted-root-malformed", "the trusted root is empty")
    authorities: list[_Authority] = []
    tlogs: dict[bytes, LogKey] = {}
    ctlogs: dict[bytes, LogKey] = {}
    for document in documents:
        if (
            not isinstance(document, Mapping)
            or document.get("mediaType") != TRUSTED_ROOT_MEDIA_TYPE
        ):
            raise _refuse("trusted-root-malformed", "a document is not a v0.1 trusted root")
        authority_items = document.get("certificateAuthorities") or []
        if not isinstance(authority_items, list):
            raise _refuse("trusted-root-malformed", "certificateAuthorities is not a list")
        for item in authority_items:
            if not isinstance(item, Mapping):
                raise _refuse("trusted-root-malformed", "a certificate authority is not an object")
            certificates = _mapping(item.get("certChain")).get("certificates")
            if not isinstance(certificates, list) or not certificates:
                raise _refuse("trusted-root-malformed", "a certificate authority has no chain")
            try:
                chain = tuple(
                    x509.load_der_x509_certificate(
                        _b64(
                            _mapping(c).get("rawBytes"),
                            "trusted-root-malformed",
                            "an authority certificate",
                        )
                    )
                    for c in certificates
                )
            except ValueError:
                raise _refuse(
                    "trusted-root-malformed", "an authority certificate is not DER"
                ) from None
            start, end = _window(item, "a certificate authority")
            authorities.append(_Authority(chain=chain, start=start, end=end))
        tlogs.update(_log_keys(document.get("tlogs"), "tlog"))
        ctlogs.update(_log_keys(document.get("ctlogs"), "ctlog"))
    return TrustedRoot(authorities=tuple(authorities), tlogs=tlogs, ctlogs=ctlogs)


# ---- signatures ------------------------------------------------------------------------------


def _verify_signature(public_key: object, signature: bytes, data: bytes) -> bool:
    """ECDSA (SHA-256 on P-256, SHA-384 on P-384) or Ed25519; any other key never verifies."""
    try:
        if isinstance(public_key, ec.EllipticCurvePublicKey):
            digest = {"secp256r1": hashes.SHA256(), "secp384r1": hashes.SHA384()}.get(
                public_key.curve.name
            )
            if digest is None:
                return False
            public_key.verify(signature, data, ec.ECDSA(digest))
        elif isinstance(public_key, ed25519.Ed25519PublicKey):
            public_key.verify(signature, data)
        else:
            return False
    except InvalidSignature:
        return False
    return True


# ---- the transparency-log entry --------------------------------------------------------------


def _int(value: object, reason: str, what: str, *, maximum: int = _MAX_INT64) -> int:
    """A non-negative integer up to ``maximum``: a JSON number, or ASCII decimal digits (the
    protobuf JSON form of an int64); a bool, a non-ASCII digit or an overlong string refuses."""
    if (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_INT_DIGITS
        and value.isascii()
        and value.isdigit()
    ):
        number = int(value)
    elif type(value) is int:
        number = value
    else:
        raise _refuse(reason, f"{what} is not an integer")
    if not 0 <= number <= maximum:
        raise _refuse(reason, f"{what} is out of range")
    return number


def _envelope_signature(envelope: Mapping) -> bytes:
    """The DSSE envelope's one signature: exactly one, an object with base64 ``sig``."""
    signatures = envelope.get("signatures")
    if (
        not isinstance(signatures, list)
        or len(signatures) != 1
        or not isinstance(signatures[0], Mapping)
    ):
        raise _refuse("bundle-malformed", "the envelope must hold exactly one signature")
    return _b64(signatures[0].get("sig"), "bundle-malformed", "the envelope signature")


def _hash_children(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _inclusion_root(index: int, size: int, leaf: bytes, proof: Sequence[bytes]) -> bytes:
    """RFC 9162 section 2.1.3.2: the root an inclusion proof computes, or a refusal."""
    if index >= size:
        raise _refuse("tlog-inclusion", "the inclusion proof's index is outside its tree")
    fn, sn, node = index, size - 1, leaf
    for sibling in proof:
        if sn == 0:
            raise _refuse("tlog-inclusion", "the inclusion proof is too long")
        if fn & 1 or fn == sn:
            node = _hash_children(sibling, node)
            if not fn & 1:
                while fn and not fn & 1:
                    fn >>= 1
                    sn >>= 1
        else:
            node = _hash_children(node, sibling)
        fn >>= 1
        sn >>= 1
    if sn != 0:
        raise _refuse("tlog-inclusion", "the inclusion proof is too short")
    return node


def _verify_checkpoint(envelope: object, log: LogKey, size: int, root: bytes) -> None:
    """A signed note: ``origin\\nsize\\nbase64(root)\\n[...]\\n\\n— name base64(hint || sig)``."""
    if not isinstance(envelope, str):
        raise _refuse("tlog-checkpoint", "the inclusion proof has no checkpoint")
    text, separator, signatures = envelope.partition("\n\n")
    if not separator:
        raise _refuse("tlog-checkpoint", "the checkpoint has no signature block")
    note = text + "\n"
    lines = text.split("\n")
    if len(lines) < 3 or lines[1] != str(size) or lines[2] != base64.b64encode(root).decode():
        raise _refuse("tlog-checkpoint", "the checkpoint does not name the proof's root and size")
    for line in signatures.split("\n"):
        if not line.startswith("— "):
            continue
        _name, _, encoded = line[2:].rpartition(" ")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(raw) > 4 and raw[:4] == log.key_id[:4]:
            if _verify_signature(log.public_key, raw[4:], note.encode()):
                return
            raise _refuse("tlog-checkpoint", "the checkpoint signature does not verify")
    raise _refuse("tlog-checkpoint", "the checkpoint is not signed by the entry's log")


def _verify_tlog_entry(
    entry: Mapping, root: TrustedRoot, envelope: Mapping, leaf: x509.Certificate
) -> tuple[dt.datetime, int]:
    """Check one transparency-log entry (module docstring, step 1): (integrated time, index)."""
    kind = entry.get("kindVersion")
    if not isinstance(kind, Mapping) or (kind.get("kind"), kind.get("version")) != _DSSE_KIND:
        raise _refuse("tlog-entry", "the log entry is not a dsse 0.0.1 entry")
    log_id = _b64(_mapping(entry.get("logId")).get("keyId"), "tlog-entry", "the entry's log id")
    log = root.tlogs.get(log_id)
    if log is None:
        raise _refuse("tlog-entry", "the entry's log is not in the trusted root")
    integrated = _int(
        entry.get("integratedTime"), "tlog-entry", "integratedTime", maximum=_MAX_INTEGRATED_TIME
    )
    log_index = _int(entry.get("logIndex"), "tlog-entry", "logIndex")
    integrated_at = dt.datetime.fromtimestamp(integrated, dt.UTC)
    if not log.valid_at(integrated_at):
        raise _refuse("tlog-entry", "the entry's log key was not valid at its integrated time")
    encoded_body = entry.get("canonicalizedBody")
    body = _b64(encoded_body, "tlog-entry", "canonicalizedBody")

    promise = _b64(
        _mapping(entry.get("inclusionPromise")).get("signedEntryTimestamp"),
        "tlog-promise",
        "the signed entry timestamp",
    )
    signed = json.dumps(
        {
            "body": encoded_body,
            "integratedTime": integrated,
            "logID": log_id.hex(),
            "logIndex": log_index,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    if not _verify_signature(log.public_key, promise, signed):
        raise _refuse("tlog-promise", "the signed entry timestamp does not verify")

    proof = entry.get("inclusionProof")
    if not isinstance(proof, Mapping):
        raise _refuse("tlog-inclusion", "the entry has no inclusion proof")
    hashes_ = proof.get("hashes")
    if not isinstance(hashes_, list) or len(hashes_) > _MAX_PROOF_HASHES:
        raise _refuse("tlog-inclusion", "the inclusion proof's hashes are malformed")
    size = _int(proof.get("treeSize"), "tlog-inclusion", "treeSize")
    expected_root = _b64(proof.get("rootHash"), "tlog-inclusion", "rootHash")
    computed = _inclusion_root(
        _int(proof.get("logIndex"), "tlog-inclusion", "the proof's logIndex"),
        size,
        hashlib.sha256(b"\x00" + body).digest(),
        [_b64(item, "tlog-inclusion", "a proof hash") for item in hashes_],
    )
    if computed != expected_root:
        raise _refuse("tlog-inclusion", "the inclusion proof does not reach its root hash")
    _verify_checkpoint(_mapping(proof.get("checkpoint")).get("envelope"), log, size, expected_root)

    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        raise _refuse("tlog-entry", "the entry body is not a dsse entry") from None
    spec = _mapping(_mapping(parsed).get("spec"))
    payload_hash = spec.get("payloadHash")
    logged = spec.get("signatures")
    if (_mapping(parsed).get("kind"), _mapping(parsed).get("apiVersion")) != _DSSE_KIND:
        raise _refuse("tlog-entry", "the entry body is not a dsse 0.0.1 entry")
    payload = _b64(envelope.get("payload"), "bundle-malformed", "the envelope payload")
    if payload_hash != {"algorithm": "sha256", "value": hashlib.sha256(payload).hexdigest()}:
        raise _refuse("tlog-entry", "the logged payload hash is not the envelope's")
    if not isinstance(logged, list) or len(logged) != 1 or not isinstance(logged[0], Mapping):
        raise _refuse("tlog-entry", "the logged signatures are not the envelope's")
    logged_sig = _b64(logged[0].get("signature"), "tlog-entry", "the logged signature")
    verifier = _b64(logged[0].get("verifier"), "tlog-entry", "the logged verifier")
    try:
        logged_cert = x509.load_pem_x509_certificate(verifier)
    except ValueError:
        raise _refuse("tlog-entry", "the logged verifier is not a certificate") from None
    envelope_sig = _envelope_signature(envelope)
    if logged_sig != envelope_sig or logged_cert != leaf:
        raise _refuse("tlog-entry", "the logged signature or certificate is not the bundle's")
    return integrated_at, log_index


# ---- the certificate -------------------------------------------------------------------------


def _chain_at(
    leaf: x509.Certificate, root: TrustedRoot, when: dt.datetime
) -> list[x509.Certificate]:
    """The verified chain from ``leaf`` to a Fulcio authority valid at ``when``."""
    naive = when.astimezone(dt.UTC).replace(tzinfo=None)
    ca_policy = ExtensionPolicy.permit_all().require_present(
        x509.BasicConstraints, Criticality.AGNOSTIC, None
    )
    for authority in root.authorities:
        if not authority.valid_at(when):
            continue
        verifier = (
            PolicyBuilder()
            .store(Store([authority.chain[-1]]))
            .time(naive)
            .extension_policies(ca_policy=ca_policy, ee_policy=ExtensionPolicy.permit_all())
            .build_client_verifier()
        )
        try:
            chain = list(verifier.verify(leaf, list(authority.chain[:-1])).chain)
        except (VerificationError, ValueError, TypeError, UnsupportedAlgorithm):
            continue
        if len(chain) >= 2:
            return chain
    raise _refuse(
        "certificate-chain",
        "the certificate does not chain to a trusted Fulcio authority at the log's time",
    )


def _check_usage(leaf: x509.Certificate) -> None:
    try:
        usage = leaf.extensions.get_extension_for_class(x509.KeyUsage).value
        extended = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    except x509.ExtensionNotFound:
        raise _refuse("certificate-usage", "the certificate lacks key usage") from None
    if not usage.digital_signature or ExtendedKeyUsageOID.CODE_SIGNING not in extended:
        raise _refuse("certificate-usage", "the certificate is not a code-signing certificate")
    try:
        if leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca:
            raise _refuse("certificate-usage", "the certificate is a CA certificate")
    except x509.ExtensionNotFound:
        pass


def _verify_sct(leaf: x509.Certificate, issuer: x509.Certificate, root: TrustedRoot) -> None:
    """At least one embedded SCT verifies against a CT log of the root (RFC 6962 3.2)."""
    try:
        scts = leaf.extensions.get_extension_for_class(
            x509.PrecertificateSignedCertificateTimestamps
        ).value
    except x509.ExtensionNotFound:
        raise _refuse("certificate-sct", "the certificate has no embedded SCT") from None
    issuer_key_hash = hashlib.sha256(
        issuer.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    ).digest()
    tbs = leaf.tbs_precertificate_bytes
    for sct in scts:
        log = root.ctlogs.get(sct.log_id)
        if log is None or sct.version != SctVersion.v1:
            continue
        stamp = sct.timestamp.replace(tzinfo=dt.UTC)
        if not log.valid_at(stamp):
            continue
        millis = (stamp - _EPOCH) // dt.timedelta(milliseconds=1)
        extensions = sct.extension_bytes
        signed = (
            b"\x00\x00"
            + millis.to_bytes(8, "big")
            + b"\x00\x01"
            + issuer_key_hash
            + len(tbs).to_bytes(3, "big")
            + tbs
            + len(extensions).to_bytes(2, "big")
            + extensions
        )
        if _verify_signature(log.public_key, sct.signature, signed):
            return
    raise _refuse("certificate-sct", "no embedded SCT verifies against a trusted CT log")


def _claim(leaf: x509.Certificate, oid: str) -> str | None:
    """A Fulcio v2 claim: a DER ``UTF8String`` in a non-critical extension."""
    try:
        raw = leaf.extensions.get_extension_for_oid(x509.ObjectIdentifier(_FULCIO_OID + oid))
    except x509.ExtensionNotFound:
        return None
    value = getattr(raw.value, "value", None)
    if not isinstance(value, bytes) or len(value) < 2 or value[0] != 0x0C:
        return None
    length, offset = value[1], 2
    if length & 0x80:
        width = length & 0x7F
        if not 1 <= width <= 2 or len(value) < 2 + width:
            return None
        length, offset = int.from_bytes(value[2 : 2 + width], "big"), 2 + width
    if len(value) != offset + length:
        return None
    try:
        return value[offset:].decode("utf-8")
    except UnicodeDecodeError:
        return None


def certificate_claims(leaf: x509.Certificate) -> CertificateClaims:
    """The leaf's Fulcio claims and its single URI SAN; ``None`` for anything absent."""
    try:
        names = leaf.extensions.get_extension_for_class(
            x509.SubjectAlternativeName
        ).value.get_values_for_type(x509.UniformResourceIdentifier)
    except x509.ExtensionNotFound:
        names = []
    return CertificateClaims(
        san=names[0] if len(names) == 1 else None,
        **{name: _claim(leaf, oid) for name, oid in _CLAIM_OIDS.items()},
    )


# ---- the bundle ------------------------------------------------------------------------------


@dataclass(frozen=True)
class VerifiedBundle:
    """What a verified bundle proves: its in-toto ``statement``, signed by a certificate with
    ``claims``, logged at ``signed_at`` (the log's integrated time) as ``log_index``."""

    statement: Mapping
    claims: CertificateClaims
    signed_at: dt.datetime
    log_index: int


def verify_bundle(bundle: bytes, root: TrustedRoot) -> VerifiedBundle:
    """Verify one Sigstore bundle offline against ``root`` (module docstring).

    Raises :class:`VerificationRefusal` naming the first failing check, and nothing else: what
    no check names is ``bundle-malformed``.
    """
    try:
        return _verify_bundle(bundle, root)
    except VerificationRefusal:
        raise
    except Exception:  # malformed material must refuse, never raise
        raise _refuse("bundle-malformed", "the bundle could not be read") from None


def _verify_bundle(bundle: bytes, root: TrustedRoot) -> VerifiedBundle:
    if not isinstance(bundle, bytes) or len(bundle) > _MAX_BUNDLE_BYTES:
        raise _refuse("bundle-malformed", "the bundle is not bytes of a sane size")
    lines = [line for line in bundle.splitlines() if line.strip()]
    if len(lines) != 1:
        raise _refuse("bundle-malformed", "the bundle file must hold exactly one bundle")
    try:
        document = json.loads(lines[0])
    except (ValueError, RecursionError):
        raise _refuse("bundle-malformed", "the bundle is not JSON") from None
    if not isinstance(document, Mapping) or document.get("mediaType") not in BUNDLE_MEDIA_TYPES:
        raise _refuse("bundle-malformed", "the bundle is not a v0.3 Sigstore bundle")
    material = document.get("verificationMaterial")
    envelope = document.get("dsseEnvelope")
    if not isinstance(material, Mapping) or not isinstance(envelope, Mapping):
        raise _refuse("bundle-malformed", "the bundle has no verification material or envelope")
    signature = _envelope_signature(envelope)
    payload_type = envelope.get("payloadType")
    if not isinstance(payload_type, str):
        raise _refuse("bundle-malformed", "the envelope has no payload type")
    certificate = material.get("certificate")
    if not isinstance(certificate, Mapping):
        raise _refuse("bundle-malformed", "the bundle has no leaf certificate")
    try:
        leaf = x509.load_der_x509_certificate(
            _b64(certificate.get("rawBytes"), "bundle-malformed", "the certificate")
        )
    except ValueError:
        raise _refuse("bundle-malformed", "the leaf certificate is not DER") from None
    entries = material.get("tlogEntries")
    if not isinstance(entries, list) or not entries:
        raise _refuse("tlog-missing", "the bundle has no transparency-log entry")
    if len(entries) != 1 or not isinstance(entries[0], Mapping):
        raise _refuse("tlog-entry", "the bundle must hold exactly one transparency-log entry")

    signed_at, log_index = _verify_tlog_entry(entries[0], root, envelope, leaf)
    chain = _chain_at(leaf, root, signed_at)
    _check_usage(leaf)
    _verify_sct(leaf, chain[1], root)

    payload = _b64(envelope.get("payload"), "bundle-malformed", "the envelope payload")
    encoded_type = payload_type.encode()
    pae = b"DSSEv1 %d %s %d %s" % (len(encoded_type), encoded_type, len(payload), payload)
    if not _verify_signature(leaf.public_key(), signature, pae):
        raise _refuse("signature", "the envelope signature does not verify with the certificate")

    if payload_type != IN_TOTO_PAYLOAD_TYPE:
        raise _refuse("statement", "the envelope's payload type is not in-toto")
    try:
        statement = json.loads(payload)
    except (ValueError, RecursionError):
        raise _refuse("statement", "the statement is not JSON") from None
    if not isinstance(statement, Mapping) or statement.get("_type") != IN_TOTO_STATEMENT_V1:
        raise _refuse("statement", "the payload is not an in-toto v1 statement")
    return VerifiedBundle(
        statement=statement,
        claims=certificate_claims(leaf),
        signed_at=signed_at,
        log_index=log_index,
    )
