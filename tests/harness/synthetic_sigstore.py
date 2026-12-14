"""A planted, in-memory Sigstore: a Fulcio-shaped CA, a CT log and a Rekor log, all made here.

``build`` signs a file the way ``actions/attest-build-provenance`` does -- a DSSE envelope over
an in-toto statement naming the file's sha256, a leaf certificate carrying Fulcio's GitHub
claims and an embedded SCT, and one ``dsse`` Rekor entry with its signed entry timestamp,
inclusion proof and signed checkpoint -- and returns the v0.3 bundle and a trusted root that
pins exactly these keys.  It lets the verifier's tests run the production-shaped positive
(``workflow_dispatch`` on ``refs/heads/main``) through real cryptography, and break one
property at a time with every other signature still valid.

Every key is generated per call and never written anywhere: planted dummies, no network, and no
wall clock (the signing time is the caller's ``signed_at``).
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
from dataclasses import dataclass, field

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

FULCIO = "1.3.6.1.4.1.57264.1."
SCT_OID = "1.3.6.1.4.1.11129.2.4.2"
TRUSTED_ROOT_MEDIA_TYPE = "application/vnd.dev.sigstore.trustedroot+json;version=0.1"
BUNDLE_MEDIA_TYPE = "application/vnd.dev.sigstore.bundle.v0.3+json"
SIGNED_AT = dt.datetime(2026, 12, 14, 10, 0, 0, tzinfo=dt.UTC)
CLAIM_OIDS = {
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


def production_claims(
    *,
    repository: str = "example/example",
    repository_id: int = 123456789,
    workflow: str = ".github/workflows/validate-dispatch.yml",
    ref: str = "refs/heads/main",
    sha: str = "d" * 40,
    trigger: str = "workflow_dispatch",
    run_id: int = 1,
    attempt: int = 1,
) -> dict[str, str]:
    """Fulcio claims of a phase-2 run: ``workflow_dispatch`` of ``workflow`` on ``ref``."""
    identity = f"https://github.com/{repository}/{workflow}@{ref}"
    return {
        "san": identity,
        "issuer": "https://token.actions.githubusercontent.com",
        "build_signer_uri": identity,
        "build_signer_digest": sha,
        "runner_environment": "github-hosted",
        "source_repository_uri": f"https://github.com/{repository}",
        "source_repository_digest": sha,
        "source_repository_ref": ref,
        "source_repository_identifier": str(repository_id),
        "build_trigger": trigger,
        "run_invocation_uri": (
            f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{attempt}"
        ),
    }


@dataclass(frozen=True)
class LeafShape:
    """How ``build`` shapes the leaf: Fulcio's by default, one property off to test a refusal.

    ``not_before`` / ``not_after`` are offsets from the signing time; ``usages`` the extended
    key usages; ``ca`` marks the leaf a CA; ``sct`` embeds the SCT; ``extra_sans`` adds URI
    SANs after the identity.
    """

    not_before: dt.timedelta = dt.timedelta(minutes=-1)
    not_after: dt.timedelta = dt.timedelta(minutes=9)
    usages: tuple = (ExtendedKeyUsageOID.CODE_SIGNING,)
    ca: bool = False
    sct: bool = True
    extra_sans: tuple[str, ...] = ()


FULCIO_LEAF = LeafShape()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def _spki(key) -> bytes:
    return key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _utf8(text: str) -> bytes:
    raw = text.encode()
    if len(raw) < 128:
        return b"\x0c" + bytes([len(raw)]) + raw
    return b"\x0c\x81" + bytes([len(raw)]) + raw


def _name(common: str) -> x509.Name:
    return x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "planted.invalid"),
            x509.NameAttribute(NameOID.COMMON_NAME, common),
        ]
    )


def _ca(subject: str, key, issuer_name, issuer_key, *, path_length) -> x509.Certificate:
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(SIGNED_AT - dt.timedelta(days=365))
        .not_valid_after(SIGNED_AT + dt.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=path_length), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
    )
    if issuer_key is not key:
        builder = builder.add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    return builder.sign(issuer_key, hashes.SHA384())


@dataclass
class Sigstore:
    """One planted trust domain; ``build`` signs with it, ``trusted_root`` pins it."""

    signed_at: dt.datetime = SIGNED_AT
    root_key: object = field(default_factory=lambda: ec.generate_private_key(ec.SECP384R1()))
    intermediate_key: object = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )
    ct_key: object = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))
    rekor_key: object = field(default_factory=lambda: ec.generate_private_key(ec.SECP256R1()))

    def __post_init__(self) -> None:
        self.root = _ca(
            "planted-root", self.root_key, _name("planted-root"), self.root_key, path_length=1
        )
        self.intermediate = _ca(
            "planted-intermediate",
            self.intermediate_key,
            self.root.subject,
            self.root_key,
            path_length=0,
        )
        self.ct_log_id = hashlib.sha256(_spki(self.ct_key.public_key())).digest()
        self.rekor_log_id = hashlib.sha256(_spki(self.rekor_key.public_key())).digest()

    # ---- the trusted root --------------------------------------------------------------------

    def trusted_root(self, *, ctlogs: bool = True, tlogs: bool = True, cas: bool = True) -> bytes:
        def log(key, log_id: bytes) -> dict:
            return {
                "baseUrl": "https://log.planted.invalid",
                "hashAlgorithm": "SHA2_256",
                "publicKey": {
                    "rawBytes": _b64(_spki(key.public_key())),
                    "keyDetails": "PKIX_ECDSA_P256_SHA_256",
                    "validFor": {"start": "2026-01-01T00:00:00Z"},
                },
                "logId": {"keyId": _b64(log_id)},
            }

        document = {
            "mediaType": TRUSTED_ROOT_MEDIA_TYPE,
            "tlogs": [log(self.rekor_key, self.rekor_log_id)] if tlogs else [],
            "certificateAuthorities": (
                [
                    {
                        "subject": {"organization": "planted.invalid", "commonName": "planted"},
                        "uri": "https://fulcio.planted.invalid",
                        "certChain": {
                            "certificates": [
                                {"rawBytes": _b64(cert.public_bytes(serialization.Encoding.DER))}
                                for cert in (self.intermediate, self.root)
                            ]
                        },
                        "validFor": {"start": "2026-01-01T00:00:00Z"},
                    }
                ]
                if cas
                else []
            ),
            "ctlogs": [log(self.ct_key, self.ct_log_id)] if ctlogs else [],
            "timestampAuthorities": [],
        }
        return (json.dumps(document, separators=(",", ":")) + "\n").encode()

    # ---- the leaf ----------------------------------------------------------------------------

    def _leaf_builder(
        self, leaf_key, claims: dict[str, str], shape: LeafShape
    ) -> x509.CertificateBuilder:
        sans = [x509.UniformResourceIdentifier(uri) for uri in (claims["san"], *shape.extra_sans)]
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([]))
            .issuer_name(self.intermediate.subject)
            .public_key(leaf_key.public_key())
            .serial_number(0x5EED)
            .not_valid_before(self.signed_at + shape.not_before)
            .not_valid_after(self.signed_at + shape.not_after)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage(list(shape.usages)), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(
                    self.intermediate_key.public_key()
                ),
                critical=False,
            )
            .add_extension(x509.SubjectAlternativeName(sans), critical=True)
        )
        if shape.ca:
            builder = builder.add_extension(
                x509.BasicConstraints(ca=True, path_length=None), critical=True
            )
        for name, oid in CLAIM_OIDS.items():
            if claims.get(name) is not None:
                builder = builder.add_extension(
                    x509.UnrecognizedExtension(
                        x509.ObjectIdentifier(FULCIO + oid), _utf8(claims[name])
                    ),
                    critical=False,
                )
        return builder

    def _sct(self, precert_tbs: bytes) -> bytes:
        """The DER extension value of a one-SCT list over ``precert_tbs`` (RFC 6962 3.2-3.3)."""
        millis = (self.signed_at - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)) // dt.timedelta(
            milliseconds=1
        )
        issuer_key_hash = hashlib.sha256(_spki(self.intermediate_key.public_key())).digest()
        signed = (
            b"\x00\x00"
            + millis.to_bytes(8, "big")
            + b"\x00\x01"
            + issuer_key_hash
            + len(precert_tbs).to_bytes(3, "big")
            + precert_tbs
            + b"\x00\x00"
        )
        signature = self.ct_key.sign(signed, ec.ECDSA(hashes.SHA256()))
        sct = (
            b"\x00"
            + self.ct_log_id
            + millis.to_bytes(8, "big")
            + b"\x00\x00"
            + b"\x04\x03"
            + len(signature).to_bytes(2, "big")
            + signature
        )
        tls_list = len(sct).to_bytes(2, "big") + sct
        tls_list = len(tls_list).to_bytes(2, "big") + tls_list
        return b"\x04" + _der_length(len(tls_list)) + tls_list

    def leaf(
        self, leaf_key, claims: dict[str, str], shape: LeafShape = FULCIO_LEAF
    ) -> x509.Certificate:
        builder = self._leaf_builder(leaf_key, claims, shape)
        if not shape.sct:
            return builder.sign(self.intermediate_key, hashes.SHA384())
        precert = builder.sign(self.intermediate_key, hashes.SHA384())
        return builder.add_extension(
            x509.UnrecognizedExtension(
                x509.ObjectIdentifier(SCT_OID), self._sct(precert.tbs_certificate_bytes)
            ),
            critical=False,
        ).sign(self.intermediate_key, hashes.SHA384())

    # ---- the bundle --------------------------------------------------------------------------

    def build(
        self,
        subject: bytes,
        claims: dict[str, str],
        *,
        predicate_type: str = "https://slsa.dev/provenance/v1",
        payload_type: str = "application/vnd.in-toto+json",
        envelope_key=None,
        leaf_shape: LeafShape = FULCIO_LEAF,
    ) -> bytes:
        """The v0.3 bundle signing ``subject`` under a leaf with ``claims``.

        ``envelope_key`` signs the DSSE envelope instead of the leaf's own key (everything
        else, the log entry included, stays consistent): the ``signature`` failure.
        ``payload_type`` and ``leaf_shape`` change one property with every signature valid.
        """
        leaf_key = ec.generate_private_key(ec.SECP256R1())
        leaf = self.leaf(leaf_key, claims, leaf_shape)
        statement = {
            "_type": "https://in-toto.io/Statement/v1",
            "subject": [
                {
                    "name": "attestation.json",
                    "digest": {"sha256": hashlib.sha256(subject).hexdigest()},
                }
            ],
            "predicateType": predicate_type,
            "predicate": {"buildDefinition": {}, "runDetails": {}},
        }
        payload = json.dumps(statement, separators=(",", ":")).encode()
        encoded_type = payload_type.encode()
        pae = b"DSSEv1 %d %s %d %s" % (len(encoded_type), encoded_type, len(payload), payload)
        signature = (envelope_key or leaf_key).sign(pae, ec.ECDSA(hashes.SHA256()))
        envelope = {
            "payload": _b64(payload),
            "payloadType": payload_type,
            "signatures": [{"sig": _b64(signature)}],
        }
        body = json.dumps(
            {
                "apiVersion": "0.0.1",
                "kind": "dsse",
                "spec": {
                    "envelopeHash": {
                        "algorithm": "sha256",
                        "value": hashlib.sha256(json.dumps(envelope).encode()).hexdigest(),
                    },
                    "payloadHash": {
                        "algorithm": "sha256",
                        "value": hashlib.sha256(payload).hexdigest(),
                    },
                    "signatures": [
                        {
                            "signature": _b64(signature),
                            "verifier": _b64(leaf.public_bytes(serialization.Encoding.PEM)),
                        }
                    ],
                },
            },
            separators=(",", ":"),
        ).encode()
        return self._bundle(leaf, envelope, body)

    def _bundle(self, leaf: x509.Certificate, envelope: dict, body: bytes) -> bytes:
        integrated = int(self.signed_at.timestamp())
        log_index = 42
        encoded_body = _b64(body)
        promise = self.rekor_key.sign(
            json.dumps(
                {
                    "body": encoded_body,
                    "integratedTime": integrated,
                    "logID": self.rekor_log_id.hex(),
                    "logIndex": log_index,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode(),
            ec.ECDSA(hashes.SHA256()),
        )
        # A two-leaf tree: a planted neighbour at index 0, this entry at index 1.
        neighbour = hashlib.sha256(b"\x00planted neighbour").digest()
        ours = hashlib.sha256(b"\x00" + body).digest()
        root_hash = hashlib.sha256(b"\x01" + neighbour + ours).digest()
        note = f"log.planted.invalid - 1\n2\n{_b64(root_hash)}\n"
        checkpoint_sig = self.rekor_key.sign(note.encode(), ec.ECDSA(hashes.SHA256()))
        checkpoint = (
            note + "\n— log.planted.invalid " + _b64(self.rekor_log_id[:4] + checkpoint_sig) + "\n"
        )
        bundle = {
            "mediaType": BUNDLE_MEDIA_TYPE,
            "verificationMaterial": {
                "certificate": {"rawBytes": _b64(leaf.public_bytes(serialization.Encoding.DER))},
                "tlogEntries": [
                    {
                        "logIndex": str(log_index),
                        "logId": {"keyId": _b64(self.rekor_log_id)},
                        "kindVersion": {"kind": "dsse", "version": "0.0.1"},
                        "integratedTime": str(integrated),
                        "inclusionPromise": {"signedEntryTimestamp": _b64(promise)},
                        "inclusionProof": {
                            "logIndex": "1",
                            "rootHash": _b64(root_hash),
                            "treeSize": "2",
                            "hashes": [_b64(neighbour)],
                            "checkpoint": {"envelope": checkpoint},
                        },
                        "canonicalizedBody": encoded_body,
                    }
                ],
            },
            "dsseEnvelope": envelope,
        }
        return (json.dumps(bundle) + "\n").encode()


def _der_length(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw
