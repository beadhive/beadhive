"""The keyless verifier's pins and its checks on a verified certificate (trust ADR section 5).

A ``gh-actions`` key attestation is signed keyless: GitHub Actions' OIDC token buys a Fulcio
certificate whose extensions carry the run's identity, and the signature is logged in Rekor.
Once the bundle's cryptography has been verified offline (``application.sigstore_offline``),
what remains is policy over plain values, and it lives here so it can be read and tested on its
own:

* :class:`KeylessPins` -- the exact pins (trust ADR section 5; ``bh-qpxui`` Recommendation):
  the certificate identity ``https://github.com/<repo>/<workflow path>@<ref>`` compared whole
  (never ``--signer-workflow`` or ``--owner``, which match by prefix: ``bh-qpxui`` E4), the
  issuer, the source ref, the trigger, the numeric repository id, the SLSA predicate type and
  the trusted root's sha256.  Every pin is required: an unset pin is a refusal, never a pass.
* :class:`CertificateClaims` -- the Fulcio claims read from the verified leaf certificate.
* :func:`certificate_refusal` -- the pins against the claims, fail closed on any missing claim:
  SAN and ``buildSignerURI`` equal the identity; the issuer; ``sourceRepositoryRef``;
  ``buildTrigger``; ``sourceRepositoryURI`` and the numeric ``sourceRepositoryIdentifier``;
  ``runnerEnvironment`` is ``github-hosted`` (``--deny-self-hosted-runners``).
* :func:`attestation_refusal` -- the signed ``remote-attestation-v1`` document against the
  certificate and against what the client asked for: ``producer``, ``candidate.tree``, ``key``
  and ``cmd_hash`` equal the caller's locally computed values (never read from the document),
  and ``workflow.{repository, repository_id, path, ref, sha, event, run_id, run_attempt,
  run_url}`` and ``runner.signer.environment`` agree with the certificate.  Each comparison
  requires both values to be present (``bh-qpxui`` E12, the ``same()`` hardening).

Every refusal names one :data:`REFUSAL_REASONS` code, so each failure has its own reason.

Pure: standard library and the work domain only; no I/O.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass

from .remote_validation import is_name, is_object_id, is_repository, run_url
from .validator_digest import is_workflow_path

__all__ = [
    "GITHUB_ACTIONS_ISSUER",
    "GITHUB_HOSTED",
    "IN_TOTO_PAYLOAD_TYPE",
    "IN_TOTO_STATEMENT_V1",
    "REFUSAL_REASONS",
    "SLSA_PROVENANCE_V1",
    "CertificateClaims",
    "KeylessPins",
    "PinsError",
    "Refusal",
    "VerificationRefusal",
    "attestation_refusal",
    "certificate_refusal",
    "parse_identity",
]

#: The GitHub Actions OIDC issuer Fulcio records (``--cert-oidc-issuer``).
GITHUB_ACTIONS_ISSUER = "https://token.actions.githubusercontent.com"
#: The SLSA provenance predicate ``actions/attest-build-provenance`` signs (``--predicate-type``).
SLSA_PROVENANCE_V1 = "https://slsa.dev/provenance/v1"
#: The in-toto statement type and the DSSE payload type that carries it.
IN_TOTO_STATEMENT_V1 = "https://in-toto.io/Statement/v1"
IN_TOTO_PAYLOAD_TYPE = "application/vnd.in-toto+json"
#: ``runnerEnvironment`` of a GitHub-hosted runner (``--deny-self-hosted-runners``).
GITHUB_HOSTED = "github-hosted"

#: Every reason a verification can refuse, one per failing check.  Stable identifiers: the
#: shadow report and the attested store's records name them.
REFUSAL_REASONS = (
    # configuration and material
    "pins-incomplete",
    "trusted-root-pin",
    "trusted-root-malformed",
    "bundle-malformed",
    # the bundle's cryptography (application.sigstore_offline)
    "certificate-chain",
    "certificate-usage",
    "certificate-sct",
    "tlog-missing",
    "tlog-entry",
    "tlog-promise",
    "tlog-inclusion",
    "tlog-checkpoint",
    "signature",
    "statement",
    "subject-digest",
    # the certificate against the pins
    "certificate-claims",
    "certificate-identity",
    "certificate-issuer",
    "certificate-source-ref",
    "certificate-trigger",
    "certificate-repository",
    "certificate-runner",
    # freshness (Rekor's integrated time, never the document's created_at)
    "signed-in-future",
    "signed-too-long-ago",
    # the signed document against the certificate and the client
    "attestation-schema",
    "producer",
    "tree",
    "key",
    "cmd-hash",
    "verdict-certificate",
    # the validator (trust ADR section 4)
    "validator-commit-missing",
    "validator-commit-unreachable",
    "validator-digest-mismatch",
    "validator-digest-unknown",
)

_FULL_HEADS_REF = re.compile(r"refs/heads/[^\s\x00-\x1f\x7f~^:?*\[\\]{1,240}")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
_IDENTITY = re.compile(r"https://github\.com/([^/@\s]+/[^/@\s]+)/([^@\s]+)@(refs/[^\s]+)")


@dataclass(frozen=True)
class Refusal:
    """Why a verification refused: one :data:`REFUSAL_REASONS` ``reason`` and a ``detail``."""

    reason: str
    detail: str

    def __post_init__(self) -> None:
        if self.reason not in REFUSAL_REASONS:
            raise ValueError(f"unknown refusal reason: {self.reason!r}")
        if not isinstance(self.detail, str) or not self.detail.strip():
            raise ValueError("a refusal needs a non-empty detail")

    @property
    def verified(self) -> bool:
        return False


class VerificationRefusal(Exception):
    """Raised inside a verifier to stop at the first failing check; carries its :class:`Refusal`."""

    def __init__(self, reason: str, detail: str) -> None:
        self.refusal = Refusal(reason, detail)
        super().__init__(f"{reason}: {detail}")


class PinsError(ValueError):
    """The pins are incomplete or malformed: nothing can verify against them."""


def parse_identity(identity: str) -> tuple[str, str, str]:
    """``(repository, workflow path, ref)`` of ``https://github.com/<o>/<r>/<path>@<ref>``.

    Raises :class:`PinsError` unless the repository is ``owner/name``, the path is a
    ``.github/workflows/<name>.yml`` file and the ref is a full branch ref.
    """
    match = _IDENTITY.fullmatch(identity) if isinstance(identity, str) else None
    if match is None:
        raise PinsError(
            "the certificate identity must be https://github.com/<owner>/<repo>/"
            "<workflow path>@refs/heads/<branch>"
        )
    repository, path, ref = match.groups()
    if not is_repository(repository):
        raise PinsError(f"the certificate identity's repository is not owner/name: {repository!r}")
    if not is_workflow_path(path):
        raise PinsError(f"the certificate identity's path is not a workflow file: {path!r}")
    if not _FULL_HEADS_REF.fullmatch(ref):
        raise PinsError(f"the certificate identity's ref is not a full branch ref: {ref!r}")
    return repository, path, ref


@dataclass(frozen=True)
class KeylessPins:
    """The exact pins one ``gh-actions`` trust entry verifies against (trust ADR section 5).

    Built from config (``work.validation_trust.<name>.pins``), never from a document.  Every
    field is required; :class:`PinsError` names the first one missing or malformed.
    """

    identity: str
    source_ref: str
    trigger: str
    repository_id: int
    trusted_root_sha256: str
    issuer: str = GITHUB_ACTIONS_ISSUER
    predicate_type: str = SLSA_PROVENANCE_V1

    def __post_init__(self) -> None:
        if not self.identity:
            raise PinsError("pins.identity is not set")
        parse_identity(self.identity)
        if not isinstance(self.source_ref, str) or not _FULL_HEADS_REF.fullmatch(self.source_ref):
            raise PinsError("pins.source_ref must be a full branch ref (refs/heads/<branch>)")
        if not is_name(self.trigger):
            raise PinsError("pins.trigger is not set")
        if type(self.repository_id) is not int or self.repository_id < 1:
            raise PinsError("pins.repository_id must be the numeric repository id")
        if not isinstance(self.trusted_root_sha256, str) or not _SHA256_HEX.fullmatch(
            self.trusted_root_sha256
        ):
            raise PinsError("pins.trusted_root_sha256 must be 64 lowercase hex")
        for field in ("issuer", "predicate_type"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.startswith("https://"):
                raise PinsError(f"pins.{field} must be an https URI")

    @property
    def repository(self) -> str:
        """``owner/name`` from the identity."""
        return parse_identity(self.identity)[0]

    @property
    def workflow_path(self) -> str:
        """The verdict workflow's repo-relative path from the identity (the validator's file)."""
        return parse_identity(self.identity)[1]

    @property
    def repository_uri(self) -> str:
        return f"https://github.com/{self.repository}"

    def digest(self) -> str:
        """sha256 of the pins' canonical JSON: the attested record's ``pins_digest``."""
        text = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class CertificateClaims:
    """The Fulcio claims of a verified leaf certificate; ``None`` where the claim is absent.

    Names follow Fulcio's OID registry (``1.3.6.1.4.1.57264.1.*``): ``issuer`` (.8),
    ``build_signer_uri`` (.9), ``build_signer_digest`` (.10), ``runner_environment`` (.11),
    ``source_repository_uri`` (.12), ``source_repository_digest`` (.13),
    ``source_repository_ref`` (.14), ``source_repository_identifier`` (.15),
    ``build_trigger`` (.20) and ``run_invocation_uri`` (.21); ``san`` is the single URI SAN.
    """

    san: str | None
    issuer: str | None
    build_signer_uri: str | None
    build_signer_digest: str | None
    runner_environment: str | None
    source_repository_uri: str | None
    source_repository_digest: str | None
    source_repository_ref: str | None
    source_repository_identifier: str | None
    build_trigger: str | None
    run_invocation_uri: str | None


_REQUIRED_CLAIMS = (
    "san",
    "issuer",
    "build_signer_uri",
    "build_signer_digest",
    "runner_environment",
    "source_repository_uri",
    "source_repository_ref",
    "source_repository_identifier",
    "build_trigger",
    "run_invocation_uri",
)


def certificate_refusal(claims: CertificateClaims, pins: KeylessPins) -> Refusal | None:
    """The first way ``claims`` fail ``pins``, or ``None`` when every pin holds.

    A claim the certificate lacks fails (``certificate-claims``); nothing defaults.
    """
    missing = [name for name in _REQUIRED_CLAIMS if not getattr(claims, name)]
    if missing:
        return Refusal("certificate-claims", f"the certificate lacks {', '.join(missing)}")
    if claims.san != pins.identity or claims.build_signer_uri != pins.identity:
        return Refusal(
            "certificate-identity",
            f"certificate identity {claims.san!r} (buildSignerURI {claims.build_signer_uri!r}) "
            f"is not the pinned {pins.identity!r}",
        )
    if claims.issuer != pins.issuer:
        return Refusal("certificate-issuer", f"issuer {claims.issuer!r} is not {pins.issuer!r}")
    if claims.source_repository_ref != pins.source_ref:
        return Refusal(
            "certificate-source-ref",
            f"sourceRepositoryRef {claims.source_repository_ref!r} is not {pins.source_ref!r}",
        )
    if claims.build_trigger != pins.trigger:
        return Refusal(
            "certificate-trigger",
            f"buildTrigger {claims.build_trigger!r} is not {pins.trigger!r}",
        )
    if (
        claims.source_repository_uri != pins.repository_uri
        or claims.source_repository_identifier != str(pins.repository_id)
    ):
        return Refusal(
            "certificate-repository",
            f"repository {claims.source_repository_uri!r} id "
            f"{claims.source_repository_identifier!r} is not {pins.repository_uri!r} id "
            f"{pins.repository_id}",
        )
    if claims.runner_environment != GITHUB_HOSTED:
        return Refusal(
            "certificate-runner",
            f"runnerEnvironment {claims.runner_environment!r} is not {GITHUB_HOSTED!r}",
        )
    return None


def _run_invocation(uri: str, repository: str) -> tuple[int, int] | None:
    """``(run_id, attempt)`` of ``https://github.com/<repo>/actions/runs/<id>/attempts/<n>``."""
    prefix = f"https://github.com/{repository}/actions/runs/"
    if not uri.startswith(prefix):
        return None
    run, sep, attempt = uri[len(prefix) :].partition("/attempts/")
    if not sep or not _is_ascii_number(run) or not _is_ascii_number(attempt):
        return None
    run_id, run_attempt = int(run), int(attempt)
    if run_id < 1 or run_attempt < 1 or str(run_id) != run or str(run_attempt) != attempt:
        return None
    return run_id, run_attempt


def _same(name: str, document: object, certificate: object) -> Refusal | None:
    """Both present and equal, or a ``verdict-certificate`` refusal naming ``name``."""
    if document is None or certificate is None or document != certificate:
        return Refusal(
            "verdict-certificate",
            f"{name}: the attestation says {document!r}, the certificate {certificate!r}",
        )
    return None


def attestation_refusal(
    attestation: Mapping,
    claims: CertificateClaims,
    pins: KeylessPins,
    *,
    backend: str,
    tree: str,
    key: str,
    cmd_hash: str,
) -> Refusal | None:
    """The first way a parsed ``remote-attestation-v1`` fails, or ``None`` (module docstring).

    ``backend`` is the routing entry's name whose pins verified the bundle; ``tree``, ``key``
    and ``cmd_hash`` are the client's own values (the run's ``RunRef`` tree and the local
    catalog's command hash), never read from the document.  ``claims`` must already have
    passed :func:`certificate_refusal` against ``pins``.
    """
    producer = attestation["producer"]
    if producer["type"] != "gh-actions" or producer["backend"] != backend:
        return Refusal(
            "producer",
            f"producer {producer['backend']!r}/{producer['type']!r} is not {backend!r}/gh-actions",
        )
    if not is_object_id(tree) or attestation["candidate"]["tree"] != tree:
        return Refusal(
            "tree", f"the attestation names tree {attestation['candidate']['tree']}, not {tree}"
        )
    if attestation["key"] != key:
        return Refusal("key", f"the attestation is for key {attestation['key']!r}, not {key!r}")
    if attestation["cmd_hash"] != cmd_hash:
        return Refusal(
            "cmd-hash",
            f"the attestation's cmd_hash {attestation['cmd_hash']} is not the local {cmd_hash}",
        )
    workflow = attestation["workflow"]
    invocation = _run_invocation(claims.run_invocation_uri or "", pins.repository)
    run_id, run_attempt = invocation if invocation is not None else (None, None)
    for name, document, certificate in (
        ("workflow.repository", workflow["repository"], pins.repository),
        (
            "workflow.repository_id",
            workflow["repository_id"],
            _int(claims.source_repository_identifier),
        ),
        ("workflow.path", workflow["path"], pins.workflow_path),
        ("workflow.ref", workflow["ref"], claims.source_repository_ref),
        ("workflow.sha", workflow["sha"], claims.build_signer_digest),
        ("workflow.event", workflow["event"], claims.build_trigger),
        ("workflow.run_id", workflow["run_id"], run_id),
        ("workflow.run_attempt", workflow["run_attempt"], run_attempt),
        (
            "workflow.run_url",
            workflow["run_url"],
            run_url(pins.repository, run_id) if run_id is not None else None,
        ),
        (
            "runner.signer.environment",
            attestation["runner"]["signer"]["environment"],
            claims.runner_environment,
        ),
    ):
        refusal = _same(name, document, certificate)
        if refusal is not None:
            return refusal
    return None


def _is_ascii_number(value: str) -> bool:
    """ASCII decimal digits only, short enough to be an id (``"²".isdigit()`` is true)."""
    return 0 < len(value) <= 19 and value.isascii() and value.isdigit()


def _int(value: str | None) -> int | None:
    return int(value) if isinstance(value, str) and _is_ascii_number(value) else None
