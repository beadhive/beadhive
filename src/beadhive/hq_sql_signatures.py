"""Complete, domain-separated SQL FrameLease payload signatures.

The frame owns its private signing key.  The trusted receiver supplies the
operator-granted current public key; sender-provided key IDs are never trust.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from jsonschema import Draft202012Validator, FormatChecker, ValidationError

from . import hq_authority_enforce
from .beadyard_identity import parse_id
from .hq_authority_payload import authority_payload
from .hq_framelease_contracts import DOMAIN_V2, HeartbeatLease

DOMAIN = b"beadhive/sql-framelease/v1\x00"
DOMAIN_V2_SIGNATURE = b"beadhive/sql-framelease/v2\x00"
AUTHORITY_DOMAIN = b"beadhive/sql-authority/v1\x00"
#: The operator's signature over one hq-service release-catalog row (hq-service store/catalog.go).
CATALOG_DOMAIN = b"beadhive/hq-catalog/v1\x00"
HIVE_LEASE_DOMAIN = b"beadhive/sql-hive-lease/v1\x00"
HIVE_LEASE_DOMAIN_V2 = b"beadhive/sql-hive-lease/v2\x00"
REGISTRATION_DOMAIN = b"beadhive/sql-registration/v1\x00"
REGISTRATION_DOMAIN_V2 = b"beadhive/sql-registration/v2\x00"
MAX_BYTES = 65536


class SqlSignatureError(ValueError):
    """The SQL carrier is malformed or not signed by current operator-granted identity."""


def _request_domain(request: dict, legacy: bytes, bound: bytes) -> bytes:
    """Select exact signed wire version and require v2's canonical HQ binding."""
    domain = request.get("domain")
    if domain == legacy.rstrip(b"\x00").decode() and "beadyard_id" not in request:
        return legacy
    if domain == bound.rstrip(b"\x00").decode() and "beadyard_id" in request:
        parse_id(request["beadyard_id"])
        return bound
    raise SqlSignatureError("signed request version and beadyard identity disagree")


def canonical(document: dict, *, limit: int = MAX_BYTES) -> bytes:
    if not isinstance(document, dict):
        raise SqlSignatureError("signed SQL document must be an object")
    try:
        body = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, UnicodeError):
        raise SqlSignatureError("signed SQL document encoding invalid") from None
    if len(body) > limit:
        raise SqlSignatureError("signed SQL document exceeds size bound")
    return body


def sql_principal(authority) -> str:
    """Stable SQL account for one incarnation across its HQ-ID binding."""
    identity = authority_payload(authority)
    identity.pop("beadyard_id", None)
    return "frame_" + hashlib.sha256(canonical(identity)).hexdigest()[:20]


def _key_problem(public_key) -> tuple[str | None, bytes]:
    """``(reason, wire)`` for one OpenSSH public-key line; reason is None when valid.

    Accepts the ``authorized_keys`` shape OpenSSH writes: ``ssh-ed25519 <base64>``
    followed by an optional free-form trailing comment, which may itself contain
    spaces (``ssh-keygen -C "Jane Doe laptop"``).  Reasons are fixed text naming the
    structural defect, never key material or comment content (bh-k1jwq).
    """
    if not isinstance(public_key, str):
        return "not text", b""
    text = public_key.strip()
    if not text:
        return "empty", b""
    if any(ch in text for ch in "\r\n\x00"):
        return "must be a single OpenSSH public-key line", b""
    parts = text.split(maxsplit=2)
    if parts[0] != "ssh-ed25519":
        return "key type is not ssh-ed25519", b""
    if len(parts) < 2:
        return "key data missing", b""
    try:
        wire = base64.b64decode(parts[1], validate=True)
        key = serialization.load_ssh_public_key(" ".join(parts[:2]).encode())
    except (ValueError, TypeError, binascii.Error):
        return "key data is not a valid base64 OpenSSH blob", b""
    if not isinstance(key, Ed25519PublicKey):
        return "key data is not an Ed25519 key", b""
    return None, wire


def public_key_problem(public_key) -> str | None:
    """Non-secret reason `public_key` is not a usable Ed25519 key line, else None."""
    return _key_problem(public_key)[0]


def fingerprint(public_key: str) -> str:
    """OpenSSH SHA256 fingerprint of an Ed25519 public key, without shell tools.

    The trailing comment is ignored, exactly as ``ssh-keygen -lf`` ignores it, so a
    key's fingerprint never depends on its description.
    """
    reason, wire = _key_problem(public_key)
    if reason is not None:
        raise SqlSignatureError(f"invalid granted Ed25519 public key: {reason}")
    return "SHA256:" + base64.b64encode(hashlib.sha256(wire).digest()).decode().rstrip("=")


def _unsigned_envelope(lease) -> dict:
    if not isinstance(lease, HeartbeatLease):
        lease = HeartbeatLease.model_validate(lease)
    return {
        "apiVersion": "frame.beadhive.ai/v1alpha2"
        if lease.domain == DOMAIN_V2
        else "frame.beadhive.ai/v1alpha1",
        "kind": "FrameLease",
        "metadata": {"name": lease.frame_id},
        "spec": lease.model_dump(mode="json", exclude_none=True),
    }


def sign_heartbeat(lease, *, signing_key: str) -> dict:
    """Sign the entire canonical envelope from an explicitly supplied SSH key path."""
    if not isinstance(signing_key, str) or not Path(signing_key).is_absolute():
        raise SqlSignatureError("explicit absolute frame signing key required")
    try:
        private = serialization.load_ssh_private_key(Path(signing_key).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError()
        public = (
            private.public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        envelope = _unsigned_envelope(lease)
        if envelope["spec"]["key_id"] != fingerprint(public):
            raise SqlSignatureError("frame key does not match lease key identity")
        signature_domain = DOMAIN_V2_SIGNATURE if lease.domain == DOMAIN_V2 else DOMAIN
        signature = private.sign(signature_domain + canonical(envelope))
    except (OSError, TypeError, ValueError):
        raise SqlSignatureError("frame signing key unavailable or invalid") from None
    envelope["spec"]["signature"] = {
        "keyId": fingerprint(public),
        "algorithm": "ed25519",
        "scope": "payload",
        "value": base64.b64encode(signature).decode(),
    }
    canonical(envelope)
    return envelope


def sign_authority(record: dict, *, signing_key: str) -> str:
    """Sign exact protected authority metadata and state for operator publication."""
    if not isinstance(signing_key, str) or not Path(signing_key).is_absolute():
        raise SqlSignatureError("explicit absolute operator signing key required")
    try:
        private = serialization.load_ssh_private_key(Path(signing_key).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError()
        return base64.b64encode(
            private.sign(AUTHORITY_DOMAIN + canonical(record, limit=4 * 1024 * 1024))
        ).decode()
    except (OSError, TypeError, ValueError):
        raise SqlSignatureError("operator signing key unavailable or invalid") from None


def sign_catalog_record(record: dict, *, signing_key: str) -> str:
    """Sign one release-catalog plan record (``CATALOG_DOMAIN``) with the operator key."""
    if not isinstance(signing_key, str) or not Path(signing_key).is_absolute():
        raise SqlSignatureError("explicit absolute operator signing key required")
    try:
        private = serialization.load_ssh_private_key(Path(signing_key).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError()
        return base64.b64encode(
            private.sign(CATALOG_DOMAIN + canonical(record, limit=4 * 1024 * 1024))
        ).decode()
    except (OSError, TypeError, ValueError):
        raise SqlSignatureError("operator signing key unavailable or invalid") from None


def verify_authority(
    record: dict, signature: str, *, granted_public_key: str, domain: bytes = AUTHORITY_DOMAIN
) -> None:
    try:
        public = serialization.load_ssh_public_key(granted_public_key.encode())
        if not isinstance(public, Ed25519PublicKey):
            raise SqlSignatureError("operator key type unsupported")
        public.verify(
            base64.b64decode(signature, validate=True),
            domain + canonical(record, limit=4 * 1024 * 1024),
        )
    except SqlSignatureError:
        raise
    except (ValueError, TypeError, InvalidSignature, binascii.Error):
        raise SqlSignatureError("protected SQL authority signature invalid") from None


def signature_report(status: str, signer_fingerprint: str | None = None) -> dict:
    """The signature fields of ``bh hq authority status``.

    ``signed`` is derived from *status* alone: it is true only for ``verified``, and a signer
    fingerprint is carried only then. The other statuses (``unsigned``, ``invalid``,
    ``no_pinned_key``, ``unavailable``, ``unsupported_backend``) are all ``signed: false``.
    """
    verified = status == "verified"
    return {
        "signed": verified,
        "signature_status": status,
        "signer_fingerprint": signer_fingerprint if verified else None,
    }


def authority_signature_report(signature, *, public_key, verify) -> dict:
    """Judge one committed authority *signature*; a signature that is only present is never
    ``signed``.

    *verify* is the route's existing signature check. It must verify under *public_key*, the
    host-pinned operator key, and raise :class:`SqlSignatureError` for a bad signature. An
    Ed25519 signature names no signer, so the signer is known only when that check passes: it
    is then the holder of the key that verified. Nothing else reports a fingerprint.
    """
    if isinstance(signature, memoryview):
        signature = signature.tobytes()
    if not isinstance(signature, str | bytes) or not signature:
        return signature_report("unavailable")
    if hq_authority_enforce.unsigned_signature(signature):
        return signature_report("unsigned")
    if not public_key:
        return signature_report("no_pinned_key")
    try:
        signer = fingerprint(public_key)
    except SqlSignatureError:
        return signature_report("no_pinned_key")
    try:
        verify()
    except SqlSignatureError:
        return signature_report("invalid")
    except Exception:  # noqa: BLE001 - an incomplete check is never a verdict of "signed"
        return signature_report("unavailable")
    return signature_report("verified", signer)


def sign_hive_request(request: dict, *, signing_key: str) -> dict:
    """Bind request UUID, original CAS, operation and full incarnation to one signer."""
    if not isinstance(signing_key, str) or not Path(signing_key).is_absolute():
        raise SqlSignatureError("explicit absolute frame signing key required")
    try:
        private = serialization.load_ssh_private_key(Path(signing_key).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError()
        public = (
            private.public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        if request.get("key_fingerprint") != fingerprint(public):
            raise SqlSignatureError("hive request signer differs from granted key identity")
        domain = _request_domain(request, HIVE_LEASE_DOMAIN, HIVE_LEASE_DOMAIN_V2)
        signature = private.sign(domain + canonical(request))
        envelope = {
            "request": request,
            "signature": {
                "keyId": fingerprint(public),
                "algorithm": "ed25519",
                "scope": "payload",
                "value": base64.b64encode(signature).decode(),
            },
        }
        canonical(envelope)
        return envelope
    except SqlSignatureError:
        raise
    except (OSError, TypeError, ValueError):
        raise SqlSignatureError("hive request signing key unavailable or invalid") from None


def verify_hive_request(envelope: dict, *, granted_public_key: str) -> tuple[dict, str]:
    try:
        encoded = canonical(envelope)
        if not isinstance(envelope, dict) or set(envelope) != {"request", "signature"}:
            raise SqlSignatureError("hive request envelope shape invalid")
        request, signature = envelope["request"], envelope["signature"]
        if (
            not isinstance(request, dict)
            or not isinstance(signature, dict)
            or set(signature) != {"keyId", "algorithm", "scope", "value"}
            or signature["keyId"] != fingerprint(granted_public_key)
            or signature["algorithm"] != "ed25519"
            or signature["scope"] != "payload"
            or request.get("key_fingerprint") != signature["keyId"]
        ):
            raise SqlSignatureError("hive request signature identity or domain mismatch")
        public = serialization.load_ssh_public_key(granted_public_key.encode())
        if not isinstance(public, Ed25519PublicKey):
            raise SqlSignatureError("hive request signer key type unsupported")
        domain = _request_domain(request, HIVE_LEASE_DOMAIN, HIVE_LEASE_DOMAIN_V2)
        public.verify(
            base64.b64decode(signature["value"], validate=True),
            domain + canonical(request),
        )
        return request, hashlib.sha256(encoded).hexdigest()
    except SqlSignatureError:
        raise
    except (KeyError, TypeError, ValueError, InvalidSignature, binascii.Error):
        raise SqlSignatureError("hive request authentication failed") from None


def sign_registration(request: dict, *, signing_key: str) -> dict:
    """Sign the complete canonical manifest plus original grant revision."""
    if not isinstance(signing_key, str) or not Path(signing_key).is_absolute():
        raise SqlSignatureError("explicit absolute frame signing key required")
    try:
        private = serialization.load_ssh_private_key(Path(signing_key).read_bytes(), password=None)
        if not isinstance(private, Ed25519PrivateKey):
            raise ValueError()
        public = (
            private.public_key()
            .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
            .decode()
        )
        if request.get("key_fingerprint") != fingerprint(public):
            raise SqlSignatureError("registration identity or domain mismatch")
        domain = _request_domain(request, REGISTRATION_DOMAIN, REGISTRATION_DOMAIN_V2)
        result = {
            "request": request,
            "signature": {
                "keyId": fingerprint(public),
                "algorithm": "ed25519",
                "scope": "payload",
                "value": base64.b64encode(private.sign(domain + canonical(request))).decode(),
            },
        }
        canonical(result)
        return result
    except SqlSignatureError:
        raise
    except (OSError, TypeError, ValueError):
        raise SqlSignatureError("registration signing key unavailable or invalid") from None


def verify_registration(envelope: dict, *, granted_public_key: str) -> tuple[dict, str]:
    try:
        encoded = canonical(envelope)
        if not isinstance(envelope, dict) or set(envelope) != {"request", "signature"}:
            raise SqlSignatureError("registration envelope shape invalid")
        request, signature = envelope["request"], envelope["signature"]
        if (
            not isinstance(request, dict)
            or not isinstance(signature, dict)
            or set(signature) != {"keyId", "algorithm", "scope", "value"}
            or signature["keyId"] != fingerprint(granted_public_key)
            or signature["algorithm"] != "ed25519"
            or signature["scope"] != "payload"
            or request.get("key_fingerprint") != signature["keyId"]
        ):
            raise SqlSignatureError("registration signer or domain mismatch")
        public = serialization.load_ssh_public_key(granted_public_key.encode())
        if not isinstance(public, Ed25519PublicKey):
            raise SqlSignatureError("registration key type unsupported")
        domain = _request_domain(request, REGISTRATION_DOMAIN, REGISTRATION_DOMAIN_V2)
        public.verify(
            base64.b64decode(signature["value"], validate=True),
            domain + canonical(request),
        )
        return request, hashlib.sha256(encoded).hexdigest()
    except SqlSignatureError:
        raise
    except (KeyError, TypeError, ValueError, InvalidSignature, binascii.Error):
        raise SqlSignatureError("registration authentication failed") from None


def verify_heartbeat(envelope: dict, *, granted_public_key: str):
    """Return only a fully authenticated heartbeat and exact carrier digest."""
    try:
        encoded = canonical(envelope)
        version = (
            "v1alpha2" if envelope.get("apiVersion") == "frame.beadhive.ai/v1alpha2" else "v1alpha1"
        )
        schema = json.loads(
            (Path(__file__).parent / f"schemas/frame/{version}/framelease.schema.json").read_text()
        )
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(envelope)
        signature = envelope["spec"]["signature"]
        if (
            signature["algorithm"] != "ed25519"
            or signature["scope"] != "payload"
            or "signedObject" in signature
            or signature["keyId"] != fingerprint(granted_public_key)
        ):
            raise SqlSignatureError("SQL FrameLease signature identity or scope mismatch")
        unsigned = {
            "apiVersion": envelope["apiVersion"],
            "kind": envelope["kind"],
            "metadata": envelope["metadata"],
            "spec": {key: value for key, value in envelope["spec"].items() if key != "signature"},
        }
        lease = HeartbeatLease.model_validate(unsigned["spec"])
        if unsigned != _unsigned_envelope(lease):
            raise SqlSignatureError("SQL FrameLease payload is not canonical")
        if lease.key_id != signature["keyId"]:
            raise SqlSignatureError("SQL FrameLease key identity mismatch")
        public = serialization.load_ssh_public_key(granted_public_key.encode())
        if not isinstance(public, Ed25519PublicKey):
            raise SqlSignatureError("granted FrameLease key type unsupported")
        signature_domain = DOMAIN_V2_SIGNATURE if lease.domain == DOMAIN_V2 else DOMAIN
        public.verify(
            base64.b64decode(signature["value"], validate=True),
            signature_domain + canonical(unsigned),
        )
        return lease, "sha256:" + hashlib.sha256(encoded).hexdigest()
    except SqlSignatureError:
        raise
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        ValidationError,
        InvalidSignature,
        binascii.Error,
    ):
        raise SqlSignatureError("SQL FrameLease authentication failed") from None
