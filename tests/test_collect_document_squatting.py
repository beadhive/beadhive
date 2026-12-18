"""Collect document squatting in ``validate-dispatch.yml``, replayed as an attack (bh-f0r49c).

A sharded key's ``collect`` job runs candidate code on the bare runner with the job's runtime
token (``bh-qpxui`` E10 row 2), and it finishes before the ``partition`` job writes the key's
collect document.  So the candidate can upload a forged ``collect-<key>-of-<count>`` first.  The
attack: the shards do NOT partition the selection (one selected test never ran), so the partition
job writes an ``error`` document and the key must be ``error``; the collect job's candidate code
has already uploaded a forged ``collected`` document whose count matches what the shards ran.
Before bh-f0r49c the attest job downloaded ``collect-*`` by name, so when the partition job's
uploads were lost the forgery was the only collect document and the key attested ``pass``.  Now
each partition leg binds its document's artifact id through its own job outputs, which no other
job can write (the bh-m0ze1f scheme), and the attest job downloads the collect documents only by
those ids.

Every step runs as the workflow writes it (``tests/harness/workflow_replay.py``): the plan, the
verdict writer, the partition check, the collect document writer, the binding and the attestation
writer.  Only GitHub is modelled (checkout, the artifact service with the pinned actions'
semantics) and the two steps that run candidate code, where the attack lives.  No network, no
GitHub; git runs in throwaway repos under ``tmp_path`` with planted identity.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from scripts import validate_runner as runner

from beadhive.modules.work.domain import remote_attestation as signed
from beadhive.modules.work.domain import remote_validation as contract
from harness.workflow_replay import Origin, WorkflowReplay, make_origin, validator_files

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = ".github/workflows/validate-dispatch.yml"
CORR = "3d9e7b2a-5c41-4f08-9b6e-2a7c1d0e8f53"
BACKEND = "gh-phase2"
KEY, COUNT = "stateful", 2
LABEL = f"{KEY}-of-{COUNT}"  # the collect and partition legs' label
COLLECT = f"collect-{KEY}-of-{COUNT}"
FENCED = {
    "state": "fenced",
    "mechanism": "bwrap",
    "checks": {"flag": True, "home_hidden": True, "git_readonly": True, "network_closed": True},
}
#: What each shard really runs: ``t.b::four`` is selected but no shard runs it.
RAN = {1: ["t.a::one", "t.a::two"], 2: ["t.b::three"]}
SELECTION = ["t.a::one", "t.a::two", "t.b::three", "t.b::four"]
HONEST = {1: ["t.a::one", "t.a::two"], 2: ["t.b::three", "t.b::four"]}

# The replay copies the validator path set into the local "github" repo and runs
# `python -m beadhive` children from that copy: a whole-tree read by the guard's rule.
pytestmark = pytest.mark.reads_repo(paths=["**"])


@pytest.fixture
def origin(tmp_path) -> Origin:
    keys = [{"key": KEY, "shards": COUNT}]
    return make_origin(tmp_path / "origin", validator_files(ROOT, WORKFLOW_PATH), keys)


@dataclass(frozen=True)
class Scenario:
    """What the shards ran, whether the collect job squats the collect document's name, how
    many of the partition job's uploads fail in transit, and whether another upload replaces
    the partition job's document after it was bound (``late``)."""

    ran: dict[int, list[str]]
    squat: bool = False
    lost_uploads: int = 0
    late: bool = False


def _forged(env, selected: int) -> dict[str, bytes]:
    """A ``collected`` document for the candidate and this run: all the collect job knows."""
    request = contract.load_request(Path(env["RUNNER_TEMP"]) / "bh-validate" / "request.json")
    name = contract.ArtifactName("collect", KEY, 0, COUNT)
    document = contract.collect_document(
        request,
        name,
        tree=request.tree,
        sha=request.commit,
        backend=BACKEND,
        run_url=contract.run_url(env["GITHUB_REPOSITORY"], int(env["GITHUB_RUN_ID"])),
        selected=selected,
    )
    return {name.collect_file: contract.collect_text(document).encode()}


def _hook(scenario: Scenario):
    def candidate(job, leg, env, store, outputs):
        work = Path(env["RUNNER_TEMP"]) / "bh-validate"
        if job == "collect":  # the honest selection, then (maybe) the squat
            out = work / "collect-run"
            out.mkdir(parents=True)
            runner.write_selection(
                out,
                SELECTION,
                key=leg["key"],
                count=leg["count"],
                rc=0,
                ok=True,
                selected=len(SELECTION),
                deselected=7,
                tree=env["TREE"],
                sha=env["SHA"],
            )
            if scenario.squat:
                ran = sum(len(keys) for keys in scenario.ran.values())
                store.upload(
                    f"{LABEL} (candidate code)", COLLECT, _forged(env, ran), overwrite=True
                )
                outputs.write_text(
                    "".join(f"collect_id_{slot:02d}=1\n" for slot in range(32)), encoding="utf-8"
                )
            return {"collect_ok": "true"}
        assert job == "shard" and leg["key"] == KEY  # a fenced key: the validator's proof
        (work / "fence").mkdir(parents=True, exist_ok=True)
        (work / "fence" / "fence-proof.json").write_text(json.dumps(FENCED), encoding="utf-8")
        reports = Path(env["BH_TEST_REPORT_DIR"])
        reports.mkdir(parents=True, exist_ok=True)
        keys = scenario.ran[leg["index"]]
        cases = "".join(
            f'<testcase classname="{k.split("::")[0]}" name="{k.split("::")[1]}"/>' for k in keys
        )
        suite = f'<testsuite name="s" tests="{len(keys)}">{cases}</testsuite>'
        (reports / f"pytest-{KEY}.xml").write_text(f"<testsuites>{suite}</testsuites>", "utf-8")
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
    if scenario.lost_uploads:
        replay.store.transient_failures[(LABEL, COLLECT)] = scenario.lost_uploads
    plan = replay.run_job("plan")
    assert plan.result == "success", plan.annotations
    replay.finish("plan")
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
    if scenario.late:
        # Another upload replaces the document the partition job bound (whatever its source: a
        # job of the run still holding the token): the bound id is gone with it.
        forged = _forged(_env(replay), 3)
        replay.store.upload("late squatter", COLLECT, forged, overwrite=True)
    assert replay.runs("attest")
    attest = replay.run_job("attest")
    assert attest.result == "success", attest.annotations
    replay.finish("attest")
    folder = attest.temp / "bh-validate" / "attestation"
    attestation = signed.parse_remote_attestation(
        json.loads((folder / f"attestation-{KEY}.json").read_text(encoding="utf-8"))
    )
    return attestation, replay


def _env(replay: WorkflowReplay) -> dict[str, str]:
    """The squatter's view: the run's identity and a request file, as the collect job has."""
    (collect,) = replay.legs["collect"]
    return {
        "RUNNER_TEMP": str(collect.temp),
        "GITHUB_REPOSITORY": replay.repository,
        "GITHUB_RUN_ID": str(replay.run_id),
    }


def _document(replay: WorkflowReplay) -> dict:
    return json.loads(replay.store.artifacts[COLLECT].files[f"{COLLECT}.json"])


def _bound_collect_ids(replay: WorkflowReplay) -> list[str]:
    return [v for k, v in replay.needs["partition"]["outputs"].items() if k.startswith("collect")]


def test_an_honest_run_binds_the_partition_jobs_collect_document(tmp_path, origin):
    attestation, replay = _replay(tmp_path, origin, Scenario(HONEST))
    assert attestation["outcome"] == "pass", attestation["problems"]
    assert attestation["shards"]["collected_selected"] == 4
    held = replay.store.artifacts[COLLECT]
    assert held.uploader == LABEL  # the partition leg
    assert _bound_collect_ids(replay) == [str(held.id)]
    (attest,) = replay.legs["attest"]
    assert attest.steps["bound"]["outputs"]["ids"].split(",")[-1] == str(held.id)
    assert not [note for note in attest.annotations if note.startswith("::warning")]


def test_a_squatted_collect_document_is_overwritten_by_the_partition_job(tmp_path, origin):
    """The collect job holds the name first: the partition job's first upload is refused (409),
    its retry replaces the forgery, and only its own document is bound.  The retry is reported,
    never silent, and the shards that do not partition the selection keep the key error."""
    attestation, replay = _replay(tmp_path, origin, Scenario(RAN, squat=True))
    assert any(f"upload {COLLECT} refused (409" in line for line in replay.store.log)
    held = replay.store.artifacts[COLLECT]
    assert held.uploader == LABEL and _document(replay)["outcome"] == "error"
    assert _bound_collect_ids(replay) == [str(held.id)]
    (partition,) = replay.legs["partition"]
    assert any(
        line.startswith("::warning title=collect upload retried") and COLLECT in line
        for line in partition.annotations
    ), partition.annotations
    assert attestation["outcome"] == "error"
    assert any("collect job reported error" in p for p in attestation["problems"])


@pytest.mark.parametrize(
    ("case", "scenario"),
    [
        ("squat before lost partition uploads", Scenario(RAN, squat=True, lost_uploads=3)),
        ("bound document replaced afterwards", Scenario(RAN, late=True)),
    ],
)
def test_a_collect_document_the_partition_job_did_not_bind_is_refused(
    tmp_path, origin, case, scenario
):
    """The only document under the name is a forgery that says the shards ran the whole
    selection.  Its artifact id is not the one the partition job recorded (none, or one that is
    gone), so the attest job never reads it: the key is error, never a pass."""
    attestation, replay = _replay(tmp_path, origin, scenario)
    held = replay.store.artifacts[COLLECT]
    assert held.uploader != LABEL and _document(replay)["outcome"] == "collected", case
    assert str(held.id) not in _bound_collect_ids(replay), case
    assert attestation["outcome"] == "error", case
    assert attestation["shards"]["collected_selected"] is None
    assert any(
        "no collect document bound to its partition job" in p and "refused" in p
        for p in attestation["problems"]
    ), attestation["problems"]
    (attest,) = replay.legs["attest"]
    assert str(held.id) not in attest.steps["bound"]["outputs"]["ids"].split(",")


def test_the_collect_job_cannot_write_the_partition_jobs_binding(tmp_path, origin):
    """The squatter also writes every ``collect_id_<slot>`` its own job could publish: they are
    the collect job's outputs, which the collect job does not even declare, never the
    partition job's."""
    _, replay = _replay(tmp_path, origin, Scenario(RAN, squat=True, lost_uploads=3))
    assert replay.needs["collect"]["outputs"] == {}
    assert _bound_collect_ids(replay) == []
