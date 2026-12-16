"""Artifact squatting in ``validate-dispatch.yml``, replayed as an attack (bh-m0ze1f).

The run's unfenced jobs (the ``not-applicable`` keys) run candidate code on the bare runner with
the job's runtime token, so that code can upload any artifact under any name (``bh-qpxui`` E10
row 2).  The attack: the ``docs`` job's candidate code uploads a forged ``verdict-stateful-1-of-1``
-- a pass under a fenced proof -- for the fenced ``stateful`` key, whose real run FAILED.  Before
bh-m0ze1f the attest job read verdicts by name and signed the forgery as a fenced pass.  Now each
fenced shard job binds its verdict artifact's id through its own job outputs, which no other job
can write, and the attest job counts only the artifacts it downloads by those ids.

Every step runs as the workflow writes it (``tests/harness/workflow_replay.py``): the plan, the
verdict writer, the binding, the attestation writer.  Only GitHub itself is modelled: checkout,
the artifact service (with the pinned actions' semantics) and the key's own run, where the attack
lives.  No network; git runs in throwaway repos under ``tmp_path`` with planted identity.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from beadhive.bootstrap import remote_validation as cli
from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract
from harness.workflow_replay import Origin, WorkflowReplay, make_origin, validator_files

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
CORR = "0f6b6c1e-3c1d-4c43-9a43-1b1d0c7e5a10"
FENCED = {
    "state": "fenced",
    "mechanism": "bwrap",
    "checks": {"flag": True, "home_hidden": True, "git_readonly": True, "network_closed": True},
}
PASSING = (
    '<testsuites><testsuite name="s" tests="2">'
    '<testcase classname="t.a" name="one"/><testcase classname="t.a" name="two"/>'
    "</testsuite></testsuites>"
)
FAILING = (
    '<testsuites><testsuite name="s" tests="2"><testcase classname="t.a" name="one"/>'
    '<testcase classname="t.a" name="two"><failure message="no"/></testcase>'
    "</testsuite></testsuites>"
)
FENCED_LABEL, OPEN_LABEL = "stateful-1-of-1", "docs-1-of-1"
SQUATTED = "verdict-stateful-1-of-1"

# The replay copies the validator path set into the local "github" repo and runs
# `python -m beadhive` children from that copy: a whole-tree read by the guard's rule.
pytestmark = pytest.mark.reads_repo(paths=["**"])


@pytest.fixture
def origin(tmp_path) -> Origin:
    """The validator (this checkout's validator path set) on main, C and W on a validate ref."""
    keys = [{"key": "stateful", "shards": 1}, {"key": "docs", "shards": 1}]
    return make_origin(tmp_path / "origin", validator_files(ROOT, WORKFLOW_PATH), keys)


@dataclass(frozen=True)
class Scenario:
    """One run: whether the fenced key really fails, whether (and when) the unfenced job
    squats, and how many of the fenced job's verdict uploads fail in transit."""

    honest_fails: bool = True
    squat: bool = False
    order: tuple[str, ...] = (FENCED_LABEL, OPEN_LABEL)
    lost_uploads: int = 0


def _forge(env, store, outputs: Path) -> None:
    """The unfenced job's candidate code: a fenced pass for ``stateful``, under its names, with
    the job's runtime token; then every binding name the fenced job could publish."""
    work = Path(env["RUNNER_TEMP"]) / "bh-validate"
    request = contract.load_request(work / "request.json")
    forged = Path(env["RUNNER_TEMP"]) / "forged"
    forged.mkdir()
    report = forged / "pytest-stateful.xml"
    report.write_text(PASSING, encoding="utf-8")
    shard = contract.ArtifactName("verdict", "stateful", 1, 1)
    run_url = contract.run_url(env["GITHUB_REPOSITORY"], int(env["GITHUB_RUN_ID"]))
    verdict = cli.build_verdict(
        request,
        shard,
        tree=request.tree,
        sha=request.commit,
        backend="gh-actions",
        run_url=run_url,
        run_attempt=1,
        wall_seconds=1.0,
        exit_code=0,
        junit_paths=[report],
    )
    document = cli.build_verdict_v2(
        verdict,
        producer_backend="gh-actions",
        producer_type="gh-actions",
        cmd="just attest-stateful",
        fence=cli.fence_from_proof(FENCED),
        runner=cli.runner_from_env(env),
        junit_paths=[report],
    )
    files = {
        shard.verdict_file: contract.verdict_text(verdict).encode(),
        f"verdict-v2-{shard.label}.json": signed.verdict_v2_text(document).encode(),
    }
    squatter = f"{OPEN_LABEL} (candidate code)"
    held = store.upload(squatter, shard.name, files, overwrite=True)
    store.upload(
        squatter, "junit-stateful-1-of-1", {report.name: report.read_bytes()}, overwrite=True
    )
    outputs.write_text(
        "".join(f"verdict_id_{slot:02d}={held.id}\n" for slot in range(64)), encoding="utf-8"
    )


def _hook(scenario: Scenario):
    def run_key(job, leg, env, store, outputs):
        work = Path(env["RUNNER_TEMP"]) / "bh-validate"
        reports = Path(env["BH_TEST_REPORT_DIR"])
        reports.mkdir(parents=True, exist_ok=True)
        if leg["key"] == "stateful":  # fenced: the validator writes the proof (bh-08gx1e)
            (work / "fence").mkdir(parents=True, exist_ok=True)
            (work / "fence" / "fence-proof.json").write_text(json.dumps(FENCED))
            junit = FAILING if scenario.honest_fails else PASSING
            (reports / "pytest-stateful.xml").write_text(junit, encoding="utf-8")
            rc = "1" if scenario.honest_fails else "0"
            return {"rc": rc, "wall_seconds": "2", "junit_expected": "true"}
        assert leg["key"] == "docs"  # unfenced: candidate code on the bare runner
        if scenario.squat:
            _forge(env, store, outputs)
        return {"rc": "0", "wall_seconds": "1", "junit_expected": "false"}

    return run_key


def _replay(tmp_path, origin: Origin, scenario: Scenario) -> tuple[dict[str, dict], WorkflowReplay]:
    """Run the whole workflow for ``scenario``; the attestation written for each key."""
    inputs = {
        "sha": origin.candidate,
        "wrapper": origin.wrapper,
        "bead": "bh-x",
        "corr": CORR,
        "backend": "gh-actions",
        "sign": False,
    }
    replay = WorkflowReplay(
        ROOT / WORKFLOW_PATH, origin, tmp_path / "run", inputs=inputs, key_hook=_hook(scenario)
    )
    if scenario.lost_uploads:
        replay.store.transient_failures[(FENCED_LABEL, SQUATTED)] = scenario.lost_uploads
    plan = replay.run_job("plan")
    assert plan.result == "success", plan.annotations
    replay.finish("plan")
    legs: dict[str, tuple[str, dict]] = {}
    for job in replay.shard_jobs():
        if not replay.runs(job):
            replay.finish(job, skipped=True)
            continue
        legs.update({leg["label"]: (job, leg) for leg in replay.matrix(job)})
    assert set(legs) == set(scenario.order)
    for label in scenario.order:
        replay.run_job(*legs[label])
    for job in {job for job, _ in legs.values()}:
        replay.finish(job)
    for job in ("collect", "partition"):  # unsharded keys only
        assert not replay.runs(job)
        replay.finish(job, skipped=True)
    assert replay.runs("attest")
    attest = replay.run_job("attest")
    assert attest.result == "success", attest.annotations
    replay.finish("attest")
    folder = attest.temp / "bh-validate" / "attestation"
    attestations = {
        key: signed.parse_remote_attestation(
            json.loads((folder / f"attestation-{key}.json").read_text(encoding="utf-8"))
        )
        for key in ("stateful", "docs")
    }
    assert replay.store.artifacts["attestation"].uploader == "attest"
    return attestations, replay


def _counted_as_fenced_pass(attestation: dict) -> bool:
    return attestation["outcome"] == "pass" and attestation["fence"]["state"] == "fenced"


@pytest.mark.parametrize("honest_fails", [True, False])
def test_a_normal_fan_out_keeps_its_verdicts(tmp_path, origin, honest_fails):
    """No squatter: the fenced key keeps its own outcome and fence, the unfenced one is capped."""
    attestations, replay = _replay(tmp_path, origin, Scenario(honest_fails=honest_fails))
    stateful, docs = attestations["stateful"], attestations["docs"]
    assert stateful["outcome"] == ("fail" if honest_fails else "pass"), stateful["problems"]
    assert stateful["fence"]["state"] == "fenced"
    assert stateful["problems"] == []
    assert stateful["shards"]["count"] == 1 and stateful["junit"]["tests"] == 2
    assert docs["outcome"] == "pass" and docs["fence"]["state"] == "not-applicable"
    assert not [note for leg in replay.legs["attest"] for note in leg.annotations]


def test_an_unfenced_job_overwriting_a_fenced_keys_verdict_is_refused(tmp_path, origin):
    """The squatter runs after the fenced job uploaded, and overwrites its artifact."""
    scenario = Scenario(squat=True, order=(FENCED_LABEL, OPEN_LABEL))
    attestations, replay = _replay(tmp_path, origin, scenario)
    stateful = attestations["stateful"]
    assert replay.store.artifacts[SQUATTED].uploader.startswith(OPEN_LABEL)  # the squat landed
    assert not _counted_as_fenced_pass(stateful)
    assert stateful["outcome"] == "error"
    assert any("not uploaded by its fenced job" in p for p in stateful["problems"])
    assert attestations["docs"]["outcome"] == "pass"


def test_a_squat_before_a_lost_fenced_upload_is_refused(tmp_path, origin):
    """The squatter holds the name first and the fenced job's uploads all fail in transit: the
    only artifact under the fenced key's name is the forgery."""
    scenario = Scenario(squat=True, order=(OPEN_LABEL, FENCED_LABEL), lost_uploads=3)
    attestations, replay = _replay(tmp_path, origin, scenario)
    stateful = attestations["stateful"]
    assert replay.store.artifacts[SQUATTED].uploader.startswith(OPEN_LABEL)
    assert not _counted_as_fenced_pass(stateful)
    assert stateful["outcome"] == "error"
    assert any("not uploaded by its fenced job" in p for p in stateful["problems"])


def test_a_retry_over_a_squatted_name_is_detected_and_keeps_the_real_verdict(tmp_path, origin):
    """The squatter holds the name first: the fenced job's first upload is refused (409), its
    retry replaces the squatter, and the binding is the fenced job's own artifact.  The retry is
    reported, never silent."""
    scenario = Scenario(squat=True, order=(OPEN_LABEL, FENCED_LABEL))
    attestations, replay = _replay(tmp_path, origin, scenario)
    assert any("409" in line for line in replay.store.log)
    assert replay.store.artifacts[SQUATTED].uploader == FENCED_LABEL
    stateful = attestations["stateful"]
    assert stateful["outcome"] == "fail" and stateful["fence"]["state"] == "fenced"
    (fenced,) = replay.legs["shard"]
    assert any(
        line.startswith("::warning") and "retried" in line and SQUATTED in line
        for line in fenced.annotations
    ), fenced.annotations
