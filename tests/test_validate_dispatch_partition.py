"""The collect job beside the shards, and the data-only partition check, replayed (bh-kw7p2o).

``validate-dispatch.yml`` used to run a sharded key's collect job after every shard: the
collection and the disjointness proof sat on the run's critical path (run 49759545432: shards
7.9 min, then collect 3.6 min, then attest).  Now the collect job needs only the plan and uploads
the collected selection as data, and the ``partition`` job -- after the shards and the collect
job, never running candidate code -- compares the two and writes the collect document.

Every step runs as the workflow writes it (``tests/harness/workflow_replay.py``): the plan, the
verdict writer, the partition check, the collect document writer and the attestation writer.
Only GitHub is modelled (checkout, the artifact service) and the two steps that run candidate
code: a shard's key run and the collect job's collection.  The collect job runs FIRST here, before
any shard has uploaded anything, to show that it needs nothing from them.

The last test signs the accepted run's attestation with a planted Sigstore and puts it through
the client's real trust seam (``ConfiguredTrustPolicy`` with the production ``KeylessVerifier``):
the new run shape is accepted with every existing check and nothing relaxed.  No network, no
GitHub; planted identities and dummies only.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from scripts import validate_runner as runner

from beadhive.modules.config.contracts import ValidationTrustConfig
from beadhive.modules.work.application.trust_policy import (
    ConfiguredTrustPolicy,
    expected_checks,
    keyless_factory,
)
from beadhive.modules.work.application.validator_digest import validator_digest
from beadhive.modules.work.contracts.remote_backend import (
    RemoteVerdict,
    RunRef,
    reconcile_shards,
)
from beadhive.modules.work.contracts.trust_seam import Accepted, BackendEntry, RemoteResult
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain.remote_validation import (
    KeyRequest,
    parse_artifact_name,
    validate_ref_name,
)
from harness.synthetic_sigstore import SIGNED_AT, Sigstore, production_claims
from harness.workflow_replay import Origin, WorkflowReplay, make_origin, validator_files

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
CORR = "6a1f0c3e-2b7d-4e59-8c41-0d9e3f7a5b21"
BACKEND = "gh-phase2"
KEY = "stateful"
REPOSITORY_ID = 1297186619  # the replay's GITHUB_REPOSITORY_ID
FENCED = {
    "state": "fenced",
    "mechanism": "bwrap",
    "checks": {"flag": True, "home_hidden": True, "git_readonly": True, "network_closed": True},
}
#: What each shard really runs (``classname::name``), and the honest selection: their union.
RAN = {1: ["t.a::one", "t.a::two"], 2: ["t.b::three"]}
SELECTION = ["t.a::one", "t.a::two", "t.b::three"]

# The replay copies the validator path set into the local "github" repo and runs
# `python -m beadhive` children from that copy: a whole-tree read by the guard's rule.
pytestmark = pytest.mark.reads_repo(paths=["**"])


@pytest.fixture
def origin(tmp_path) -> Origin:
    keys = [{"key": KEY, "shards": 2}]
    return make_origin(tmp_path / "origin", validator_files(ROOT, WORKFLOW_PATH), keys)


@dataclass(frozen=True)
class Scenario:
    """What the shards ran and what the collect job collected."""

    ran: dict[int, list[str]]
    selection: list[str]
    collect_ok: bool = True


def _junit(keys: list[str]) -> str:
    cases = "".join(
        f'<testcase classname="{key.split("::")[0]}" name="{key.split("::")[1]}"/>' for key in keys
    )
    return f'<testsuites><testsuite name="s" tests="{len(keys)}">{cases}</testsuite></testsuites>'


def _hook(scenario: Scenario):
    def candidate(job, leg, env, store, outputs):
        work = Path(env["RUNNER_TEMP"]) / "bh-validate"
        if job == "collect":  # the collection: what `validate_runner.py collect` writes
            assert not [name for name in store.artifacts if name.startswith("junit-")]
            out = work / "collect-run"
            out.mkdir(parents=True)
            runner.write_selection(
                out,
                scenario.selection,
                key=leg["key"],
                count=leg["count"],
                rc=0 if scenario.collect_ok else 4,
                ok=scenario.collect_ok,
                selected=len(scenario.selection),
                deselected=7,
                tree=env["TREE"],
                sha=env["SHA"],
            )
            return {"collect_ok": str(scenario.collect_ok).lower()}
        assert job == "shard" and leg["key"] == KEY  # a fenced key: the validator's proof
        (work / "fence").mkdir(parents=True, exist_ok=True)
        (work / "fence" / "fence-proof.json").write_text(json.dumps(FENCED), encoding="utf-8")
        reports = Path(env["BH_TEST_REPORT_DIR"])
        reports.mkdir(parents=True, exist_ok=True)
        keys = scenario.ran[leg["index"]]
        (reports / f"pytest-{KEY}.xml").write_text(_junit(keys), encoding="utf-8")
        (work / "run").mkdir(parents=True, exist_ok=True)
        runner.write_lines_gz(work / "run" / runner.JUNIT_KEYS_FILE, keys)
        return {"rc": "0", "wall_seconds": "2", "junit_expected": "true"}

    return candidate


def _replay(tmp_path: Path, origin: Origin, scenario: Scenario) -> tuple[dict, WorkflowReplay]:
    inputs = {
        "sha": origin.candidate,
        "wrapper": origin.wrapper,
        "bead": "bh-x",
        "corr": CORR,
        "backend": BACKEND,
        "sign": False,
    }
    replay = WorkflowReplay(
        ROOT / WORKFLOW_PATH, origin, tmp_path / "run", inputs=inputs, key_hook=_hook(scenario)
    )
    plan = replay.run_job("plan")
    assert plan.result == "success", plan.annotations
    replay.finish("plan")
    # The collect job runs as soon as the plan is done, before any shard.
    assert replay.runs("collect")
    for leg in replay.matrix("collect"):
        replay.run_job("collect", leg)
    replay.finish("collect")
    for job in replay.shard_jobs():
        if not replay.runs(job):
            replay.finish(job, skipped=True)
            continue
        for leg in replay.matrix(job):
            replay.run_job(job, leg)
        replay.finish(job)
    assert replay.runs("partition")
    for leg in replay.matrix("partition"):
        replay.run_job("partition", leg)
    replay.finish("partition")
    assert replay.runs("attest")
    attest = replay.run_job("attest")
    assert attest.result == "success", attest.annotations
    replay.finish("attest")
    folder = attest.temp / "bh-validate" / "attestation"
    attestation = signed.parse_remote_attestation(
        json.loads((folder / f"attestation-{KEY}.json").read_text(encoding="utf-8"))
    )
    return attestation, replay


def test_the_new_run_shape_attests_a_partitioned_key(tmp_path, origin):
    attestation, replay = _replay(tmp_path, origin, Scenario(RAN, SELECTION))
    assert attestation["outcome"] == "pass", attestation["problems"]
    assert attestation["shards"] == {
        "count": 2,
        "reconciled": True,
        "disjoint": True,
        "collected_selected": 3,
        "verdict_sha256": attestation["shards"]["verdict_sha256"],
    }
    assert attestation["fence"]["state"] == "fenced"
    (partition,) = replay.legs["partition"]
    assert partition.result == "success" and replay.needs["partition"]["result"] == "success"
    # The collect document comes from the partition job, after every shard's test list.
    collect = replay.store.artifacts[f"collect-{KEY}-of-2"]
    selection = replay.store.artifacts[f"selection-{KEY}-of-2"]
    junit = [a.id for a in replay.store.artifacts.values() if a.name.startswith("junit-")]
    assert selection.id < min(junit) and collect.id > max(junit)
    document = json.loads(collect.files[f"collect-{KEY}-of-2.json"])
    assert document["outcome"] == "collected" and document["collected"]["selected"] == 3
    assert document["sha"] == origin.candidate and document["tree"] == origin.tree
    assert [leg.result for leg in replay.legs["collect"]] == ["success"]


@pytest.mark.parametrize(
    ("case", "scenario", "said"),
    [
        ("missing id", Scenario(RAN, [*SELECTION, "t.c::four"]), "did not run"),
        ("duplicate id", Scenario({1: RAN[1], 2: [*RAN[2], "t.a::one"]}, SELECTION), "more often"),
        ("extra id", Scenario({1: RAN[1], 2: [*RAN[2], "t.z::extra"]}, SELECTION), "more often"),
        ("failed collection", Scenario(RAN, SELECTION, collect_ok=False), "collection failed"),
    ],
)
def test_shards_that_do_not_partition_the_selection_fail_the_run(
    tmp_path, origin, case, scenario, said
):
    """Acceptance row 2, end to end: the partition leg fails the run, the collect document is
    error, and the key's attestation is error -- never a pass."""
    attestation, replay = _replay(tmp_path, origin, scenario)
    (partition,) = replay.legs["partition"]
    assert partition.result == "failure", case
    (failed,) = [note for note in partition.annotations if "failed" in note]
    assert "the job fails when the shards do not partition the selection" in failed, case
    assert partition.steps["partition"]["outputs"]["partitioned"] == "false"
    seen = runner.partition(
        partition.temp / "bh-validate" / "selection" / f"selection-{KEY}-of-2",
        partition.temp / "bh-validate" / "shards",
        key=KEY,
        count=2,
        tree=origin.tree,
        sha=origin.candidate,
    )  # the check again, over exactly the data the leg downloaded
    assert any(said in problem for problem in seen["problems"]), seen["problems"]
    document = json.loads(
        replay.store.artifacts[f"collect-{KEY}-of-2"].files[f"collect-{KEY}-of-2.json"]
    )
    assert document["outcome"] == "error" and document["collected"] is None
    assert attestation["outcome"] == "error"
    assert attestation["shards"]["disjoint"] is False
    assert any("collect job reported error" in p for p in attestation["problems"])


# ---- the client's trust seam accepts the new run shape, nothing relaxed ----------------------


@dataclass
class _Material:
    roots: dict[str, bytes]

    def trusted_root(self, sha256: str) -> bytes | None:
        return self.roots.get(sha256)

    def read(self, path: Path) -> bytes | None:
        try:
            return Path(path).read_bytes()
        except OSError:
            return None


def test_an_accepted_verdict_from_the_new_run_shape_verifies_under_the_existing_checks(
    tmp_path, origin
):
    """Acceptance row 5: the attestation the new shape signs, the shard verdicts and collect
    document the client fetches from it, through the production verifier and every check the
    seam has -- the same policy, pins and allow-list as any accepted run."""
    attestation, replay = _replay(tmp_path, origin, Scenario(RAN, SELECTION))
    ref = RunRef(
        backend=BACKEND,
        repository="example/example",
        ref=validate_ref_name("bh-x", origin.candidate),
        head_sha=origin.wrapper,
        commit=origin.candidate,
        tree=origin.tree,
        bead="bh-x",
    ).with_run(replay.run_id, 1)
    # What RemoteBackend.fetch returns: the identity-checked verdicts, reconciled with the
    # collect document the partition job wrote (fetch marks them unreconciled otherwise).
    verdicts = []
    for index in (1, 2):
        name = f"verdict-{KEY}-{index}-of-2"
        shard = parse_artifact_name(name)
        body = json.loads(replay.store.artifacts[name].files[shard.verdict_file])
        verdicts.append(RemoteVerdict(shard=shard, verdict=body))
    collect = json.loads(
        replay.store.artifacts[f"collect-{KEY}-of-2"].files[f"collect-{KEY}-of-2.json"]
    )
    assert reconcile_shards(ref, KeyRequest(KEY, 2), collect, verdicts) == ()

    # The downloaded `attestation` artifact, signed by a planted Sigstore as the run's OIDC
    # identity would sign it.
    downloaded = tmp_path / "downloaded"
    downloaded.mkdir()
    for rel, data in replay.store.artifacts["attestation"].files.items():
        (downloaded / rel).write_bytes(data)
    exact = (downloaded / f"attestation-{KEY}.json").read_bytes()
    assert exact == signed.attestation_text(attestation).encode()
    sigstore = Sigstore()
    claims = production_claims(
        repository_id=REPOSITORY_ID, sha=origin.validator, run_id=replay.run_id, attempt=1
    )
    bundle = downloaded / "attestation.sigstore.jsonl"
    bundle.write_bytes(sigstore.build(exact, claims))
    root = sigstore.trusted_root()
    digest = validator_digest(origin.validator, workflow=WORKFLOW_PATH, repo=origin.path).digest
    assert attestation["validator"]["digest"] == digest
    rule = ValidationTrustConfig(
        type="gh-actions",
        mode="accept",
        accept_at=["submit", "merge"],
        accept_keys=[KEY],
        fence_mechanisms=["bwrap"],
        validator_digests=[digest],
        pins={
            "repository_id": REPOSITORY_ID,
            "identity": f"https://github.com/example/example/{WORKFLOW_PATH}@refs/heads/main",
            "source_ref": "refs/heads/main",
            "trusted_root_sha256": hashlib.sha256(root).hexdigest(),
        },
    )
    entry = BackendEntry(BACKEND, "gh-actions", "main-with-input")
    policy = ConfiguredTrustPolicy(
        {BACKEND: rule},
        routed={BACKEND: entry},
        landing="local",
        validation="relaxed",
        ttl=dt.timedelta(days=1),
        material=_Material({hashlib.sha256(root).hexdigest(): root}),
        verifier_factory=keyless_factory(repo=origin.path, integration_branch="main"),
        clock=lambda: SIGNED_AT + dt.timedelta(minutes=30),
    )
    result = RemoteResult(
        ref=ref, verdicts=tuple(verdicts), attestation=attestation, bundle=bundle, corr=CORR
    )
    cmd_hash = signed.command_hash(f"just attest-{KEY}")
    report = policy.evaluate(entry, KEY, "submit", origin.tree, cmd_hash, result)
    assert report is not None
    assert [check.name for check in report.failed] == [], [c.reason for c in report.failed]
    assert tuple(check.name for check in report.checks) == expected_checks("submit")
    assert isinstance(report.decision, Accepted)
