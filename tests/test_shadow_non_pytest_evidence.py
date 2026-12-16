"""The recorded shadow evidence of run 49759545432 for unsharded non-pytest keys (bh-9n8pt4).

Run 49759545432 returned ``unit`` and ``architecture-contracts`` (both one shard, both lint-only
recipes: ``junit_expected: false``) at ``finish-exact``; the recorded trust reports refused them
on ``shard-verdicts`` ("shard 1 has no JUnit counts") and ``fence`` ("reports no fenced leg but
is not fence-exempt"), so doctor named ``shard-verdicts`` the first failed check and the pairs
never counted.  The verifier was wrong (bh-l1igk7: a declared non-pytest key passes without
counts); ``fence`` is trust config (``fence_exempt_keys``), not code.

The fixtures are the run's own bytes: the fetched shard verdict
(``non_pytest_verdicts/<key>.json``), the signed key attestation and the recorded trust report
(``non_pytest_verdicts/shadow-49759545432/``).  The attestation is re-signed by the planted
Sigstore (``test_trust_policy``'s world) with only what binds it to the real validator replaced
(``validator`` and ``workflow.sha``: the world's validator repository); every other field --
key, ``cmd_hash``, candidate, request, shards, JUnit, fence, runner, cache, run, the signing
instant -- is the run's.  No network, no wall clock, planted dummies only.

| Check | Expected | Tests |
|---|---|---|
| Recorded evidence, re-evaluated | every check the recorded report has, except ``shard-verdicts``
  now holds | ``test_the_recorded_evidence_reproduces_with_shard_verdicts_now_holding`` |
| Recorded evidence, fence-exempt | clean; the pair is ``agree`` when local is green |
  ``test_the_recorded_evidence_counts_as_agree_when_local_is_green``; against a red local it is a
  contradicted green (``test_the_recorded_evidence_against_a_red_local_*``) |
| A real shard mismatch | still refused (``shard-verdicts``), the pair never agrees |
  ``test_a_real_shard_mismatch_is_still_refused`` |
| The evidence relabelled as a pytest key | refused: no JUnit counts |
  ``test_the_evidence_relabelled_as_a_pytest_key_is_refused`` |
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from tests import test_trust_policy as _tp
from tests.test_trust_policy import WORKFLOW, Material, World

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application import shadow_report as sr
from beadhive.modules.work.application.attested_store import AttestedStore
from beadhive.modules.work.application.trust_policy import (
    ConfiguredTrustPolicy,
    TrustReport,
    keyless_factory,
)
from beadhive.modules.work.application.validator_digest import validator_digest
from beadhive.modules.work.contracts.remote_backend import RemoteVerdict, RunRef
from beadhive.modules.work.contracts.trust_seam import BackendEntry, LedgerFacts, RemoteResult
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain.advisory_verdict import NON_PYTEST_KEYS
from beadhive.modules.work.domain.remote_validation import parse_artifact_name
from harness.synthetic_sigstore import Sigstore, production_claims

# The world fixtures, resolved by name (test_trust_policy's own; autouse included).
_routed_remotes_offline = _tp._routed_remotes_offline
git_env = _tp.git_env
sigstore = _tp.sigstore
world = _tp.world

FIXTURES = Path(__file__).parent / "fixtures" / "non_pytest_verdicts"
EVIDENCE = FIXTURES / "shadow-49759545432"
KEYS = ("unit", "architecture-contracts")
EXACT = "finish-exact"
#: The run's entry: ``gh-actions``, dispatched main-with-input.
ENTRY = BackendEntry("gh-actions", "gh-actions", "main-with-input")
#: The shadow facts the recorded reports carry: the epic's finish ledger entry (M, P, C).
CONTAINER = "96f381216b909ba512e9471d374692e217d4cb53"
#: When the trust reports were recorded (the policy clock; the TTL is as of ``created_at``).
RECORDED = dt.datetime(2026, 12, 16, 9, 15, 57, tzinfo=dt.UTC)
#: When the run's signing job signed (the recorded ``verified`` detail).
SIGNED = dt.datetime(2026, 12, 16, 9, 15, 17, tzinfo=dt.UTC)


def _json(path: Path) -> dict:
    return json.loads(path.read_text())


def _recorded(key: str) -> dict:
    return _json(EVIDENCE / f"trust-report-{key}.json")


@pytest.fixture(scope="module")
def run_sigstore() -> Sigstore:
    """A planted Sigstore signing at the run's own signing instant."""
    return Sigstore(signed_at=SIGNED)


@pytest.fixture
def evidence_world(world, run_sigstore) -> World:
    """The world, re-pointed at the run's candidate and signed at the run's instant."""
    binding = _recorded("unit")["binding"]
    return replace(world, sigstore=run_sigstore, tree=binding["tree"], commit=binding["commit"])


def _rule(world: World, key: str, **changes) -> ValidationTrustConfig:
    """The trust rule as the run met it -- ``accept`` at finish-exact, ``key`` not in
    ``accept_keys`` (a policy check, never held against the verdict) and not fence-exempt --
    with the run's repository pinned."""
    document = _json(EVIDENCE / f"attestation-{key}.json")["workflow"]
    values = {
        "accept_at": ["submit", "merge", EXACT],
        "accept_keys": ["stateful"],
        "pins": {
            "repository_id": document["repository_id"],
            "identity": f"https://github.com/{document['repository']}/{WORKFLOW}@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": hashlib.sha256(world.root).hexdigest(),
        },
    }
    values.update(changes)
    return world.rule(**values)


def _policy(world: World, rule: ValidationTrustConfig) -> ConfiguredTrustPolicy:
    return ConfiguredTrustPolicy(
        {ENTRY.name: rule},
        routed={ENTRY.name: ENTRY},
        landing="local",
        validation="relaxed",
        ttl=dt.timedelta(days=1),
        material=Material({hashlib.sha256(world.root).hexdigest(): world.root}),
        verifier_factory=keyless_factory(repo=world.repo, integration_branch="main"),
        clock=lambda: RECORDED,
        shared_land=False,
    )


def _result(
    world: World, key: str, /, *, verdicts: tuple[RemoteVerdict, ...] | None = None, **changes
) -> RemoteResult:
    """The run's return of ``key``: its fetched verdict and its attestation, re-signed.

    ``changes`` replace attestation fields (``a__b`` for nested ones) after the validator
    binding, so a test can break one thing the run signed."""
    recorded = _recorded(key)
    binding, ledger = recorded["binding"], recorded["ledger"]
    document = _json(EVIDENCE / f"attestation-{key}.json")
    # Only what binds the document to the real validator changes: the world's repository.
    document["validator"] = validator_digest(
        world.validator, workflow=WORKFLOW, repo=world.repo
    ).to_json()
    document["workflow"]["sha"] = world.validator
    for dotted, value in changes.items():
        target = document
        *parents, leaf = dotted.split("__")
        for parent in parents:
            target = target[parent]
        target[leaf] = value
    data = signed.attestation_text(document).encode()
    workflow = document["workflow"]
    claims = production_claims(
        repository=workflow["repository"],
        repository_id=workflow["repository_id"],
        sha=world.validator,
        run_id=workflow["run_id"],
        attempt=workflow["run_attempt"],
    )
    artifact = world.tmp / f"artifact-{key}-{next(world.runs)}"
    artifact.mkdir()
    bundle = artifact / "attestation.sigstore.jsonl"
    bundle.write_bytes(world.sigstore.build(data, claims))
    ref = RunRef(
        backend=ENTRY.name,
        repository=binding["repository"],
        ref="refs/heads/validate/x",
        head_sha=binding["wrapper"],
        commit=binding["commit"],
        tree=binding["tree"],
        bead=binding["bead"],
        run_id=binding["run_id"],
        run_attempt=binding["run_attempt"],
    )
    if verdicts is None:
        verdicts = (
            RemoteVerdict(
                shard=parse_artifact_name(f"verdict-{key}-1-of-1"),
                verdict=_json(FIXTURES / f"{key}.json"),
            ),
        )
    facts = LedgerFacts(
        ledger["boundary"],
        ledger["purpose"],
        ledger["bead"],
        ledger["merge"],
        ledger["parent"],
        ledger["container"],
    )
    return RemoteResult(
        ref=ref,
        verdicts=verdicts,
        attestation=json.loads(data),
        bundle=bundle,
        corr=binding["corr"],
        ledger=facts,
    )


def _shadow(policy: ConfiguredTrustPolicy, result: RemoteResult, key: str) -> TrustReport:
    cmd_hash = _recorded(key)["cmd_hash"]
    report = policy.shadow_evaluate(
        ENTRY, key, EXACT, result.ref.tree, cmd_hash, result, purpose="gate"
    )
    assert report is not None
    return report


def _pairs(tmp_path: Path, report: TrustReport, local: str | None) -> tuple[sr.ShadowPair, ...]:
    """The report written as the ingest pass writes it, then paired as doctor pairs it."""
    root = tmp_path / "validation"
    AttestedStore(root, clock=lambda: RECORDED).record(report)
    reports, skipped = sr.read_trust_reports(root)
    assert skipped == 0
    return sr.build_report(reports, sr.read_remote_reds(root), lambda _t, _c: local).pairs


def _outcomes(checks) -> dict[str, bool]:
    return {check["name"]: check["ok"] for check in checks}


# ---- the fixtures are the run's -----------------------------------------------------------------


@pytest.mark.parametrize("key", KEYS)
def test_the_fixtures_are_one_run_and_one_declared_non_pytest_key(key):
    recorded = _recorded(key)
    document = _json(EVIDENCE / f"attestation-{key}.json")
    verdict = _json(FIXTURES / f"{key}.json")
    assert key in NON_PYTEST_KEYS
    assert recorded["key"] == document["key"] == verdict["key"] == key
    assert recorded["cmd_hash"] == document["cmd_hash"] == signed.command_hash(f"just attest-{key}")
    assert recorded["binding"]["run_id"] == document["workflow"]["run_id"] == 49759545432
    assert recorded["tree"] == document["candidate"]["tree"] == verdict["tree"]
    assert document["candidate"]["commit"] == verdict["sha"] == recorded["ledger"]["merge"]
    assert document["shards"]["count"] == verdict["shard"]["count"] == 1
    assert document["junit"]["expected"] is verdict["junit_expected"] is False
    assert document["fence"]["state"] == "not-applicable"
    # what doctor reported: the recorded report failed shard-verdicts first, and fence too
    failed = {c["name"]: c["detail"] for c in recorded["checks"] if not c["ok"]}
    assert list(failed) == ["accept-keys", "shard-verdicts", "fence"]
    assert failed["shard-verdicts"].endswith("shard 1 has no JUnit counts")


# ---- the recorded evidence, re-evaluated --------------------------------------------------------


@pytest.mark.parametrize("key", KEYS)
def test_the_recorded_evidence_reproduces_with_shard_verdicts_now_holding(
    evidence_world, key, tmp_path
):
    """Under the config the run met, every check comes out as the recorded report has it --
    except ``shard-verdicts``, which now holds.  What still refuses the pair is ``fence``: the
    key is not in ``fence_exempt_keys`` (trust config, not code)."""
    world = evidence_world
    report = _shadow(_policy(world, _rule(world, key)), _result(world, key), key)
    now = {check.name: check.ok for check in report.checks}
    expected = _outcomes(_recorded(key)["checks"]) | {"shard-verdicts": True}
    assert now == expected
    assert report.check("verified").detail == "signed at 2026-12-16 09:15:17+00:00"
    (pair,) = _pairs(tmp_path, report, "green")
    assert (pair.status, pair.first_failed) == ("unverified", "fence")


@pytest.mark.parametrize("key", KEYS)
def test_the_recorded_evidence_counts_as_agree_when_local_is_green(evidence_world, key, tmp_path):
    world = evidence_world
    rule = _rule(world, key, fence_exempt_keys=[key])
    report = _shadow(_policy(world, rule), _result(world, key), key)
    assert [check.name for check in report.failed] == ["accept-keys"]  # policy only
    assert report.check("shard-verdicts").ok and report.check("fence").detail == "fence-exempt key"
    assert not report.accepted  # shadow decides nothing
    (pair,) = _pairs(tmp_path, report, "green")
    assert (pair.entry, pair.key, pair.boundary) == ("gh-actions", key, EXACT)
    assert (pair.remote, pair.local, pair.status) == ("green", "green", "agree")
    assert pair.merge == _recorded(key)["ledger"]["merge"] and pair.epic == "bh-tlbuoo"


@pytest.mark.parametrize("key", KEYS)
def test_the_recorded_evidence_against_a_red_local_is_a_contradicted_green(
    evidence_world, key, tmp_path
):
    world = evidence_world
    rule = _rule(world, key, fence_exempt_keys=[key])
    report = _shadow(_policy(world, rule), _result(world, key), key)
    (pair,) = _pairs(tmp_path, report, "red")
    assert pair.status == "contradicted_green"


# ---- a real shard mismatch is still refused -----------------------------------------------------


def _verdict(key: str, index: int, count: int) -> RemoteVerdict:
    body = _json(FIXTURES / f"{key}.json")
    body["shard"] = {"index": index, "count": count}
    shard = parse_artifact_name(f"verdict-{key}-{index}-of-{count}")
    return RemoteVerdict(shard=shard, verdict=body)


def _signed_shards(count: int) -> dict:
    """The attestation's per-shard lists for ``count`` shards, as the signer writes them."""
    runner = _json(EVIDENCE / "attestation-unit.json")["runner"]["signer"]
    indexes = range(1, count + 1)
    return {
        "shards__count": count,
        "shards__verdict_sha256": ["0" * 64] * count,
        "fence__shards": [
            {"index": i, "mechanism": None, "state": "not-applicable"} for i in indexes
        ],
        "cache__shards": [{"index": i, "manifests": [], "mode": "none"} for i in indexes],
        "runner__shards": [{"index": i, **runner} for i in indexes],
    }


#: case -> (the fetched shards of a key, attestation changes, why ``shard-verdicts`` refuses).
MISMATCHES = {
    # the fetched shard was planned for two shards; the run signed one
    "planned for another count": ([(1, 2)], {}, "another count than 1"),
    # the same shard fetched twice
    "fetched twice": ([(1, 1), (1, 1)], {}, "fetched twice"),
    # the run signed two shards; one was fetched
    "a shard missing": ([(1, 2)], _signed_shards(2), "missing shard(s) 2"),
    # nothing of the key was fetched at all
    "no verdict": ([], {}, "no shard verdict of the key was fetched"),
}


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("case", MISMATCHES.values(), ids=MISMATCHES.keys())
def test_a_real_shard_mismatch_is_still_refused(evidence_world, key, case, tmp_path):
    shards, changes, why = case
    world = evidence_world
    rule = _rule(world, key, fence_exempt_keys=[key])
    fetched = tuple(_verdict(key, index, count) for index, count in shards)
    result = _result(world, key, verdicts=fetched, **changes)
    report = _shadow(_policy(world, rule), result, key)
    assert [check.name for check in report.failed] == ["accept-keys", "shard-verdicts"]
    assert why in report.check("shard-verdicts").detail
    (pair,) = _pairs(tmp_path, report, "green")
    assert (pair.status, pair.first_failed) == ("unverified", "shard-verdicts")


def test_the_evidence_relabelled_as_a_pytest_key_is_refused(evidence_world, tmp_path):
    """The same JUnit-less shard under a pytest key (``stateful``) never counts: the
    non-pytest exemption is the request key's declaration, never the verdict's claim."""
    world = evidence_world
    key = "stateful"
    cmd = f"just attest-{key}"
    verdict = _json(FIXTURES / "unit.json") | {"key": key}
    fetched = (RemoteVerdict(shard=parse_artifact_name(f"verdict-{key}-1-of-1"), verdict=verdict),)
    result = _result(
        world, "unit", verdicts=fetched, key=key, cmd=cmd, cmd_hash=signed.command_hash(cmd)
    )
    rule = _rule(world, "unit", accept_keys=[key], fence_exempt_keys=[key])
    policy = _policy(world, rule)
    report = policy.shadow_evaluate(
        ENTRY, key, EXACT, result.ref.tree, signed.command_hash(cmd), result, purpose="gate"
    )
    assert report is not None
    assert [check.name for check in report.failed] == ["shard-verdicts"]
    assert "has no JUnit counts" in report.check("shard-verdicts").detail
    (pair,) = _pairs(tmp_path, report, "green")
    assert (pair.status, pair.first_failed) == ("unverified", "shard-verdicts")
