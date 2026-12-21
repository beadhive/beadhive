"""Follow-ups to the queued-run watcher (bh-8bqi9a, epic bh-g8rc2w; after bh-1ny163).

Every row runs against a scripted fake ``gh`` (planted JSON, no network) and injected clocks
that only ``sleep`` moves; a real route ledger; and, for the release rows, a registered
throwaway hive.  Nothing sleeps for real, dispatches, pushes or reads a token.

| Finding | Expected | Tests |
|---|---|---|
| 1 grace | a started run under the default title is polled as running for a bounded grace
  (injected clock), then refused; a foreign corr is still refused at once |
  ``test_a_run_started_*``, ``test_past_the_title_grace_*``, ``test_the_title_grace_*``,
  ``test_a_foreign_run_*``, ``test_a_completed_run_*`` |
| 2 prepare wait | derived from queue_timeout + timeout: a 60-min-queued green run is ingested by
  the same ``just release`` | ``test_the_wait_*``, ``test_the_derived_wait_*``,
  ``test_the_landed_fixed_hour_*`` |
| 3 re-observe | a failed fetch (or poll) keeps the left-run record for the next re-observe |
  ``test_a_failed_fetch_*``, ``test_a_failed_poll_*`` |
| 4 worst case | documented per boundary in docs/VALIDATION-ROUTING.md | ``test_the_doc_*`` |
| 5 real body | ``reobserve_release`` runs for real against a fake gh (only the composition's
  seams are replaced, never the function) | ``test_reobserve_release_*``, ``test_a_failed_*`` |
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.test_release_exact_flow import _Hit, _reuse
from tests.test_release_exact_queued_run import (
    CORR,
    ENTRY,
    GREEN,
    MINUTE,
    OTHER_CORR,
    QUEUED,
    REPOSITORY,
    RUN_ID,
    STARTED,
    Clock,
    FakeGh,
    GhBackend,
    _request,
    _router,
    _view,
)
from tests.test_release_exact_read import ReleaseTrust, _install, _routing, _rule
from tests.test_release_flow import GATE_CMD, _minted_host_identity, hive
from tests.test_release_push_step2 import TAG, _bumped, _guard_real_clock, _runs, _step
from tests.test_validation_routed_gate import LocalRuns, _cfg, _make_hive, gh, git_env, key, local

from beadhive import release, selective_validation, validation_ledger
from beadhive.modules.config.contracts import GhActionsRoutingBackend
from beadhive.modules.work.application import remote_backend_gh as ghb
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.remote_backend_gh import DispatchLookup
from beadhive.modules.work.application.remote_backend_routed import EntryPushConfig
from beadhive.modules.work.application.validation_router import Candidate
from beadhive.modules.work.contracts.remote_backend import RemoteBackendError, RemoteRunUnobserved
from beadhive.modules.work.domain.landing_boundary import release_label

_FIXTURES = (hive, _minted_host_identity, git_env)

ROOT = Path(__file__).resolve().parents[1]
EPOCH = datetime(2026, 12, 21, tzinfo=UTC)
#: The default lookup budget (40 reads x 3 s): the title grace a started run gets.
LOOKUP = DispatchLookup(attempts=40, delay=3.0)
GRACE = 120.0
UNNAMED = _view(
    "in_progress", ghb.DISPATCH_WORKFLOW_NAME, jobs=({"name": "plan", "status": "in_progress"},)
)
UNNAMED_DONE = _view("completed", ghb.DISPATCH_WORKFLOW_NAME, conclusion="success")
FOREIGN = _view(
    "in_progress",
    ghb.DISPATCH_RUN_NAME.format(corr=OTHER_CORR),
    jobs=({"name": "plan", "status": "in_progress"},),
)


@dataclass
class ClockedGhBackend(GhBackend):
    """The real routed backend (dispatch, poll, title proof and its grace through ``gh``) on the
    injected clock; push, download and prune are the in-memory fake's.  ``failing_fetches``
    planted fetch failures come first."""

    failing_fetches: int = 0

    def fetch(self, ref):
        if self.failing_fetches:
            self.failing_fetches -= 1
            raise RemoteBackendError("results download failed (planted)")
        return super().fetch(ref)

    def prune(self, *, legacy: bool = False) -> list[str]:
        assert self.fake is not None
        return self.fake.prune(legacy=legacy)

    def probe(self) -> str | None:
        return None


def _backend(tmp_path, gh: FakeGh, clock: Clock, fake=None, **kw) -> ClockedGhBackend:
    entry = GhActionsRoutingBackend(
        name=ENTRY, type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )
    fake = fake or FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    return ClockedGhBackend(
        config=EntryPushConfig(entry),
        repo=tmp_path,
        workdir=tmp_path / "dl",
        gh=gh,
        lookup=LOOKUP,
        sleep=clock.sleep,
        clock=lambda: EPOCH + timedelta(seconds=clock.now),
        fake=fake,
        **kw,
    )


LABEL = release_label("b" * 40)
CANDIDATE = Candidate(tree="a" * 40, commit="b" * 40, bead=LABEL, release="b" * 40)


# ---- finding 1: a started run under the default title gets a bounded grace -------------------


def test_a_run_started_under_the_default_title_is_waited_on_within_the_grace(tmp_path):
    """Queued 5 min, then 1 min started under the workflow's name, then its own title: ours."""
    clock = Clock()

    def views(now: float) -> dict:
        if now < 5 * MINUTE:
            return QUEUED
        if now < 6 * MINUTE:
            return UNNAMED
        return STARTED if now < 16 * MINUTE else GREEN

    gh = FakeGh(clock, views)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == []  # the grace kept it: no local fallback
    assert "run cancel" not in gh.verbs()
    assert not any("refused" in line or "post-execution" in line for line in lines)


def test_past_the_title_grace_a_run_under_the_default_title_is_refused_never_cancelled(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda now: QUEUED if now < 5 * MINUTE else UNNAMED)
    router, lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == ["unit"]  # never proven ours: the key's local run decides it
    # refused at the first poll past the grace, counted from the first sighting (15 s polls)
    assert 5 * MINUTE + GRACE <= clock.now < 5 * MINUTE + GRACE + 2 * 15.0
    assert "run cancel" not in gh.verbs()
    assert gate.left == []  # not left for a re-observe either
    (kept,) = router.ledger.entries()
    assert kept.ref.run_id is None and f"title grace {GRACE:.0f}s" in kept.reason


def test_a_foreign_run_is_still_refused_at_its_first_started_poll(tmp_path):
    clock = Clock()
    gh = FakeGh(clock, lambda now: QUEUED if now < 5 * MINUTE else FOREIGN)
    router, _lines = _router(tmp_path, _backend(tmp_path, gh, clock), clock)
    gate = router.start([key("unit")], CANDIDATE)
    runs = LocalRuns()

    assert gate.finish(runs) == {"unit": 0}

    assert runs.ran == ["unit"]
    assert clock.now < 5 * MINUTE + 15.0  # no grace for another correlation id
    assert "run cancel" not in gh.verbs()
    (kept,) = router.ledger.entries()
    assert f"bh-validate {OTHER_CORR}" in kept.reason and "title grace" not in kept.reason


def test_the_title_grace_is_on_the_injected_clock_and_the_lookup_budget(tmp_path):
    clock = Clock()
    answer = {"view": QUEUED}
    backend = _backend(tmp_path, FakeGh(clock, lambda _now: answer["view"]), clock)
    found = backend.dispatch(backend.fake.submit(_request()), corr=CORR, sign=False)
    assert backend.title_grace_s == GRACE  # dispatch_lookup_attempts x _delay_seconds

    answer["view"] = UNNAMED
    assert backend.poll(found).state == "running"  # first sighting: the grace starts
    clock.now += GRACE - 1
    assert backend.poll(found).state == "running"
    clock.now += 1
    with pytest.raises(RemoteRunUnobserved, match=r"120s after it started \(title grace 120s\)"):
        backend.poll(found)
    assert clock.slept == []  # the grace is a clock read, never a sleep


def test_a_completed_run_under_the_default_title_is_refused_at_once(tmp_path):
    clock = Clock()
    answer = {"view": QUEUED}
    backend = _backend(tmp_path, FakeGh(clock, lambda _now: answer["view"]), clock)
    found = backend.dispatch(backend.fake.submit(_request()), corr=CORR, sign=False)
    answer["view"] = UNNAMED_DONE
    with pytest.raises(RemoteRunUnobserved, match="refused"):
        backend.poll(found)


def test_the_unnamed_predicates():
    kw = {"run_id": RUN_ID, "branch": "main", "workflow_name": ghb.DISPATCH_WORKFLOW_NAME}
    assert ghb.is_running_unnamed_dispatch(UNNAMED, **kw)
    assert not ghb.is_running_unnamed_dispatch(QUEUED, **kw)
    assert not ghb.is_running_unnamed_dispatch(UNNAMED_DONE, **kw)
    assert not ghb.is_running_unnamed_dispatch(FOREIGN, **kw)
    assert not ghb.is_running_unnamed_dispatch(STARTED, **kw)
    assert ghb.is_unnamed_dispatch(UNNAMED_DONE, **kw) and ghb.is_queued_dispatch(QUEUED, **kw)


# ---- finding 2: prepare's wait derives from queue_timeout + timeout ---------------------------


def test_the_wait_bound_is_the_slowest_step_2_entrys_queue_timeout_plus_timeout(tmp_path):
    from beadhive.bootstrap import attested_validation

    entry = {"provider": "github", "org": "org", "repo": "repo"}
    rule = _rule(accept_at=["submit", "release-exact"], release_push=True)
    routing = {
        "enabled": True,
        "backends": [
            gh("gh-m", dispatch="main-with-input"),  # 60m + 60m
            gh("gh-n", dispatch="main-with-input", repository="other/other", queue_timeout="90m"),
            local(),
        ],
    }
    cfg = _cfg(routing, trust={"gh-m": rule, "gh-n": rule})
    assert attested_validation.release_push_wait_seconds(cfg, entry) == 90 * 60 + 60 * 60
    assert attested_validation.release_push_wait_seconds(_cfg(_routing()), entry) is None


def test_the_wait_falls_back_to_the_landed_hour_when_the_bound_is_unreadable(monkeypatch):
    from beadhive.bootstrap import attested_validation

    monkeypatch.setattr(attested_validation, "release_push_wait_seconds", lambda *_a: 7200)
    assert release._release_push_wait({}, {}) == 7200 + release.RELEASE_PUSH_WAIT_MARGIN
    monkeypatch.setattr(attested_validation, "release_push_wait_seconds", lambda *_a: None)
    assert release._release_push_wait({}, {}) == release.RELEASE_PUSH_WAIT_FALLBACK == 3600.0

    def boom(*_a):
        raise ValueError("unreadable (planted)")

    monkeypatch.setattr(attested_validation, "release_push_wait_seconds", boom)
    assert release._release_push_wait({}, {}) == 3600.0


class _GreenAt(dict):
    """B's accepted attestations as the read sees them: none until B's run ends on the clock."""

    def __init__(self, clock, at: float) -> None:
        super().__init__()
        self.clock, self.at = clock, at

    def get(self, key, default=None):
        return _Hit() if self.clock.now >= self.at else default


def _wait_scenario(hive, monkeypatch):
    """B's background run: queued 59 min, then green after 10 min of running (69 min)."""
    from beadhive.bootstrap import attested_validation

    bumped = _bumped(hive)
    _step(monkeypatch, step2=True)
    clock = Clock()
    ends = 69 * MINUTE
    _reuse(monkeypatch, _GreenAt(clock, ends))
    ran = _runs(monkeypatch)
    record = release._remote_run_path(hive["repo"], bumped, ".json")
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"sha": bumped, "pid": 1, "log": "b.log"}) + "\n")
    monkeypatch.setattr(release, "_still_running", lambda _marker: clock.now < ends)
    # step 2's entries at their defaults: queue_timeout 60m + timeout 60m
    monkeypatch.setattr(attested_validation, "release_push_wait_seconds", lambda *_a: 7200)
    _guard_real_clock(monkeypatch, monotonic=True)
    return bumped, clock, ran


def test_the_derived_wait_ingests_a_60_min_queued_green_run_in_the_same_release(
    hive, monkeypatch, capsys
):
    bumped, clock, ran = _wait_scenario(hive, monkeypatch)

    rc = release.release_push_prepare(
        TAG, "mr", GATE_CMD, poll=15, monotonic=clock, sleep=clock.sleep
    )

    assert rc == 0
    assert ran == []  # every key stood on B's run: no local fallback
    assert 69 * MINUTE <= clock.now < 69 * MINUTE + 15
    assert f"release push armed for B {bumped[:12]}" in capsys.readouterr().out


def test_the_landed_fixed_hour_would_have_run_the_keys_locally(hive, monkeypatch):
    """The contrast: the old 3600 s bound stops waiting before B's run ends."""
    _bumped_sha, clock, ran = _wait_scenario(hive, monkeypatch)

    release.release_push_prepare(
        TAG, "mr", GATE_CMD, timeout=3600, poll=15, monotonic=clock, sleep=clock.sleep
    )

    assert clock.now < 61 * MINUTE and ran  # moved on at the hour: local fallback


# ---- findings 3 and 5: reobserve_release's real body, against a fake gh ----------------------


class _Trust(ReleaseTrust):
    """``ReleaseTrust`` with the policy's routed-entry map, which the reclaim pass reads when
    a later router build finds the kept run released in the ledger."""

    routed: dict = {}


@pytest.fixture
def routed_hive(tmp_path, monkeypatch, git_env):
    from beadhive import host

    host.mint_if_needed()
    return _make_hive(tmp_path / "ws", monkeypatch)


def _left_record(tmp_path, entry, repo, fake) -> tuple[str, dict]:
    """R's gate run left queued past queue_timeout by an earlier release run, as recorded."""
    head = _head(repo)
    clock = Clock()
    gh = FakeGh(clock, lambda _now: QUEUED)
    router, _lines = _router(tmp_path / "first", _backend(tmp_path, gh, clock, fake), clock)
    tree = validation_ledger.tree_of(entry, head)
    gate = router.start(
        [key("unit")], Candidate(tree=tree, commit=head, bead=release_label(head), release=head)
    )
    gate.finish(LocalRuns())
    (left,) = gate.left
    return head, json.loads(json.dumps(left.to_json()))


def _head(repo: Path) -> str:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD^{commit}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _seam(monkeypatch, backend, clock: Clock) -> None:
    """The composition's seams only: the backend factory, the router's clock and pause, and no
    host broker.  ``reobserve_release`` itself is never replaced."""
    from beadhive.bootstrap import validation_routing as routing

    monkeypatch.setattr(routing, "backend_for", lambda _entry, **_kw: backend)
    monkeypatch.setattr(routing, "monotonic_clock", clock)
    monkeypatch.setattr(routing, "pause", clock.sleep)
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)


def test_reobserve_release_ingests_a_completed_left_run_by_its_id(
    tmp_path, routed_hive, monkeypatch, capsys
):
    entry, repo = routed_hive
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    head, record = _left_record(tmp_path, entry, repo, fake)
    clock = Clock()
    gh = FakeGh(clock, lambda _now: GREEN)
    _seam(monkeypatch, _backend(tmp_path, gh, clock, fake), clock)
    trust = _Trust(ENTRY)
    _install(monkeypatch, trust)

    found = selective_validation.reobserve_release(
        entry, _cfg(_routing()), commit=head, runs=[record]
    )

    assert found.refused == "" and found.accepted == frozenset({"unit"})
    assert found.left == ()  # ingested: nothing left to re-observe
    assert "workflow run" not in gh.verbs()  # nothing dispatched
    assert "run view" in gh.verbs() and "run cancel" not in gh.verbs()
    assert [row[1:3] for row in trust.attested] == [("unit", "release-exact")]
    assert clock.slept == []  # one poll, never a wait
    assert f"re-observing run {RUN_ID} on {ENTRY}" in capsys.readouterr().out


def test_a_failed_fetch_during_re_observe_keeps_the_left_run_for_the_next(
    tmp_path, routed_hive, monkeypatch
):
    entry, repo = routed_hive
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    head, record = _left_record(tmp_path, entry, repo, fake)
    clock = Clock()
    gh = FakeGh(clock, lambda _now: GREEN)
    backend = _backend(tmp_path, gh, clock, fake, failing_fetches=1)
    _seam(monkeypatch, backend, clock)
    trust = _Trust(ENTRY)
    _install(monkeypatch, trust)
    cfg = _cfg(_routing())

    first = selective_validation.reobserve_release(entry, cfg, commit=head, runs=[record])

    assert first.accepted == frozenset() and [run["run_id"] for run in first.left] == [RUN_ID]
    assert "results cannot be fetched" in first.left[0]["reason"]
    assert first.left[0]["entry"]["cancel"] == "abandoned"  # reclaim never cancels it
    assert "run cancel" not in gh.verbs() and trust.attested == []

    # The next re-observe, from the kept record (as the release keeps it on disk): ingested.
    kept = json.loads(json.dumps(first.left[0]))
    second = selective_validation.reobserve_release(entry, cfg, commit=head, runs=[kept])

    assert second.accepted == frozenset({"unit"}) and second.left == ()
    assert [row[1:3] for row in trust.attested] == [("unit", "release-exact")]


def test_a_failed_poll_during_re_observe_keeps_the_left_run(tmp_path, routed_hive, monkeypatch):
    entry, repo = routed_hive
    fake = FakeRemoteBackend(workdir=tmp_path / "fake", repository=REPOSITORY, name=ENTRY)
    head, record = _left_record(tmp_path, entry, repo, fake)
    clock = Clock()

    def broken(args):
        if list(args[:2]) == ["run", "view"]:
            return ghb.GhResult(1, "", "HTTP 502 (planted)")
        return FakeGh(clock, lambda _now: GREEN)(args)

    _seam(monkeypatch, _backend(tmp_path, broken, clock, fake), clock)
    _install(monkeypatch, _Trust(ENTRY))

    found = selective_validation.reobserve_release(
        entry, _cfg(_routing()), commit=head, runs=[record]
    )

    assert found.accepted == frozenset() and [run["run_id"] for run in found.left] == [RUN_ID]
    assert "polling failed" in found.left[0]["reason"]


# ---- finding 4: the worst case is documented per boundary -----------------------------------


@pytest.mark.reads_repo(paths=["docs/VALIDATION-ROUTING.md"])
def test_the_doc_names_the_worst_case_wait_per_boundary():
    text = (ROOT / "docs" / "VALIDATION-ROUTING.md").read_text()
    section = text.split("**Worst-case wait per boundary (bh-8bqi9a).**", 1)[1].split("\n10. ", 1)[
        0
    ]
    for boundary in ("`submit`", "`merge`", "`finish-exact`", "`release-exact`", "step 2"):
        assert boundary in section
    assert "`queue_timeout` + `timeout`" in section and "2 h" in section
