"""The routing executor in ``selective_validation`` (bh-71xzhx; routing ADR item 5, D4, D6, D7).

Every row of the bead's acceptance table is a test here, against the in-memory
``FakeRemoteBackend``, a real route ledger in a temporary directory, an injected clock and
sleeper, and (for the gate-level rows) a real throwaway git hive.  No network, no real GitHub
run, no wall-clock wait; planted dummy values only.

| Check | Expected | Tests |
|---|---|---|
| Routing disabled | receipt-identity: a run records exactly what an unrouted run does today |
  ``test_routing_disabled_is_receipt_identical`` (twin hives),
  ``test_an_enabled_all_local_gate_records_what_an_unrouted_one_does`` |
| D4 invariant | an accepted remote key leaves no local ``runs/``, ``verdicts/`` or ``carried/``
  record | ``test_an_accepted_remote_key_leaves_no_local_record`` |
| Exit 75 before / after execution | the two D7 paths, each tested | ``test_pre_execution_*``,
  ``test_post_execution_*`` |
| All remotes excluded | every key re-routes to ``local`` |
  ``test_every_remote_excluded_routes_every_key_local``,
  ``test_post_execution_failures_of_every_key_all_run_locally`` |
| End to end against the fake backend | submit with a ``shadow`` entry records shadow results
  and still runs locally | ``test_submit_with_a_shadow_entry_records_shadow_results`` |

Review carry-overs: (a) ``test_a_phase2_wrapper_*``; (b), superseded by bh-gbbdbz:
``test_a_gate_run_and_a_shadow_of_one_bead_*``.
Review round 1: S1 (a gate start that fails part-way leaks no remote run)
``test_a_*_raising_*``; nits N1/N2/N4/N6 in the tests after them.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from beadhive.modules.config.contracts import ValidationRoutingConfig
from beadhive.modules.work.application import remote_push
from beadhive.modules.work.application.remote_backend_fake import FakeRemoteBackend
from beadhive.modules.work.application.remote_backend_gh import GhResult
from beadhive.modules.work.application.remote_backend_routed import (
    EntryPushConfig,
    RoutedGhActionsBackend,
    routed_gh_backend,
)
from beadhive.modules.work.application.route_ledger import RouteLedger
from beadhive.modules.work.application.validation_router import (
    UNKNOWN,
    Candidate,
    GateKey,
    Pacing,
    RouterIO,
    ValidationRouter,
    _no_signed_material,
)
from beadhive.modules.work.application.validation_routing import NoRoute, Route
from beadhive.modules.work.contracts.remote_backend import (
    RemoteBackendError,
    RemoteRunUnobserved,
    RunRef,
)
from beadhive.modules.work.contracts.trust_seam import Accepted, Advisory
from beadhive.modules.work.domain.remote_attestation import command_hash
from beadhive.modules.work.domain.remote_validation import (
    KeyRequest,
    RemoteRequest,
    validate_ref_name,
)

TREE = "a" * 40
COMMIT = "b" * 40
BEAD = "bh-x"
MARKER = "scripts/pytest_with_report.py"
REPOSITORY = "example/example"
CANDIDATE = Candidate(tree=TREE, commit=COMMIT, bead=BEAD)


def cmd(name: str) -> str:
    return f"just attest-{name}"


def key(name: str, required: bool = True) -> GateKey:
    return GateKey(name, command_hash(cmd(name)), required=required)


def table(*entries: dict, **top) -> ValidationRoutingConfig:
    return ValidationRoutingConfig.model_validate(
        {"enabled": True, "backends": list(entries), **top}
    )


def local(name: str = "loc", **kw) -> dict:
    return {"name": name, "type": "local", **kw}


def gh(name: str, **kw) -> dict:
    return {"name": name, "type": "gh-actions", "repository": REPOSITORY, **kw}


class Trust:
    """Counts every local entry and the remote entries named in ``remote``; ``attest`` answers
    ``Accepted`` (``decision="accept"``) or ``Advisory`` and records every call."""

    trust: dict = {}
    problems: tuple = ()

    def __init__(self, *remote: str, decision: str = "accept") -> None:
        self.remote = set(remote)
        self.decision = decision
        self.attested: list[tuple] = []

    def counts(self, entry, key, boundary) -> bool:
        return entry.type == "local" or entry.name in self.remote

    def attest(self, entry, key, boundary, tree, cmd_hash, result):
        self.attested.append((entry.name, key, boundary, tree, cmd_hash, result.corr))
        if self.decision == "accept":
            return Accepted(entry, key, boundary, tree, cmd_hash)
        return Advisory("trust mode is shadow")


@dataclass
class DispatchFake(FakeRemoteBackend):
    """A fake ``main-with-input`` backend: ``dispatch`` finds the run at once."""

    dispatched: list = field(default_factory=list)
    purposes: list = field(default_factory=list)
    seeds: list = field(default_factory=list)
    refuse_dispatch: bool = False

    def dispatch(self, ref: RunRef, *, corr: str, sign: bool, purpose: str = "gate", **seed):
        self.dispatched.append((ref.bead, corr, sign))
        self.purposes.append((purpose, ref.ref))
        self.seeds.append(seed)
        if self.refuse_dispatch:
            raise RemoteBackendError("dispatch refused (planted)")
        self.advance(ref)
        return self.poll(ref).run


@dataclass
class UnobservedFake(DispatchFake):
    """GitHub accepted the dispatch, but its run is never found: unobserved, not proof that
    nothing ran."""

    def dispatch(self, ref: RunRef, *, corr: str, sign: bool, purpose: str = "gate") -> RunRef:
        self.dispatched.append((ref.bead, corr, sign))
        raise RemoteRunUnobserved("no validate-dispatch run named for the corr (planted)")


@dataclass
class BrokenFake(FakeRemoteBackend):
    """A backend whose push always fails: a pre-execution exit 75."""

    submits: int = 0

    def submit(self, request: RemoteRequest) -> RunRef:
        self.submits += 1
        raise RemoteBackendError("push refused (planted)")

    def submit_shadow(self, request: RemoteRequest) -> RunRef:
        return self.submit(request)


class Clock:
    """Monotonic seconds that only ``sleep`` moves; each sleep advances the fakes when ``auto``."""

    def __init__(self, fakes, *, auto: bool = True) -> None:
        self.now = 0.0
        self.fakes = fakes
        self.auto = auto

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.auto:
            for fake in self.fakes:
                for run in list(fake._runs.values()):
                    fake.advance(run.ref)


def router(tmp_path, tbl, trust, *fakes, auto=True, boundary="submit", seed=None):
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    clock = Clock(fakes, auto=auto)
    lines: list[str] = []
    io = RouterIO(
        **({"seed": seed} if seed is not None else {}),
        backends={fake.name: fake for fake in fakes},
        clock=clock,
        sleep=clock.sleep,
        echo=lines.append,
        warn=lines.append,
        pacing=Pacing(first_delay=1, factor=1, max_delay=1, find_within=5),
        new_corr=lambda: "0f8fad5b-d9cb-469f-a165-70867728950e",
    )
    return ValidationRouter(tbl, trust, ledger, io, boundary=boundary), clock, lines


def fake(tmp_path, name, cls=FakeRemoteBackend, **kw):
    return cls(workdir=tmp_path / name, repository=REPOSITORY, name=name, **kw)


class LocalRuns:
    """The caller's local runner: records each key it runs and answers scripted exit codes."""

    def __init__(self, **answers: list[int]) -> None:
        self.answers = {name: list(codes) for name, codes in answers.items()}
        self.ran: list[str] = []

    def __call__(self, name: str) -> int:
        self.ran.append(name)
        codes = self.answers.get(name)
        return codes.pop(0) if codes else 0


# ---- the D7 split: exit 75 before execution ---------------------------------------------------


def test_pre_execution_75_retries_on_the_next_eligible_entry(tmp_path):
    broken = fake(tmp_path, "gh-a", BrokenFake)
    good = fake(tmp_path, "gh-b")
    r, _clock, lines = router(
        tmp_path, table(gh("gh-a"), gh("gh-b"), local()), Trust("gh-a", "gh-b"), broken, good
    )
    gate = r.start([key("unit")], CANDIDATE)
    assert broken.submits == 1 and gate.local == [] and len(gate.remote) == 1
    assert gate.remote[0].backend.name == "gh-b"
    assert any("pre-execution exit 75 on gh-a" in line for line in lines)
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0}
    assert runs.ran == []  # accepted on gh-b: nothing ran locally
    assert r.ledger.breaker_reason("gh-a") is None  # one 75 does not trip the breaker


@pytest.mark.parametrize("retry_unknown", [0, 1])
def test_pre_execution_75_with_the_budget_spent_routes_every_remote_away(tmp_path, retry_unknown):
    first, second = fake(tmp_path, "gh-a", BrokenFake), fake(tmp_path, "gh-b", BrokenFake)
    tbl = table(gh("gh-a"), gh("gh-b"), local(), retry_unknown=retry_unknown)
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a", "gh-b"), first, second)
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and gate.remote == []
    assert (first.submits, second.submits) == (1, retry_unknown)


def test_pre_execution_75_of_a_failed_dispatch_deletes_nothing_it_did_not_push(tmp_path):
    """A main-with-input dispatch that fails after the push is still pre-execution: no run was
    requested, the ledger entry is closed and the key is routed again."""
    refused = fake(tmp_path, "gh-m", DispatchFake, refuse_dispatch=True)
    tbl = table(gh("gh-m", dispatch="main-with-input"), local(), retry_unknown=0)
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-m"), refused)
    gate = r.start([key("unit")], CANDIDATE)
    assert refused.dispatched and gate.local == ["unit"]
    assert r.ledger.entries() == []


# ---- the D7 split: exit 75 after execution ----------------------------------------------------


def test_post_execution_75_of_an_accepted_but_unobserved_dispatch_never_moves_remote(tmp_path):
    """The dispatch was accepted, so the run may exist: never retried on the next remote (that
    is the pre-execution path), routed with every remote excluded, the request kept."""
    lost = fake(tmp_path, "gh-m", UnobservedFake)
    spare = fake(tmp_path, "gh-spare", DispatchFake)
    tbl = table(
        gh("gh-m", dispatch="main-with-input"),
        gh("gh-spare", dispatch="main-with-input"),
        local(),
        retry_unknown=1,
    )
    r, _clock, lines = router(tmp_path, tbl, Trust("gh-m", "gh-spare"), lost, spare)
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and gate.remote == []
    assert spare.dispatched == [] and spare._runs == {}
    assert gate.attempts["unit"] == 0  # not a retry: the local run is authoritative
    (kept,) = r.ledger.entries()
    assert kept.state == "released" and "unobserved" in kept.reason
    assert any("post-execution exit 75 on gh-m" in line for line in lines)


@dataclass
class MismatchedViewFake(DispatchFake):
    """GitHub took the dispatch and printed its run URL, but every read of the run still shows
    the workflow's default title and no attempt: the real gh client's bounded re-read refuses.
    ``dispatch`` is :class:`RoutedGhActionsBackend`'s own, against a scripted fake gh."""

    views: list = field(default_factory=list)
    sleeps: list = field(default_factory=list)

    def dispatch(self, ref: RunRef, *, corr: str, sign: bool, purpose: str = "gate") -> RunRef:
        from beadhive.modules.config.contracts import GhActionsRoutingBackend
        from beadhive.modules.work.application.remote_backend_gh import DispatchLookup

        self.dispatched.append((ref.bead, corr, sign))
        run_id = 49051879321  # a real-length run id, so the bounded reason is measured honestly
        stuck = {
            "databaseId": run_id,
            "workflowName": "validate-dispatch",
            "status": "queued",
            "conclusion": "",
            "attempt": None,
            "headSha": "f" * 40,
            "headBranch": "main",
            "event": "workflow_dispatch",
            "displayTitle": "validate-dispatch",
        }

        def gh_runner(args):
            if args[:2] == ["workflow", "run"]:
                return GhResult(0, f"https://github.com/{REPOSITORY}/actions/runs/{run_id}\n")
            assert args[:2] == ["run", "view"], args
            self.views.append(list(args))
            return GhResult(0, json.dumps(stuck))

        entry = GhActionsRoutingBackend(
            name=self.name, type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
        )
        routed = RoutedGhActionsBackend(
            config=EntryPushConfig(entry),
            repo=self.workdir,
            workdir=self.workdir / "dl",
            gh=gh_runner,
            lookup=DispatchLookup(attempts=3, delay=2.0),
            sleep=self.sleeps.append,
        )
        return routed.dispatch(ref, corr=corr, sign=sign, purpose=purpose)


def test_a_dispatched_run_that_never_reads_as_ours_persists_the_observed_fields(tmp_path):
    """bh-mgia49: the bounded re-read refuses, and the ledger's released reason names what gh
    answered (title, workflow, event, branch, attempt, short head sha), inside its bound."""
    stuck = fake(tmp_path, "gh-m", MismatchedViewFake)
    tbl = table(gh("gh-m", dispatch="main-with-input"), local(), retry_unknown=0)
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-m"), stuck)
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and gate.remote == []
    assert len(stuck.views) == 3 and stuck.sleeps == [2.0, 2.0]
    (kept,) = r.ledger.entries()
    assert kept.state == "released" and "unobserved" in kept.reason
    assert "run 49051879321 refused after 3 reads" in kept.reason
    for observed in (
        "displayTitle='validate-dispatch'",
        "workflowName='validate-dispatch'",
        "event='workflow_dispatch'",
        "headBranch='main'",
        "attempt=None",
        f"headSha='{'f' * 12}'",
    ):
        assert observed in kept.reason


def _one_remote(tmp_path, remote, *, trust=None, auto=True, **top):
    spare = fake(tmp_path, "gh-spare")
    tbl = table(gh(remote.name), gh("gh-spare"), local(), **top)
    r, clock, lines = router(
        tmp_path, tbl, trust or Trust(remote.name, "gh-spare"), remote, spare, auto=auto
    )
    gate = r.start([key("unit")], CANDIDATE)
    assert [x.backend.name for x in gate.remote] == [remote.name]
    return r, gate, spare, clock, lines


def test_post_execution_75_run_not_found_runs_locally_and_keeps_the_ref(tmp_path):
    lost = fake(tmp_path, "gh-a")
    r, gate, spare, clock, lines = _one_remote(tmp_path, lost, auto=False)
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0}
    assert runs.ran == ["unit"] and clock.now >= 5
    assert spare._runs == {}  # never moved to another remote
    (kept,) = r.ledger.entries()
    assert kept.state == "released" and "not found" in kept.reason
    assert any("post-execution exit 75 on gh-a" in line for line in lines)


@pytest.mark.parametrize(("can_cancel", "cancel"), [(True, "cancelled"), (False, "abandoned")])
def test_post_execution_75_timeout_cancels_or_abandons_then_runs_locally(
    tmp_path, can_cancel, cancel
):
    slow = fake(tmp_path, "gh-a", can_cancel=can_cancel)
    spare = fake(tmp_path, "gh-spare")
    tbl = table(gh("gh-a", timeout=3), gh("gh-spare"), local())
    r, clock, _lines = router(tmp_path, tbl, Trust("gh-a", "gh-spare"), slow, spare, auto=False)
    gate = r.start([key("unit")], CANDIDATE)
    ref = gate.remote[0].entry.ref
    slow.advance(ref)
    slow.advance(ref)  # found and running, never completing
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0} and runs.ran == ["unit"]
    assert slow.cancels == (1 if can_cancel else 0) and spare._runs == {}
    (kept,) = r.ledger.entries()
    assert (kept.state, kept.cancel) == ("released", cancel) and "timeout" in kept.reason


@pytest.mark.parametrize(
    ("remote", "why"),
    [
        ({"failing": frozenset({"unit-1-of-1"})}, "remote red"),
        ({"missing": frozenset({"unit-1-of-1"})}, "post-execution exit 75"),
        ({"conclusion": "cancelled", "missing": frozenset({"unit-1-of-1"})}, "post-execution"),
    ],
    ids=["red", "missing-shard", "cancelled"],
)
def test_post_execution_red_or_unknown_runs_locally_never_on_another_remote(tmp_path, remote, why):
    result = fake(tmp_path, "gh-a", **remote)
    r, gate, spare, _clock, lines = _one_remote(tmp_path, result)
    runs = LocalRuns(unit=[1])
    assert gate.finish(runs) == {"unit": 1}  # the LOCAL result is the key's result
    assert runs.ran == ["unit"] and spare._runs == {}
    assert gate.attempts["unit"] == 0  # the authoritative local run consumes no retry
    assert any(why in line for line in lines)
    assert r.ledger.entries() == []  # a completed run is closed


def test_post_execution_advisory_trust_answer_runs_locally(tmp_path):
    green = fake(tmp_path, "gh-a")
    trust = Trust("gh-a", "gh-spare", decision="advisory")
    _r, gate, spare, _clock, lines = _one_remote(tmp_path, green, trust=trust)
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0} and runs.ran == ["unit"]
    assert trust.attested and spare._runs == {}
    assert any("is advisory (trust mode is shadow)" in line for line in lines)


def test_unhealthy_after_consecutive_unknowns_opens_the_breaker(tmp_path):
    tbl = table(gh("gh-a"), local(), unhealthy_after=2, retry_unknown=0)
    for _ in range(2):
        broken = fake(tmp_path, "gh-a", BrokenFake)
        r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a"), broken)
        r.start([key("unit")], CANDIDATE)
    assert "circuit open" in (r.ledger.breaker_reason("gh-a") or "")
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"]


# ---- all remotes excluded ---------------------------------------------------------------------


def test_every_remote_excluded_routes_every_key_local(tmp_path):
    tbl = table(gh("gh-a"), gh("gh-b"), local("loc-a"), local("loc-b"))
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a", "gh-b"))
    gate = r.start([], CANDIDATE)
    gate.keys = {name: key(name) for name in ("unit", "docs", "stateful")}
    gate.excluded = {name: set() for name in gate.keys}
    for name in gate.keys:
        decision = gate._route(name, every_remote=True)
        assert isinstance(decision, Route) and decision.backend.name == "loc-a"


def test_post_execution_failures_of_every_key_all_run_locally(tmp_path):
    red = fake(tmp_path, "gh-a", failing=frozenset({"unit-1-of-1", "docs-1-of-1"}))
    tbl = table(gh("gh-a"), gh("gh-b"), local())
    other = fake(tmp_path, "gh-b")
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a", "gh-b"), red, other)
    gate = r.start([key("unit"), key("docs")], CANDIDATE)
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0, "docs": 0}
    assert sorted(runs.ran) == ["docs", "unit"] and other._runs == {}


def test_a_key_no_entry_can_take_now_is_75_and_loud(tmp_path):
    tbl = table(local(max_queued=0))
    r, _clock, lines = router(tmp_path, tbl, Trust())
    r.io.local_queued = {"loc": 0}
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.results == {"unit": UNKNOWN} and gate.local == []
    assert any(
        "no routing entry can take it now" in line and "at capacity" in line for line in lines
    )


def test_a_capacity_skip_is_persisted_in_the_route_ledger_for_the_doctor(tmp_path):
    """bh-g4rj8t: the skip reason reached only the gate's stderr; it is now kept per entry."""
    from beadhive.modules.work.application.route_ledger import read_capacity_skips

    tbl = table(gh("gh-a", max_parallel=1), local())
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a"), fake(tmp_path, "gh-a"))
    gate = r.start([key("unit"), key("docs")], CANDIDATE)
    assert gate.local == ["docs"]  # unit took gh-a's one job
    gate.finish(LocalRuns())
    skips = read_capacity_skips(r.ledger.root)
    assert skips == {
        "gh-a": {"reason": "gh-a: at capacity 1/1 (the key needs 1)", "key": "docs", "at": 1000.0}
    }


# ---- a local 75 retries on the same entry -----------------------------------------------------


@pytest.mark.parametrize(
    ("retry_unknown", "answers", "rc", "reruns"),
    [(1, [0], 0, 1), (1, [UNKNOWN], UNKNOWN, 1), (0, [0], UNKNOWN, 0), (2, [UNKNOWN, 0], 0, 2)],
)
def test_a_local_75_retries_on_the_same_entry_within_retry_unknown(
    tmp_path, retry_unknown, answers, rc, reruns
):
    r, _clock, _lines = router(tmp_path, table(local(), retry_unknown=retry_unknown), Trust())
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and gate.excluded["unit"] == set()
    runs = LocalRuns(unit=answers)
    assert gate.retry_local("unit", UNKNOWN, lambda: runs("unit")) == rc
    assert len(runs.ran) == reruns


# ---- shadows -----------------------------------------------------------------------------------


def test_a_gate_key_gets_one_advisory_shadow_and_still_runs_locally(tmp_path):
    first, second = fake(tmp_path, "gh-a"), fake(tmp_path, "gh-b")
    tbl = table(gh("gh-a"), gh("gh-b"), local())
    r, _clock, lines = router(tmp_path, tbl, Trust(), first, second)
    gate = r.start([key("unit"), key("docs")], CANDIDATE)
    assert sorted(gate.local) == ["docs", "unit"] and gate.remote == []
    assert len(first._runs) == 1 and second._runs == {}  # one shadow, on the first remote
    (request,) = [run.request for run in first._runs.values()]
    assert sorted(k.key for k in request.keys) == ["docs", "unit"]
    (shadow,) = r.ledger.entries()
    assert (shadow.purpose, shadow.state, shadow.boundary) == ("shadow", "open", "submit")
    gate.close()
    (released,) = r.ledger.entries()
    assert released.state == "released"  # a later reclaim pass ingests it once terminal
    assert any("advisory shadow of" in line for line in lines)


def test_no_shadow_when_advisory_shadow_is_off(tmp_path):
    remote = fake(tmp_path, "gh-a")
    r, _clock, _lines = router(
        tmp_path, table(gh("gh-a"), local(), advisory_shadow=False), Trust(), remote
    )
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and remote._runs == {} and r.ledger.entries() == []


def test_a_gate_run_and_a_shadow_of_one_bead_on_one_main_with_input_entry_stay_apart(tmp_path):
    """bh-gbbdbz (it replaces review carry-over (b)'s hold-back): one key is a gate job on the
    phase-2 entry, the other key's shadow goes to the same entry.  Both are sent, each on its
    own validate ref and with its own dispatch purpose (the concurrency group's key), so
    neither cancels nor overwrites the other."""
    phase2 = fake(tmp_path, "gh-m", DispatchFake)
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())

    class GateOnlyForUnit(Trust):
        def counts(self, entry, key, boundary):
            return entry.type == "local" or key == "unit"

    r, _clock, _lines = router(tmp_path, tbl, GateOnlyForUnit(), phase2)
    gate = r.start([key("unit"), key("docs")], CANDIDATE)
    assert [x.backend.name for x in gate.remote] == ["gh-m"] and gate.local == ["docs"]
    by_purpose = {e.purpose: e.ref.ref for e in r.ledger.entries()}
    assert by_purpose == {
        "gate": validate_ref_name(BEAD, COMMIT),
        "shadow": validate_ref_name(BEAD, COMMIT, prefix="refs/heads/bh/validate/shadow/"),
    }
    assert sorted(phase2.purposes) == sorted(by_purpose.items())  # one dispatch each
    assert {run.ref.ref for run in phase2._runs.values()} == set(by_purpose.values())
    shadow_keys = [
        sorted(k.key for k in run.request.keys)
        for run in phase2._runs.values()
        if run.ref.ref == by_purpose["shadow"]
    ]
    assert shadow_keys == [["docs"]]


def test_a_shadow_on_a_backend_that_cannot_keep_it_apart_is_not_sent(tmp_path):
    @dataclass
    class GateRefsOnly(FakeRemoteBackend):
        submit_shadow = None  # type: ignore[assignment]

    remote = fake(tmp_path, "gh-a", GateRefsOnly)
    r, _clock, lines = router(tmp_path, table(gh("gh-a"), local()), Trust(), remote)
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and remote._runs == {} and r.ledger.entries() == []
    assert any("advisory shadow on gh-a not sent" in line for line in lines)


def test_a_shadow_of_the_same_tree_already_in_flight_is_not_sent_twice(tmp_path):
    remote = fake(tmp_path, "gh-a")
    tbl = table(gh("gh-a"), local())
    r, _clock, lines = router(tmp_path, tbl, Trust(), remote)
    r.start([key("unit")], CANDIDATE).close()
    r.start([key("unit")], CANDIDATE).close()
    assert len(r.ledger.entries()) == 1
    assert any("already in flight" in line for line in lines)


def test_fail_fast_cancels_the_open_remote_gate_runs(tmp_path):
    slow = fake(tmp_path, "gh-a")
    r, _clock, lines = router(tmp_path, table(gh("gh-a"), local()), Trust("gh-a"), slow, auto=False)
    gate = r.start([key("unit")], CANDIDATE)
    ref = gate.remote[0].entry.ref
    slow.advance(ref)
    slow.advance(ref)
    assert gate.finish(LocalRuns(), stopped=lambda: True) == {"unit": None}
    assert slow.cancels == 1
    (kept,) = r.ledger.entries()
    assert (kept.state, kept.cancel) == ("released", "cancelled")


def test_a_main_with_input_gate_request_is_dispatched_with_its_corr(tmp_path):
    phase2 = fake(tmp_path, "gh-m", DispatchFake)
    trust = Trust("gh-m")
    r, _clock, _lines = router(
        tmp_path, table(gh("gh-m", dispatch="main-with-input"), local()), trust, phase2
    )
    gate = r.start([key("unit")], CANDIDATE)
    (entry,) = r.ledger.entries()
    assert entry.corr == "0f8fad5b-d9cb-469f-a165-70867728950e" and entry.ref.run_id is not None
    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert trust.attested[0][-1] == entry.corr  # RemoteResult.corr is the dispatch's


@pytest.mark.parametrize("pins", [None, "planted-seed-pins"])
def test_a_dispatch_carries_the_entrys_seed_pins_only_when_it_has_them(tmp_path, pins):
    """bh-envkyx: the router hands the backend the entry's seed pins (``RouterIO.seed``) and
    passes no ``seed`` at all when the entry pins none, so a backend that predates the
    argument still dispatches exactly as before."""
    phase2 = fake(tmp_path, "gh-m", DispatchFake)
    asked: list[str] = []

    def seed(name):
        asked.append(name)
        return pins

    r, _clock, _lines = router(
        tmp_path,
        table(gh("gh-m", dispatch="main-with-input"), local()),
        Trust("gh-m"),
        phase2,
        seed=seed,
    )
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.finish(LocalRuns()) == {"unit": 0}
    assert asked == ["gh-m"]
    assert phase2.seeds == ([{}] if pins is None else [{"seed": pins}])


@pytest.mark.parametrize(
    ("pins", "problems", "expected"),
    [
        ({"seed_identity": "S", "trusted_root_sha256": "R"}, (), ("S", "R")),
        ({"seed_identity": "", "trusted_root_sha256": "R"}, (), None),  # LC.5: no seed
        ({"seed_identity": "S", "trusted_root_sha256": ""}, (), None),  # no root, no verify
        ({"seed_identity": "S", "trusted_root_sha256": "R"}, ("a trust problem",), None),
    ],
)
def test_the_entrys_seed_pins_are_sent_only_when_it_pins_both(pins, problems, expected):
    from types import SimpleNamespace

    from beadhive.bootstrap.validation_routing import _seed

    rule = SimpleNamespace(pins=SimpleNamespace(**pins))
    seed = _seed(SimpleNamespace(trust={"gh-m": rule}, problems=problems))
    found = seed("gh-m")
    assert (None if found is None else (found.identity, found.trusted_root_sha256)) == expected
    assert seed("another-entry") is None


# ---- a gate start that fails part-way leaks no remote run (review S1) -------------------------


@dataclass
class RaisingFake(FakeRemoteBackend):
    """A backend whose push raises something no handler expects (a bug, or ``^C``)."""

    error: type[BaseException] = RuntimeError

    def submit(self, request: RemoteRequest) -> RunRef:
        raise self.error("planted")

    def submit_shadow(self, request: RemoteRequest) -> RunRef:
        return self.submit(request)


@dataclass
class RaisingDispatchFake(DispatchFake):
    """A ``main-with-input`` backend whose push succeeds and whose dispatch then raises."""

    error: type[BaseException] = RuntimeError

    def dispatch(self, ref: RunRef, *, corr: str, sign: bool, purpose: str = "gate") -> RunRef:
        self.dispatched.append((ref.bead, corr, sign))
        raise self.error("planted")


class UnitOnGhAOnly(Trust):
    """``unit`` counts only on gh-a and ``docs`` only on gh-b: one gate request per entry."""

    def counts(self, entry, key, boundary):
        return entry.type == "local" or (entry.name, key) in {("gh-a", "unit"), ("gh-b", "docs")}


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_a_later_entry_raising_cancels_and_releases_the_runs_already_dispatched(tmp_path, error):
    first = fake(tmp_path, "gh-a")
    second = fake(tmp_path, "gh-b", RaisingFake, error=error)
    tbl = table(gh("gh-a"), gh("gh-b"), local())
    r, _clock, _lines = router(tmp_path, tbl, UnitOnGhAOnly(), first, second)
    with pytest.raises(error, match="planted"):
        r.start([key("unit"), key("docs")], CANDIDATE)
    assert first.cancels == 1
    (kept,) = r.ledger.entries()
    assert (kept.name, kept.purpose) == ("gh-a", "gate")
    assert (kept.state, kept.cancel) == ("released", "cancelled")


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_a_shadow_send_raising_cancels_the_gate_runs_already_dispatched(tmp_path, error):
    gate_entry = fake(tmp_path, "gh-a")
    shadow_entry = fake(tmp_path, "gh-b", RaisingFake, error=error)
    tbl = table(gh("gh-b"), gh("gh-a"), local())  # trust stops gh-b first: the shadow's entry
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-a"), gate_entry, shadow_entry)
    with pytest.raises(error, match="planted"):
        r.start([key("unit")], CANDIDATE)  # gate on gh-a, then its shadow to gh-b raises
    assert gate_entry.cancels == 1
    (kept,) = r.ledger.entries()
    assert (kept.name, kept.purpose) == ("gh-a", "gate")
    assert (kept.state, kept.cancel) == ("released", "cancelled")


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_a_request_in_the_ledger_is_cancelled_and_released_when_its_dispatch_raises(
    tmp_path, error
):
    phase2 = fake(tmp_path, "gh-m", RaisingDispatchFake, error=error)
    tbl = table(gh("gh-m", dispatch="main-with-input"), local())
    r, _clock, _lines = router(tmp_path, tbl, Trust("gh-m"), phase2)
    with pytest.raises(error, match="planted"):
        r.start([key("unit")], CANDIDATE)
    assert phase2.dispatched and phase2.cancels == 1
    (kept,) = r.ledger.entries()
    assert (kept.state, kept.cancel) == ("released", "cancelled")
    assert error.__name__ in kept.reason


# ---- review nits N1, N2, N4, N6 ---------------------------------------------------------------


def test_an_os_error_while_polling_counts_as_a_failed_poll(tmp_path):
    flaky = fake(tmp_path, "gh-a")
    r, gate, spare, _clock, lines = _one_remote(tmp_path, flaky, auto=False)

    def broken_poll(_ref):
        raise OSError("planted")

    flaky.poll = broken_poll
    runs = LocalRuns()
    assert gate.finish(runs) == {"unit": 0} and runs.ran == ["unit"] and spare._runs == {}
    assert any("polling failed: OSError" in line for line in lines)


def test_an_os_error_fetching_signed_material_is_an_unsigned_result():
    class Port:
        def signed_material(self, ref, key):
            raise OSError("planted")

    assert _no_signed_material(Port(), None, "unit") == (None, None)


def test_an_accepted_dispatch_the_ledger_cannot_record_is_post_execution(tmp_path):
    """N2: GitHub took the dispatch, so its run may exist: never retried on another remote."""
    phase2 = fake(tmp_path, "gh-m", DispatchFake)
    spare = fake(tmp_path, "gh-spare", DispatchFake)
    tbl = table(
        gh("gh-m", dispatch="main-with-input"),
        gh("gh-spare", dispatch="main-with-input"),
        local(),
        retry_unknown=1,
    )
    r, _clock, lines = router(tmp_path, tbl, Trust("gh-m", "gh-spare"), phase2, spare)

    def full_disk(_entry, _ref):
        raise OSError("planted")

    r.ledger.update_ref = full_disk
    gate = r.start([key("unit")], CANDIDATE)
    assert gate.local == ["unit"] and gate.remote == [] and gate.attempts["unit"] == 0
    assert len(phase2.dispatched) == 1 and spare.dispatched == []
    (kept,) = r.ledger.entries()
    assert kept.state == "released" and "cannot record" in kept.reason
    assert any("post-execution exit 75 on gh-m" in line for line in lines)


@pytest.mark.parametrize(
    ("raised", "off"),
    [(FileNotFoundError, False), (PermissionError, True), (ValueError, True)],
    ids=["absent", "unreadable", "invalid"],
)
def test_an_existing_but_unreadable_host_config_turns_routing_off(monkeypatch, raised, off):
    from types import SimpleNamespace

    from beadhive import config_consumer_ports, selective_validation
    from beadhive.bootstrap.validation_routing import routing_table

    def load_host():
        raise raised("planted")

    monkeypatch.setattr(
        config_consumer_ports, "work_settings", SimpleNamespace(load_host=load_host)
    )
    host_work = selective_validation._host_work()
    assert (host_work is not None) is off
    cfg = {"work": {"validation_routing": {"enabled": True, "backends": [local()]}}}
    assert routing_table(cfg, None, host_work=host_work).enabled is not off


def test_an_identity_refusal_is_named_instead_of_the_missing_shard(tmp_path):
    """N6: the routed backend refused the shard's verdict; the warning says why first."""

    @dataclass
    class Refusing(FakeRemoteBackend):
        def refusals(self, ref, key):
            return (f"{key}-1-of-1: verdict refused: names another run (planted)",)

    refused = fake(tmp_path, "gh-a", Refusing, missing=frozenset({"unit-1-of-1"}))
    _r, gate, _spare, _clock, lines = _one_remote(tmp_path, refused)
    assert gate.finish(LocalRuns()) == {"unit": 0}
    (line,) = [line for line in lines if "post-execution exit 75 on gh-a" in line]
    assert line.index("verdict refused") < line.index("missing shard")


def test_the_routed_backend_keeps_what_its_last_fetch_refused(tmp_path):
    from beadhive.modules.config.contracts import GhActionsRoutingBackend
    from beadhive.modules.work.application import remote_backend_gh
    from beadhive.modules.work.domain.remote_validation import ArtifactName

    entry = GhActionsRoutingBackend(name="gh-x", type="gh-actions", repository=REPOSITORY)
    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=tmp_path, workdir=tmp_path / "dl"
    )
    ref = RunRef(
        backend="gh-x",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    name = ArtifactName("verdict", "unit", 1, 1)
    fetched = remote_backend_gh._Fetched(
        ref, None, [], {name: ("unit-1-of-1: verdict refused: backend (planted)",)}, {}
    )
    backend._fetch = lambda _ref: fetched
    assert backend.fetch(ref) == []
    assert backend.refusals(ref, "unit") == ("unit-1-of-1: verdict refused: backend (planted)",)
    assert backend.refusals(ref, "docs") == ()


# ---- carry-over (a): a phase-2 wrapper push starts no phase-1 run -----------------------------

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "planted",
    "GIT_AUTHOR_EMAIL": "planted@example.invalid",
    "GIT_COMMITTER_NAME": "planted",
    "GIT_COMMITTER_EMAIL": "planted@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
}


def _sh(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **_GIT_ENV},
    ).stdout.strip()


def _git_runner(args, *, cwd, env=None, input=None):
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env={**os.environ, **_GIT_ENV, **(env or {})},
        input=input,
        capture_output=True,
        text=True,
        check=False,
    )
    return remote_push.GitResult(done.returncode, done.stdout, done.stderr)


@pytest.mark.parametrize(
    ("dispatch", "skips"), [("main-with-input", True), ("candidate-ref", False)]
)
def test_a_phase2_wrapper_push_carries_skip_ci_and_a_phase1_one_does_not(tmp_path, dispatch, skips):
    """Carry-over (a): the phase-1 workflow runs on ``push`` to ``bh/validate/**``.  A phase-2
    request's W is pushed there too (so W and C are fetchable), so its message carries
    ``[skip ci]`` -- GitHub starts no push-triggered workflow for it -- while a phase-1 W, whose
    push IS its run, does not.  The ref stays under ``refs/heads/bh/validate/`` (the push choke
    point and the standing grant), and no workflow file is edited.  Pushed to a local bare
    repository: no network."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    work, bare = tmp_path / "work", tmp_path / "remote.git"
    work.mkdir()
    _sh(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("a\n")
    _sh(work, "add", "a.txt")
    _sh(work, "commit", "-q", "--no-gpg-sign", "-m", "feat: c")
    _sh(tmp_path, "init", "-q", "--bare", str(bare))
    entry = GhActionsRoutingBackend(
        name="gh-actions", type="gh-actions", repository=REPOSITORY, dispatch=dispatch
    )
    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=work, workdir=tmp_path / "dl", remote=str(bare)
    )
    backend.git = _git_runner
    commit = _sh(work, "rev-parse", "HEAD")
    request = RemoteRequest(
        tree=_sh(work, "rev-parse", "HEAD^{tree}"),
        commit=commit,
        bead=BEAD,
        requester="planted",
        keys=(KeyRequest("unit"),),
        max_parallel=1,
    )
    ref = backend.submit(request)
    assert ref.backend == "gh-actions" and ref.ref.startswith("refs/heads/bh/validate/")
    message = _sh(bare, "log", "-1", "--format=%B", ref.head_sha)
    assert ("[skip ci]" in message) is skips
    assert _sh(bare, "rev-parse", ref.ref) == ref.head_sha
    remote_push.verify_wrapper(_git_runner, work, ref)  # the trust input is unchanged


def test_a_gate_and_a_shadow_of_one_candidate_push_to_their_own_refs(tmp_path):
    """bh-gbbdbz: on one entry, a gate request's W and a shadow's W of the same candidate land
    on two refs (``<ref_prefix>`` and ``<ref_prefix>shadow/``), so neither overwrites the other,
    and deleting the shadow's ref leaves the gate's.  A local bare repository: no network."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    work, bare = tmp_path / "work", tmp_path / "remote.git"
    work.mkdir()
    _sh(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("a\n")
    _sh(work, "add", "a.txt")
    _sh(work, "commit", "-q", "--no-gpg-sign", "-m", "feat: c")
    _sh(tmp_path, "init", "-q", "--bare", str(bare))
    entry = GhActionsRoutingBackend(
        name="gh-m",
        type="gh-actions",
        repository=REPOSITORY,
        dispatch="main-with-input",
        ref_prefix="refs/heads/bh/validate/m/",
    )
    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=work, workdir=tmp_path / "dl", remote=str(bare)
    )
    backend.git = _git_runner
    commit = _sh(work, "rev-parse", "HEAD")

    def request(*keys: str) -> RemoteRequest:
        return RemoteRequest(
            tree=_sh(work, "rev-parse", "HEAD^{tree}"),
            commit=commit,
            bead=BEAD,
            requester="planted",
            keys=tuple(KeyRequest(k) for k in keys),
            max_parallel=1,
        )

    gate = backend.submit(request("unit"))
    shadow = backend.submit_shadow(request("docs"))
    assert gate.ref == validate_ref_name(BEAD, commit, prefix="refs/heads/bh/validate/m/")
    assert shadow.ref == validate_ref_name(BEAD, commit, prefix="refs/heads/bh/validate/m/shadow/")
    assert gate.head_sha != shadow.head_sha
    assert _sh(bare, "rev-parse", gate.ref) == gate.head_sha  # the shadow moved nothing
    assert _sh(bare, "rev-parse", shadow.ref) == shadow.head_sha
    backend.delete(shadow)
    assert _sh(bare, "for-each-ref", "--format=%(refname)") == gate.ref


@pytest.mark.parametrize(("purpose", "sent"), [("gate", None), ("shadow", "purpose=shadow")])
def test_a_phase2_dispatch_names_its_purpose_only_for_a_shadow(tmp_path, purpose, sent):
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    entry = GhActionsRoutingBackend(
        name="gh-fast", type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )
    calls: list[list[str]] = []
    view = {
        "databaseId": 77,
        "workflowName": "validate-dispatch",
        "status": "queued",
        "conclusion": "",
        "attempt": 1,
        "headSha": "d" * 40,
        "headBranch": "main",
        "event": "workflow_dispatch",
        "displayTitle": "bh-validate 0f8fad5b-d9cb-469f-a165-70867728950e",
    }

    def gh_runner(args):
        calls.append(list(args))
        if args[:2] == ["workflow", "run"]:
            return GhResult(0, f"https://github.com/{REPOSITORY}/actions/runs/77\n")
        return GhResult(0, json.dumps(view))

    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=tmp_path, workdir=tmp_path / "dl", gh=gh_runner
    )
    submitted = RunRef(
        backend="gh-fast",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    backend.dispatch(
        submitted, corr="0f8fad5b-d9cb-469f-a165-70867728950e", sign=False, purpose=purpose
    )
    fields = [arg for arg in calls[0] if "=" in arg]
    assert "backend=gh-fast" in fields
    assert [f for f in fields if f.startswith("purpose=")] == ([sent] if sent else [])


def test_a_phase2_run_is_polled_as_the_dispatched_workflow_dispatch_run(tmp_path):
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    entry = GhActionsRoutingBackend(
        name="gh-actions", type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )
    calls: list[list[str]] = []
    view = {
        "databaseId": 77,
        "workflowName": "validate-dispatch",
        "status": "in_progress",
        "conclusion": "",
        "attempt": 1,
        "headSha": "d" * 40,
        "headBranch": "main",
        "event": "workflow_dispatch",
        "displayTitle": "bh-validate 0f8fad5b-d9cb-469f-a165-70867728950e",
        "jobs": [],
    }

    def gh_runner(args):
        calls.append(list(args))
        if args[:2] == ["workflow", "run"]:
            return GhResult(0, f"https://github.com/{REPOSITORY}/actions/runs/77\n")
        return GhResult(0, json.dumps(view))

    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=tmp_path, workdir=tmp_path / "dl", gh=gh_runner
    )
    submitted = RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    found = backend.dispatch(submitted, corr="0f8fad5b-d9cb-469f-a165-70867728950e", sign=True)
    assert (found.run_id, found.run_attempt) == (77, 1)
    assert calls[0][:3] == ["workflow", "run", "validate-dispatch.yml"]
    assert "sign=true" in calls[0] and "backend=gh-actions" in calls[0]
    status = backend.poll(found)
    assert status.state == "running" and status.run.run_id == 77
    view["event"] = "push"  # a push run on the ref is not the dispatched run
    with pytest.raises(RemoteBackendError):
        backend.poll(found)


@pytest.mark.parametrize("listed", [True, False])
def test_a_never_observed_dispatch_is_looked_up_by_its_corr_with_one_run_list(tmp_path, listed):
    """bh-g4rj8t: reclaim's one lookup of a never-observed dispatch -- one ``gh run list`` of
    the dispatch workflow's runs on the integration branch, matched by the corr run name."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    corr = "0f8fad5b-d9cb-469f-a165-70867728950e"
    entry = GhActionsRoutingBackend(
        name="gh-actions", type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )
    run = {
        "databaseId": 77,
        "workflowName": "validate-dispatch",
        "status": "completed",
        "conclusion": "success",
        "attempt": 2,
        "headSha": "d" * 40,
        "headBranch": "main",
        "event": "workflow_dispatch",
        "displayTitle": f"bh-validate {corr}",
    }
    other = {**run, "databaseId": 78, "displayTitle": "bh-validate another"}
    calls: list[list[str]] = []

    def gh_runner(args):
        calls.append(list(args))
        return GhResult(0, json.dumps([other, run] if listed else [other]))

    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry), repo=tmp_path, workdir=tmp_path / "dl", gh=gh_runner
    )
    submitted = RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    found = backend.find_dispatched(submitted, corr=corr)
    assert len(calls) == 1 and calls[0][:2] == ["run", "list"]
    assert "--event" in calls[0] and "workflow_dispatch" in calls[0]
    assert calls[0][calls[0].index("--branch") + 1] == "main"
    if listed:
        assert found == submitted.with_run(77, 2)
    else:
        assert found is None
    assert backend.dispatch_window_s == 40 * 3.0 + 600.0


def test_a_candidate_ref_entry_has_no_corr_lookup(tmp_path):
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    entry = GhActionsRoutingBackend(name="gh-actions", type="gh-actions", repository=REPOSITORY)
    calls: list[list[str]] = []
    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry),
        repo=tmp_path,
        workdir=tmp_path / "dl",
        gh=lambda args: calls.append(list(args)) or GhResult(0, "[]"),
    )
    submitted = RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    assert backend.find_dispatched(submitted, corr="x") is None and calls == []


def test_the_production_routed_backend_bounds_git_and_a_hang_is_a_failed_result(
    tmp_path, monkeypatch
):
    """bh-og176l bounds every lane git call; the routed construction seam gets the same runner
    (push/fetch on the longer bound), so a hung push is exit 124, never a raised timeout."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend
    from beadhive.modules.work.application.remote_backend_routed import routed_gh_backend

    seen = []

    def hang(cmd, **kw):
        seen.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    entry = GhActionsRoutingBackend(name="gh-x", type="gh-actions", repository=REPOSITORY)
    backend = routed_gh_backend(
        entry, repo=tmp_path, workdir=tmp_path / "dl", integration_branch="main"
    )
    monkeypatch.setattr(subprocess, "run", hang)
    out = [backend.git(["push", "r"], cwd=tmp_path), backend.git(["ls-remote"], cwd=tmp_path)]
    assert [r.returncode for r in out] == [124, 124]
    assert seen == [remote_push.DEFAULT_PUSH_TIMEOUT, remote_push.DEFAULT_GIT_TIMEOUT]


def test_the_routed_backend_honours_the_entrys_own_bounds(tmp_path, monkeypatch):
    """The entry's git, push and gh timeouts replace the fixed defaults (bh-6zm7wp)."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend
    from beadhive.modules.work.application import remote_backend_routed as routed

    seen = []

    def hang(cmd, **kw):
        seen.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    entry = GhActionsRoutingBackend(
        name="gh-x",
        type="gh-actions",
        repository=REPOSITORY,
        git_timeout_seconds=7,
        push_timeout_seconds=11,
        gh_timeout_seconds=13,
    )
    backend = routed.routed_gh_backend(
        entry, repo=tmp_path, workdir=tmp_path / "dl", integration_branch="main"
    )
    monkeypatch.setattr(subprocess, "run", hang)
    backend.git(["fetch", "r"], cwd=tmp_path)
    backend.git(["ls-remote"], cwd=tmp_path)
    assert backend.gh(["run", "list"]).returncode == 124
    assert seen == [11.0, 7.0, 13.0]


def _prune_table(**entry):
    return table(gh("gh-actions", **entry), local())


def test_a_routed_gate_prunes_each_remote_entry_once_per_interval(tmp_path):
    from beadhive.bootstrap import validation_routing as routing

    tbl = _prune_table(prune_interval_hours=2)
    fake_backend = fake(tmp_path, "gh-actions")
    out: list[str] = []
    for _ in range(2):  # the second pass is inside the interval: the stamp stops it
        routing._prune_entries(tbl, {"gh-actions": fake_backend}, tmp_path, out.append, out.append)
    assert fake_backend.prune_calls == 1
    assert (tmp_path / "route-prune" / "gh-actions" / "prune.stamp").is_file()


def test_a_routed_prune_failure_is_a_warning_not_an_error(tmp_path):
    from beadhive.bootstrap import validation_routing as routing

    fake_backend = fake(tmp_path, "gh-actions", prune_error="remote down (planted)")
    warned: list[str] = []
    routing._prune_entries(
        _prune_table(), {"gh-actions": fake_backend}, tmp_path, lambda _l: None, warned.append
    )
    assert fake_backend.prune_calls == 1
    assert any("could not prune" in w for w in warned)


@pytest.mark.parametrize(("accepted", "unobserved"), [(True, True), (False, False)])
def test_a_phase2_dispatch_whose_run_is_not_found_is_unobserved_only_if_accepted(
    tmp_path, accepted, unobserved
):
    from beadhive.modules.config.contracts import GhActionsRoutingBackend
    from beadhive.modules.work.application.remote_backend_gh import DispatchLookup

    entry = GhActionsRoutingBackend(
        name="gh-actions", type="gh-actions", repository=REPOSITORY, dispatch="main-with-input"
    )

    def gh_runner(args):
        if args[:2] == ["workflow", "run"]:
            return GhResult(0 if accepted else 1, "", "" if accepted else "HTTP 422 (planted)")
        return GhResult(0, "[]")  # the run list never names the run

    backend = RoutedGhActionsBackend(
        config=EntryPushConfig(entry),
        repo=tmp_path,
        workdir=tmp_path / "dl",
        gh=gh_runner,
        lookup=DispatchLookup(attempts=2, delay=0),
        sleep=lambda _s: None,
    )
    submitted = RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    with pytest.raises(RemoteBackendError) as raised:
        backend.dispatch(submitted, corr="0f8fad5b-d9cb-469f-a165-70867728950e", sign=False)
    assert isinstance(raised.value, RemoteRunUnobserved) is unobserved


@pytest.mark.parametrize(
    ("fields", "attempts", "delay"),
    [
        ({}, 40, 3.0),
        ({"dispatch_lookup_attempts": 4, "dispatch_lookup_delay_seconds": 0.5}, 4, 0.5),
    ],
)
def test_the_routed_backend_uses_the_entrys_dispatch_lookup_budget(
    tmp_path, fields, attempts, delay
):
    """Unset: today's 40 x 3.0 s.  Configured: the entry's budget, slept through an injected
    sleep (no wall clock) while a run that never appears is looked up."""
    from beadhive.modules.config.contracts import GhActionsRoutingBackend

    entry = GhActionsRoutingBackend(
        name="gh-actions",
        type="gh-actions",
        repository=REPOSITORY,
        dispatch="main-with-input",
        **fields,
    )
    backend = routed_gh_backend(
        entry, repo=tmp_path, workdir=tmp_path / "dl", integration_branch="main"
    )
    assert (backend.lookup.attempts, backend.lookup.delay) == (attempts, delay)
    sleeps: list[float] = []
    backend.sleep = sleeps.append
    backend.gh = lambda args: GhResult(0, "" if args[:2] == ["workflow", "run"] else "[]")
    submitted = RunRef(
        backend="gh-actions",
        repository=REPOSITORY,
        ref=validate_ref_name(BEAD, COMMIT),
        head_sha="c" * 40,
        commit=COMMIT,
        tree=TREE,
        bead=BEAD,
    )
    with pytest.raises(RemoteBackendError):
        backend.dispatch(submitted, corr="0f8fad5b-d9cb-469f-a165-70867728950e", sign=False)
    assert sleeps == [delay] * (attempts - 1)


# ---- the gate in selective_validation (a real throwaway hive) ---------------------------------


@pytest.fixture
def git_env(monkeypatch):
    for name, value in _GIT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-12-14T00:00:00+00:00")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-14T00:00:00+00:00")


def _make_hive(workspace: Path, monkeypatch, name: str = "repo"):
    from beadhive import registry

    repo = workspace / "github" / "org" / name
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    monkeypatch.setenv("GIT_WORKSPACE", str(workspace))
    entry = {"provider": "github", "org": "org", "repo": name}
    assert registry.hive_dir(entry) == repo
    (repo / "fixture.txt").write_text("fixture\n")
    _sh(repo, "add", "fixture.txt")
    _sh(repo, "commit", "-q", "--no-gpg-sign", "-m", "fixture")
    return entry, repo


@pytest.fixture
def hive(tmp_path, monkeypatch, git_env):
    from beadhive import host

    host.mint_if_needed()
    return _make_hive(tmp_path / "ws", monkeypatch)


class Fleet:
    """The composition's backend seam, answered with one fake per entry name (the same
    instance across gates, so a later pass sees the runs a gate started)."""

    def __init__(self, tmp_path: Path, **classes) -> None:
        self.tmp_path = tmp_path
        self.classes = classes
        self.fakes: dict[str, FakeRemoteBackend] = {}
        self.built: list[str] = []

    def __call__(self, entry, **_kwargs):
        self.built.append(entry.name)
        if entry.name not in self.fakes:
            cls = self.classes.get(entry.name, FakeRemoteBackend)
            self.fakes[entry.name] = fake(self.tmp_path, entry.name, cls)
        return self.fakes[entry.name]

    def advance_all(self) -> None:
        for one in self.fakes.values():
            for run in list(one._runs.values()):
                one.advance(run.ref)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    from beadhive import selective_validation
    from beadhive.bootstrap import validation_routing as routing

    found = Fleet(tmp_path / "fleet")
    monkeypatch.setattr(routing, "backend_for", found)
    monkeypatch.setattr(routing, "pause", lambda _seconds: found.advance_all())
    monkeypatch.setattr(selective_validation, "_host_work", lambda: None)
    return found


def _cfg(routing: dict | None, *, trust: dict | None = None, keys=("unit", "docs")) -> dict:
    work: dict = {
        "gate": {"model": "keys"},
        "attest": {
            "drift_check": "true",
            "keys": [{"name": name, "cmd": cmd(name)} for name in keys],
        },
    }
    if routing is not None:
        work["validation_routing"] = routing
    if trust is not None:
        work["validation_trust"] = trust
    return {"work": work}


def _gate(entry, cfg, *, phase="check", target_ref="wt/bead/issue/bh-x", bead=BEAD, record=True):
    from beadhive import selective_validation, validation_ledger

    ran: list[str] = []

    def runner(command):
        ran.append(command)
        if record:
            validation_ledger.record(entry, "HEAD", command, 0, cfg=cfg)
        return 0

    rc = selective_validation.run(
        entry,
        cfg,
        base_rev="HEAD",
        head_rev="HEAD",
        runner=runner,
        full=True,
        phase=phase,
        target_ref=target_ref,
        bead=bead,
    )
    return rc, ran


def _snapshot(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "route-prune" not in path.parts  # housekeeping stamp, no record
    }


_VOLATILE = re.compile(r"[0-9]+\.[0-9]+s\b|run-[0-9a-f]{32}|[0-9a-f]{32}")


def _shape(snapshot: dict[str, bytes]) -> list[str]:
    return sorted(_VOLATILE.sub("<v>", path) for path in snapshot)


def _twin_outcomes(tmp_path, monkeypatch, hive, capsys, cfgs):
    from beadhive import private_paths

    outcomes = []
    for (entry, repo), config in zip(
        (hive, _make_hive(tmp_path / "ws", monkeypatch, "twin")), cfgs, strict=True
    ):
        root = private_paths.git_private_root(repo)
        before = _snapshot(root)
        rc, ran = _gate(entry, config)
        out = capsys.readouterr()
        written = {k: v for k, v in _snapshot(root).items() if before.get(k) != v}
        outcomes.append((rc, sorted(ran), _VOLATILE.sub("<v>", out.out), out.err, _shape(written)))
        assert not (root / "validation" / "routes").exists()
    return outcomes


def test_routing_disabled_is_receipt_identical(tmp_path, monkeypatch, hive, fleet, capsys):
    """Routing ADR D1: ``enabled: false`` -- even with a full table of remote entries -- is
    today's gate: the same output, keys and records as a hive with no routing section at all,
    no route ledger, no backend built, no shadow."""
    disabled = {
        "enabled": False,
        "backends": [gh("gh-a"), gh("gh-m", dispatch="main-with-input"), local()],
    }
    outcomes = _twin_outcomes(tmp_path, monkeypatch, hive, capsys, (_cfg(None), _cfg(disabled)))
    assert outcomes[0] == outcomes[1]
    rc, ran, _out, _err, written = outcomes[0]
    assert rc == 0 and ran == [cmd("docs"), cmd("unit")]
    assert any("verdicts" in path for path in written)  # the comparison has records in it
    assert fleet.built == []


def test_an_enabled_all_local_gate_records_what_an_unrouted_one_does(
    tmp_path, monkeypatch, hive, fleet, capsys
):
    """Routing ADR D8: a routed LOCAL run records the same run record and ledger verdict as an
    unrouted one (shadows off, so nothing remote happens)."""
    enabled = {"enabled": True, "advisory_shadow": False, "backends": [gh("gh-a"), local()]}
    outcomes = _twin_outcomes(tmp_path, monkeypatch, hive, capsys, (_cfg(None), _cfg(enabled)))
    assert outcomes[0] == outcomes[1]


def test_an_accepted_remote_key_leaves_no_local_record(hive, fleet, monkeypatch, capsys):
    """Routing ADR D4's invariant, through ``selective_validation.run``: a fake trust seam
    accepts the remote green of ``unit`` at ``submit``; ``unit`` is green for this gate, runs
    nowhere locally and leaves no ``runs/``, ``verdicts/`` or ``carried/`` record, and the
    local ledger still says ``absent`` for it."""
    from beadhive import private_paths, validation_ledger
    from beadhive.bootstrap import validation_routing as routing
    from beadhive.modules.work.domain.impact import AttestKey

    entry, repo = hive

    class OnlyUnit(Trust):
        def counts(self, backend, key, boundary):
            return backend.type == "local" or key == "unit"

    trust = OnlyUnit("gh-a")
    monkeypatch.setattr(routing, "trust_policy_for_hive", lambda *a, **k: trust)
    cfg = _cfg({"enabled": True, "advisory_shadow": False, "backends": [gh("gh-a"), local()]})
    rc, ran = _gate(entry, cfg)
    assert rc == 0 and ran == [cmd("docs")]
    assert [a[:3] for a in trust.attested] == [("gh-a", "unit", "submit")]
    assert "unit: remote green on gh-a" in capsys.readouterr().out
    unit = AttestKey("unit", cmd("unit"), selectors={})
    assert validation_ledger.key_verdict(entry, "HEAD", unit).state == "absent"
    validation = private_paths.git_private_root(repo) / "validation"
    tree = _sh(repo, "rev-parse", "HEAD^{tree}")
    unit_hash = command_hash(cmd("unit"))
    assert not (validation / "verdicts" / tree / f"{unit_hash}.json").exists()
    assert not (validation / "carried" / tree / f"{unit_hash}.json").exists()
    assert not any(
        cmd("unit").encode() in path.read_bytes()
        for path in (validation / "runs").rglob("*")
        if path.is_file()
    )
    docs = AttestKey("docs", cmd("docs"), selectors={})
    assert validation_ledger.key_verdict(entry, "HEAD", docs).state == "current"


def test_a_nested_gate_under_a_broker_lease_is_never_routed(hive, fleet, monkeypatch):
    """Routing ADR D2: a request under ``BH_VALIDATION_LEASE`` is its parent's, never routed:
    even an invalid enabled table is not read."""
    from beadhive_validation_broker import LEASE_ENV

    entry, _repo = hive
    monkeypatch.setenv(LEASE_ENV, "planted-lease")
    rc, ran = _gate(entry, _cfg({"enabled": True, "backends": [gh("gh-a")]}))
    assert rc == 0 and sorted(ran) == [cmd("docs"), cmd("unit")] and fleet.built == []


def test_a_routing_configuration_error_refuses_before_any_key_runs(hive, fleet, capsys):
    entry, _repo = hive
    cfg = _cfg({"enabled": True, "backends": [gh("gh-a")]})  # no local entry: finish unroutable
    rc, ran = _gate(entry, cfg)
    assert rc == 2 and ran == []
    err = capsys.readouterr().err
    assert "validation routing refused before any key ran" in err and "column finish" in err


# ---- shardability from the candidate's recipes (bh-ep351k) ------------------------------------

ROOT = Path(__file__).resolve().parents[1]
#: The routing entry the operator wants (the shadow config refused by 0.49.2).
SHARDED = {"stateful": 4, "integration": 8}


def test_the_router_judges_shards_by_its_catalog_fact_not_the_gate_keys(tmp_path):
    """A gate that does not run a sharded key is not refused for it when the catalog fact says
    the key can be sharded; without the fact the GateKey flag decides, as before."""
    tbl = table(gh("gh-a", shards={"unit": 4}), local())
    ledger = RouteLedger(tmp_path / "routes", now=lambda: 1000.0)
    io = RouterIO(backends={}, clock=lambda: 0.0, sleep=lambda _s: None, echo=print, warn=print)
    facts = ValidationRouter(tbl, Trust(), ledger, io, boundary="submit", shardable={"unit"})
    assert facts.static_problems("check", [key("docs")], integration_branch="main") == []
    assert facts.is_shardable(key("unit")) and not facts.is_shardable(key("docs"))
    none = ValidationRouter(tbl, Trust(), ledger, io, boundary="submit", shardable=())
    (problem,) = none.static_problems("check", [key("unit")], integration_branch="main")
    assert "'unit' has 4 shards but is not shardable" in problem
    legacy = ValidationRouter(tbl, Trust(), ledger, io, boundary="submit")
    assert legacy.static_problems("check", [key("unit")], integration_branch="main") == []


def _commit_justfile(repo: Path, text: str | None) -> None:
    if text is None:
        return
    (repo / "justfile").write_text(text, encoding="utf-8")
    _sh(repo, "add", "justfile")
    _sh(repo, "commit", "-q", "--no-gpg-sign", "-m", "justfile")


@pytest.mark.reads_repo(paths=["justfile"])
@pytest.mark.parametrize("keys", [("unit", "docs"), ("unit", "docs", "stateful", "integration")])
def test_the_real_justfile_admits_stateful_4_and_integration_8(hive, fleet, capsys, keys):
    """Acceptance row 1, against this repo's own justfile: a gh-actions entry with shards
    {stateful: 4, integration: 8} passes the static problems and gate admission -- whether the
    gate runs those keys or not (0.49.2 refused a gate that did not)."""
    entry, repo = hive
    _commit_justfile(repo, (ROOT / "justfile").read_text(encoding="utf-8"))
    backends = [gh("gh-actions", dispatch="main-with-input", shards=SHARDED), local()]
    cfg = _cfg({"enabled": True, "advisory_shadow": False, "backends": backends}, keys=keys)
    rc, ran = _gate(entry, cfg)
    err = capsys.readouterr().err
    assert "not shardable" not in err and "refused" not in err
    assert rc == 0 and sorted(ran) == sorted(cmd(name) for name in keys)


_TWO_LINES = f"""\
attest-stateful:
    just lane-a
    just lane-b

lane-a:
    uv run python {MARKER} tests/a

lane-b:
    uv run python {MARKER} tests/b

attest-integration:
    uv run ruff check
"""


@pytest.mark.parametrize("justfile", [_TWO_LINES, None], ids=["two-and-zero-lines", "no-justfile"])
def test_a_truly_unshardable_key_is_still_refused(hive, fleet, capsys, justfile):
    """Acceptance row 2: stateful expands to two pytest lines and integration to none (no
    sound split), or the candidate has no justfile at all: the gate is refused before any key
    runs, naming both keys -- even though the gate runs them (0.49.2 never read a recipe and
    took any key the gate ran as shardable)."""
    entry, repo = hive
    _commit_justfile(repo, justfile)
    backends = [gh("gh-actions", dispatch="main-with-input", shards=SHARDED), local()]
    keys = ("unit", "docs", "stateful", "integration")
    rc, ran = _gate(entry, _cfg({"enabled": True, "backends": backends}, keys=keys))
    err = capsys.readouterr().err
    assert rc == 2 and ran == []
    assert "'integration' has 8 shards but is not shardable" in err
    assert "'stateful' has 4 shards but is not shardable" in err


def _published(entry: dict, shards: dict | None = SHARDED) -> dict:
    """The config an operator would publish: the hive registered, the gh-actions entry sharding
    ``shards`` (none when ``None``), the four keys in the catalog."""
    fields = {} if shards is None else {"shards": shards}
    backends = [gh("gh-actions", dispatch="main-with-input", **fields), local()]
    cfg = _cfg(
        {"enabled": True, "backends": backends}, keys=("unit", "docs", "stateful", "integration")
    )
    return {**cfg, "managed_repos": [entry]}


def _before_publish(cfg: dict, monkeypatch, capsys) -> tuple[list[str], list[str], int, str]:
    """What an operator sees before publishing ``cfg``: the shard problems, ``bh doctor
    --json``'s ``validation_routing.problems``, and ``bh config validate``'s exit code and
    output (no host layer)."""
    import typer

    from beadhive import cli, config_validate, doctor

    monkeypatch.setattr(doctor.config, "load_host", lambda: {})
    monkeypatch.setattr(cli, "_host_layer_or_empty", lambda: {})
    monkeypatch.setattr(cli, "_load_config_or_exit", lambda: (cfg, None))
    found = [p["message"] for p in config_validate.validation_routing_shard_problems(cfg)]
    doctored = doctor._data_validation_routing(cfg)["problems"]
    capsys.readouterr()
    try:
        cli._run_config_validate(False)
        rc = 0
    except typer.Exit as stop:
        rc = stop.exit_code
    captured = capsys.readouterr()
    return found, doctored, rc, captured.out + captured.err


@pytest.mark.parametrize("justfile", [_TWO_LINES, ""], ids=["two-and-zero-lines", "no-recipe"])
def test_an_unshardable_entry_is_caught_before_it_is_published(hive, monkeypatch, capsys, justfile):
    """Added acceptance item: an entry that would refuse every gate -- stateful expands to two
    pytest lines and integration to none, or the hive's justfile has no attest recipe -- is a
    problem in ``bh config validate`` (exit 1) and in ``bh doctor --json``'s
    ``validation_routing.problems``, with the router's own message, before any gate runs."""
    entry, repo = hive
    _commit_justfile(repo, justfile)
    found, doctored, rc, out = _before_publish(_published(entry), monkeypatch, capsys)
    assert len(found) == 2
    assert "'integration' has 8 shards but is not shardable" in found[0]
    assert "'stateful' has 4 shards but is not shardable" in found[1]
    assert all(p.startswith("`managed_repos[0] (repo)`: ") for p in found)
    assert [p for p in doctored if "not shardable" in p] == found
    assert rc == 1 and all(p in out for p in found)  # the router's message, verbatim


@pytest.mark.reads_repo(paths=["justfile"])
def test_the_real_justfile_with_stateful_4_and_integration_8_is_clean_before_publish(
    hive, monkeypatch, capsys
):
    """The real justfile with shards {stateful: 4, integration: 8}: no shard problem in
    either surface, nor in ``bh config validate``'s output (this minimal test config has other,
    schema-level findings, so its exit code is not the point here)."""
    entry, repo = hive
    _commit_justfile(repo, (ROOT / "justfile").read_text(encoding="utf-8"))
    found, doctored, rc, out = _before_publish(_published(entry), monkeypatch, capsys)
    assert found == [] and not [p for p in doctored if "shard" in p]
    assert "shard" not in out, out


def test_shardability_is_skipped_when_it_cannot_be_checked_here(hive, monkeypatch, capsys):
    """Nothing sharded reads no justfile and starts no process; a sharded entry is skipped,
    not refused, when the hive's integration branch has no justfile on this host or this
    host has no ``just``."""
    import shutil
    import subprocess as sp

    from beadhive import config_validate

    entry, repo = hive
    started: list = []
    real = sp.run
    monkeypatch.setattr(sp, "run", lambda *a, **k: started.append(a) or real(*a, **k))
    assert config_validate.validation_routing_shard_problems(_published(entry, None)) == []
    assert config_validate.validation_routing_shard_problems(_cfg(None)) == []
    assert started == []
    assert config_validate.validation_routing_shard_problems(_published(entry)) == []  # no file
    _commit_justfile(repo, _TWO_LINES)
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert config_validate.validation_routing_shard_problems(_published(entry)) == []


def test_submit_with_a_shadow_entry_records_shadow_results(hive, fleet, monkeypatch, capsys):
    """End to end, through ``bh work submit``'s own validation call
    (``work_submission.impl__validate_submit_checkout``): with a ``gh-actions`` entry whose
    trust mode is ``shadow``, every key still runs locally and one advisory shadow is sent;
    once the fake run completes, the next pass stores its verdicts as advisory records under
    the entry's name and writes the seam's trust report for each key (never an attested
    record)."""
    from beadhive import private_paths, selective_validation, validation_records, work_submission
    from beadhive.bootstrap import validation_routing as routing

    entry, repo = hive
    branch = "wt/bead/issue/bh-x"
    _sh(repo, "branch", branch)
    trust = {"gh-shadow": {"type": "gh-actions", "mode": "shadow"}}
    cfg = _cfg(
        {"enabled": True, "backends": [gh("gh-shadow"), local("factory-local-any")]}, trust=trust
    )
    worktree = _SubmitWorktree(repo)
    work_submission.impl__validate_submit_checkout(
        _submit_api(worktree), entry, branch, cfg, bead="bh-x"
    )
    assert sorted(worktree.ran) == [cmd("docs"), cmd("unit")]  # the gate still runs locally
    shadow = fleet.fakes["gh-shadow"]
    ((run_ref, run),) = shadow._runs.items()
    assert sorted(k.key for k in run.request.keys) == ["docs", "unit"]
    validation = private_paths.git_private_root(repo) / "validation"
    tree = _sh(repo, "rev-parse", "HEAD^{tree}")
    assert validation_records.advisory_records(repo, tree=tree) == []  # never waited on
    shadow.complete(run.ref)
    settings = selective_validation.hive_trust_settings(cfg, entry, create=True)
    reclaimed = routing.reclaim_routes(
        cfg,
        entry,
        settings,
        store_advisory=lambda verdict, junit, name: validation_records.ingest_advisory(
            repo, verdict, junit, backend_name=name
        ),
        catalog={"unit": cmd("unit"), "docs": cmd("docs")},
        echo=print,
    )
    assert [r.action for r in reclaimed] == ["ingested"]
    records = validation_records.advisory_records(repo, tree=tree)
    assert sorted(r["key"] for r in records) == ["docs", "unit"]
    assert {r.get("backend_name") for r in records} == {"gh-shadow"}
    reports = sorted((validation / "trust-reports" / tree).rglob("*.json"))
    assert len(reports) == 2
    report = json.loads(reports[0].read_text())
    assert report["entry"]["name"] == "gh-shadow" and report["boundary"] == "submit"
    assert not (validation / "attested").exists()  # a shadow never counts
    assert "advisory shadow of docs, unit sent to gh-shadow" in capsys.readouterr().out


class _SubmitWorktree:
    """The worktree double a real single-bead submit validation sees (as in test_trust_policy):
    the hive's repository stands in for the clean clone; key commands are recorded, not run."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo
        self.ran: list[str] = []

    def _branch_sha(self, entry, branch):
        return _sh(self.repo, "rev-parse", branch)

    def measuring_base(self, cfg, entry, bead, fork_of=None):
        return "main"

    def clone_for_branch(self, entry, branch):
        return self.repo

    def clean_checkout(self, entry, ref, command, **kwargs):
        self.ran.append(command)
        return 0


def _submit_api(worktree: _SubmitWorktree):
    from types import SimpleNamespace

    from beadhive import registry, selective_validation, validation_ledger

    return SimpleNamespace(
        worktree=worktree,
        selective_validation=selective_validation,
        config=SimpleNamespace(validate_cmd=lambda *a, **k: "just check"),
        registry=registry,
        validation_ledger=validation_ledger,
        validation_records=SimpleNamespace(running_runs=lambda *a, **k: []),
        otel=SimpleNamespace(
            count_validation=lambda *a, **k: None, record_validation_duration=lambda *a: None
        ),
        typer=SimpleNamespace(echo=print, Exit=SystemExit),
        time=SimpleNamespace(perf_counter=lambda: 0),
        RETRYABLE_VALIDATION_EXIT=75,
        _vres=lambda rc: "pass",
        _hive=lambda entry: "hive",
    )


def test_no_route_explains_an_empty_table():
    """``NoRoute.explain`` names every entry, or says there is none (the loud 75 line)."""
    assert "no enabled entry" in NoRoute().explain()
