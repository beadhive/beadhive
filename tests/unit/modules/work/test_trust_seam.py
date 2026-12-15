"""The trust seam protocol and AdvisoryOnly (trust ADR section 6, "The trust seam"; routing D10).

AdvisoryOnly is the policy in force until the real seam lands: ``counts`` is true for a
``local`` entry at every column and false for every remote entry, for every key; ``attest``
always answers Advisory.
"""

from __future__ import annotations

import itertools

import pytest

from beadhive.modules.work.contracts import trust_seam
from beadhive.modules.work.contracts.remote_backend import RemoteVerdict, RunRef
from beadhive.modules.work.contracts.trust_seam import (
    ADVISORY_ONLY_REASON,
    COLUMNS,
    Accepted,
    Advisory,
    AdvisoryOnly,
    BackendEntry,
    RemoteResult,
    TrustPolicy,
)
from beadhive.modules.work.domain.landing_boundary import landing_boundary
from beadhive.modules.work.domain.remote_validation import ArtifactName

TREE = "a" * 40
COMMIT = "b" * 40
WRAPPER = "c" * 40
CMD_HASH = "0123456789abcdef"
KEYS = ("docs", "unit", "stateful", "root-composition", "architecture-contracts", "rust")

LOCAL = BackendEntry.local("factory-local-any")
REMOTE_ENTRIES = (
    BackendEntry("gh-actions", "gh-actions", "candidate-ref"),
    BackendEntry("gh-phase2", "gh-actions", "main-with-input"),
    BackendEntry("factory-gitea", "gitea-act", "main-with-input"),
    BackendEntry("gitea-ref", "gitea-act", "candidate-ref"),
    BackendEntry("hq-workers", "hyperqueue", "cross-host"),
    BackendEntry("kueue", "k8s-kueue", "same-host"),
)


def _ref() -> RunRef:
    return RunRef(
        backend="gh-actions",
        repository="example/example",
        ref="refs/heads/validate/bh-x-" + COMMIT[:12],
        head_sha=WRAPPER,
        commit=COMMIT,
        tree=TREE,
        bead="bh-x",
        run_id=7,
        run_attempt=1,
    )


def _result(**changes) -> RemoteResult:
    verdict = RemoteVerdict(shard=ArtifactName("verdict", "docs", 1, 1), verdict={"tree": TREE})
    return RemoteResult(**{"ref": _ref(), "verdicts": (verdict,), **changes})


# ---- AdvisoryOnly ---------------------------------------------------------------------------


def test_advisory_only_satisfies_the_protocol():
    assert isinstance(AdvisoryOnly(), TrustPolicy)


@pytest.mark.parametrize(("key", "boundary"), list(itertools.product(KEYS, COLUMNS)))
def test_advisory_only_counts_local_at_every_column(key, boundary):
    assert AdvisoryOnly().counts(LOCAL, key, boundary) is True


@pytest.mark.parametrize(
    ("entry", "key", "boundary"), list(itertools.product(REMOTE_ENTRIES, KEYS, COLUMNS))
)
def test_advisory_only_never_counts_a_remote_entry(entry, key, boundary):
    assert AdvisoryOnly().counts(entry, key, boundary) is False


@pytest.mark.parametrize("entry", (LOCAL, *REMOTE_ENTRIES))
@pytest.mark.parametrize("boundary", COLUMNS)
def test_advisory_only_attest_is_always_advisory(entry, boundary):
    for result in (_result(), _result(attestation={"schema": "x"}, bundle=None)):
        decision = AdvisoryOnly().attest(entry, "docs", boundary, TREE, CMD_HASH, result)
        assert decision == Advisory(ADVISORY_ONLY_REASON)
        assert decision.counts is False


def test_advisory_only_refuses_a_phase_string_as_a_boundary():
    # The boundary is always landing_boundary's answer, never a phase or profile name.
    with pytest.raises(ValueError, match="boundary"):
        AdvisoryOnly().counts(LOCAL, "docs", "merge-main")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="boundary"):
        AdvisoryOnly().attest(LOCAL, "docs", "check", TREE, CMD_HASH, _result())  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("tree", "cmd_hash", "key"),
    [("W", CMD_HASH, "docs"), (TREE, "short", "docs"), (TREE, CMD_HASH, "bad key")],
)
def test_attest_refuses_malformed_client_identity(tree, cmd_hash, key):
    with pytest.raises(ValueError):
        AdvisoryOnly().attest(REMOTE_ENTRIES[1], key, "submit", tree, cmd_hash, _result())


def test_the_seam_composes_with_landing_boundary():
    boundary = landing_boundary("merge", "main", "refs/heads/main")
    assert boundary == "finish"
    assert AdvisoryOnly().counts(LOCAL, "unit", boundary)
    assert not AdvisoryOnly().counts(REMOTE_ENTRIES[1], "unit", boundary)
    assert trust_seam.landing_boundary is landing_boundary


# ---- BackendEntry ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "type_", "shape"),
    [
        ("bad name", "local", "in-process"),
        ("x", "nope", "in-process"),
        ("x", "local", "candidate-ref"),
        ("x", "gh-actions", "in-process"),
        ("x", "gh-actions", "push"),
        ("x", "gitea-act", "in-process"),
        ("x", "hyperqueue", "in-process"),
        ("x", "hyperqueue", "bad shape!"),
    ],
)
def test_backend_entry_refuses_bad_shapes(name, type_, shape):
    with pytest.raises(ValueError):
        BackendEntry(name, type_, shape)


def test_backend_entry_local_constructor():
    assert LOCAL == BackendEntry("factory-local-any", "local", "in-process")
    assert LOCAL.is_local and not REMOTE_ENTRIES[0].is_local


# ---- RemoteResult, Accepted, Advisory -------------------------------------------------------


def test_remote_result_fields_and_signed_shape(tmp_path):
    result = _result()
    assert result.attestation is None and result.bundle is None and not result.signed
    signed = _result(attestation={"schema": "x"}, bundle=tmp_path / "bundle.json")
    assert signed.signed
    with pytest.raises(ValueError, match="bundle"):
        _result(bundle=tmp_path / "bundle.json")
    with pytest.raises(TypeError):
        _result(verdicts=[])
    with pytest.raises(TypeError):
        _result(ref="not a ref")


def test_accepted_names_what_it_vouches_for():
    accepted = Accepted(REMOTE_ENTRIES[1], "unit", "submit", TREE, CMD_HASH)
    assert accepted.counts is True
    with pytest.raises(ValueError, match="local"):
        Accepted(LOCAL, "unit", "submit", TREE, CMD_HASH)
    with pytest.raises(ValueError):
        Accepted(REMOTE_ENTRIES[1], "unit", "merge-main", TREE, CMD_HASH)  # type: ignore[arg-type]


def test_advisory_needs_a_reason():
    with pytest.raises(ValueError):
        Advisory("  ")
