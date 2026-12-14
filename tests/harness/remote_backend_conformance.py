"""Reusable RemoteBackend conformance scenarios (bh-ggzzgt.3).

Every ``RemoteBackend`` implementation (``beadhive.modules.work.contracts.remote_backend``) runs
the same scenarios: ``tests/test_validation_remote_contract.py`` runs them against
``FakeRemoteBackend``, and the ``gh-actions`` backend (bh-ggzzgt.5) runs them against recorded
API fixtures.  An implementation supplies a **harness factory**: a zero-argument callable
returning a fresh :class:`BackendHarness` per scenario, wrapping the backend under test plus the
one control a scenario cannot take from the port -- :meth:`BackendHarness.advance`, which makes
the remote progress one step (the fake steps its state machine; a recorded backend serves its
next recorded response).

Usage::

    from harness import remote_backend_conformance as kit

    @kit.parametrize_scenarios()
    def test_my_backend_conforms(scenario, tmp_path):
        kit.run_scenario(scenario, lambda: MyHarness(tmp_path))

Scenarios never sleep and never read a clock: progress is driven by ``advance`` and bounded by
``harness.max_steps``.  A scenario a harness cannot support raises :class:`ScenarioSkipped`,
which :func:`run_scenario` turns into a pytest skip rather than a vacuous pass.  Fetched
verdicts are checked with bh-euyxw3's own ``validation_records.build_advisory_record``.  Shard
reconciliation is checked through what ``fetch`` returns: a successful run's sharded keys
reconcile (no verdict carries ``problems``), and any verdict that does is never green: it is
recorded ``error``, or ``fail`` when the shard genuinely failed.

``cancel`` (routing ADR D8) is checked by three scenarios: an open run cancelled reaches
``completed`` with conclusion ``cancelled``; a second ``cancel`` changes nothing; and cancelling
a completed run changes nothing.  A backend that cannot cancel raises
``RemoteCancelUnsupported``, which those scenarios turn into a skip -- the caller then abandons
the run instead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import pytest

from beadhive import validation_records
from beadhive.modules.work.contracts.remote_backend import (
    CONCLUSIONS,
    RUN_STATES,
    RemoteBackend,
    RemoteCancelUnsupported,
    RemoteRunNotComplete,
    RemoteVerdict,
    RunRef,
    RunStatus,
    missing_shards,
    verdict_identity_problem,
)
from beadhive.modules.work.domain.remote_validation import (
    RemoteRequest,
    is_object_id,
    run_url,
    validate_ref_name,
)

__all__ = [
    "SCENARIOS",
    "BackendHarness",
    "Scenario",
    "ScenarioSkipped",
    "parametrize_scenarios",
    "record_of",
    "run_scenario",
]


class ScenarioSkipped(Exception):
    """The harness cannot provide what this scenario needs."""


class BackendHarness(Protocol):
    """A fresh backend for one scenario, the request it will be given, and its one control.

    ``request`` is what scenarios submit (a recorded harness returns the request its fixtures
    were recorded for); ``ref_prefix`` the prefix the backend names refs under; ``max_steps``
    bounds how many ``advance`` calls a run may need to complete.
    """

    backend: RemoteBackend
    request: RemoteRequest
    ref_prefix: str
    max_steps: int

    def advance(self, ref: RunRef) -> None: ...


@dataclass(frozen=True)
class Scenario:
    name: str
    run: Callable[[BackendHarness], None]

    def __repr__(self) -> str:
        return self.name


def _drive(harness: BackendHarness, ref: RunRef) -> list[RunStatus]:
    """Poll, advance, poll ... until completed, within ``max_steps``; every status seen."""
    seen = [harness.backend.poll(ref)]
    for _ in range(harness.max_steps):
        if seen[-1].completed:
            return seen
        harness.advance(ref)
        seen.append(harness.backend.poll(ref))
    assert seen[-1].completed, f"run did not complete within {harness.max_steps} steps"
    return seen


def record_of(verdict: RemoteVerdict) -> dict:
    """bh-euyxw3's advisory record for a fetched verdict (nothing stored)."""
    return validation_records.build_advisory_record(
        dict(verdict.verdict), verdict.junit_paths, now=lambda: "2026-12-13T00:00:00+00:00"
    )


def _completed(harness: BackendHarness) -> tuple[RunRef, RunStatus, list[RemoteVerdict]]:
    ref = harness.backend.submit(harness.request)
    final = _drive(harness, ref)[-1]
    return ref, final, harness.backend.fetch(final.run)


# ---- scenarios ------------------------------------------------------------------------------


def submit_names_the_request(harness: BackendHarness) -> None:
    request = harness.request
    ref = harness.backend.submit(request)
    assert isinstance(ref, RunRef)
    assert ref.backend == harness.backend.name
    prefix = harness.ref_prefix
    assert ref.ref == validate_ref_name(request.bead, request.commit, prefix=prefix, base=prefix)
    assert ref.tree == request.tree and ref.bead == request.bead
    # head_sha is the wrapper W (the request file on top of C); commit is the candidate C.
    assert ref.commit == request.commit
    assert is_object_id(ref.head_sha) and ref.head_sha != request.commit
    assert ref.repository.count("/") == 1
    assert ref.run_id is None and ref.run_attempt is None and ref.run_url is None


def poll_states_are_well_formed_and_move_forward(harness: BackendHarness) -> None:
    ref = harness.backend.submit(harness.request)
    seen = _drive(harness, ref)
    order = [RUN_STATES.index(status.state) for status in seen]
    assert order == sorted(order), f"run state went backwards: {[s.state for s in seen]}"
    run_ids = {status.run.run_id for status in seen if status.run.run_id is not None}
    assert len(run_ids) <= 1, "a run's id changed between polls"
    for status in seen:
        assert isinstance(status, RunStatus)
        assert status.run.same_request(ref), "poll returned a ref for a different request"
        assert (status.conclusion is not None) == status.completed
    final = seen[-1]
    assert final.conclusion in CONCLUSIONS
    assert final.run.run_id is not None and final.run.run_attempt is not None
    assert final.run.run_attempt >= 1
    # One canonical run URL, shared with the runner: never attempt-qualified.
    assert final.run.run_url == run_url(final.run.repository, final.run.run_id)
    assert "/attempts/" not in final.run.run_url


def poll_is_idempotent(harness: BackendHarness) -> None:
    ref = harness.backend.submit(harness.request)
    first, second = harness.backend.poll(ref), harness.backend.poll(ref)
    assert first == second, "polling without progress changed the answer"


def fetch_before_completion_is_refused(harness: BackendHarness) -> None:
    ref = harness.backend.submit(harness.request)
    status = harness.backend.poll(ref)
    if status.completed:
        raise ScenarioSkipped("the harness's run is already complete at its first poll")
    try:
        harness.backend.fetch(status.run)
    except RemoteRunNotComplete:
        return
    raise AssertionError("fetch of an incomplete run did not raise RemoteRunNotComplete")


def fetched_verdicts_are_the_requests_shards(harness: BackendHarness) -> None:
    request = harness.request
    _ref, final, verdicts = _completed(harness)
    expected = set(request.shards())
    names = [verdict.shard.sibling("verdict") for verdict in verdicts]
    assert len(names) == len(set(names)), "a shard was fetched twice"
    assert set(names) <= expected, f"unrequested shards fetched: {set(names) - expected}"
    if final.conclusion == "success":
        assert not missing_shards(request, verdicts), "a successful run is missing shards"
    for verdict in verdicts:
        assert isinstance(verdict, RemoteVerdict)
        body = verdict.verdict
        # The fail-closed identity rule (bh-dv4eo item 6): C's commit and tree, never W's, and
        # the correlated run at one of its attempts.
        assert verdict_identity_problem(final.run, body) is None, verdict_identity_problem(
            final.run, body
        )
        assert body["sha"] == request.commit != final.run.head_sha
        assert body["tree"] == request.tree and body["key"] == verdict.shard.key
        shard = body.get("shard", {"index": 1, "count": 1})
        assert (shard["index"], shard["count"]) == (verdict.shard.index, verdict.shard.count)
        assert all(path.is_file() for path in verdict.junit_paths)


def fetched_verdicts_become_advisory_records(harness: BackendHarness) -> None:
    _ref, _final, verdicts = _completed(harness)
    if not verdicts:
        raise ScenarioSkipped("the harness's run produced no verdicts")
    for verdict in verdicts:
        record = record_of(verdict)
        assert record["kind"] == "advisory"
        assert record["tree"] == harness.request.tree
        assert record["outcome"] in ("pass", "fail", "error", "vacuous")


def a_successful_run_records_only_passes(harness: BackendHarness) -> None:
    _ref, final, verdicts = _completed(harness)
    if final.conclusion != "success":
        raise ScenarioSkipped("the harness's run did not succeed")
    outcomes = {record_of(verdict)["outcome"] for verdict in verdicts}
    assert outcomes <= {"pass"}, f"a successful run recorded {outcomes}"


def sharded_keys_reconcile_or_record_errors(harness: BackendHarness) -> None:
    sharded = {item.key for item in harness.request.keys if item.shards > 1}
    if not sharded:
        raise ScenarioSkipped("the harness's request shards no key")
    _ref, final, verdicts = _completed(harness)
    for verdict in verdicts:
        if verdict.problems:
            # fetch's duty (remote_backend.reconcile_shards): an unreconciled key is never green
            # (remote_backend.unreconciled: error, or a genuine fail kept).
            assert verdict.shard.key in sharded, f"an unsharded key was reconciled: {verdict}"
            outcome = record_of(verdict)["outcome"]
            assert outcome == "error" or (
                outcome == "fail" and verdict.verdict["outcome"] == "fail"
            ), verdict.problems
    if final.conclusion == "success":
        problems = [problem for verdict in verdicts for problem in verdict.problems]
        assert not problems, f"a successful run's sharded keys do not reconcile: {problems}"


def _cancel(harness: BackendHarness, ref: RunRef) -> None:
    try:
        harness.backend.cancel(ref)
    except RemoteCancelUnsupported as exc:
        raise ScenarioSkipped(f"the backend cannot cancel: {exc}") from None


def _open_run(harness: BackendHarness) -> RunStatus:
    """Submit, then advance until the run is found; skip if it completes first."""
    ref = harness.backend.submit(harness.request)
    status = harness.backend.poll(ref)
    for _ in range(harness.max_steps):
        if status.completed or status.run.run_id is not None:
            break
        harness.advance(ref)
        status = harness.backend.poll(ref)
    if status.completed:
        raise ScenarioSkipped("the harness's run completes before it can be cancelled")
    return status


def cancel_ends_an_open_run_as_cancelled(harness: BackendHarness) -> None:
    status = _open_run(harness)
    _cancel(harness, status.run)
    final = _drive(harness, status.run)[-1]
    assert final.conclusion == "cancelled", f"a cancelled run concluded {final.conclusion}"
    assert final.run.same_request(status.run)
    verdicts = harness.backend.fetch(final.run)
    names = {verdict.shard.sibling("verdict") for verdict in verdicts}
    assert names <= set(harness.request.shards()), "a cancelled run fetched unrequested shards"


def cancel_is_idempotent(harness: BackendHarness) -> None:
    status = _open_run(harness)
    _cancel(harness, status.run)
    after_first = harness.backend.poll(status.run)
    harness.backend.cancel(status.run)  # must not raise
    assert harness.backend.poll(status.run) == after_first, "a second cancel changed the run"


def cancel_of_a_completed_run_changes_nothing(harness: BackendHarness) -> None:
    ref = harness.backend.submit(harness.request)
    final = _drive(harness, ref)[-1]
    before = [verdict.verdict for verdict in harness.backend.fetch(final.run)]
    _cancel(harness, final.run)
    assert harness.backend.poll(final.run) == final, "cancel changed a completed run"
    after = [verdict.verdict for verdict in harness.backend.fetch(final.run)]
    assert after == before, "cancel changed a completed run's verdicts"


SCENARIOS: tuple[Scenario, ...] = tuple(
    Scenario(fn.__name__, fn)
    for fn in (
        submit_names_the_request,
        poll_states_are_well_formed_and_move_forward,
        poll_is_idempotent,
        fetch_before_completion_is_refused,
        fetched_verdicts_are_the_requests_shards,
        fetched_verdicts_become_advisory_records,
        a_successful_run_records_only_passes,
        sharded_keys_reconcile_or_record_errors,
        cancel_ends_an_open_run_as_cancelled,
        cancel_is_idempotent,
        cancel_of_a_completed_run_changes_nothing,
    )
)


def run_scenario(scenario: Scenario, factory: Callable[[], BackendHarness]) -> None:
    """Run one scenario on a fresh harness; :class:`ScenarioSkipped` becomes a pytest skip."""
    try:
        scenario.run(factory())
    except ScenarioSkipped as skipped:
        pytest.skip(str(skipped))


def parametrize_scenarios():
    """``pytest.mark.parametrize("scenario", SCENARIOS)`` with readable ids."""
    return pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.name for s in SCENARIOS])
