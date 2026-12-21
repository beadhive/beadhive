"""A gh-actions run that queues on GitHub is waited on, on a wall-clock budget, and a release
can re-observe a run the watcher left in the queue by its run id (bh-1ny163).

v0.54.1: B's ``release-exact`` run 50691291954 sat 37 minutes in GitHub's queue.  A queued run
still shows the workflow's name (``validate-dispatch``) as its title, so the post-dispatch read
refused it after 40 reads as "unobserved" and the release ran its heavy keys locally.  The run
later completed green, and nothing could ingest it by its id.

Every row runs against a scripted fake ``gh`` (planted JSON, no network) driven by an injected
clock that only ``sleep`` moves, a real route ledger in a temporary directory and, for the
release rows, the registered throwaway hive of ``test_release_exact_flow`` with its remote half
planted.  Nothing sleeps for real, dispatches, pushes or reads a token.

| Check | Expected | Tests |
|---|---|---|
| queued 37 min, then green | waited on, ingested, no local fallback | ``*_queued_37_*`` |
| queued title = workflow name | queued, not foreign or unobserved | ``test_a_queued_*`` |
| a foreign run (wrong corr) | still refused, never cancelled | ``test_a_foreign_*`` |
| budget exhausted | names elapsed and run id; re-observe ingests | ``*_queue_budget_*``, |
|   |   | ``test_a_later_*`` |
| pacing, budget | polls <= 15 s; wall-clock, configurable | ``test_the_queue_*`` |
| release record | recorded, re-observed, not re-dispatched | ``*_attest_*``, ``*_prepare_*`` |
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import pytest
from tests.test_release_exact_flow import _config, _Hit, _keys, _reuse
from tests.test_release_flow import GATE_CMD, _minted_host_identity, hive
from tests.test_release_push_step2 import TAG, _bumped, _prepare, _runs, _step
from tests.test_validation_routed_gate import LocalRuns, Trust, key, local, table
from tests.test_validation_routed_gate import gh as gh_entry

from beadhive import release, selective_validation
from beadhive.modules.config.contracts import GhActionsRoutingBackend
from beadhive.modules.work.application import remote_backend_gh as ghb
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.remote_backend_gh import DispatchLookup, GhResult
from beadhive.modules.work.application.remote_backend_routed import (
    EntryPushConfig,
    RoutedGhActionsBackend,
)
from beadhive.modules.work.application.route_ledger import RouteLedger
from beadhive.modules.work.application.validation_router import (
    Candidate,
    LeftRun,
    Pacing,
    RouterIO,
    ValidationRouter,
)
from beadhive.modules.work.contracts.remote_backend import RemoteRunUnobserved, RunRef
from beadhive.modules.work.domain.landing_boundary import release_label

_FIXTURES = (hive, _minted_host_identity)

REPOSITORY = "example/example"
ENTRY = "gh-m"
TREE = "a" * 40
COMMIT = "b" * 40
LABEL = release_label(COMMIT)
CORR = "0f8fad5b-d9cb-469f-a165-70867728950e"
OTHER_CORR = "11111111-2222-4333-8444-555555555555"
RUN_ID = 1000  # the fake backend's first run id, so its verdicts name this run
MINUTE = 60.0


class Clock:
    """Monotonic seconds that only ``sleep`` moves; every sleep is recorded."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _view(status: str, title: str, *, conclusion: str = "", jobs: tuple = ()) -> dict:
    return {
        "databaseId": RUN_ID,
        "workflowName": ghb.DISPATCH_WORKFLOW_NAME,
        "status": status,
        "conclusion": conclusion,
        "attempt": 1,
        "headSha": "f" * 40,
        "headBranch": "main",
        "event": "workflow_dispatch",
        "displayTitle": title,
        "jobs": list(jobs),
    }


QUEUED = _view("queued", ghb.DISPATCH_WORKFLOW_NAME)  # GitHub's default title before run-name
OURS = ghb.DISPATCH_RUN_NAME.format(corr=CORR)
STARTED = _view("in_progress", OURS, jobs=({"name": "plan", "status": "in_progress"},))
GREEN = _view("completed", OURS, conclusion="success")


@dataclass
class FakeGh:
    """A scripted ``gh``: ``views(now)`` answers ``gh run view`` on the injected clock."""

    clock: Clock
    views: object
    calls: list = field(default_factory=list)

    def __call__(self, args) -> GhResult:
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["workflow", "run"]:
            return GhResult(0, f"https://github.com/{REPOSITORY}/actions/runs/{RUN_ID}\n")
        if args[:2] == ["run", "view"]:
            return GhResult(0, json.dumps(self.views(self.clock.now)))
        if args[:2] == ["run", "download"]:
            return GhResult(1, "", "no artifact matches any of the names provided")
        if args[:2] == ["run", "cancel"]:
            return GhResult(0, "")
        raise AssertionError(f"unexpected gh call {args}")

    def verbs(self) -> list[str]:
        return [" ".join(call[:2]) for call in self.calls]


@dataclass
class GhBackend(RoutedGhActionsBackend):
    """The real routed backend (dispatch, poll and its title proof all through ``gh``) whose
    push and artifact download are the in-memory fake's: no git, no network."""

    fake: FakeRemoteBackend | None = None

    def submit(self, request):
        assert self.fake is not None
        return self.fake.submit(request)

    def fetch(self, ref: RunRef):
        assert self.fake is not None
        self.fake.complete(ref)
        return self.fake.fetch(ref)


def _backend(tmp_path, gh: FakeGh, clock: Clock, fake=None) -> GhBackend:
    entry = GhActionsRoutingBackend(
        name=ENTRY, type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )
    fake = fake or FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    return GhBackend(
        config=EntryPushConfig(entry),
        repo=tmp_path,
        workdir=tmp_path / "dl",
        gh=gh,
        lookup=DispatchLookup(attempts=3, delay=2.0),
        sleep=clock.sleep,
        fake=fake,
    )


def _router(tmp_path, backend, clock: Clock, *, boundary="release-exact", trust=None, **kw):
    lines: list[str] = []
    io = RouterIO(
        backends={ENTRY: backend},
        clock=clock,
        sleep=clock.sleep,
        echo=lines.append,
        warn=lines.append,
        pacing=Pacing(max_delay=selective_validation.RELEASE_POLL_MAX_DELAY),
        new_corr=lambda: CORR,
    )
    tbl = table(gh_entry(ENTRY, dispatch="main-with-input", **kw), local())
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    router = ValidationRouter(tbl, trust or Trust(ENTRY), ledger, io, boundary=boundary)
    return router, lines


CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead=LABEL, release=COMMIT)


# ---- the 37-minute queue, then green ---------------------------------------------------------


def test_a_run_queued_37_minutes_then_green_is_waited_on_and_ingested(tmp_path):
    clock = Clock()

    def views(now: float) -> dict:
        if now < 37 * MINUTE:
            return QUEUED
        return STARTED if now < 47 * MINUTE else GREEN

    gh = FakeGh(clock, views)
    trust = Trust(ENTRY)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock, trust=trust)
    gate = router.start([key("unit")], CANDIDATE)
    assert [remote.entry.ref.run_id for remote in gate.remote] == [RUN_ID]  # pinned at once
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == []  # no local fallback
    assert clock.now >= 47 * MINUTE  # it waited out the queue and the run
    assert max(clock.slept) <= 15.0  # the release poll stays capped at 15 s
    assert [row[1:3] for row in trust.attested] == [("unit", "release-exact")]
    assert "run cancel" not in gh.verbs()
    assert any(f"run {RUN_ID} on {ENTRY} is queued" in line for line in lines)
    assert not any("post-execution" in line for line in lines)
    assert router.ledger.entries() == []  # a completed run is closed


# ---- queued, not foreign -----------------------------------------------------------------


def test_a_queued_run_under_the_workflow_name_is_pinned_not_refused(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    backend = _backend(tmp_path, gh, clock)
    ref = backend.fake.submit(_request())

    found = backend.dispatch(ref, corr=CORR, sign=False)

    assert (found.run_id, found.run_attempt) == (RUN_ID, 1)
    assert clock.slept == []  # one read: no 40-read wait for a title GitHub has not set yet
    assert backend.poll(found).state == "queued"


def test_without_queued_ok_the_landed_read_still_refuses_the_default_title(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    with pytest.raises(ghb.RemoteBackendError, match=f"run {RUN_ID} refused after 3 reads"):
        ghb.read_dispatched_run(
            gh,
            REPOSITORY,
            RUN_ID,
            title=OURS,
            branch="main",
            lookup=DispatchLookup(attempts=3, delay=2.0),
            sleep=clock.sleep,
        )


def test_a_run_started_under_the_default_title_is_not_queued():
    started = _view("in_progress", ghb.DISPATCH_WORKFLOW_NAME)
    assert not ghb.is_queued_dispatch(
        started, run_id=RUN_ID, branch="main", workflow_name=ghb.DISPATCH_WORKFLOW_NAME
    )
    assert ghb.is_queued_dispatch(
        QUEUED, run_id=RUN_ID, branch="main", workflow_name=ghb.DISPATCH_WORKFLOW_NAME
    )
    assert not ghb.is_queued_dispatch(
        QUEUED, run_id=RUN_ID + 1, branch="main", workflow_name=ghb.DISPATCH_WORKFLOW_NAME
    )


# ---- a foreign run is still refused ------------------------------------------------------


def test_a_foreign_run_at_dispatch_is_still_refused_as_unobserved(tmp_path):
    clock = Clock()
    foreign = _view("queued", ghb.DISPATCH_RUN_NAME.format(corr=OTHER_CORR))
    backend = _backend(tmp_path, FakeGh(clock, lambda _now: foreign), clock)
    ref = backend.fake.submit(_request())

    with pytest.raises(RemoteRunUnobserved, match=f"run {RUN_ID} refused after 3 reads"):
        backend.dispatch(ref, corr=CORR, sign=False)
    assert clock.slept == [2.0, 2.0]  # the landed bounded re-read, unchanged


def test_a_foreign_run_that_starts_after_queueing_is_refused_never_cancelled(tmp_path):
    clock = Clock()
    foreign = _view("in_progress", ghb.DISPATCH_RUN_NAME.format(corr=OTHER_CORR))
    gh = FakeGh(clock, lambda now: QUEUED if now < 5 * MINUTE else foreign)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == ["unit"]  # not ours: the key's local run decides it
    assert "run cancel" not in gh.verbs()  # someone else's run is never cancelled
    assert gate.left == []  # and never re-observed
    (kept,) = router.ledger.entries()
    assert kept.state == "released" and kept.ref.run_id is None  # reclaim looks up by corr
    assert f"bh-validate {OTHER_CORR}" in kept.reason
    assert any("post-execution exit 75" in line for line in lines)


# ---- budget exhausted: refused with elapsed and run id, re-observed later ------------------


def test_past_the_queue_budget_the_gate_names_elapsed_and_run_id_and_leaves_the_run(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == ["unit"]
    assert 60 * MINUTE <= clock.now < 61 * MINUTE  # the default 60m queue_timeout
    (warned,) = [line for line in lines if "post-execution" in line]
    assert re.search(
        rf"run {RUN_ID} still queued after 36[0-9]{{2}}s \(queue_timeout 3600s\)", warned
    )
    assert "run cancel" not in gh.verbs()  # left running at release-exact
    (left,) = gate.left
    assert left.run_id == RUN_ID and dict(left.keys) == {"unit": 1}
    assert (left.entry.state, left.entry.cancel) == ("released", "abandoned")  # never cancelled
    (kept,) = router.ledger.entries()
    assert (kept.state, kept.cancel, kept.ref.run_id) == ("released", "abandoned", RUN_ID)


def test_past_the_queue_budget_outside_a_release_the_run_is_cancelled(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock, boundary="submit")
    gate = router.start([key("unit")], Candidate(tree=TREE, commit=COMMIT, bead="bh-x"))

    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert "run cancel" in gh.verbs() and gate.left == []


def test_a_later_re_observe_by_run_id_ingests_the_completed_run(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock, fake), clock)
    gate = router.start([key("unit")], CANDIDATE)
    gate.finish(LocalRuns())
    (left,) = gate.left
    record = json.loads(json.dumps(left.to_json()))  # what the release keeps on disk

    # A later process: a fresh backend (nothing in memory), the run now complete and named.
    later_clock = Clock()
    later_gh = FakeGh(later_clock, lambda _now: GREEN)
    trust = Trust(ENTRY)
    later, lines = _router(
        tmp_path, _backend(tmp_path, later_gh, later_clock, fake), later_clock, trust=trust
    )
    adopted = later.adopt([key("unit")], CANDIDATE, LeftRun.from_json(record))
    assert not isinstance(adopted, str)

    assert adopted.observe() == {"unit": 0}

    assert later_clock.slept == []  # one read, never a wait
    assert later_gh.verbs().count("workflow run") == 0  # nothing dispatched
    assert [row[1:3] for row in trust.attested] == [("unit", "release-exact")]
    assert adopted.left == [] and later.ledger.entries() == []
    assert any("accepted at release-exact" in line for line in lines)


def test_a_re_observe_of_a_run_still_queued_keeps_it_left_and_never_cancels(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    gate.finish(LocalRuns())
    (left,) = gate.left

    adopted = router.adopt([key("unit")], CANDIDATE, left)
    assert adopted.observe() == {"unit": None}
    assert [run.run_id for run in adopted.left] == [RUN_ID]
    assert "run cancel" not in gh.verbs()
    (kept,) = router.ledger.entries()
    assert (kept.state, kept.cancel) == ("released", "abandoned")


def test_a_re_observe_refuses_a_run_of_another_candidate(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    gate.finish(LocalRuns())
    (left,) = gate.left
    other = Candidate(tree=TREE, commit="c" * 40, bead=release_label("c" * 40), release="c" * 40)

    assert "was dispatched for" in router.adopt([key("unit")], other, left)
    assert "keys this gate does not run" in router.adopt([key("docs")], CANDIDATE, left)


# ---- pacing and the configurable budget ----------------------------------------------------


def test_the_queue_budget_is_wall_clock_and_configurable(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock, queue_timeout="5m")
    gate = router.start([key("unit")], CANDIDATE)
    gate.finish(LocalRuns())

    assert 5 * MINUTE <= clock.now < 6 * MINUTE
    assert max(clock.slept) <= 15.0
    assert any(re.search(r"still queued after 3[0-9]{2}s \(queue_timeout 300s\)", x) for x in lines)


@pytest.mark.parametrize(("value", "seconds"), [(None, 3600), ("90m", 5400), (120, 120)])
def test_the_queue_timeout_key_defaults_to_an_hour(value, seconds):
    raw = {"name": ENTRY, "type": "gh-actions", "repository": REPOSITORY}
    if value is not None:
        raw["queue_timeout"] = value
    assert GhActionsRoutingBackend.model_validate(raw).queue_timeout_seconds == seconds


@pytest.mark.parametrize("bad", [True, 0, "0m", "soon"])
def test_a_bad_queue_timeout_is_refused(bad):
    raw = {"name": ENTRY, "type": "gh-actions", "repository": REPOSITORY, "queue_timeout": bad}
    with pytest.raises(ValueError, match="duration"):
        GhActionsRoutingBackend.model_validate(raw)


def test_the_run_timeout_counts_from_the_start_not_the_queue(tmp_path):
    """50 minutes queued then 20 running: inside the 60m timeout, which counts from the start."""
    clock = Clock()

    def views(now: float) -> dict:
        if now < 50 * MINUTE:
            return QUEUED
        return STARTED if now < 70 * MINUTE else GREEN

    gh = FakeGh(clock, views)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0} and runs.ran == []


# ---- the release: recorded, re-observed instead of re-dispatched ---------------------------


def _left_record(sha: str) -> dict:
    return {"run_id": RUN_ID, "entry": {"planted": sha[:12]}, "keys": {"unit": 1}}


def test_remote_attest_records_a_left_run_and_re_observes_it_instead_of_dispatching(
    hive, monkeypatch, capsys
):
    _keys(hive)
    _config(monkeypatch, configured=True, accepted=True)
    sha = hive["sha"]
    dispatched: list = []
    observed: list = []

    def dispatch(entry, cfg, *, commit, repo_path=None):
        dispatched.append(commit)
        return selective_validation.ReleaseDispatch(
            keys=("unit", "docs"),
            accepted=frozenset(),
            sent=("refs/x",),
            left=(_left_record(commit),),
        )

    def reobserve(entry, cfg, *, commit, runs, repo_path=None):
        observed.append([run["run_id"] for run in runs])
        return selective_validation.ReleaseDispatch(
            keys=("unit", "docs"), accepted=frozenset({"unit", "docs"})
        )

    monkeypatch.setattr(selective_validation, "dispatch_release", dispatch)
    monkeypatch.setattr(selective_validation, "reobserve_release", reobserve)
    path = release._remote_run_path(hive["repo"], sha, release.LEFT_RUNS_SUFFIX)

    assert release.attest_remote(sha, "mr", GATE_CMD, local=False) == release.REFUSED
    assert f"run(s) {RUN_ID} left queued on GitHub" in capsys.readouterr().out
    assert json.loads(path.read_text())["runs"] == [_left_record(sha)]

    assert release.attest_remote(sha, "mr", GATE_CMD, local=False, run_id=RUN_ID + 1) == (
        release.REFUSED
    )
    assert f"records no left run {RUN_ID + 1}" in capsys.readouterr().err

    _reuse(monkeypatch, {"unit": _Hit(), "docs": _Hit()})
    assert release.attest_remote(sha, "mr", GATE_CMD, local=False, run_id=RUN_ID) == 0
    out = capsys.readouterr().out
    assert dispatched == [sha] and observed == [[RUN_ID]]  # re-observed, never re-dispatched
    assert f"re-observing run(s) {RUN_ID}" in out
    assert not path.exists()  # ingested: nothing left to re-observe


def test_prepare_re_observes_bs_left_run_before_the_proof_read(hive, monkeypatch, capsys):
    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    hits: dict = {}
    _reuse(monkeypatch, hits)
    ran = _runs(monkeypatch)
    path = release._remote_run_path(hive["repo"], bumped, release.LEFT_RUNS_SUFFIX)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sha": bumped, "runs": [_left_record(bumped)]}))

    def reobserve(entry, cfg, *, commit, runs, repo_path=None):
        assert commit == bumped and [run["run_id"] for run in runs] == [RUN_ID]
        hits.update(unit=_Hit(), docs=_Hit())  # the run completed: both keys now proven
        return selective_validation.ReleaseDispatch(
            keys=("unit", "docs"), accepted=frozenset({"unit", "docs"})
        )

    monkeypatch.setattr(selective_validation, "reobserve_release", reobserve)

    assert _prepare() == 0

    out = capsys.readouterr().out
    assert ran == []  # no local fallback: the re-observed run proved every key
    assert f"re-observing run(s) {RUN_ID} of R {bumped[:12]}" in out
    assert f"release push armed for B {bumped[:12]} with {TAG}" in out
    assert not path.exists()


# ---- helpers ---------------------------------------------------------------------------------


def _request():
    from beadhive.modules.work.domain.remote_validation import KeyRequest, RemoteRequest

    return RemoteRequest(
        tree=TREE,
        commit=COMMIT,
        bead=LABEL,
        requester="bh",
        keys=(KeyRequest("unit", 1),),
        max_parallel=1,
    )
