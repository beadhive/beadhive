"""bh-ggzzgt.5: the gh-actions RemoteBackend against recorded GitHub API fixtures (no network).

Two recorded runs (``tests/fixtures/remote_backend_gh/README.md``): E2E_RUN, this bead's own real
end-to-end run (docs + unit, every state from "not visible yet" to completed, the real push's
git calls), and SHARDED_RUN, bh-d0q7vs's reference run (docs, unit, stateful x 4 + collect,
the stateful shards genuinely failing).  Variants of a failed job, a missing artifact or a
shard set that does not reconcile are made by mutating a copy of a recorded fixture.
"""

from __future__ import annotations

import functools
import gzip
import json
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from beadhive import validation_records
from beadhive.modules.config.contracts import RemoteValidationConfig
from beadhive.modules.work.application import remote_backend_gh as ghb
from beadhive.modules.work.application import remote_push
from beadhive.modules.work.contracts.remote_backend import (
    RemoteBackend,
    RemoteBackendError,
    RemoteRunNotComplete,
    RunRef,
    RunStatus,
)
from beadhive.modules.work.domain.remote_validation import (
    LEGACY_REF_PREFIX,
    REQUEST_PATH,
    KeyRequest,
    RemoteRequest,
    parse_request,
)
from harness import remote_backend_conformance as kit
from harness.remote_backend_gh_replay import ReplayGh, ReplayGit, load_fixture

ROOT = Path(__file__).resolve().parents[1]
E2E_RUN = "run-49073794012"
SHARDED_RUN = "run-49068360796"
FIXED_NOW = "2026-12-13T00:00:00+00:00"
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


#: The recorded runs predate bh-am7yv4's default base: they replay under the base they used,
#: which a configured ``ref_base`` reproduces.
RECORDED_REF_BASE = LEGACY_REF_PREFIX


def _config(fixture) -> RemoteValidationConfig:
    request = fixture.request
    return RemoteValidationConfig(
        enabled=True,
        ref_base=RECORDED_REF_BASE,
        repository=fixture.ref["repository"],
        keys=[item["key"] for item in request["keys"]],
        shards={item["key"]: item["shards"] for item in request["keys"] if item["shards"] > 1},
    )


def _ref(fixture) -> RunRef:
    return RunRef(**fixture.ref)


class _RecordedPush:
    """The push a recorded run was started by (bh-d0q7vs pushed SHARDED_RUN, not this bead)."""

    def __init__(self, fixture):
        self.fixture = fixture

    def __call__(self, config, *, repo, request, remote, runner, clock):
        assert request == parse_request(self.fixture.request), "not the recorded request"
        return _ref(self.fixture)


class _Harness:
    """A conformance-kit harness over one recorded run: ``advance`` serves its next step."""

    ref_prefix = RECORDED_REF_BASE

    def __init__(self, name: str, workdir: Path, *, recorded_push: bool = False, **replay):
        fixture = load_fixture(name)
        self.fixture = fixture
        self.request = parse_request(fixture.request)
        self.gh = ReplayGh(fixture, **replay)
        self.git = ReplayGit(fixture.git)
        extra = {"push": _RecordedPush(fixture)} if recorded_push else {"remote": "origin"}
        self.backend = ghb.GhActionsBackend(
            _config(fixture),
            repo=workdir,
            workdir=workdir / "downloads",
            git=self.git,
            gh=self.gh,
            clock=lambda: NOW,
            **extra,
        )
        self.max_steps = len(fixture.steps)

    def advance(self, ref: RunRef) -> None:
        self.gh.advance()

    def complete(self) -> RunStatus:
        self.gh.step = len(self.fixture.steps) - 1
        return self.backend.poll(_ref(self.fixture))


@pytest.fixture
def hive(tmp_path):
    path = tmp_path / "hive"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _store(hive):
    return functools.partial(validation_records.ingest_advisory, hive, now=lambda: FIXED_NOW)


def _outcomes(records) -> dict:
    return {(r["key"], r["shard"]["index"], r["shard"]["count"]): r["outcome"] for r in records}


def _mutable_artifacts(tmp_path: Path, name: str) -> Path:
    copy = tmp_path / "artifacts"
    shutil.copytree(load_fixture(name).artifacts, copy)
    return copy


def _edit_json(path: Path, **changes) -> None:
    value = json.loads(path.read_text())
    value.update(changes)
    path.write_text(json.dumps(value))


# ---- the conformance kit ----------------------------------------------------------------------


@kit.parametrize_scenarios()
def test_the_e2e_recording_conforms(scenario, tmp_path):
    kit.run_scenario(scenario, lambda: _Harness(E2E_RUN, tmp_path / scenario.name))


@kit.parametrize_scenarios()
def test_the_sharded_recording_conforms(scenario, tmp_path):
    kit.run_scenario(
        scenario, lambda: _Harness(SHARDED_RUN, tmp_path / scenario.name, recorded_push=True)
    )


def test_the_backend_is_the_port(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    assert isinstance(harness.backend, RemoteBackend)
    assert harness.backend.name == ghb.BACKEND == "gh-actions"


def _cancels(harness) -> list[list[str]]:
    return [call for call in harness.gh.calls if call[:2] == ["run", "cancel"]]


def test_cancel_stops_an_open_run_and_it_completes_cancelled(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    harness.advance(_ref(harness.fixture))  # the run exists and is running
    status = harness.backend.poll(_ref(harness.fixture))
    assert not status.completed
    harness.backend.cancel(status.run)
    assert _cancels(harness) == [
        ["run", "cancel", str(status.run.run_id), "-R", "beadhive/beadhive"]
    ]
    final = harness.backend.poll(status.run)
    assert (final.state, final.conclusion) == ("completed", "cancelled")


def test_cancel_is_idempotent_and_a_finished_run_is_not_asked_again(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    harness.advance(_ref(harness.fixture))
    run = harness.backend.poll(_ref(harness.fixture)).run
    harness.backend.cancel(run)
    harness.backend.cancel(run)  # already cancelled: nothing more is sent
    assert len(_cancels(harness)) == 1
    finished = _Harness(E2E_RUN, tmp_path / "finished")
    done = finished.complete()
    finished.backend.cancel(done.run)  # completed success: untouched
    assert _cancels(finished) == []
    assert finished.backend.poll(done.run) == done


def test_cancel_before_the_run_is_visible_is_a_backend_error(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    with pytest.raises(RemoteBackendError, match="no run of .* is visible"):
        harness.backend.cancel(_ref(harness.fixture))
    assert _cancels(harness) == []


def test_a_refused_cancel_surfaces_redacted_unless_the_run_completed_meanwhile(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    harness.advance(_ref(harness.fixture))
    run = harness.backend.poll(_ref(harness.fixture)).run
    harness.gh.cancel_refusal = "HTTP 403 for https://user:dummysecret@github.com/x"
    with pytest.raises(RemoteBackendError, match="gh run cancel failed") as raised:
        harness.backend.cancel(run)
    assert "dummysecret" not in str(raised.value)
    # the run finished while the request was in flight: refused, but nothing is left to cancel
    racing = _Harness(E2E_RUN, tmp_path / "race")
    racing.advance(_ref(racing.fixture))
    pinned = racing.backend.poll(_ref(racing.fixture)).run
    real = racing.gh

    def finish_then_refuse(args):
        if list(args[:2]) == ["run", "cancel"]:
            real.step = len(real.fixture.steps) - 1
            return ghb.GhResult(1, "", "Cannot cancel a workflow run that is completed")
        return real(args)

    replace(racing.backend, gh=finish_then_refuse).cancel(pinned)


@pytest.mark.reads_repo(paths=[".github/workflows/validate.yml"])
def test_the_workflow_name_is_the_validate_workflows():
    text = (ROOT / ".github/workflows/validate.yml").read_text(encoding="utf-8")
    assert f"\nname: {ghb.WORKFLOW_NAME}\n" in text


# ---- poll: correlation and states -------------------------------------------------------------


def test_poll_finds_the_run_by_ref_and_sha_then_pins_its_id(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    ref = _ref(harness.fixture)
    assert harness.backend.poll(ref) == RunStatus("queued", ref)  # pushed, no run visible yet
    harness.advance(ref)
    found = harness.backend.poll(ref)
    run_id = harness.fixture.final_view["databaseId"]
    assert found.run == ref.with_run(run_id, 1)
    listing = harness.gh.calls[-2]
    assert listing[:2] == ["run", "list"]
    branch = ref.ref.removeprefix("refs/heads/")
    for flag, value in {"--branch": branch, "--commit": ref.head_sha, "--event": "push"}.items():
        assert listing[listing.index(flag) + 1] == value
    # Once pinned, the run is read by its id, never looked up again.
    harness.gh.calls.clear()
    harness.backend.poll(found.run)
    assert [call[:3] for call in harness.gh.calls] == [["run", "view", str(run_id)]]


def test_queued_then_running_then_completed_with_an_injected_clock(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    ref = _ref(harness.fixture)
    now = [0.0]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:  # no real sleep: time moves and the run makes progress
        sleeps.append(seconds)
        now[0] += seconds
        harness.advance(ref)

    seen: list[RunStatus] = []
    policy = ghb.PollPolicy(first_delay=10, factor=2, max_delay=30)
    final = ghb.wait_for_run(
        harness.backend, ref, clock=lambda: now[0], sleep=sleep, policy=policy, observe=seen.append
    )
    states = [status.state for status in seen]
    assert states[0] == "queued" and states[-1] == "completed" and "running" in states
    assert states == sorted(states, key=("queued", "running", "completed").index)
    assert sleeps == [min(10 * 2**i, 30) for i in range(len(sleeps))]
    assert final.completed and final.conclusion == harness.fixture.final_view["conclusion"]
    assert (
        final.run.run_url == f"https://github.com/beadhive/beadhive/actions/runs/{final.run.run_id}"
    )


def _stuck_backend(status_of):
    class Stuck:
        name = "gh-actions"

        def poll(self, ref):
            return status_of(ref)

    return Stuck()


def test_a_run_never_found_fails_closed_after_find_within():
    ref = RunRef(**load_fixture(E2E_RUN).ref)
    now = [0.0]
    policy = ghb.PollPolicy(first_delay=10, factor=1, find_within=60, complete_within=600)
    sleeps: list[float] = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    with pytest.raises(RemoteBackendError, match="no gh-actions run for"):
        ghb.wait_for_run(
            _stuck_backend(lambda r: RunStatus("queued", r)),
            ref,
            clock=lambda: now[0],
            sleep=sleep,
            policy=policy,
        )
    assert sum(sleeps) == 60


def test_a_run_that_never_completes_fails_closed_after_complete_within():
    ref = RunRef(**load_fixture(E2E_RUN).ref)
    now = [0.0]
    policy = ghb.PollPolicy(first_delay=100, factor=1, complete_within=1000)

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(RemoteBackendError, match="did not complete in 1000s"):
        ghb.wait_for_run(
            _stuck_backend(lambda r: RunStatus("running", r.with_run(7, 1))),
            ref,
            clock=lambda: now[0],
            sleep=sleep,
            policy=policy,
        )


def test_a_transient_poll_error_is_tolerated_up_to_max_poll_errors():
    ref = RunRef(**load_fixture(E2E_RUN).ref)
    answers = iter([RemoteBackendError("502"), RemoteBackendError("502")])

    def poll(r):
        answer = next(answers, None)
        if answer is not None:
            raise answer
        return RunStatus("completed", r.with_run(7, 1), "success")

    final = ghb.wait_for_run(_stuck_backend(poll), ref, clock=lambda: 0.0, sleep=lambda s: None)
    assert final.conclusion == "success"
    answers = iter([RemoteBackendError("502")] * 3)
    with pytest.raises(RemoteBackendError, match="502"):
        ghb.wait_for_run(_stuck_backend(poll), ref, clock=lambda: 0.0, sleep=lambda s: None)


def test_runs_of_another_workflow_sha_branch_or_event_are_not_ours(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    ref = _ref(harness.fixture)
    final = harness.fixture.steps[-1]
    for change in (
        {"workflowName": "ci"},
        {"headSha": "f" * 40},
        {"headBranch": "main"},
        {"event": "workflow_dispatch"},
    ):
        final["list"] = [{**run, **change} for run in final["list"]]
        harness.gh.step = len(harness.fixture.steps) - 1
        assert harness.backend.poll(ref) == RunStatus("queued", ref), change
        final["list"] = load_fixture(E2E_RUN).steps[-1]["list"]


def test_a_pinned_run_that_is_not_ours_is_refused(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    status = harness.complete()
    harness.fixture.steps[-1]["view"]["headSha"] = "f" * 40
    with pytest.raises(RemoteBackendError, match="is not the validate push run"):
        harness.backend.poll(status.run)


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", "success"),
        ("failure", "failure"),
        ("cancelled", "cancelled"),
        ("timed_out", "timed_out"),
        ("startup_failure", "error"),
        ("action_required", "error"),
        (None, "error"),
    ],
)
def test_conclusions_map_to_the_ports(tmp_path, conclusion, expected):
    harness = _Harness(E2E_RUN, tmp_path)
    harness.fixture.steps[-1]["view"]["conclusion"] = conclusion
    assert harness.complete().conclusion == expected


def test_an_unknown_run_status_is_refused_not_guessed(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    harness.fixture.steps[-1]["view"]["status"] = "paused"
    with pytest.raises(RemoteBackendError, match="unknown status 'paused'"):
        harness.complete()


def test_a_gh_failure_surfaces_redacted(tmp_path):
    fixture = load_fixture(E2E_RUN)
    token = "ghp_DUMMYTOKENDUMMYTOKEN0123456789"

    def failing(args):
        return ghb.GhResult(1, "", f"HTTP 502 from https://x:{token}@api.github.com/")

    backend = ghb.GhActionsBackend(
        _config(fixture), repo=tmp_path, workdir=tmp_path, gh=failing, git=ReplayGit([])
    )
    with pytest.raises(RemoteBackendError) as raised:
        backend.poll(_ref(fixture))
    assert token not in str(raised.value) and "***@api.github.com" in str(raised.value)


# ---- fetch and results -----------------------------------------------------------------------


def test_fetch_before_completion_is_refused_before_any_download(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    ref = _ref(harness.fixture)
    harness.advance(ref)
    status = harness.backend.poll(ref)
    assert not status.completed
    with pytest.raises(RemoteRunNotComplete):
        harness.backend.fetch(status.run)
    assert not [call for call in harness.gh.calls if call[1] == "download"]


def test_the_sharded_run_records_its_real_failures_with_the_run_url(tmp_path, hive):
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True)
    status = harness.complete()
    assert (status.state, status.conclusion) == ("completed", "failure")
    results = harness.backend.results(status.run)
    assert not [verdict.problems for verdict in results if verdict.problems]  # they reconcile
    records = ghb.ingest(results, _store(hive))
    assert _outcomes(records) == {
        ("docs", 1, 1): "pass",
        ("unit", 1, 1): "pass",
        **{("stateful", i, 4): "fail" for i in range(1, 5)},
    }
    assert {r["run_url"] for r in records} == {
        "https://github.com/beadhive/beadhive/actions/runs/49068360796"
    }
    stateful = [r["junit"]["tests"] for r in records if r["key"] == "stateful"]
    assert sum(stateful) == 20408  # the collect job's selected count
    stored = validation_records.advisory_records(hive, tree=harness.fixture.ref["tree"])
    assert _outcomes(stored) == _outcomes(records)
    assert all(r["kind"] == "advisory" for r in stored)
    # JUnit only where a verdict names reports (the four stateful shards), after verdict-*.
    downloads = [call for call in harness.gh.calls if call[1] == "download"]
    patterns = [[call[i + 1] for i, a in enumerate(call) if a == "-p"] for call in downloads]
    assert patterns == [
        ["verdict-*", "collect-*"],
        [f"junit-stateful-{i}-of-4" for i in range(1, 5)],
    ]


def test_extra_files_in_a_junit_artifact_are_tolerated(tmp_path):
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True)
    verdicts = harness.backend.fetch(harness.complete().run)
    for verdict in verdicts:
        if verdict.shard.key == "stateful":
            folder = verdict.junit_paths[0].parent
            assert {p.name for p in folder.iterdir()} >= {"key.log", "junit-keys.txt.gz"}
            assert [p.name for p in verdict.junit_paths] == verdict.verdict["junit"]


def test_a_missing_verdict_artifact_is_an_error_record_naming_key_and_shard(tmp_path, hive):
    harness = _Harness(
        SHARDED_RUN, tmp_path, recorded_push=True, missing=frozenset({"verdict-unit-1-of-1"})
    )
    results = harness.backend.results(harness.complete().run)
    assert len(results) == 6  # one per requested shard: nothing dropped
    unit = next(v for v in results if v.shard.key == "unit")
    assert unit.problems == (
        "unit-1-of-1: no verdict-unit-1-of-1 artifact (its job concluded success)",
    )
    assert unit.verdict["job_url"].endswith("/job/150935970729")
    records = ghb.ingest(results, _store(hive))
    assert _outcomes(records)[("unit", 1, 1)] == "error"
    assert _outcomes(records)[("docs", 1, 1)] == "pass"


def test_a_failed_job_without_a_verdict_is_an_error_record(tmp_path, hive):
    harness = _Harness(
        SHARDED_RUN, tmp_path, recorded_push=True, missing=frozenset({"verdict-docs-1-of-1"})
    )
    for job in harness.fixture.steps[-1]["view"]["jobs"]:
        if job["name"] == "docs-1-of-1":
            job["conclusion"] = "failure"
    results = harness.backend.results(harness.complete().run)
    docs = next(v for v in results if v.shard.key == "docs")
    assert docs.problems == (
        "docs-1-of-1: no verdict-docs-1-of-1 artifact (its job concluded failure)",
    )
    assert _outcomes(ghb.ingest(results, _store(hive)))[("docs", 1, 1)] == "error"


def test_a_pass_verdict_from_a_job_that_did_not_succeed_is_an_error(tmp_path, hive):
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True)
    for job in harness.fixture.steps[-1]["view"]["jobs"]:
        if job["name"] == "unit-1-of-1":
            job["conclusion"] = "cancelled"
    results = harness.backend.results(harness.complete().run)
    unit = next(v for v in results if v.shard.key == "unit")
    assert unit.problems == ("unit-1-of-1: the verdict says pass but its job concluded cancelled",)
    assert _outcomes(ghb.ingest(results, _store(hive)))[("unit", 1, 1)] == "error"


def test_a_plan_that_failed_turns_every_shard_into_an_error(tmp_path, hive):
    names = {p.name for p in load_fixture(SHARDED_RUN).artifacts.iterdir()}
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True, missing=frozenset(names))
    view = harness.fixture.steps[-1]["view"]
    view["jobs"] = [
        {**job, "conclusion": "failure"} for job in view["jobs"] if job["name"] == "plan"
    ]
    results = harness.backend.results(harness.complete().run)
    assert len(results) == 6
    assert all("no job ran it (the plan job concluded failure)" in v.problems[0] for v in results)
    assert set(_outcomes(ghb.ingest(results, _store(hive))).values()) == {"error"}


def _green_stateful(artifacts: Path) -> None:
    """Turn the recorded stateful shards green (a test-side mutation of the fixture copy)."""
    for index in range(1, 5):
        verdict_path = (
            artifacts / f"verdict-stateful-{index}-of-4/verdict-stateful-{index}-of-4.json"
        )
        verdict = json.loads(verdict_path.read_text())
        tests = sum(verdict["counts"].values())
        report = artifacts / f"junit-stateful-{index}-of-4" / (verdict["junit"][0] + ".gz")
        xml = '<testsuites><testsuite name="pytest">' + "<testcase/>" * tests
        report.write_bytes(gzip.compress((xml + "</testsuite></testsuites>").encode(), mtime=0))
        counts = {"passed": tests, "failed": 0, "skipped": 0, "errors": 0}
        _edit_json(verdict_path, outcome="pass", exit_code=0, counts=counts)


def test_a_sharded_key_that_does_not_reconcile_is_error_records_naming_the_key(tmp_path, hive):
    # The planner's SPEC DECISION item 6 (the implicit acceptance row): fail closed.
    artifacts = _mutable_artifacts(tmp_path, SHARDED_RUN)
    _green_stateful(artifacts)
    collect = artifacts / "collect-stateful-of-4/collect-stateful-of-4.json"
    _edit_json(collect, collected={"selected": 20409, "total": 20916, "deselected": 507})
    harness = _Harness(SHARDED_RUN, tmp_path / "run", recorded_push=True, artifacts=artifacts)
    for job in harness.fixture.steps[-1]["view"]["jobs"]:
        job["conclusion"] = "success"
    results = harness.backend.results(harness.complete().run)
    stateful = [v for v in results if v.shard.key == "stateful"]
    assert len(stateful) == 4
    assert all(
        v.problems
        == ("stateful (4 shards): the shards ran 20408 tests but the key collected 20409",)
        for v in stateful
    )
    records = ghb.ingest(results, _store(hive))
    assert _outcomes(records) == {
        ("docs", 1, 1): "pass",
        ("unit", 1, 1): "pass",
        **{("stateful", i, 4): "error" for i in range(1, 5)},
    }


def test_the_same_shards_reconciled_are_green(tmp_path, hive):
    artifacts = _mutable_artifacts(tmp_path, SHARDED_RUN)
    _green_stateful(artifacts)
    harness = _Harness(SHARDED_RUN, tmp_path / "run", recorded_push=True, artifacts=artifacts)
    for job in harness.fixture.steps[-1]["view"]["jobs"]:
        job["conclusion"] = "success"
    results = harness.backend.results(harness.complete().run)
    assert set(_outcomes(ghb.ingest(results, _store(hive))).values()) == {"pass"}


def test_a_missing_collect_document_keeps_genuine_failures_failing(tmp_path, hive):
    harness = _Harness(
        SHARDED_RUN, tmp_path, recorded_push=True, missing=frozenset({"collect-stateful-of-4"})
    )
    results = harness.backend.results(harness.complete().run)
    stateful = [v for v in results if v.shard.key == "stateful"]
    assert all("no collect document" in v.problems[0] for v in stateful)
    outcomes = _outcomes(ghb.ingest(results, _store(hive)))
    assert {outcomes[("stateful", i, 4)] for i in range(1, 5)} == {"fail"}  # never green


@pytest.mark.parametrize(
    ("artifact", "changes", "needle"),
    [
        ("verdict-docs-1-of-1", {"sha": "e" * 40}, "verdict refused: verdict sha"),
        ("verdict-docs-1-of-1", {"tree": "d" * 40}, "verdict refused: verdict tree"),
        (
            "verdict-docs-1-of-1",
            {"run_url": "https://github.com/beadhive/beadhive/actions/runs/1"},
            "verdict refused: verdict run_url",
        ),
        ("verdict-docs-1-of-1", {"run_attempt": 2}, "verdict refused: verdict run_attempt"),
        # bh-ggzzgt.3 r3 nit N3, checked for every verdict, sharded or not.
        ("verdict-docs-1-of-1", {"key": "unit"}, "holds the verdict of 'unit' shard 1/1"),
        (
            "verdict-stateful-2-of-4",
            {"shard": {"index": 3, "count": 4}},
            "holds the verdict of 'stateful' shard 3/4",
        ),
    ],
)
def test_a_verdict_that_is_not_this_runs_is_refused_and_recorded_error(
    tmp_path, hive, artifact, changes, needle
):
    artifacts = _mutable_artifacts(tmp_path, SHARDED_RUN)
    _edit_json(artifacts / artifact / f"{artifact}.json", **changes)
    harness = _Harness(SHARDED_RUN, tmp_path / "run", recorded_push=True, artifacts=artifacts)
    results = harness.backend.results(harness.complete().run)
    label = artifact.removeprefix("verdict-")
    refused = next(v for v in results if v.shard.label == label)
    assert refused.problems[0].startswith(f"{label}: ") and needle in refused.problems[0]
    record = _outcomes(ghb.ingest(results, _store(hive)))
    assert record[(refused.shard.key, refused.shard.index, refused.shard.count)] == "error"


def test_a_failing_shard_whose_junit_is_missing_stays_fail_without_it(tmp_path, hive):
    harness = _Harness(
        SHARDED_RUN, tmp_path, recorded_push=True, missing=frozenset({"junit-stateful-1-of-4"})
    )
    results = harness.backend.results(harness.complete().run)
    first = next(v for v in results if v.shard.label == "stateful-1-of-4")
    assert first.junit_paths == () and "not supplied" in first.problems[-1]
    assert _outcomes(ghb.ingest(results, _store(hive)))[("stateful", 1, 4)] == "fail"


def test_a_passing_shard_whose_junit_is_missing_is_an_error(tmp_path, hive):
    artifacts = _mutable_artifacts(tmp_path, SHARDED_RUN)
    _green_stateful(artifacts)
    shutil.rmtree(artifacts / "junit-stateful-2-of-4")
    harness = _Harness(SHARDED_RUN, tmp_path / "run", recorded_push=True, artifacts=artifacts)
    for job in harness.fixture.steps[-1]["view"]["jobs"]:
        job["conclusion"] = "success"
    results = harness.backend.results(harness.complete().run)
    second = next(v for v in results if v.shard.label == "stateful-2-of-4")
    assert "not supplied" in second.problems[-1]
    assert _outcomes(ghb.ingest(results, _store(hive)))[("stateful", 2, 4)] == "error"


def test_a_download_that_fails_fails_the_fetch(tmp_path):
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True)
    status = harness.complete()
    real = harness.gh

    def broken(args):
        if args[1] == "download":
            return ghb.GhResult(1, "", "HTTP 500: server error")
        return real(args)

    harness.backend.gh = broken
    with pytest.raises(RemoteBackendError, match="gh run download 49068360796 failed"):
        harness.backend.fetch(status.run)


def test_a_wrapper_that_is_not_c_plus_the_request_is_never_trusted(tmp_path):
    harness = _Harness(SHARDED_RUN, tmp_path, recorded_push=True)
    for entry in harness.git.transcript:
        if entry["args"][:2] == ["rev-list", "--parents"]:
            entry["stdout"] = f"{harness.fixture.ref['head_sha']} {'e' * 40}\n"
    with pytest.raises(RemoteBackendError, match="expected exactly"):
        harness.backend.fetch(harness.complete().run)
    assert not [call for call in harness.gh.calls if call[1] == "download"]


# ---- submit and delete ---------------------------------------------------------------------


IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_submit_pushes_the_wrapper_and_delete_removes_the_ref(tmp_path, monkeypatch):
    for name, value in IDENTITY.items():  # the backend's own git (run_git) commits W
        monkeypatch.setenv(name, value)
    repo, bare = tmp_path / "work", tmp_path / "remote.git"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "feat: c")
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    request = RemoteRequest(
        tree=_git(repo, "rev-parse", "HEAD^{tree}"),
        commit=_git(repo, "rev-parse", "HEAD"),
        bead="bh-x1",
        requester="dev/t",
        keys=(KeyRequest("docs"), KeyRequest("unit")),
        max_parallel=17,
    )
    config = RemoteValidationConfig(enabled=True, repository="o/r", keys=["docs"])
    backend = ghb.GhActionsBackend(
        config, repo=repo, workdir=tmp_path / "dl", remote=str(bare), gh=None, clock=lambda: NOW
    )
    ref = backend.submit(request)
    assert ref.ref == f"refs/heads/bh/validate/bh-x1-{request.commit[:12]}"
    assert _git(bare, "rev-parse", ref.ref) == ref.head_sha
    assert (
        parse_request(json.loads(_git(bare, "show", f"{ref.head_sha}:{REQUEST_PATH}"))) == request
    )
    remote_push.verify_wrapper(remote_push.run_git, repo, ref)
    backend.delete(ref)
    assert _git(bare, "for-each-ref", "refs/heads/") == ""
    disabled = ghb.GhActionsBackend(
        RemoteValidationConfig(enabled=False, repository="o/r", keys=["docs"]),
        repo=repo,
        workdir=tmp_path / "dl",
        remote=str(bare),
    )
    with pytest.raises(RemoteBackendError, match="disabled"):
        disabled.submit(request)
    with pytest.raises(TypeError):
        backend.submit(request.to_json())  # type: ignore[arg-type]


def test_a_ref_of_another_backend_or_repository_is_refused(tmp_path):
    harness = _Harness(E2E_RUN, tmp_path)
    ref = _ref(harness.fixture)
    for other in (
        RunRef(**{**harness.fixture.ref, "backend": "fake"}),
        RunRef(**{**harness.fixture.ref, "repository": "other/repo"}),
    ):
        with pytest.raises(RemoteBackendError):
            harness.backend.poll(other)
    assert harness.gh.calls == []
    assert harness.backend.poll(ref).state == "queued"


def test_run_gh_never_prompts_and_survives_a_missing_gh(monkeypatch):
    seen: list[dict] = []

    def fake_run(argv, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(argv, 0, "[]", "")

    monkeypatch.setattr(ghb.subprocess, "run", fake_run)
    assert ghb.run_gh(["run", "list"]) == ghb.GhResult(0, "[]", "")
    assert seen[0]["stdin"] is subprocess.DEVNULL
    assert seen[0]["env"]["GH_PROMPT_DISABLED"] == "1"

    def missing(argv, **kwargs):
        raise FileNotFoundError("gh")

    monkeypatch.setattr(ghb.subprocess, "run", missing)
    assert ghb.run_gh(["run", "list"]).returncode == 127


def test_fetch_names_a_shards_verdict_v2_file_where_its_artifact_has_one(tmp_path):
    """Trust ADR Amendment RR, item 4: a decided red compares each shard's ``verdict-v2`` with
    the signed shard digests, so ``fetch`` hands over the file in the same verdict artifact."""
    artifacts = _mutable_artifacts(tmp_path, SHARDED_RUN)
    planted = artifacts / "verdict-stateful-2-of-4" / "verdict-v2-stateful-2-of-4.json"
    planted.write_text('{"planted": true}\n')
    harness = _Harness(SHARDED_RUN, tmp_path / "run", recorded_push=True, artifacts=artifacts)
    verdicts = {v.shard.label: v for v in harness.backend.fetch(harness.complete().run)}
    found = verdicts["stateful-2-of-4"].verdict_v2
    assert found is not None and found.read_bytes() == planted.read_bytes()
    assert found.parent.name == "verdict-stateful-2-of-4"
    assert all(v.verdict_v2 is None for label, v in verdicts.items() if label != "stateful-2-of-4")
