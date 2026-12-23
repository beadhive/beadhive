"""Structural contracts for submission and review-gate lifecycle extraction."""

from __future__ import annotations

import ast
import inspect

import pytest

from beadhive import work, work_logic, work_submission

SUBMISSION_OPERATIONS = (
    "check",
    "_mark_self_check",
    "_record_check_verdict",
    "_checked_sha",
    "_guard_fork_remote",
    "submit",
    "_record_submit_commits",
    "_guard_submit_worktree",
    "_resolve_submit_actor",
    "_guard_claim_fence",
    "_guard_submit_ready",
    "_warn_submit_release_hint",
    "_validate_submit_checkout",
    "_open_submit_gate",
)


@pytest.mark.parametrize("operation", SUBMISSION_OPERATIONS)
def test_submission_operations_have_one_injected_implementation_behind_the_facade(operation):
    implementation = getattr(work_submission, f"impl_{operation}")
    facade = getattr(work, operation)
    facade_source = inspect.getsource(facade)
    facade_node = ast.parse(facade_source).body[0]

    assert implementation.__module__ == work_submission.__name__
    assert next(iter(inspect.signature(implementation).parameters)) == "api"
    assert f"work_submission.impl_{operation}" in facade_source
    assert "sys.modules[__name__]" in facade_source
    body = facade_node.body
    # A lifecycle verb refuses to start while the host is quiet (bh-d1d87j). That one call is
    # the CLI facade's own, before any delegation, so the contract is read after it.
    if len(body) == 3 and _is_quiet_guard(body[1]):
        body = [body[0], body[2]]
    assert len(body) == 2
    assert isinstance(body[-1], ast.Return)


def _is_quiet_guard(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "_refuse_if_quiet"
    )


def test_submission_service_does_not_import_the_mutable_work_facade():
    tree = ast.parse(inspect.getsource(work_submission))
    imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    from_imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

    assert "beadhive.work" not in imports
    assert "work" not in from_imports
    assert "beadhive.work" not in from_imports


def test_existing_policy_and_ledger_boundaries_remain_executable_owners():
    assert work.work_logic is work_logic
    assert "api.validation_ledger.record" in inspect.getsource(
        work_submission.impl__record_check_verdict
    )
    assert "reuse=True" in inspect.getsource(work_submission.impl__validate_submit_checkout)
    open_gate = inspect.getsource(work_submission.impl__open_submit_gate)
    assert "api.work_logic.ensure_review_gate" in open_gate
    # review=pending only after the gate is open, through the core's submit-state transition.
    assert open_gate.index("ensure_review_gate") < open_gate.index("_mark_submitted(")
    assert "api.work_lifecycle.mark_submitted" in inspect.getsource(work_submission._mark_submitted)
    assert "set-state" not in open_gate


def test_submit_links_commits_only_after_the_gate_and_review_state():
    """bh-vx6qni.4: a submit refused on its way to review=pending leaves no commit linkage."""
    implementation = inspect.getsource(work_submission.impl_submit)
    assert implementation.index("api._open_submit_gate(") < implementation.index(
        "api._record_submit_commits("
    )


def test_submit_shares_one_authoritative_pre_mutation_bead_read_across_policy_checks():
    implementation = inspect.getsource(work_submission.impl_submit)
    resolve = inspect.getsource(work_submission.impl__resolve_submit_actor)

    # The one read is the core's claim-holder admission (bh-sy36q.1), reached from actor resolution.
    assert "api.bd.show(" not in implementation
    assert "actor, data = api._resolve_submit_actor(" in implementation
    assert resolve.count("api.work_lifecycle.admit_submission(") == 1
    assert "api.bd.show(" not in resolve
    assert "api._guard_submit_ready(entry, target, branch, bead, cfg, data)" in implementation
    assert "api._warn_submit_release_hint(bead, main, entry, branch, base, data)" in implementation
    guard = inspect.getsource(work_submission.impl__guard_submit_ready)
    assert "measuring_base(cfg, entry, bead, data," in guard


def test_read_only_review_presentation_remains_outside_submission_boundary():
    assert work.review.__module__ == "beadhive.work_show"
    assert not hasattr(work_submission, "impl_review")
