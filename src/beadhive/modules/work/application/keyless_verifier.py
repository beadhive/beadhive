"""``KeylessVerifier``: the ``gh-actions`` adapter of the offline verifier port (trust ADR 4, 5).

One instance verifies for one ``work.validation_trust.<name>`` entry.  Its pins come from config
(:meth:`KeylessVerifier.from_trust_config`), never from a document, and its trusted root is the
caller's ``trusted_root.jsonl`` bytes, whose sha256 must equal the pinned
``trusted_root_sha256``.  :meth:`KeylessVerifier.verify` runs offline and fails closed, in this
order, with one :data:`~..domain.keyless_policy.REFUSAL_REASONS` code per check:

1. the trusted root's sha256 equals the pin (``trusted-root-pin``) and it parses;
2. the bundle verifies offline against it (``application.sigstore_offline``);
3. the certificate's claims equal the pins: exact identity, issuer, source ref, trigger,
   repository and numeric id, GitHub-hosted runner (``certificate-*``);
4. the statement is SLSA provenance v1 and the attestation file's sha256 is one of its subjects
   (``statement``, ``subject-digest``): a tampered document fails here;
5. the log's integrated time is not in the future beyond :data:`FUTURE_SKEW` and within
   ``max_age`` (``signed-in-future``, ``signed-too-long-ago``);
6. the document is a valid ``remote-attestation-v1`` (``attestation-schema``), its producer is
   this entry, it names the client's tree, key and ``cmd_hash``, and its ``workflow`` and signer
   runner agree with the certificate (``producer``, ``tree``, ``key``, ``cmd-hash``,
   ``verdict-certificate``);
7. the validator (section 4): the certificate's ``buildSignerDigest`` is a commit local git has
   (``validator-commit-missing`` -- a commit it cannot find is a failure, not a skip) and that is
   reachable from the local integration branch (``validator-commit-unreachable``); the validator
   digest recomputed there equals the signed one (``validator-digest-mismatch``: the signer ran
   another workflow blob or tooling than that commit holds) and is in ``validator_digests``
   (``validator-digest-unknown``).  The digest is recomputed over the path set the run attested
   (``validator.paths``), not the candidate's own constant, because the run's validator is that
   commit's, and a candidate that adds a validator file names one absent there (bh-x66bre, trust
   ADR amendment VP).  Every attested path must be a blob at the commit, the set must name the
   verdict workflow and cover every candidate validator directory present there.  A document
   without ``paths`` is refused by the schema (``attestation-schema``), as before.

Never ``--signer-workflow`` or ``--owner``: the identity is compared whole.  Git runs only
against the local repository with lazy fetching, terminal prompts and replace refs off
(:func:`run_local_git`); nothing here opens a network connection.

``verify`` never raises on bad material: what no check names (a value of the wrong type, an
error no step anticipated) is a ``bundle-malformed`` refusal whose detail never echoes the input.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import importlib.metadata
import json
import os
import subprocess
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from beadhive.modules.config.contracts import ValidationTrustConfig

from ..contracts.attestation_verifier import (
    FUTURE_SKEW,
    AttestationVerifier,
    RefusingVerifier,
    VerificationRequest,
    VerificationResult,
    VerifiedAttestation,
)
from ..domain.keyless_policy import (
    KeylessPins,
    PinsError,
    Refusal,
    VerificationRefusal,
    attestation_refusal,
    certificate_refusal,
)
from ..domain.landing_boundary import normalise_branch_ref
from ..domain.remote_attestation import RemoteAttestationError, parse_remote_attestation
from ..domain.remote_validation import is_object_id
from ..domain.validator_digest import (
    TreeEntry,
    ValidatorDigest,
    ValidatorDigestError,
    select_validator_blobs,
    validator_paths,
)
from .sigstore_offline import TrustedRoot, VerifiedBundle, parse_trusted_root, verify_bundle
from .validator_digest import GitRunner, read_tree

__all__ = [
    "VERIFIER_NAME",
    "verifier_version",
    "BundleVerifier",
    "KeylessVerifier",
    "keyless_pins",
    "run_local_git",
]

#: The ``verification.verifier`` name an attested record carries.
VERIFIER_NAME = "beadhive.sigstore-keyless/v1"


@functools.cache
def verifier_version() -> str:
    """The ``verification.verifier_version`` an attested record carries: the version of the
    installed ``beadhive`` distribution whose code verified (``unknown`` when unresolvable)."""
    try:
        return importlib.metadata.version("beadhive")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


#: Verifies a bundle against a parsed trusted root (``sigstore_offline.verify_bundle``).
BundleVerifier = Callable[[bytes, TrustedRoot], VerifiedBundle]

#: The verifier's git never reaches a remote or a person, and reads objects as stored:
#: ``GIT_NO_LAZY_FETCH`` stops a partial clone fetching a missing object (a missing validator
#: commit stays missing), ``GIT_TERMINAL_PROMPT`` stops a credential prompt, and
#: ``GIT_NO_REPLACE_OBJECTS`` stops a local replace ref substituting another validator tree.
GIT_ENV = {"GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"}

_MALFORMED = Refusal("bundle-malformed", "the verification material could not be read")


def run_local_git(args: Sequence[str], repo: Path) -> tuple[int, bytes]:
    """The verifier's :data:`GitRunner`: ``git -C repo <args>`` under :data:`GIT_ENV`, stdin
    closed; a git that cannot start answers 127."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env={**os.environ, **GIT_ENV},
            check=False,
        )
    except OSError:
        return 127, b""
    return proc.returncode, proc.stdout


def keyless_pins(config: ValidationTrustConfig) -> KeylessPins:
    """The :class:`KeylessPins` of a ``gh-actions`` trust entry; :class:`PinsError` if unset."""
    pins = config.pins
    if pins.repository_id is None:
        raise PinsError("pins.repository_id is not set")
    return KeylessPins(
        identity=pins.identity,
        source_ref=pins.source_ref,
        trigger=pins.trigger,
        repository_id=pins.repository_id,
        trusted_root_sha256=pins.trusted_root_sha256,
    )


class KeylessVerifier:
    """The Sigstore keyless adapter of :class:`AttestationVerifier` (module docstring)."""

    def __init__(
        self,
        *,
        backend: str,
        pins: KeylessPins,
        trusted_root: bytes,
        validator_digests: Iterable[str],
        repo: str | Path,
        integration_branch: str,
        git: GitRunner = run_local_git,
        bundle_verifier: BundleVerifier = verify_bundle,
    ) -> None:
        if not isinstance(trusted_root, bytes):
            raise TypeError("trusted_root must be the trusted_root.jsonl bytes")
        self.backend = backend
        self.pins = pins
        self.trusted_root = trusted_root
        self.validator_digests = frozenset(validator_digests)
        self.repo = Path(repo)
        self.integration_ref = normalise_branch_ref(integration_branch)
        self._git = git
        self._bundle_verifier = bundle_verifier

    @classmethod
    def from_trust_config(
        cls,
        backend: str,
        config: ValidationTrustConfig,
        *,
        trusted_root: bytes,
        repo: str | Path,
        integration_branch: str,
        git: GitRunner = run_local_git,
    ) -> AttestationVerifier:
        """The verifier for trust entry ``backend``; a :class:`RefusingVerifier`, so it fails
        every verification, when the entry is not ``gh-actions`` or a pin is unset
        (``pins-incomplete``) or ``trusted_root`` is not bytes (``trusted-root-malformed``)."""
        if getattr(config, "type", None) != "gh-actions":
            return RefusingVerifier(
                Refusal("pins-incomplete", "the trust entry is not a gh-actions entry")
            )
        if not isinstance(trusted_root, bytes):
            return RefusingVerifier(
                Refusal("trusted-root-malformed", "the trusted root is not the file's bytes")
            )
        try:
            pins = keyless_pins(config)
        except PinsError as exc:
            return RefusingVerifier(Refusal("pins-incomplete", str(exc)))
        return cls(
            backend=backend,
            pins=pins,
            trusted_root=trusted_root,
            validator_digests=config.validator_digests,
            repo=repo,
            integration_branch=integration_branch,
            git=git,
        )

    def verify(self, request: VerificationRequest) -> VerificationResult:
        try:
            return self._verify(request)
        except VerificationRefusal as refused:
            return refused.refusal
        except Exception:  # the port never raises on bad material
            return _MALFORMED

    def _verify_signed(
        self, *, attestation: bytes, bundle: bytes, now: dt.datetime, max_age: dt.timedelta
    ) -> VerifiedBundle | Refusal:
        """Steps 1-5 only, for tests: are these exact ``attestation`` bytes signed under the
        pins, and fresh?  The document itself is not read (any schema), so ``bh-qpxui``'s E12
        spike verdict, which is not a ``remote-attestation-v1`` document, can be checked.  Not
        part of the port: a caller that accepts attestations uses :meth:`verify`."""
        try:
            return self._signed_steps(attestation, bundle, now, max_age)
        except VerificationRefusal as refused:
            return refused.refusal
        except Exception:  # never raises on bad material
            return _MALFORMED

    # ---- the steps ---------------------------------------------------------------------------

    def _signed_steps(
        self, attestation: bytes, bundle: bytes, now: dt.datetime, max_age: dt.timedelta
    ) -> VerifiedBundle:
        root_sha256 = hashlib.sha256(self.trusted_root).hexdigest()
        if root_sha256 != self.pins.trusted_root_sha256:
            raise VerificationRefusal(
                "trusted-root-pin",
                f"the trusted root's sha256 {root_sha256} is not the pinned "
                f"{self.pins.trusted_root_sha256}",
            )
        verified = self._bundle_verifier(bundle, parse_trusted_root(self.trusted_root))
        _raise(certificate_refusal(verified.claims, self.pins))
        _check_subject(verified.statement, attestation, self.pins.predicate_type)
        _check_fresh(verified.signed_at, now, max_age)
        return verified

    def _verify(self, request: VerificationRequest) -> VerifiedAttestation:
        bundle = self._signed_steps(
            request.attestation, request.bundle, request.now, request.max_age
        )
        attestation = _parse(request.attestation)
        _raise(
            attestation_refusal(
                attestation,
                bundle.claims,
                self.pins,
                backend=self.backend,
                tree=request.tree,
                key=request.key,
                cmd_hash=request.cmd_hash,
            )
        )
        validator = self._check_validator(bundle.claims.build_signer_digest or "", attestation)
        return VerifiedAttestation(
            attestation=attestation,
            certificate=bundle.claims,
            validator=validator,
            signed_at=bundle.signed_at,
            rekor_log_index=bundle.log_index,
            bundle_sha256=hashlib.sha256(request.bundle).hexdigest(),
            trusted_root_sha256=self.pins.trusted_root_sha256,
            pins_digest=self.pins.digest(),
            verifier=VERIFIER_NAME,
            verifier_version=verifier_version(),
        )

    def _git_rc(self, args: Sequence[str]) -> int:
        code, _out = self._git(args, self.repo)
        return code

    def _check_validator(self, commit: str, attestation: dict) -> ValidatorDigest:
        if not is_object_id(commit):
            raise VerificationRefusal(
                "certificate-claims", "the certificate's buildSignerDigest is not a git object id"
            )
        if self._git_rc(["cat-file", "-e", f"{commit}^{{commit}}"]) != 0:
            raise VerificationRefusal(
                "validator-commit-missing",
                f"the validator commit {commit} (buildSignerDigest) is not in the local repository",
            )
        if self.integration_ref is None:
            raise VerificationRefusal(
                "validator-commit-unreachable", "the integration branch is not a branch name"
            )
        reach = self._git_rc(["merge-base", "--is-ancestor", commit, self.integration_ref])
        if reach != 0:
            raise VerificationRefusal(
                "validator-commit-unreachable",
                f"the validator commit {commit} is not reachable from {self.integration_ref}",
            )
        signed = attestation["validator"]
        # The schema requires ``paths``: a document without it is refused as
        # ``attestation-schema`` before this check, as before.
        attested = list(signed["paths"])
        try:
            entries = read_tree(commit, repo=self.repo, git=self._git)
            candidate = validator_paths(self.pins.workflow_path)
            local = self._attested_validator(commit, entries, attested, candidate)
        except ValidatorDigestError as exc:
            raise VerificationRefusal(
                "validator-digest-mismatch",
                f"the validator cannot be digested at {commit}: {exc}",
            ) from None
        if signed["digest"] != local.digest or attested != list(local.paths):
            raise VerificationRefusal(
                "validator-digest-mismatch",
                f"the signed validator digest {signed['digest']} is not the {local.digest} "
                f"local git computes at {commit}",
            )
        if local.digest not in self.validator_digests:
            raise VerificationRefusal(
                "validator-digest-unknown",
                f"the validator digest {local.digest} is not in validator_digests",
            )
        return local

    def _attested_validator(
        self,
        commit: str,
        entries: Sequence[TreeEntry],
        attested: list[str],
        candidate: Sequence[str],
    ) -> ValidatorDigest:
        """The validator digest at ``commit`` over the run's own ``attested`` path set (bh-x66bre).

        The run's validator is ``commit`` (``workflow_sha``), whose path set can differ from the
        candidate's constant: a release that adds a validator file names a file absent there.
        The digest covers the paths and their blobs, so the caller's two checks (equal to the
        signed digest, and on the allow-list) pin exactly the allow-listed path-to-blob set; a
        shrunk set is a digest the operator never listed.  Two pins of the candidate's own rule
        stay, because the allow-list alone does not hold them:

        * every attested path must be a blob at ``commit`` (absent is
          :class:`ValidatorDigestError`, from :func:`select_validator_blobs`), and the attested
          set must name the pinned verdict workflow;
        * a directory entry of the candidate's path set that exists at ``commit`` must be
          covered whole: a blob under it the attested set omits refuses, so a file added to a
          validator directory after the allow-listed digest was taken is not silently outside
          the digest.  A directory wholly absent at ``commit`` is a new entry, the bootstrap
          case, and has nothing to cover.
        """
        workflow = self.pins.workflow_path
        if workflow not in attested:
            raise ValidatorDigestError(
                f"the attested validator path set does not name the verdict workflow {workflow}"
            )
        named = set(attested)
        for entry in candidate:
            if not entry.endswith("/"):
                continue
            omitted = sorted(
                item.path
                for item in entries
                if item.path.startswith(entry) and item.path not in named
            )
            if omitted:
                raise ValidatorDigestError(
                    f"the attested validator path set omits {', '.join(omitted)} under {entry}"
                )
        return ValidatorDigest.of(commit, select_validator_blobs(entries, attested))


def _raise(refusal: Refusal | None) -> None:
    if refusal is not None:
        raise VerificationRefusal(refusal.reason, refusal.detail)


def _check_subject(statement: dict, attestation: bytes, predicate_type: str) -> None:
    if statement.get("predicateType") != predicate_type:
        raise VerificationRefusal(
            "statement", f"the predicate type is {statement.get('predicateType')!r}"
        )
    digest = hashlib.sha256(attestation).hexdigest()
    subjects = statement.get("subject")
    if not isinstance(subjects, list) or not any(
        isinstance(subject, dict)
        and isinstance(subject.get("digest"), dict)
        and subject["digest"].get("sha256") == digest
        for subject in subjects
    ):
        raise VerificationRefusal(
            "subject-digest", f"the attestation's sha256 {digest} is not a signed subject"
        )


def _check_fresh(signed_at: dt.datetime, now: dt.datetime, max_age: dt.timedelta) -> None:
    if signed_at > now + FUTURE_SKEW:
        raise VerificationRefusal(
            "signed-in-future", f"the log time {signed_at.isoformat()} is in the future"
        )
    if now - signed_at > max_age:
        raise VerificationRefusal(
            "signed-too-long-ago",
            f"the log time {signed_at.isoformat()} is older than {max_age}",
        )


def _parse(data: bytes) -> dict:
    try:
        return parse_remote_attestation(json.loads(data))
    except (ValueError, RecursionError, RemoteAttestationError) as exc:
        detail = str(exc) if isinstance(exc, RemoteAttestationError) else "not JSON"
        raise VerificationRefusal("attestation-schema", detail[:500]) from None
