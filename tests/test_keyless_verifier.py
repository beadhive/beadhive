"""The offline verifier port and its keyless adapter (trust ADR sections 4 and 5; bh-qpxui).

Three layers of evidence, all offline:

* **E12, real material**: beadhive's own signed verdict from run 49051258569
  (``tests/fixtures/remote_attestation_e12``), verified by the adapter's own cryptography
  against the spike's pinned trusted root.  E12 was a ``push`` on ``spike/gha-probe``, so the
  genuine case passes a pin set of every section 5 pin holding that run's own values, while the
  production values from config (``@refs/heads/main``, ``workflow_dispatch``) refuse it, as E12
  B3 found; every tampering fails with its own reason, and no malformed variant raises.
* **A planted Sigstore** (``harness.synthetic_sigstore``): the production-shaped positive (a
  phase-2 ``workflow_dispatch`` on ``main``, pins read from ``ValidationTrustConfig``) through
  real cryptography end to end, and one broken property at a time (the leaf's validity, usage,
  SCT and SANs, the payload type) with every other signature still valid.
* **The validator** in throwaway git repositories: another tree, another workflow blob, an
  unknown validator digest, an unreachable commit and a missing commit each fail closed; the
  digest is recomputed over the run's attested path set, and an outcome table pins what that
  accepts (the v0.54.3 bootstrap) and what still refuses (bh-x66bre).

No test opens a network connection: an autouse guard makes any socket use raise, and the
adapter modules import no network module.  Keys are planted per test and never written.
"""

from __future__ import annotations

import ast
import base64
import copy
import datetime as dt
import hashlib
import json
import socket
import subprocess
from pathlib import Path

import pytest
from cryptography.x509.oid import ExtendedKeyUsageOID

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application import keyless_verifier as adapter_module
from beadhive.modules.work.application import sigstore_offline
from beadhive.modules.work.application.keyless_verifier import (
    VERIFIER_NAME,
    KeylessVerifier,
    keyless_pins,
)
from beadhive.modules.work.application.sigstore_offline import parse_trusted_root, verify_bundle
from beadhive.modules.work.application.validator_digest import read_tree, validator_digest
from beadhive.modules.work.contracts import attestation_verifier as port
from beadhive.modules.work.contracts.attestation_verifier import (
    AttestationVerifier,
    RefusingVerifier,
    VerificationRequest,
    VerifiedAttestation,
)
from beadhive.modules.work.domain import keyless_policy
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import validator_digest as validator_domain
from beadhive.modules.work.domain.keyless_policy import (
    REFUSAL_REASONS,
    CertificateClaims,
    KeylessPins,
    PinsError,
    Refusal,
)
from beadhive.modules.work.domain.validator_digest import (
    ValidatorDigest,
    select_validator_blobs,
    validator_paths,
)
from harness.synthetic_sigstore import SIGNED_AT, LeafShape, Sigstore, production_claims

E12 = Path(__file__).resolve().parent / "fixtures" / "remote_attestation_e12"
E12_DIGESTS = {
    "verdict.json": "6fd4cb651576b3798b80df85c902d3be36aa12c17effa1e76d9d04f2601aa674",
    "verdict.sigstore.jsonl": "7ddd6f254b23b0f191d47de49dd2fe020781bf9a9aad68228443b5a76b8cb682",
    "trusted_root.jsonl": "b751601b8a079b8cbacff365715fa4f4dd769f90aed105cf517debc3903fcd91",
}
E12_REPOSITORY_ID = 1297186619
E12_WORKFLOW = "https://github.com/beadhive/beadhive/.github/workflows/qpxui-verdict-sign.yaml"
E12_IDENTITY = E12_WORKFLOW + "@refs/heads/spike/gha-probe"
E12_SIGNED_AT = dt.datetime(2026, 12, 13, 1, 30, 57, tzinfo=dt.UTC)
E12_COMMIT = "ff2ef8f268f1a16d273efe9e2cb4ab4c5a9c23a5"
DAY = dt.timedelta(days=1)

REPOSITORY = "example/example"
WORKFLOW = ".github/workflows/validate-dispatch.yml"
IDENTITY = f"https://github.com/{REPOSITORY}/{WORKFLOW}@refs/heads/main"
TREE = "a" * 40
COMMIT = "b" * 40
CMD = "just attest-stateful"
CMD_HASH = signed.command_hash(CMD)
BACKEND = "gh-phase2"


# ---- no network, anywhere --------------------------------------------------------------------


class NetworkUsed(AssertionError):
    pass


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Any socket use raises: verification must complete with the network unreachable."""
    attempts: list[str] = []

    def refuse(*args, **kwargs):
        attempts.append(repr(args[:2]))
        raise NetworkUsed("the verifier tried to use the network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield attempts
    assert attempts == [], "the verifier used the network"


def test_the_network_guard_is_live(no_network):
    with pytest.raises(NetworkUsed):
        socket.create_connection(("rekor.sigstore.dev", 443))
    no_network.clear()


_NETWORK_MODULES = {"socket", "ssl", "http", "urllib", "httpx", "requests", "aiohttp", "sigstore"}


@pytest.mark.reads_repo(
    paths=[
        "src/beadhive/modules/work/application/sigstore_offline.py",
        "src/beadhive/modules/work/application/keyless_verifier.py",
        "src/beadhive/modules/work/domain/keyless_policy.py",
        "src/beadhive/modules/work/contracts/attestation_verifier.py",
    ]
)
@pytest.mark.parametrize(
    "module", [sigstore_offline, adapter_module, keyless_policy, port], ids=lambda m: m.__name__
)
def test_the_verifier_imports_no_network_module(module):
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            imported.add(node.module.split(".")[0])
    assert not imported & _NETWORK_MODULES


# ---- E12: beadhive's own signed verdict ------------------------------------------------------


def _e12(name: str) -> bytes:
    data = (E12 / name).read_bytes()
    assert hashlib.sha256(data).hexdigest() == E12_DIGESTS[name], f"{name} was edited"
    return data


def _e12_pins(**changes) -> KeylessPins:
    """The production pin set (every section 5 pin) holding run 49051258569's own values."""
    values = {
        "identity": E12_IDENTITY,
        "source_ref": "refs/heads/spike/gha-probe",
        "trigger": "push",
        "repository_id": E12_REPOSITORY_ID,
        "trusted_root_sha256": E12_DIGESTS["trusted_root.jsonl"],
    }
    values.update(changes)
    return KeylessPins(**values)


def _e12_verifier(pins: KeylessPins | None = None, *, root: bytes | None = None, **kwargs):
    return KeylessVerifier(
        backend="gh-actions",
        pins=pins or _e12_pins(),
        trusted_root=_e12("trusted_root.jsonl") if root is None else root,
        validator_digests=(),
        repo=".",
        integration_branch="main",
        **kwargs,
    )


def _e12_signed(verifier, *, attestation=None, bundle=None, now=None, max_age=DAY):
    return verifier._verify_signed(
        attestation=_e12("verdict.json") if attestation is None else attestation,
        bundle=_e12("verdict.sigstore.jsonl") if bundle is None else bundle,
        now=now or E12_SIGNED_AT + dt.timedelta(hours=1),
        max_age=max_age,
    )


def _reason(result) -> str:
    assert isinstance(result, Refusal), f"expected a refusal, got {result!r}"
    return result.reason


def test_e12_bundle_verifies_offline_against_the_pinned_root():
    verified = verify_bundle(
        _e12("verdict.sigstore.jsonl"), parse_trusted_root(_e12("trusted_root.jsonl"))
    )
    assert verified.signed_at == E12_SIGNED_AT
    assert verified.log_index == 4372623764
    assert verified.claims == CertificateClaims(
        san=E12_IDENTITY,
        issuer="https://token.actions.githubusercontent.com",
        build_signer_uri=E12_IDENTITY,
        build_signer_digest=E12_COMMIT,
        runner_environment="github-hosted",
        source_repository_uri="https://github.com/beadhive/beadhive",
        source_repository_digest=E12_COMMIT,
        source_repository_ref="refs/heads/spike/gha-probe",
        source_repository_identifier=str(E12_REPOSITORY_ID),
        build_trigger="push",
        run_invocation_uri="https://github.com/beadhive/beadhive/actions/runs/49051258569/attempts/1",
    )
    assert verified.statement["subject"] == [
        {"name": "verdict.json", "digest": {"sha256": E12_DIGESTS["verdict.json"]}}
    ]


def test_e12_genuine_passes_the_pin_set_holding_its_own_values():
    verified = _e12_signed(_e12_verifier())
    assert isinstance(verified, sigstore_offline.VerifiedBundle)
    assert verified.claims.build_signer_digest == E12_COMMIT


def test_e12_full_verification_refuses_the_spike_schema():
    # The spike's verdict is beadhive.spike.validation-verdict/v0: signed and genuine, but not
    # a remote-attestation-v1 document, so it can never be an attestation.
    result = _e12_verifier().verify(
        VerificationRequest(
            attestation=_e12("verdict.json"),
            bundle=_e12("verdict.sigstore.jsonl"),
            tree="b431eaaa898b728e7cf1972b49902d03d82e1330",
            key="hq-storage",
            cmd_hash="a00230144882db2d",
            now=E12_SIGNED_AT + dt.timedelta(hours=1),
            max_age=DAY,
        )
    )
    assert _reason(result) == "attestation-schema"


def test_e12_production_values_from_config_refuse_the_scratch_run():
    # E12 B3: the production identity, source ref and trigger, read from the trust config.
    config = ValidationTrustConfig(
        type="gh-actions",
        pins={
            "repository_id": E12_REPOSITORY_ID,
            "identity": E12_WORKFLOW + "@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": E12_DIGESTS["trusted_root.jsonl"],
        },
    )
    pins = keyless_pins(config)
    assert pins.trigger == "workflow_dispatch"
    assert _reason(_e12_signed(_e12_verifier(pins))) == "certificate-identity"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        (
            {
                "identity": E12_WORKFLOW.replace("qpxui-verdict-sign", "other")
                + "@refs/heads/spike/gha-probe"
            },
            "certificate-identity",
        ),
        # --signer-workflow would accept a truncated path (bh-qpxui E4); the identity never does.
        (
            {
                "identity": E12_WORKFLOW.replace("sign.yaml", "s.yaml")
                + "@refs/heads/spike/gha-probe"
            },
            "certificate-identity",
        ),
        ({"source_ref": "refs/heads/main"}, "certificate-source-ref"),
        ({"trigger": "workflow_dispatch"}, "certificate-trigger"),
        ({"repository_id": E12_REPOSITORY_ID + 1}, "certificate-repository"),
        ({"issuer": "https://issuer.planted.invalid"}, "certificate-issuer"),
        ({"predicate_type": "https://slsa.dev/provenance/v0.2"}, "statement"),
    ],
    ids=[
        "other-workflow",
        "prefix-path",
        "source-ref",
        "trigger",
        "repository-id",
        "issuer",
        "predicate",
    ],
)
def test_e12_each_pin_is_load_bearing(changes, reason):
    assert _reason(_e12_signed(_e12_verifier(_e12_pins(**changes)))) == reason


def test_e12_tampered_verdict_fails_closed():
    # E12 B6: the tree rewritten; the file is no longer the signed subject.
    tampered = _e12("verdict.json").replace(b"b431eaaa898b728e7cf1972b49902d03d82e1330", b"0" * 40)
    assert _reason(_e12_signed(_e12_verifier(), attestation=tampered)) == "subject-digest"


def test_e12_trusted_root_not_the_pinned_one_fails_closed():
    root = _e12("trusted_root.jsonl") + b"\n"
    assert _reason(_e12_signed(_e12_verifier(root=root))) == "trusted-root-pin"


def _e12_root_without(field: str) -> bytes:
    lines = []
    for line in _e12("trusted_root.jsonl").decode().splitlines():
        document = json.loads(line)
        document[field] = []
        lines.append(json.dumps(document))
    return ("\n".join(lines) + "\n").encode()


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("certificateAuthorities", "certificate-chain"),
        ("ctlogs", "certificate-sct"),
        ("tlogs", "tlog-entry"),
    ],
)
def test_e12_root_missing_an_authority_fails_closed(field, reason):
    root = _e12_root_without(field)
    pins = _e12_pins(trusted_root_sha256=hashlib.sha256(root).hexdigest())
    assert _reason(_e12_signed(_e12_verifier(pins, root=root))) == reason


def _e12_bundle(mutate) -> bytes:
    bundle = json.loads(_e12("verdict.sigstore.jsonl"))
    mutate(bundle)
    return (json.dumps(bundle) + "\n").encode()


def _flip(text: str) -> str:
    raw = bytearray(base64.b64decode(text))
    raw[len(raw) // 2] ^= 0x01
    return base64.b64encode(bytes(raw)).decode()


def _entry(bundle) -> dict:
    return bundle["verificationMaterial"]["tlogEntries"][0]


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (
            lambda b: _entry(b)["inclusionPromise"].update(
                signedEntryTimestamp=_flip(_entry(b)["inclusionPromise"]["signedEntryTimestamp"])
            ),
            "tlog-promise",
        ),
        (
            lambda b: _entry(b).update(integratedTime=str(int(_entry(b)["integratedTime"]) - 60)),
            "tlog-promise",
        ),
        (
            lambda b: _entry(b)["inclusionProof"]["hashes"].__setitem__(
                0, _flip(_entry(b)["inclusionProof"]["hashes"][0])
            ),
            "tlog-inclusion",
        ),
        (
            lambda b: _entry(b)["inclusionProof"]["checkpoint"].update(
                envelope=_entry(b)["inclusionProof"]["checkpoint"]["envelope"].replace(
                    " wNI9a", " wNI9b"
                )
            ),
            "tlog-checkpoint",
        ),
        (
            lambda b: _entry(b)["inclusionProof"]["checkpoint"].update(
                envelope=_entry(b)["inclusionProof"]["checkpoint"]["envelope"].replace(
                    " wNI9ajBEAiA6", " wNI9ajBEAiA7"
                )
            ),
            "tlog-checkpoint",
        ),
        (lambda b: b["verificationMaterial"].update(tlogEntries=[]), "tlog-missing"),
        (
            lambda b: b["dsseEnvelope"]["signatures"][0].update(
                sig=_flip(b["dsseEnvelope"]["signatures"][0]["sig"])
            ),
            "tlog-entry",
        ),
        (
            lambda b: b["dsseEnvelope"].update(
                payload=base64.b64encode(
                    base64.b64decode(b["dsseEnvelope"]["payload"]) + b" "
                ).decode()
            ),
            "tlog-entry",
        ),
        (
            lambda b: b.update(mediaType="application/vnd.dev.sigstore.bundle.v0.2+json"),
            "bundle-malformed",
        ),
    ],
    ids=[
        "set-signature",
        "set-time",
        "inclusion",
        "checkpoint",
        "checkpoint-signature",
        "no-entry",
        "envelope-sig",
        "payload",
        "media-type",
    ],
)
def test_e12_tampered_bundle_fails_closed(mutate, reason):
    assert _reason(_e12_signed(_e12_verifier(), bundle=_e12_bundle(mutate))) == reason


@pytest.mark.parametrize(
    ("now", "max_age", "reason"),
    [
        (E12_SIGNED_AT + 2 * DAY, DAY, "signed-too-long-ago"),
        (E12_SIGNED_AT - dt.timedelta(minutes=10), DAY, "signed-in-future"),
    ],
)
def test_e12_freshness_counts_from_the_log_time(now, max_age, reason):
    assert _reason(_e12_signed(_e12_verifier(), now=now, max_age=max_age)) == reason


def test_e12_freshness_allows_small_skew_and_the_ttl_edge():
    verifier = _e12_verifier()
    assert not isinstance(
        _e12_signed(verifier, now=E12_SIGNED_AT - dt.timedelta(minutes=4)), Refusal
    )
    assert not isinstance(_e12_signed(verifier, now=E12_SIGNED_AT + DAY), Refusal)


# ---- E12, malformed: the verifier never raises on bad material -------------------------------

#: Values of the wrong type or out of range, each put in place of every node in turn.
JUNK = (None, True, 10**20, -1, "²", "x", "1" * 5000, [], {}, ["x"], [{}])


def _e12_request(bundle: bytes) -> VerificationRequest:
    return VerificationRequest(
        attestation=_e12("verdict.json"),
        bundle=bundle,
        tree="b431eaaa898b728e7cf1972b49902d03d82e1330",
        key="hq-storage",
        cmd_hash="a00230144882db2d",
        now=E12_SIGNED_AT + dt.timedelta(hours=1),
        max_age=DAY,
    )


def _never_raises(verifier, bundle: bytes) -> list:
    """Both entry points on ``bundle``; a raise fails the test here, not in the caller."""
    return [_e12_signed(verifier, bundle=bundle), verifier.verify(_e12_request(bundle))]


def _nodes(value, path=()):
    """Every node of a JSON value (containers too) as a key/index path."""
    if path:
        yield path
    items = value.items() if isinstance(value, dict) else enumerate(value)
    if isinstance(value, dict | list):
        for key, child in items:
            yield from _nodes(child, (*path, key))


def _replaced(document, path, junk):
    document = copy.deepcopy(document)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = junk
    return document


def _set_entry(**fields):
    return lambda b: _entry(b).update(fields)


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (_set_entry(integratedTime=10**20), "tlog-entry"),
        (_set_entry(integratedTime="²"), "tlog-entry"),
        (_set_entry(integratedTime="1" * 5000), "tlog-entry"),
        (_set_entry(integratedTime=-1), "tlog-entry"),
        (_set_entry(logIndex=str(1 << 64)), "tlog-entry"),
        (_set_entry(logId="x"), "tlog-entry"),
        (_set_entry(kindVersion="dsse"), "tlog-entry"),
        (_set_entry(inclusionPromise=["x"]), "tlog-promise"),
        (lambda b: _entry(b)["inclusionProof"].update(checkpoint="x"), "tlog-checkpoint"),
        (lambda b: _entry(b)["inclusionProof"].update(treeSize="²"), "tlog-inclusion"),
        (lambda b: b["dsseEnvelope"].update(signatures=[]), "bundle-malformed"),
        (lambda b: b["dsseEnvelope"].update(signatures=["x"]), "bundle-malformed"),
        (
            lambda b: b["dsseEnvelope"].update(signatures=b["dsseEnvelope"]["signatures"] * 2),
            "bundle-malformed",
        ),
        (lambda b: b["verificationMaterial"].update(tlogEntries=["x"]), "tlog-entry"),
    ],
    ids=[
        "time-overflow",
        "time-non-ascii-digit",
        "time-overlong",
        "time-negative",
        "index-beyond-int64",
        "log-id-string",
        "kind-version-string",
        "promise-list",
        "checkpoint-string",
        "tree-size-non-ascii-digit",
        "no-signature",
        "signature-string",
        "two-signatures",
        "entry-string",
    ],
)
def test_e12_malformed_bundle_refuses_and_never_raises(mutate, reason):
    for result in _never_raises(_e12_verifier(), _e12_bundle(mutate)):
        assert _reason(result) == reason


def test_e12_every_node_replaced_by_junk_refuses_and_never_raises():
    # The verifier reads every node of the E12 bundle but the empty timestampVerificationData
    # (a Rekor v1 entry's time is the log's), so every other replacement must refuse.
    bundle = json.loads(_e12("verdict.sigstore.jsonl"))
    verifier = _e12_verifier()
    passed = []
    for path in _nodes(bundle):
        for junk in JUNK:
            data = (json.dumps(_replaced(bundle, path, junk)) + "\n").encode()
            result = _e12_signed(verifier, bundle=data)
            if "timestampVerificationData" in path:
                assert isinstance(result, Refusal | sigstore_offline.VerifiedBundle)
            elif not isinstance(result, Refusal):
                passed.append((path, junk))
    assert not passed


@pytest.mark.parametrize(
    "data",
    [b"[" * 100_000 + b"]" * 100_000, b"\xff\xfe", b"null", b'"x"', b"{}" * 2, b""],
    ids=["deep", "not-utf8", "null", "string", "two-documents", "empty"],
)
def test_e12_unreadable_bundle_refuses_and_never_raises(data):
    for result in _never_raises(_e12_verifier(), data):
        assert _reason(result) == "bundle-malformed"


def _e12_root(mutate) -> bytes:
    """The E12 trusted root with its first document (public-good Sigstore) mutated."""
    documents = [json.loads(line) for line in _e12("trusted_root.jsonl").decode().splitlines()]
    mutate(documents[0])
    return ("\n".join(json.dumps(document) for document in documents) + "\n").encode()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["tlogs"][0].update(logId="x"),
        lambda d: d["ctlogs"][0].update(publicKey="x"),
        lambda d: d["certificateAuthorities"][0].update(certChain="x"),
        lambda d: d["certificateAuthorities"][0].update(certChain={"certificates": ["x"]}),
        lambda d: d.update(certificateAuthorities=7),
        lambda d: d["certificateAuthorities"][0]["validFor"].update(start="²"),
    ],
    ids=[
        "log-id-string",
        "public-key-string",
        "chain-string",
        "certificate-string",
        "authorities-number",
        "valid-for",
    ],
)
def test_e12_malformed_trusted_root_refuses_and_never_raises(mutate):
    root = _e12_root(mutate)
    verifier = _e12_verifier(
        _e12_pins(trusted_root_sha256=hashlib.sha256(root).hexdigest()), root=root
    )
    for result in _never_raises(verifier, _e12("verdict.sigstore.jsonl")):
        assert _reason(result) == "trusted-root-malformed"


def test_e12_trusted_root_nodes_replaced_by_junk_never_raise():
    # Not every trusted-root field is read (baseUrl, keyDetails, ...), so some replacements
    # still verify; none may raise.
    documents = [json.loads(line) for line in _e12("trusted_root.jsonl").decode().splitlines()]
    for path in _nodes(documents):
        for junk in (None, "x"):
            root = ("\n".join(json.dumps(d) for d in _replaced(documents, path, junk))).encode()
            pins = _e12_pins(trusted_root_sha256=hashlib.sha256(root).hexdigest())
            result = _e12_signed(_e12_verifier(pins, root=root))
            assert isinstance(result, Refusal | sigstore_offline.VerifiedBundle)


def test_an_unanticipated_error_is_a_refusal_that_echoes_nothing():
    def broken(bundle, root):
        raise RuntimeError("planted-dummy-detail")

    verifier = _e12_verifier(bundle_verifier=broken)
    for result in _never_raises(verifier, _e12("verdict.sigstore.jsonl")):
        assert _reason(result) == "bundle-malformed"
        assert "planted" not in result.detail


# ---- the validator repository ----------------------------------------------------------------


@pytest.fixture
def git_env(monkeypatch):
    # Hermetic git: no system or user config (no signing, no hooks), fixed identity and dates.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    for who in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{who}_NAME", "planted")
        monkeypatch.setenv(f"GIT_{who}_EMAIL", "planted@example.invalid")
        monkeypatch.setenv(f"GIT_{who}_DATE", "2026-12-14T00:00:00+00:00")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _write_validator(repo: Path, marker: str) -> None:
    for entry in validator_paths(WORKFLOW):
        path = entry + "action.yml" if entry.endswith("/") else entry
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"planted {path} {marker}\n")


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, git_env):
    """``main`` holds validator V1 then V2 (another workflow blob); ``side`` holds V3, unmerged."""
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    _write_validator(path, "v1")
    v1 = _commit(path, "validator v1")
    (path / WORKFLOW).write_text("planted workflow v2\n")
    v2 = _commit(path, "validator v2: another workflow blob")
    _git(path, "checkout", "-q", "-b", "side")
    (path / WORKFLOW).write_text("planted workflow v3\n")
    v3 = _commit(path, "validator v3, never merged")
    _git(path, "checkout", "-q", "main")
    return path, {"v1": v1, "v2": v2, "v3": v3}


def _digest(repo_path: Path, commit: str) -> str:
    return validator_digest(commit, workflow=WORKFLOW, repo=repo_path).digest


def _attestation(repo_path: Path, commit: str, **changes) -> dict:
    local = validator_digest(commit, workflow=WORKFLOW, repo=repo_path)
    runner = {
        "environment": "github-hosted",
        "os": "Linux",
        "arch": "X64",
        "image": {"name": "ubuntu24", "version": "20261201.1", "digest": None},
        "runner_version": None,
        "label": None,
    }
    value = {
        "schema": "beadhive.remote-attestation/v1",
        "producer": {"backend": BACKEND, "type": "gh-actions"},
        "candidate": {"commit": COMMIT, "tree": TREE},
        "request": {
            "bead": "bh-x1.2",
            "corr": "0f8fad5b-d9cb-469f-a165-70867728950e",
            "wrapper": None,
        },
        "key": "stateful",
        "cmd": CMD,
        "cmd_hash": CMD_HASH,
        "outcome": "pass",
        "exit_code": 0,
        "problems": [],
        "shards": {
            "count": 1,
            "reconciled": True,
            "disjoint": True,
            "collected_selected": 6,
            "verdict_sha256": ["e" * 64],
        },
        "junit": {
            "expected": True,
            "sha256": "e" * 64,
            "tests": 6,
            "passed": 5,
            "failed": 0,
            "errors": 0,
            "skipped": 1,
        },
        "fence": {
            "state": "fenced",
            "mechanisms": ["sysctl"],
            "shards": [{"index": 1, "state": "fenced", "mechanism": "sysctl"}],
        },
        "runner": {"signer": runner, "shards": [{"index": 1, **runner}]},
        "workflow": {
            "repository": REPOSITORY,
            "repository_id": 123456789,
            "path": WORKFLOW,
            "ref": "refs/heads/main",
            "sha": commit,
            "event": "workflow_dispatch",
            "run_id": 1,
            "run_attempt": 1,
            "run_url": f"https://github.com/{REPOSITORY}/actions/runs/1",
        },
        "validator": local.to_json(),
        "cache": {"signer": "none", "shards": [{"index": 1, "mode": "none", "manifests": []}]},
        "result_protocol": {"applied": False, "verdicts": []},
        "created_at": "2026-12-14T10:00:00Z",
        "wall_seconds": 420.0,
    }
    for dotted, item in changes.items():
        target = value
        *parents, leaf = dotted.split("__")
        for parent in parents:
            target = target[parent]
        target[leaf] = item
    return signed.parse_remote_attestation(value)


def _config(repo_path: Path, root: bytes, digests) -> ValidationTrustConfig:
    return ValidationTrustConfig(
        type="gh-actions",
        mode="shadow",
        validator_digests=list(digests),
        pins={
            "repository_id": 123456789,
            "identity": IDENTITY,
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": hashlib.sha256(root).hexdigest(),
        },
    )


@pytest.fixture(scope="module")
def sigstore() -> Sigstore:
    return Sigstore()


def _run(
    sigstore: Sigstore,
    repo_path: Path,
    attestation: dict,
    *,
    signer_commit: str,
    digests=None,
    tree: str = TREE,
    key: str = "stateful",
    cmd_hash: str = CMD_HASH,
    claims: dict | None = None,
    now: dt.datetime = SIGNED_AT + dt.timedelta(minutes=30),
    **build,
):
    """Sign ``attestation`` in the planted Sigstore and verify it as the seam would."""
    data = signed.attestation_text(attestation).encode()
    bundle = sigstore.build(data, claims or production_claims(sha=signer_commit), **build)
    root = sigstore.trusted_root()
    verifier = KeylessVerifier.from_trust_config(
        BACKEND,
        _config(
            repo_path, root, [_digest(repo_path, signer_commit)] if digests is None else digests
        ),
        trusted_root=root,
        repo=repo_path,
        integration_branch="main",
    )
    assert isinstance(verifier, AttestationVerifier)
    return verifier.verify(
        VerificationRequest(
            attestation=data,
            bundle=bundle,
            tree=tree,
            key=key,
            cmd_hash=cmd_hash,
            now=now,
            max_age=DAY,
        )
    )


# ---- the production-shaped positive, end to end ----------------------------------------------


def test_production_shape_passes_with_production_pins(sigstore, repo):
    path, commits = repo
    result = _run(sigstore, path, _attestation(path, commits["v1"]), signer_commit=commits["v1"])
    assert isinstance(result, VerifiedAttestation), result
    assert result.verified
    assert result.attestation["candidate"]["tree"] == TREE
    assert result.validator.digest == _digest(path, commits["v1"])
    assert result.validator.commit == commits["v1"]
    assert result.certificate.build_trigger == "workflow_dispatch"
    assert result.signed_at == SIGNED_AT
    assert result.rekor_log_index == 42
    assert result.signature_format == "sigstore-bundle"
    assert result.verifier == VERIFIER_NAME
    assert result.pins_digest == keyless_pins(_config(path, sigstore.trusted_root(), [])).digest()


# ---- the acceptance table: each fails closed with its own reason -----------------------------


def test_tampered_attestation_fails_closed(sigstore, repo):
    path, commits = repo
    attestation = _attestation(path, commits["v1"])
    data = signed.attestation_text(attestation).encode()
    bundle = sigstore.build(data, production_claims(sha=commits["v1"]))
    root = sigstore.trusted_root()
    tampered = signed.attestation_text({**attestation, "outcome": "pass", "key": "unit"}).encode()
    verifier = KeylessVerifier.from_trust_config(
        BACKEND,
        _config(path, root, [_digest(path, commits["v1"])]),
        trusted_root=root,
        repo=path,
        integration_branch="main",
    )
    result = verifier.verify(
        VerificationRequest(
            attestation=tampered,
            bundle=bundle,
            tree=TREE,
            key="unit",
            cmd_hash=CMD_HASH,
            now=SIGNED_AT,
            max_age=DAY,
        )
    )
    assert _reason(result) == "subject-digest"


def test_other_tree_fails_closed(sigstore, repo):
    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v1"]),
        signer_commit=commits["v1"],
        tree="c" * 40,
    )
    assert _reason(result) == "tree"


def test_other_workflow_blob_fails_closed(sigstore, repo):
    # The certificate says the validator ran at v2, whose workflow blob differs from the v1
    # validator the attestation claims: the digest local git computes at v2 is not the signed one.
    path, commits = repo
    attestation = _attestation(
        path,
        commits["v2"],
        validator=validator_digest(commits["v1"], workflow=WORKFLOW, repo=path).to_json(),
    )
    result = _run(
        sigstore,
        path,
        attestation,
        signer_commit=commits["v2"],
        digests=[_digest(path, commits["v1"]), _digest(path, commits["v2"])],
    )
    assert _reason(result) == "validator-digest-mismatch"


def test_unknown_validator_digest_fails_closed(sigstore, repo):
    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v2"]),
        signer_commit=commits["v2"],
        digests=[_digest(path, commits["v1"])],
    )
    assert _reason(result) == "validator-digest-unknown"


def test_unreachable_validator_commit_fails_closed(sigstore, repo):
    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v3"]),
        signer_commit=commits["v3"],
        digests=[_digest(path, commits["v3"])],
    )
    assert _reason(result) == "validator-commit-unreachable"


def test_missing_validator_commit_is_a_failure_not_a_skip(sigstore, repo):
    path, commits = repo
    absent = "9" * 40
    attestation = _attestation(path, commits["v1"], workflow__sha=absent)
    result = _run(
        sigstore, path, attestation, signer_commit=absent, digests=[_digest(path, commits["v1"])]
    )
    assert _reason(result) == "validator-commit-missing"


# ---- the attested path set (bh-x66bre, trust ADR amendment VP) -------------------------------
#
# A run's validator is ``workflow_sha``, so its path set is that commit's constant, which can be
# older than the candidate's: v0.54.3 added ``validate-git.yml`` to the candidate's set, absent
# at the v0.54.2 ``workflow_sha``, and every remote key was refused.  The verifier recomputes
# over the attested set; the table pins what that accepts and what still refuses.

NEW_PATH = ".github/workflows/validate-git.yml"
NEW_TOOLING = tuple(validator_domain.VALIDATOR_TOOLING_PATHS)
OLD_TOOLING = tuple(entry for entry in NEW_TOOLING if entry != NEW_PATH)
SETUP_DIR = ".github/actions/validate-setup/"
DROPPED = "scripts/toolchain.toml"


def _set_of(tooling) -> tuple[str, ...]:
    return tuple(sorted({WORKFLOW, *tooling}))


def _write_set(repo: Path, tooling, marker: str) -> None:
    for entry in _set_of(tooling):
        path = entry + "action.yml" if entry.endswith("/") else entry
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"planted {path} {marker}\n")


def _honest(repo: Path, commit: str, paths) -> dict:
    """The ``validator`` object an honest writer at ``commit`` records for path set ``paths``."""
    blobs = select_validator_blobs(read_tree(commit, repo=repo), paths)
    return ValidatorDigest.of(commit, blobs).to_json()


@pytest.fixture
def path_set_repo(tmp_path, git_env):
    """``main``: ``old`` holds the old path set, ``new`` adds ``NEW_PATH`` (the candidate's
    set), ``grown`` adds a file under the setup directory that no attested set names."""
    path = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    _write_set(path, OLD_TOOLING, "v1")
    old = _commit(path, "validator: the old path set")
    _write_set(path, NEW_TOOLING, "v1")
    new = _commit(path, "validator: the new path set")
    (path / SETUP_DIR / "extra.sh").write_text("planted extra\n")
    grown = _commit(path, "validator: a file added under the setup directory")
    commits = {"old": old, "new": new, "grown": grown}
    sets = {
        "old": _honest(path, old, _set_of(OLD_TOOLING)),
        "new": _honest(path, new, _set_of(NEW_TOOLING)),
        "shrunk": _honest(path, new, tuple(p for p in _set_of(NEW_TOOLING) if p != DROPPED)),
        "no-workflow": _honest(path, new, tuple(p for p in _set_of(NEW_TOOLING) if p != WORKFLOW)),
    }
    return path, commits, sets


def _attested(sets, row: str) -> dict:
    """The ``validator`` object of each row's attestation."""
    return {
        "old": sets["old"],
        "new": sets["new"],
        "absent": sets["new"],
        "shrunk": sets["shrunk"],
        "no-workflow": sets["no-workflow"],
        "mismatch": {"digest": sets["old"]["digest"], "paths": sets["new"]["paths"]},
        # The honest digest, but its paths out of order: the signed set must be the sorted one.
        "unsorted": {"digest": sets["new"]["digest"], "paths": sets["new"]["paths"][::-1]},
        # The honest digest, but the setup directory as one entry rather than its blobs: it
        # selects the same blobs, yet the coverage check names blobs, so it refuses.
        "directory-entry": {
            "digest": sets["new"]["digest"],
            "paths": sorted(
                {SETUP_DIR, *(p for p in sets["new"]["paths"] if not p.startswith(SETUP_DIR))},
                key=str.encode,
            ),
        },
    }[row]


#: (id, candidate tooling, validator commit, attested object, allow-listed sets, outcome, detail)
PATH_SET_TABLE = [
    ("matches-candidate", NEW_TOOLING, "new", "new", ("new",), "accept", None),
    # v0.54.3: the candidate's constant has a path absent at workflow_sha; the run attested the
    # older set, which is allow-listed.  Today this refuses (validator-digest-mismatch).
    ("bootstrap-v0543", NEW_TOOLING, "old", "old", ("old",), "accept", None),
    (
        "absent-at-workflow-sha",
        NEW_TOOLING,
        "old",
        "absent",
        ("new",),
        "validator-digest-mismatch",
        "absent at the commit",
    ),
    (
        "shrunk-not-allow-listed",
        NEW_TOOLING,
        "new",
        "shrunk",
        ("new",),
        "validator-digest-unknown",
        None,
    ),
    (
        "unsorted",
        NEW_TOOLING,
        "new",
        "unsorted",
        ("new",),
        "validator-digest-mismatch",
        "is not the",
    ),
    (
        "directory-entry",
        NEW_TOOLING,
        "new",
        "directory-entry",
        ("new",),
        "validator-digest-mismatch",
        "omits .github/actions/validate-setup/action.yml",
    ),
    (
        "recomputed-not-attested",
        NEW_TOOLING,
        "new",
        "mismatch",
        ("old", "new"),
        "validator-digest-mismatch",
        "is not the",
    ),
    (
        "directory-grown",
        NEW_TOOLING,
        "grown",
        "new",
        ("new",),
        "validator-digest-mismatch",
        "omits .github/actions/validate-setup/extra.sh",
    ),
    (
        "no-verdict-workflow",
        NEW_TOOLING,
        "new",
        "no-workflow",
        ("new", "no-workflow"),
        "validator-digest-mismatch",
        "does not name the verdict workflow",
    ),
]


@pytest.mark.parametrize(
    ("candidate", "at", "row", "allowed", "outcome", "detail"),
    [row[1:] for row in PATH_SET_TABLE],
    ids=[row[0] for row in PATH_SET_TABLE],
)
def test_the_validator_is_verified_over_the_attested_path_set(
    monkeypatch, path_set_repo, candidate, at, row, allowed, outcome, detail
):
    path, commits, sets = path_set_repo
    monkeypatch.setattr(validator_domain, "VALIDATOR_TOOLING_PATHS", candidate)
    verifier = KeylessVerifier(
        backend=BACKEND,
        pins=keyless_pins(_config(path, b"", [])),
        trusted_root=b"",
        validator_digests=[sets[name]["digest"] for name in allowed],
        repo=path,
        integration_branch="main",
    )
    attested = _attested(sets, row)
    if outcome == "accept":
        local = verifier._check_validator(commits[at], {"validator": attested})
        assert local.commit == commits[at]
        assert local.digest == attested["digest"]
        return
    with pytest.raises(keyless_policy.VerificationRefusal) as refused:
        verifier._check_validator(commits[at], {"validator": attested})
    assert refused.value.refusal.reason == outcome
    if detail is not None:
        assert detail in refused.value.refusal.detail


def test_the_v0543_bootstrap_verifies_end_to_end(monkeypatch, sigstore, path_set_repo):
    # The attestation is written by the old validator (its own constant), then verified by a
    # candidate whose constant names NEW_PATH, absent at workflow_sha: the case v0.54.3 refused.
    path, commits, sets = path_set_repo
    monkeypatch.setattr(validator_domain, "VALIDATOR_TOOLING_PATHS", OLD_TOOLING)
    attestation = _attestation(path, commits["old"])
    assert attestation["validator"] == sets["old"]
    monkeypatch.setattr(validator_domain, "VALIDATOR_TOOLING_PATHS", NEW_TOOLING)
    with pytest.raises(validator_domain.ValidatorDigestError, match="absent at the commit"):
        validator_digest(commits["old"], workflow=WORKFLOW, repo=path)  # today's recomputation
    result = _run(
        sigstore, path, attestation, signer_commit=commits["old"], digests=[sets["old"]["digest"]]
    )
    assert isinstance(result, VerifiedAttestation), result
    assert result.validator.digest == sets["old"]["digest"]
    assert list(result.validator.paths) == sets["old"]["paths"]


def test_an_attestation_without_a_path_set_is_refused_by_the_schema(sigstore, path_set_repo):
    # The schema requires validator.paths: a document without it never reaches the validator
    # check, so it is refused as attestation-schema, as before the attested path set.
    path, commits, sets = path_set_repo
    attestation = _attestation(path, commits["new"])
    del attestation["validator"]["paths"]
    result = _run(
        sigstore, path, attestation, signer_commit=commits["new"], digests=[sets["new"]["digest"]]
    )
    assert _reason(result) == "attestation-schema"


# ---- the rest of the fail-closed edges ------------------------------------------------------


def test_envelope_signed_by_another_key_fails_signature(sigstore, repo):
    from cryptography.hazmat.primitives.asymmetric import ec

    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v1"]),
        signer_commit=commits["v1"],
        envelope_key=ec.generate_private_key(ec.SECP256R1()),
    )
    assert _reason(result) == "signature"


def test_a_bundle_from_another_sigstore_fails_the_chain(sigstore, repo):
    path, commits = repo
    attestation = _attestation(path, commits["v1"])
    data = signed.attestation_text(attestation).encode()
    bundle = Sigstore().build(data, production_claims(sha=commits["v1"]))
    root = sigstore.trusted_root()
    verifier = KeylessVerifier.from_trust_config(
        BACKEND,
        _config(path, root, [_digest(path, commits["v1"])]),
        trusted_root=root,
        repo=path,
        integration_branch="main",
    )
    request = VerificationRequest(
        attestation=data,
        bundle=bundle,
        tree=TREE,
        key="stateful",
        cmd_hash=CMD_HASH,
        now=SIGNED_AT,
        max_age=DAY,
    )
    # Another Rekor key: its log is not in this trusted root.
    assert _reason(verifier.verify(request)) == "tlog-entry"


@pytest.mark.parametrize(
    ("claim", "value", "reason"),
    [
        ("runner_environment", "self-hosted", "certificate-runner"),
        ("build_trigger", "push", "certificate-trigger"),
        ("source_repository_ref", "refs/heads/feature", "certificate-source-ref"),
        ("source_repository_identifier", "1", "certificate-repository"),
        ("source_repository_uri", "https://github.com/fork/example", "certificate-repository"),
        ("run_invocation_uri", None, "certificate-claims"),
        (
            "build_signer_uri",
            IDENTITY.replace("@refs/heads/main", "@refs/heads/feature"),
            "certificate-identity",
        ),
    ],
)
def test_certificate_claims_against_production_pins(sigstore, repo, claim, value, reason):
    path, commits = repo
    claims = production_claims(sha=commits["v1"])
    claims[claim] = value
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v1"]),
        signer_commit=commits["v1"],
        claims=claims,
    )
    assert _reason(result) == reason


@pytest.mark.parametrize(
    ("changes", "request_changes", "reason"),
    [
        ({"producer": {"backend": "other", "type": "gh-actions"}}, {}, "producer"),
        ({}, {"key": "unit"}, "key"),
        ({}, {"cmd_hash": "0" * 16}, "cmd-hash"),
        ({"workflow__event": "push"}, {}, "verdict-certificate"),
        ({"workflow__ref": "refs/heads/feature"}, {}, "verdict-certificate"),
        (
            {
                "workflow__run_id": 2,
                "workflow__run_url": f"https://github.com/{REPOSITORY}/actions/runs/2",
            },
            {},
            "verdict-certificate",
        ),
        ({"workflow__run_attempt": 2}, {}, "verdict-certificate"),
        ({"workflow__repository_id": 7}, {}, "verdict-certificate"),
        ({"workflow__path": ".github/workflows/other.yml"}, {}, "verdict-certificate"),
        ({"runner__signer__environment": "self-hosted"}, {}, "verdict-certificate"),
    ],
)
def test_the_attestation_must_agree_with_the_certificate_and_the_client(
    sigstore, repo, changes, request_changes, reason
):
    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v1"], **changes),
        signer_commit=commits["v1"],
        **request_changes,
    )
    assert _reason(result) == reason


def test_the_attestation_sha_must_be_the_certificate_digest(sigstore, repo):
    path, commits = repo
    attestation = _attestation(path, commits["v1"])
    result = _run(sigstore, path, attestation, signer_commit=commits["v2"], digests=[])
    assert _reason(result) == "verdict-certificate"


def test_stale_planted_attestation_is_refused(sigstore, repo):
    path, commits = repo
    result = _run(
        sigstore,
        path,
        _attestation(path, commits["v1"]),
        signer_commit=commits["v1"],
        now=SIGNED_AT + 2 * DAY,
    )
    assert _reason(result) == "signed-too-long-ago"


def test_unset_pins_refuse_every_verification(repo):
    path, _commits = repo
    verifier = KeylessVerifier.from_trust_config(
        BACKEND,
        ValidationTrustConfig(type="gh-actions"),
        trusted_root=b"{}",
        repo=path,
        integration_branch="main",
    )
    assert isinstance(verifier, RefusingVerifier)
    result = verifier.verify(
        VerificationRequest(
            attestation=b"{}",
            bundle=b"{}",
            tree=TREE,
            key="stateful",
            cmd_hash=CMD_HASH,
            now=SIGNED_AT,
            max_age=DAY,
        )
    )
    assert _reason(result) == "pins-incomplete"


@pytest.mark.parametrize(
    ("build", "reason"),
    [
        (
            {"leaf_shape": LeafShape(not_before=-2 * DAY, not_after=-DAY)},
            "certificate-chain",
        ),
        (
            {"leaf_shape": LeafShape(not_before=DAY, not_after=2 * DAY)},
            "certificate-chain",
        ),
        (
            {"leaf_shape": LeafShape(usages=(ExtendedKeyUsageOID.SERVER_AUTH,))},
            "certificate-usage",
        ),
        ({"leaf_shape": LeafShape(ca=True)}, "certificate-usage"),
        ({"leaf_shape": LeafShape(sct=False)}, "certificate-sct"),
        (
            {"leaf_shape": LeafShape(extra_sans=("https://example.invalid/planted",))},
            "certificate-claims",
        ),
        ({"payload_type": "application/json"}, "statement"),
    ],
    ids=["expired", "not-yet-valid", "server-auth", "ca", "no-sct", "two-sans", "payload-type"],
)
def test_a_planted_leaf_or_envelope_off_by_one_property_fails_closed(sigstore, repo, build, reason):
    path, commits = repo
    result = _run(
        sigstore, path, _attestation(path, commits["v1"]), signer_commit=commits["v1"], **build
    )
    assert _reason(result) == reason


def test_a_validator_commit_without_the_validator_fails_closed(sigstore, repo):
    # ValidatorDigestError: the commit is on main, but the validator's files are not in it.
    path, commits = repo
    _git(path, "rm", "-q", WORKFLOW)
    bare = _commit(path, "validator removed")
    attestation = _attestation(path, commits["v1"], workflow__sha=bare)
    result = _run(
        sigstore, path, attestation, signer_commit=bare, digests=[_digest(path, commits["v1"])]
    )
    assert _reason(result) == "validator-digest-mismatch"
    assert "cannot be digested" in result.detail


def test_a_signer_digest_that_is_not_an_object_id_never_reaches_git(repo):
    path, _commits = repo
    calls = []

    def git(args, cwd):
        calls.append(args)
        return 0, b""

    verifier = KeylessVerifier(
        backend=BACKEND,
        pins=_e12_pins(),
        trusted_root=b"",
        validator_digests=(),
        repo=path,
        integration_branch="main",
        git=git,
    )
    with pytest.raises(keyless_policy.VerificationRefusal) as refused:
        verifier._check_validator("--output=/dev/null", {})
    assert refused.value.refusal.reason == "certificate-claims"
    assert calls == []


def test_the_verifier_git_never_fetches_prompts_or_replaces(monkeypatch, repo):
    path, commits = repo
    assert KeylessVerifier.__init__.__kwdefaults__["git"] is adapter_module.run_local_git
    code, out = adapter_module.run_local_git(["rev-parse", "main"], path)
    assert (code, out.decode().strip()) == (0, commits["v2"])

    seen = {}

    def run(argv, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(adapter_module.subprocess, "run", run)
    adapter_module.run_local_git(["cat-file", "-e", commits["v1"]], path)
    env = seen["env"]
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_NO_REPLACE_OBJECTS"] == "1"
    assert seen["stdin"] is subprocess.DEVNULL

    def missing(argv, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(adapter_module.subprocess, "run", missing)
    assert adapter_module.run_local_git(["status"], path) == (127, b"")


@pytest.mark.parametrize(
    ("config", "trusted_root", "reason"),
    [
        (
            ValidationTrustConfig.model_construct(type="gitea-act"),
            b"{}",
            "pins-incomplete",
        ),
        (None, "{}", "trusted-root-malformed"),
        (None, None, "trusted-root-malformed"),
    ],
    ids=["other-type", "text-root", "no-root"],
)
def test_from_trust_config_refuses_another_type_or_a_non_bytes_root(
    repo, config, trusted_root, reason
):
    path, _commits = repo
    if config is None:
        config = _config(path, b"{}", [])
    verifier = KeylessVerifier.from_trust_config(
        BACKEND, config, trusted_root=trusted_root, repo=path, integration_branch="main"
    )
    assert isinstance(verifier, RefusingVerifier)
    assert verifier.refusal.reason == reason


# ---- the pure parts --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "identity",
    [
        "",
        "https://github.com/example/example/.github/workflows/validate-dispatch.yml",
        "https://github.com/example/.github/workflows/validate-dispatch.yml@refs/heads/main",
        "https://github.com/example/example/scripts/x.yml@refs/heads/main",
        "https://github.com/example/example/.github/workflows/validate-dispatch.yml@refs/tags/v1",
        "http://github.com/example/example/.github/workflows/validate-dispatch.yml@refs/heads/main",
    ],
)
def test_pins_refuse_a_malformed_identity(identity):
    with pytest.raises(PinsError):
        KeylessPins(
            identity=identity,
            source_ref="refs/heads/main",
            trigger="workflow_dispatch",
            repository_id=1,
            trusted_root_sha256="0" * 64,
        )


def test_pins_derive_repository_and_workflow_from_the_identity():
    pins = KeylessPins(
        identity=IDENTITY,
        source_ref="refs/heads/main",
        trigger="workflow_dispatch",
        repository_id=1,
        trusted_root_sha256="0" * 64,
    )
    assert pins.repository == REPOSITORY
    assert pins.workflow_path == WORKFLOW
    assert pins.repository_uri == f"https://github.com/{REPOSITORY}"
    assert pins.digest() == copy.deepcopy(pins).digest()
    assert (
        pins.digest()
        != KeylessPins(
            identity=IDENTITY,
            source_ref="refs/heads/main",
            trigger="workflow_dispatch",
            repository_id=2,
            trusted_root_sha256="0" * 64,
        ).digest()
    )


@pytest.mark.parametrize(
    "missing", ["repository_id", "identity", "source_ref", "trusted_root_sha256"]
)
def test_keyless_pins_refuses_each_unset_config_pin(missing):
    pins = {
        "repository_id": 1,
        "identity": IDENTITY,
        "source_ref": "refs/heads/main",
        "trusted_root_sha256": "0" * 64,
    }
    del pins[missing]
    with pytest.raises(PinsError):
        keyless_pins(ValidationTrustConfig(type="gh-actions", pins=pins))


def test_refusal_reasons_are_unique_and_closed():
    assert len(set(REFUSAL_REASONS)) == len(REFUSAL_REASONS)
    with pytest.raises(ValueError):
        Refusal("made-up", "detail")
    assert Refusal("tree", "x").verified is False
