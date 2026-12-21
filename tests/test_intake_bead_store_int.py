"""Integration: the report store over a REAL ``bd`` store passes the ReportStore contract cases.

The same :data:`REPORT_STORE_CASES` that ``MemoryReportStore`` passes
(``tests/unit/testing/test_intake_report_store_kit.py``) run here against a server-mode scratch
hive, one fresh copy of an initialised template per case so no case sees another's beads. The
store is the product's default composition (bh-9u3pu8): ``ApiReportStore`` over the copy's own
disposable ``bd serve`` (``work.beads.route: api``), with ``bd``'s named routes for what the
service cannot serve (create, state dimensions, gates). A deliberate subset of the cases
(:data:`CLI_ROUTE_CASES`) also runs on the CLI route, a plain ``BdReportStore`` over ``bd`` on a
server-mode copy, so every path ``ApiReportStore`` overrides keeps its CLI twin on real ``bd``:
the route a hive selects with ``work.beads.route: cli`` and the fallback of
``api+cli-fallback``. The metadata cases then pin the documents ``intake.source`` rides on
(external-intake-module-adr.md section 4): a dotted key is one flat top-level key,
``--metadata`` merges top-level keys and replaces a key's value whole, ``--has-metadata-key``
matches the exact dotted key, and metadata is still writable on a closed bead.

Marked ``integration``; self-skips without ``bd`` on PATH. Nothing here touches a real hive: every
store lives in ``tmp_path``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from beadhive.adapters.intake import SOURCE_KEY, ApiReportStore, BdReportStore
from beadhive.modules.intake import (
    PROPOSAL_KEY,
    IntakeRefused,
    IntakeStoreError,
    RefusalReason,
    ReviewVerdict,
    add_review,
    delivery_after_unlink,
    proposal_to_document,
)
from beadhive.testing.intake import (
    REPORT_STORE_CASES,
    SCOPE,
    draft,
    proposal,
    run_report_store_case,
)
from beadhive_bd_cli import CliRoutes, SubprocessBd, err_line
from harness.beads import own_store_env, skip_if_no_bd
from harness.integration_templates import intake_report_store, intake_store_template
from harness.server_store import ServerStore, Stores, stores

pytestmark = [pytest.mark.integration, skip_if_no_bd]

_BD = SubprocessBd(timeout=120, env=own_store_env())


@pytest.fixture
def server_stores(tmp_path: Path) -> Iterator[Stores]:
    """Every server-mode store this test copies, stopped by pid at teardown (bh-9u3pu8)."""
    with stores(tmp_path) as held:
        yield held


@pytest.fixture(scope="session")
def template(tmp_path_factory) -> Path:
    """The run-wide initialised intake store; each test copies it and never writes into it."""
    return intake_store_template(tmp_path_factory)


#: The CLI-route subset (bh-9u3pu8): for every member ``ApiReportStore`` overrides on
#: ``BdReportStore``, the contract case that drives the parent's (CLI) version of it on real
#: ``bd``. :func:`test_the_cli_route_subset_covers_every_api_override` keeps it complete: a new
#: override fails there until it names its case here.
CLI_ROUTE_CASES = {
    "_show": "store.create-reads-back",
    "create": "store.create-reads-back",
    "create_work": "store.create-work-is-plain-work",
    "_edges": "store.tracks-many-reports-to-one-work",
    "track": "store.tracks-many-reports-to-one-work",
    "untrack": "store.tracks-many-reports-to-one-work",
    "investigate": "store.investigates-is-not-tracks",
    "uninvestigate": "store.investigates-is-not-tracks",
    "relate": "store.relates-reports-either-way",
    "list_open_labeled": "store.queue-key-is-open-labeled",
    "find_by_external_ref": "store.external-ref-lookup",
    "update_fields": "store.update-fields-leaves-empty-unchanged",
    "assign": "store.assign",
    "_remove_labels": "store.clear-state-drops-only-its-dimension",
    "close": "store.close-is-the-held-close",
    "bound_reports": "store.bound-create-opens-a-hold",
    "reports_with_outbox": "store.read-outboxes-is-every-document-in-one-pass",
    "read_outboxes": "store.read-outboxes-is-every-document-in-one-pass",
    "reports_with_proposal": "store.proposal-on-any-report-of-every-status",
    # The CLI write is an overwrite after a ``seq`` re-read, not the service's compare-and-set.
    "_set_document": "store.thread-write-rechecks-seq",
    "_compare_and_set": "store.thread-write-rechecks-seq",
}


def _copies(
    template: Path, held: Stores, compose: Callable[[ServerStore], BdReportStore]
) -> Callable[[], BdReportStore]:
    """A factory of fresh, empty report stores: each call copies the initialised template and
    composes a store over the copy."""
    made: list[BdReportStore] = []

    def factory() -> BdReportStore:
        made.append(compose(held.copy(template, f"store-{len(made)}")))
        return made[-1]

    return factory


@pytest.fixture
def fresh(template: Path, server_stores: Stores) -> Callable[[], BdReportStore]:
    """Fresh ``ApiReportStore`` s (the product default, a ``BdReportStore`` subclass) over each
    copy's own ``bd serve``."""
    return _copies(
        template,
        server_stores,
        lambda store: intake_report_store(store, CliRoutes(_BD, store.path), error_line=err_line),
    )


@pytest.fixture
def fresh_cli(template: Path, server_stores: Stores) -> Callable[[], BdReportStore]:
    """Fresh CLI-route ``BdReportStore`` s over ``bd`` on each copy (no ``bd serve``)."""
    return _copies(
        template,
        server_stores,
        lambda store: BdReportStore(CliRoutes(_BD, store.path), SCOPE, error_line=err_line),
    )


@pytest.mark.parametrize("case", REPORT_STORE_CASES, ids=lambda case: case.case_id)
def test_bd_report_store_passes_the_report_store_contract(fresh, case) -> None:
    run_report_store_case(fresh, case, subject="ApiReportStore over bd serve")


@pytest.mark.parametrize(
    "case",
    [case for case in REPORT_STORE_CASES if case.case_id in set(CLI_ROUTE_CASES.values())],
    ids=lambda case: case.case_id,
)
def test_bd_report_store_cli_route_passes_its_contract_subset(fresh_cli, case) -> None:
    run_report_store_case(fresh_cli, case, subject="BdReportStore over bd (CLI route)")


def test_the_cli_route_subset_covers_every_api_override() -> None:
    """Every ``BdReportStore`` member ``ApiReportStore`` overrides names an existing contract case
    in :data:`CLI_ROUTE_CASES`, and nothing stale is listed."""
    overridden = {
        name
        for name in vars(ApiReportStore)
        if not name.startswith("__") and hasattr(BdReportStore, name)
    }
    assert overridden == CLI_ROUTE_CASES.keys()
    assert set(CLI_ROUTE_CASES.values()) <= {case.case_id for case in REPORT_STORE_CASES}


def test_dotted_metadata_keys_merge_replace_whole_and_filter_exactly(fresh) -> None:
    """ADR section 4's verification: ``intake.source`` / ``intake.thread`` / ``intake.outbox`` are
    flat keys. ``--metadata`` merges at the top level only and replaces a key's value whole;
    ``--has-metadata-key`` matches the dotted key exactly (never its ``intake`` prefix)."""
    store = fresh()
    routes = store._routes  # the same routes the store speaks
    bead = store.create(draft(bound=True))
    first = {"seq": 1, "nested": {"keep": True}, "drop": "me"}
    assert routes.issue_set_metadata_document(bead, "intake.thread", first).returncode == 0
    assert routes.issue_set_metadata_document(bead, "intake.outbox", {"seq": 1}).returncode == 0
    second = {"seq": 2, "nested": {"other": 1}}
    assert routes.issue_set_metadata_document(bead, "intake.thread", second).returncode == 0

    row = routes.issue_show_raw(bead)
    row = row[0] if isinstance(row, list) else row
    metadata = row["metadata"]
    assert metadata["intake.thread"] == second  # replaced whole: no "drop", no "keep"
    assert metadata["intake.outbox"] == {"seq": 1}  # another key survives
    assert SOURCE_KEY in metadata  # the create-time document survives both rewrites

    def holders(key: str) -> list[str]:
        return [r["id"] for r in routes.issue_list(has_metadata_key=key, all_=True, limit=0)]

    assert holders("intake.thread") == [bead]
    assert holders("intake.outbox") == [bead]
    assert holders("intake") == []  # a dot is part of the key, not a path
    assert holders("intake.thread.seq") == []
    assert holders("intake.missing") == []


def test_metadata_is_writable_on_a_closed_bead_and_a_big_document_travels_on_stdin(fresh) -> None:
    store = fresh()
    routes = store._routes
    bead = store.create(draft(bound=True))
    store.close(bead, reason="done", actor="dev/test")
    big = {"seq": 7, "comments": [{"body": "x" * 4000, "n": n} for n in range(200)]}  # ~800 KB
    assert routes.issue_set_metadata_document(bead, "intake.thread", big).returncode == 0
    row = routes.issue_show_raw(bead)
    row = row[0] if isinstance(row, list) else row
    assert row["status"] == "closed" and row["metadata"]["intake.thread"] == big
    assert [r["id"] for r in routes.issue_list(has_metadata_key="intake.thread", all_=True)] == [
        bead
    ]


def test_set_state_cannot_clear_a_delivery_value_so_unlinking_keeps_it(fresh) -> None:
    """Acceptance item 3 (external-intake-module-adr.md), measured on a scratch store: ``bd
    set-state`` replaces a dimension but cannot clear it. An empty value is refused (the label
    stays), there is no unset flag, and ``bd label remove`` drops only the label cache, leaving
    the event-sourced history saying ``pending``. So unlink keeps ``delivery:pending`` and records
    an ``unlinked`` fact instead (``delivery_after_unlink``)."""
    store = fresh()
    routes = store._routes
    bead = store.create(draft(bound=True))
    store.set_state(bead, "delivery", "pending", reason="linked", actor="dev/test")

    for state in ("delivery=", "=pending"):
        refused = routes.issue_set_state(bead, state, reason="unlink", capture=True)
        assert refused.returncode != 0 and "invalid state format" in refused.stderr
    view = store.get(bead)
    assert view is not None and "delivery:pending" in view.labels

    kept = delivery_after_unlink(view.labels)
    assert (kept.value, kept.unlinked) == ("pending", True)

    # the only way to drop the label is a raw label removal: it bypasses the event history, which
    # still records the transition, so it is not an acceptable "clear".
    assert routes.issue_remove_label(bead, "delivery:pending", capture=True).returncode == 0
    view = store.get(bead)
    assert view is not None and not [x for x in view.labels if x.startswith("delivery:")]
    history = routes._bd.run(["children", bead], routes._cwd, capture=True).stdout
    assert "State change: delivery" in history and "pending" in history

    store.set_state(bead, "delivery", "merged", reason="merged", actor="dev/test")
    view = store.get(bead)
    assert view is not None and "delivery:merged" in view.labels


def test_clear_state_drops_a_dimension_the_report_never_owned_and_nothing_else(fresh) -> None:
    """bh-5kpwc: a duplicate's ``delivery`` is cleared with the one raw label removal bd allows.
    Only the named dimension goes, and clearing it again is a no-op."""
    store = fresh()
    bead = store.create(draft(bound=True))
    store.set_state(bead, "intake", "rejected", reason="duplicate", actor="dev/test")
    store.set_state(bead, "delivery", "pending", reason="linked", actor="dev/test")

    store.clear_state(bead, "delivery", reason="duplicate", actor="dev/test")
    store.clear_state(bead, "delivery", reason="again", actor="dev/test")

    view = store.get(bead)
    assert view is not None and not [x for x in view.labels if x.startswith("delivery:")]
    assert "intake:rejected" in view.labels


def test_unknown_metadata_target_is_a_store_failure(fresh) -> None:
    store = fresh()
    with pytest.raises(IntakeStoreError):
        store.record_snapshot("acme-ghost", draft(bound=True).snapshot, actor="dev/test")


def test_one_proposal_round_trips_through_real_bd(fresh) -> None:
    """bh-l4nbq: an ``intake.proposal`` written by the store is one flat key bd lists, reads back
    equal, and a write over a moved ``seq`` is refused with nothing written."""
    store = fresh()
    routes = store._routes
    report = store.create(draft("born native"))
    first = proposal(1)
    store.write_proposal(report, first, expect_seq=0, actor="dev/test")
    reviewed = add_review(first, "rev/one", ReviewVerdict.CONFIRMED)
    store.write_proposal(report, reviewed, expect_seq=1, actor="dev/test")

    assert store.read_proposal(report) == reviewed
    row = routes.issue_show_raw(report)
    row = row[0] if isinstance(row, list) else row
    assert row["metadata"][PROPOSAL_KEY] == proposal_to_document(reviewed)
    assert [v.id for v in store.reports_with_proposal()] == [report]
    with pytest.raises(IntakeRefused) as moved:
        store.write_proposal(report, proposal(9), expect_seq=1, actor="dev/other")
    assert moved.value.reason is RefusalReason.PROPOSAL_MOVED
    assert store.read_proposal(report) == reviewed
