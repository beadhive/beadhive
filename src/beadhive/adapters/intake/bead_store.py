"""``BdReportStore``: the intake module's :class:`ReportStore` over ``bd``.

It speaks only named ``beadhive_bd_cli`` routes (injected, so this adapter never imports the
package or a bd argv builder) and is bound to ONE operational store by the composition root,
never to a public one. Every failed write raises :class:`IntakeStoreError` carrying the failed
operation, the bead and bd's exit status; a read that bd cannot answer degrades to the empty
result the legacy callers always got (None / no rows).

``intake.source`` (the binding facts and last issue snapshot) is a flat top-level metadata key
rewritten whole; see :mod:`beadhive.adapters.intake.documents`. ``intake.thread`` (the
conversation) is another such key: :meth:`BdReportStore.write_thread` re-reads the stored ``seq``
(bd has no compare-and-swap) and then rewrites the whole document in ONE ``bd update --metadata``,
so the records and the thread checkpoint always commit together. ``intake.outbox`` (the
communication records) is a third such key, written the same way by :meth:`write_outbox`, and
``intake.proposal`` (the triage proposal, bh-hrx2r) a fourth, by :meth:`write_proposal`. Only
the document's own read and write decode it; the queue and lookup reads never do.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from copy import deepcopy
from typing import Any, Protocol

from beadhive.modules.intake.contracts import (
    INTAKE_HOLD_GATE_TYPE,
    INTAKE_HOLD_REASON,
    INVESTIGATES_EDGE,
    OUTBOX_KEY,
    PROPOSAL_KEY,
    RELATES_EDGE,
    THREAD_KEY,
    BeadView,
    DuplicatePair,
    HoldGate,
    IntakeRefused,
    IntakeStoreError,
    OutboxDocument,
    OutboxDocumentError,
    Proposal,
    ProposalDocumentError,
    RefusalReason,
    ReportDraft,
    SourceSnapshot,
    StoreScope,
    Thread,
    ThreadDocumentError,
    WorkDraft,
    blockers_of,
    check_rewrite,
    is_hold_gate,
    outbox_from_document,
    outbox_to_document,
    proposal_from_document,
    proposal_to_document,
    thread_from_document,
    thread_to_document,
)

from .documents import (
    SOURCE_KEY,
    bead_view,
    current_source,
    source_document,
    stored_outbox,
    stored_proposal,
    stored_thread,
)


class ReportRoutes(Protocol):
    """The ``beadhive_bd_cli.CliRoutes`` methods this store uses (structural, injected)."""

    def create_report(
        self,
        title: str,
        issue_type: str,
        labels: str,
        *,
        description: str = ...,
        actor: str = ...,
        external_ref: str = ...,
        metadata: Any = ...,
    ) -> Any: ...

    def issue_list(self, **kwargs: Any) -> Any: ...

    def issue_show_raw(self, bead: str) -> Any: ...

    def issue_set_state(
        self, bead: str, state: str, *, reason: str, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def issue_remove_label(
        self, bead: str, label: str, *, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def issue_update_fields(
        self,
        bead: str,
        *,
        issue_type: str = ...,
        priority: str = ...,
        actor: str = ...,
        capture: bool = ...,
    ) -> Any: ...

    def issue_assign(
        self, bead: str, assignee: str, *, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def issue_close(
        self, beads: Any, *, reason: str, actor: str = ..., force: bool = ..., capture: bool = ...
    ) -> Any: ...

    def issue_close_held(
        self, bead: str, *, reason: str, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def gate_create(
        self, bead: str, gate_type: str, reason: str = ..., *, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def gate_list(self, *, include_resolved: bool = ..., strict: bool = ...) -> Any: ...

    def gate_resolve(self, gate_id: str, *, reason: str = ..., actor: str = ...) -> Any: ...

    def issue_set_metadata_document(
        self, bead: str, key: str, document: Any, *, actor: str = ..., capture: bool = ...
    ) -> Any: ...

    def dependency_add(self, source: str, target: str, type_: str, *, actor: str = ...) -> Any: ...

    def dependency_remove(self, source: str, target: str, *, actor: str = ...) -> Any: ...

    def dependency_list(self, bead: str, *, direction: str, type_: str) -> Any: ...

    def find_duplicates(self, *, threshold: float, method: str) -> Any: ...


def _first_line(result: Any) -> str:
    """Fallback failure line: the first non-blank line bd printed, else the exit status."""
    for line in (f"{result.stdout or ''}\n{result.stderr or ''}").splitlines():
        if line.strip():
            return line.strip()
    return f"exit {result.returncode}"


class BdReportStore:
    """A :class:`ReportStore` over ``routes``, bound to the store ``scope`` names.

    ``scope`` may be a :class:`StoreScope` or a zero-argument callable returning one, resolved on
    first use: a caller that only lists or disposes never needs the hive's registry entry.
    ``error_line`` renders a failed bd result as one line (the composition root passes bd's own
    ``err_line``)."""

    def __init__(
        self,
        routes: ReportRoutes,
        scope: StoreScope | Callable[[], StoreScope],
        *,
        error_line: Callable[[Any], str] = _first_line,
    ) -> None:
        self._routes = routes
        self._scope = scope
        self._error_line = error_line
        #: The open session's rows by bead (``None``: no session open; bh-25fvb).
        self._session_rows: dict[str, dict | None] | None = None

    # -- the unit-of-work session (ReportSession, bh-25fvb) -------------------------------------

    @contextmanager
    def session(self) -> Iterator[None]:
        """Inside it, each bead's row is read once and shared by every read of it; a document
        written here is kept as written, and any other write drops every row held. The ``seq``
        re-read before a document write is served from it only where the write is a
        compare-and-set (:meth:`_compare_and_set`); on the ``bd`` CLI route that re-read is the
        only check, so it always reads the store. Re-entrant: an inner scope is the outer one.

        The session state lives on the store object and is NOT thread-safe: one store, and so
        one session, belongs to one thread of work (a command, or one hold of the binding's
        lock). See :class:`~beadhive.modules.intake.contracts.ReportSession`."""
        if self._session_rows is not None:
            yield
            return
        self._session_rows = {}
        try:
            yield
        finally:
            self._session_rows = None

    def _row(self, bead: str) -> dict | None:
        """The bead's row: from the open session when it already read it, else one read (kept
        by the session). Every caller gets its own copy."""
        rows = self._session_rows
        if rows is not None and bead in rows:
            held = rows[bead]
            return deepcopy(held) if held is not None else None
        row = self._show(bead)
        if rows is not None:
            rows[bead] = deepcopy(row) if row is not None else None
        return row

    def _compare_and_set(self) -> bool:
        """Is a document write here a compare-and-set against the row the caller read? Not on
        the ``bd`` CLI: ``bd update --metadata`` overwrites whatever is stored, so the ``seq``
        re-read is the only thing that refuses a document moved since it was read."""
        return False

    def _seq_row(self, bead: str) -> dict | None:
        """The row a document write re-checks ``seq`` against. With compare-and-set the store
        refuses a document that moved, so the open session's row (exactly what the next
        compare-and-set expects) is enough. Without it the re-read IS the check: it always reads
        the store, and the open session keeps that fresh row."""
        if self._compare_and_set():
            return self._row(bead)
        row = self._show(bead)
        if self._session_rows is not None:
            self._session_rows[bead] = deepcopy(row) if row is not None else None
        return row

    def _wrote(self) -> None:
        """A write other than a document: nothing the session read may be served again."""
        if self._session_rows is not None:
            self._session_rows.clear()

    def _write_document(
        self, bead: str, key: str, document: Any, *, row: dict, actor: str, operation: str
    ) -> None:
        """:meth:`_set_document`, then the session keeps ``row`` with ``document`` in place (the
        next compare-and-set expects exactly it); a failed write drops the bead's row."""
        try:
            self._set_document(bead, key, document, row=row, actor=actor, operation=operation)
        except BaseException:
            if self._session_rows is not None:
                self._session_rows.pop(bead, None)
            raise
        if self._session_rows is not None:
            written = deepcopy(row)
            metadata = written.get("metadata")
            if isinstance(metadata, str):  # a row may carry its metadata as JSON text
                try:
                    metadata = json.loads(metadata)
                except json.JSONDecodeError:
                    metadata = None
            if not isinstance(metadata, dict):
                self._session_rows.pop(bead, None)  # nowhere to keep it: the next read reads it
                return
            metadata[key] = deepcopy(document)
            written["metadata"] = metadata
            self._session_rows[bead] = written

    # -- reads -------------------------------------------------------------------------------

    def scope(self) -> StoreScope:
        if callable(self._scope):
            self._scope = self._scope()
        return self._scope  # type: ignore[return-value]

    def get(self, bead: str) -> BeadView | None:
        data = self._row(bead)
        return bead_view(data) if data is not None else None

    def find_by_external_ref(self, url: str) -> tuple[BeadView, ...]:
        if not url:
            return ()
        rows = self._routes.issue_list(external_ref=url, all_=True, limit=0)
        return self._views(rows)

    def list_open_labeled(self, label: str) -> tuple[BeadView, ...]:
        rows = self._routes.issue_list(label=label, status="open", label_first=True)
        return self._views(rows)

    def duplicate_pairs(
        self, *, threshold: float, method: str = "mechanical"
    ) -> tuple[DuplicatePair, ...]:
        data = self._routes.find_duplicates(threshold=threshold, method=method)
        pairs = data.get("pairs") if isinstance(data, dict) else None
        if not isinstance(pairs, list):
            return ()
        return tuple(
            DuplicatePair(
                str(p.get("issue_a_id", "")),
                str(p.get("issue_b_id", "")),
                float(p.get("similarity") or 0.0),
                raw=dict(p),
            )
            for p in pairs
            if isinstance(p, dict)
        )

    def holds(self) -> tuple[HoldGate, ...]:
        """Every open ``intake-hold:`` gate and the beads it blocks, read from the gate's own
        dependents (``bd dep list <gate> --direction up``), so a gate whose edge is gone reads as
        blocking nothing."""
        rows = self._routes.gate_list()
        if not isinstance(rows, list):
            return ()
        holds: list[HoldGate] = []
        for row in rows:
            if not (isinstance(row, dict) and row.get("status") == "open" and is_hold_gate(row)):
                continue
            gate = str(row.get("id", ""))
            edges = self._edges(gate, direction="up", type_="blocks")
            blocked = (
                tuple(sorted(str(r.get("id", "")) for r in edges if isinstance(r, dict)))
                if isinstance(edges, list)
                else ()
            )
            holds.append(HoldGate(gate, blocked))
        return tuple(holds)

    def is_held(self, report: str) -> bool:
        """Whether ``report`` has an open ``intake-hold:`` gate blocking it: ONE read of the
        report's own blocking dependencies (``bd dep list <report> --direction down``), whose rows
        carry each gate's status and reason. The answer :meth:`holds` gives for this report, at a
        cost that does not grow with the number of gates."""
        edges = self._edges(report, direction="down", type_="blocks")
        if not isinstance(edges, list):
            return False
        return any(
            isinstance(row, dict) and row.get("status") == "open" and is_hold_gate(row)
            for row in edges
        )

    def bound_reports(self) -> tuple[BeadView, ...]:
        rows = self._routes.issue_list(has_metadata_key=SOURCE_KEY, all_=True, limit=0)
        return self._views(rows)

    def tracked_work(self, report: str) -> str | None:
        ids = self._edge_ids(report, direction="down")
        return ids[0] if ids else None

    def trackers_of(self, work: str) -> tuple[str, ...]:
        return self._edge_ids(work, direction="up")

    def investigations_of(self, report: str) -> tuple[str, ...]:
        # the edge runs work -> report, so the investigating beads are the report's dependents
        return self._edge_ids(report, direction="up", type_=INVESTIGATES_EDGE)

    def related_reports(self, report: str) -> tuple[str, ...]:
        # stored once, from the mentioning report: read both directions
        down = self._edge_ids(report, direction="down", type_=RELATES_EDGE)
        up = self._edge_ids(report, direction="up", type_=RELATES_EDGE)
        return tuple(sorted(set(down) | set(up)))

    def read_thread(self, bead: str) -> Thread | None:
        """The bead's ``intake.thread`` (one ``bd show``); None for no bead or no document."""
        row = self._row(bead)
        return self._thread(bead, row) if row is not None else None

    def read_outbox(self, bead: str) -> OutboxDocument | None:
        """The bead's ``intake.outbox`` (one ``bd show``); None for no bead or no document."""
        row = self._row(bead)
        return self._outbox(bead, row) if row is not None else None

    def reports_with_outbox(self) -> tuple[BeadView, ...]:
        rows = self._routes.issue_list(has_metadata_key=OUTBOX_KEY, all_=True, limit=0)
        return self._views(rows)

    def read_outboxes(self) -> dict[str, OutboxDocument]:
        """Every report's ``intake.outbox`` by report: the listing, then one ``bd show`` each
        (``bd list`` rows carry no metadata)."""
        docs: dict[str, OutboxDocument] = {}
        for view in self.reports_with_outbox():
            doc = self.read_outbox(view.id)
            if doc is not None:
                docs[view.id] = doc
        return docs

    def read_proposal(self, bead: str) -> Proposal | None:
        """The bead's ``intake.proposal`` (one ``bd show``); None for no bead or no document."""
        row = self._row(bead)
        return self._proposal(bead, row) if row is not None else None

    def reports_with_proposal(self) -> tuple[BeadView, ...]:
        rows = self._routes.issue_list(has_metadata_key=PROPOSAL_KEY, all_=True, limit=0)
        return self._views(rows)

    # -- writes ------------------------------------------------------------------------------

    def create(self, draft: ReportDraft) -> str:
        """One ``bd create``: the hive triplet labels, the type, the description and, for a bound
        report, the issue URL as ``external_ref`` plus the ``intake.source`` document, so the
        binding exists atomically with the bead. ``origin`` and ``intake`` are stamped by
        :meth:`set_state`, not here."""
        self._wrote()
        binding = draft.binding
        metadata = None
        if binding is not None:
            metadata = {SOURCE_KEY: source_document(binding, draft.snapshot)}
        result = self._routes.create_report(
            draft.title,
            draft.issue_type,
            ",".join(self.scope().hive.labels()),
            description=draft.description,
            actor=draft.actor,
            external_ref=binding.url if binding is not None else "",
            metadata=metadata,
        )
        if result.returncode:
            raise IntakeStoreError(
                f"bd create failed: {self._error_line(result)}",
                operation="create",
                returncode=result.returncode,
            )
        try:
            created = (json.loads(result.stdout or "{}") or {}).get("id") or ""
        except (json.JSONDecodeError, AttributeError):
            created = ""
        if not created:
            raise IntakeStoreError("bd create reported no new bead id", operation="create")
        if binding is not None:
            # a bound report is never work: hold it at once, before any state stamp. Not atomic
            # with the create (bd has no transaction across the two); a failure here leaves the
            # report open and unheld, carries its id, and the `bh doctor` hold sweep finds it.
            self.open_hold(str(created), actor=draft.actor)
        return str(created)

    def create_work(self, draft: WorkDraft) -> str:
        """One ``bd create`` of a plain work bead: the hive triplet labels, the type and the
        description (no ``external_ref``, no metadata, no hold, no ``origin`` or ``intake``
        state), then the priority when one is given. Born internal and dispatchable."""
        self._wrote()
        result = self._routes.create_report(
            draft.title,
            draft.issue_type,
            ",".join(self.scope().hive.labels()),
            description=draft.description,
            actor=draft.actor,
        )
        if result.returncode:
            raise IntakeStoreError(
                f"bd create failed: {self._error_line(result)}",
                operation="create_work",
                returncode=result.returncode,
            )
        try:
            created = (json.loads(result.stdout or "{}") or {}).get("id") or ""
        except (json.JSONDecodeError, AttributeError):
            created = ""
        if not created:
            raise IntakeStoreError("bd create reported no new bead id", operation="create_work")
        if draft.priority:
            self.update_fields(
                str(created), issue_type="", priority=draft.priority, actor=draft.actor
            )
        return str(created)

    def set_state(self, bead: str, dimension: str, value: str, *, reason: str, actor: str) -> None:
        self._wrote()
        result = self._routes.issue_set_state(
            bead, f"{dimension}={value}", reason=reason, actor=actor, capture=True
        )
        self._check(result, "set_state", bead)

    def clear_state(self, bead: str, dimension: str, *, reason: str, actor: str) -> None:
        """Drop the ``<dimension>:<value>`` label cache entry (``bd set-state`` has no unset, so
        this is a raw ``bd label remove``); bd keeps the event beads ``set-state`` wrote."""
        data = self._show(bead)
        if data is None:
            raise IntakeStoreError(f"{bead} not found", bead=bead, operation="clear_state")
        stale = [
            label for label in data.get("labels") or () if str(label).startswith(f"{dimension}:")
        ]
        self._remove_labels(bead, [str(label) for label in stale], actor=actor)

    def _remove_labels(self, bead: str, labels: Sequence[str], *, actor: str) -> None:
        """Drop ``labels`` from ``bead``; a sibling store serving another route overrides this."""
        for label in labels:
            result = self._routes.issue_remove_label(bead, label, actor=actor, capture=True)
            self._check(result, "clear_state", bead)

    def record_snapshot(self, bead: str, snapshot: SourceSnapshot, *, actor: str) -> None:
        """Rewrite the whole ``intake.source`` document with ``snapshot``, keeping its binding."""
        data = self._seq_row(bead)
        if data is None:
            raise IntakeStoreError(f"{bead} not found", bead=bead, operation="record_snapshot")
        document = current_source(data)
        document.update(source_document(None, snapshot))
        self._write_document(
            bead, SOURCE_KEY, document, row=data, actor=actor, operation="record_snapshot"
        )

    def update_fields(self, bead: str, *, issue_type: str, priority: str, actor: str) -> None:
        self._wrote()
        if not (issue_type or priority):
            return
        result = self._routes.issue_update_fields(
            bead, issue_type=issue_type, priority=priority, actor=actor, capture=True
        )
        self._check(result, "update_fields", bead, prefix="bd update failed: ")

    def close(self, bead: str, *, reason: str, actor: str) -> None:
        """Close ``bead``; a bound report's lifetime hold makes it the held close.

        The ordinary ``bd close`` goes first, so a bead with no hold closes (and fails) exactly as
        it always did. Only a refusal reads the bead's blockers: when every live one is its own
        ``intake-hold:`` gate this closes it with ``bd close --force`` (overriding only that
        refusal) and THEN resolves the hold, so the report is never open and unblocked (resolving
        first re-admits it to ``bd ready``; bh-6wj9y E4). A report with any other live blocker is
        refused, and a failure with no hold in play is the ordinary close failure."""
        self._wrote()
        result = self._routes.issue_close(bead, reason=reason, actor=actor, capture=True)
        if not result.returncode:
            return
        row = self._show(bead)
        blockers = blockers_of(row) if row is not None else None
        if blockers is None or not blockers.holds:
            self._check(result, "close", bead, prefix="bd close failed: ")
            return
        if blockers.others:
            raise IntakeRefused(
                RefusalReason.LIVE_BLOCKER,
                f"{bead} is blocked by {', '.join(blockers.others)} besides its intake-hold — "
                "resolve those before closing the report",
            )
        if not blockers.closed:
            forced = self._routes.issue_close_held(bead, reason=reason, actor=actor, capture=True)
            self._check(forced, "close", bead, prefix="bd close failed: ")
        for gate in blockers.holds:  # bookkeeping: a closed bead is never ready
            self.resolve_hold(gate, actor=actor)

    def open_hold(self, report: str, *, actor: str) -> None:
        self._wrote()
        result = self._routes.gate_create(
            report, INTAKE_HOLD_GATE_TYPE, INTAKE_HOLD_REASON, actor=actor, capture=True
        )
        self._check(result, "open_hold", report, prefix="bd gate create failed: ")

    def resolve_hold(self, gate: str, *, actor: str) -> None:
        self._wrote()
        result = self._routes.gate_resolve(gate, reason="report closed", actor=actor)
        self._check(result, "resolve_hold", gate, prefix="bd gate resolve failed: ")

    def assign(self, bead: str, seat: str, *, actor: str) -> None:
        self._wrote()
        result = self._routes.issue_assign(bead, seat, actor=actor, capture=True)
        self._check(result, "assign", bead)

    def track(self, report: str, work: str, *, actor: str) -> None:
        self._wrote()
        result = self._routes.dependency_add(report, work, "tracks", actor=actor)
        self._check(result, "track", report)

    def untrack(self, report: str, work: str, *, actor: str) -> None:
        self._wrote()
        result = self._routes.dependency_remove(report, work, actor=actor)
        self._check(result, "untrack", report)

    def investigate(self, report: str, work: str, *, actor: str) -> None:
        """``bd dep add <work> <report> -t validates``: the opposite direction to ``tracks``, so
        the two never share a (source, target) pair and removing one never removes the other."""
        self._wrote()
        result = self._routes.dependency_add(work, report, INVESTIGATES_EDGE, actor=actor)
        self._check(result, "investigate", report)

    def uninvestigate(self, report: str, work: str, *, actor: str) -> None:
        self._wrote()
        if work not in self.investigations_of(report):
            return  # bd removes a (source, target) pair whatever its type: never another edge
        result = self._routes.dependency_remove(work, report, actor=actor)
        self._check(result, "uninvestigate", report)

    def relate(self, report: str, other: str, *, actor: str) -> None:
        """``bd dep add <report> <other> -t relates-to``, unless the pair is related either way."""
        self._wrote()
        if other in self.related_reports(report):
            return
        result = self._routes.dependency_add(report, other, RELATES_EDGE, actor=actor)
        self._check(result, "relate", report)

    def write_thread(self, bead: str, thread: Thread, *, expect_seq: int, actor: str) -> None:
        """Re-read the stored ``seq``, then rewrite ``intake.thread`` whole in one ``bd update``.

        The re-read is the record half of the ``IntakeLock`` (one host and one process are the
        lock's): a document that moved since the caller read it is refused, writing nothing."""
        row = self._seq_row(bead)
        if row is None:
            raise IntakeStoreError(f"{bead} not found", bead=bead, operation="write_thread")
        stored = self._thread(bead, row)
        current = stored.seq if stored is not None else 0
        if current != expect_seq:
            raise IntakeRefused(
                RefusalReason.THREAD_MOVED,
                f"{bead}'s thread is at seq {current}, not {expect_seq}; re-read and retry",
            )
        if thread.seq <= expect_seq:
            raise IntakeStoreError(
                f"a thread write must advance seq past {expect_seq}",
                bead=bead,
                operation="write_thread",
            )
        if str(row.get("external_ref") or "") != thread.issue.url:
            raise IntakeStoreError(
                f"{bead} is not bound to {thread.issue.url}", bead=bead, operation="write_thread"
            )
        self._write_document(
            bead,
            THREAD_KEY,
            thread_to_document(thread),
            row=row,
            actor=actor,
            operation="write_thread",
        )

    def write_outbox(
        self, bead: str, document: OutboxDocument, *, expect_seq: int, actor: str
    ) -> None:
        """Re-read the stored ``seq``, then rewrite ``intake.outbox`` whole in one ``bd update``
        (the record half of the ``IntakeLock``, exactly as :meth:`write_thread`)."""
        row = self._seq_row(bead)
        if row is None:
            raise IntakeStoreError(f"{bead} not found", bead=bead, operation="write_outbox")
        stored = self._outbox(bead, row)
        current = stored.seq if stored is not None else 0
        if current != expect_seq:
            raise IntakeRefused(
                RefusalReason.OUTBOX_MOVED,
                f"{bead}'s outbox is at seq {current}, not {expect_seq}; re-read and retry",
            )
        if document.seq <= expect_seq:
            raise IntakeStoreError(
                f"an outbox write must advance seq past {expect_seq}",
                bead=bead,
                operation="write_outbox",
            )
        if not str(row.get("external_ref") or ""):
            raise IntakeStoreError(
                f"{bead} is not bound to an external issue", bead=bead, operation="write_outbox"
            )
        self._write_document(
            bead,
            OUTBOX_KEY,
            outbox_to_document(document),
            row=row,
            actor=actor,
            operation="write_outbox",
        )

    def write_proposal(self, bead: str, proposal: Proposal, *, expect_seq: int, actor: str) -> None:
        """Re-read the stored ``seq``, then rewrite ``intake.proposal`` whole in one ``bd update``
        (exactly as :meth:`write_outbox`, on any report: native or bound). An applied proposal
        is immutable, so nothing is ever written over one."""
        row = self._seq_row(bead)
        if row is None:
            raise IntakeStoreError(f"{bead} not found", bead=bead, operation="write_proposal")
        stored = self._proposal(bead, row)
        current = stored.seq if stored is not None else 0
        try:
            check_rewrite(stored, proposal)
        except IntakeRefused as exc:
            raise IntakeRefused(exc.reason, f"{bead}: {exc.detail}") from None
        if current != expect_seq:
            raise IntakeRefused(
                RefusalReason.PROPOSAL_MOVED,
                f"{bead}'s proposal is at seq {current}, not {expect_seq}; re-read and retry",
            )
        if proposal.seq <= expect_seq:
            raise IntakeStoreError(
                f"a proposal write must advance seq past {expect_seq}",
                bead=bead,
                operation="write_proposal",
            )
        self._write_document(
            bead,
            PROPOSAL_KEY,
            proposal_to_document(proposal),
            row=row,
            actor=actor,
            operation="write_proposal",
        )

    # -- helpers -----------------------------------------------------------------------------

    def _show(self, bead: str) -> dict | None:
        data = self._routes.issue_show_raw(bead)
        if isinstance(data, list):
            data = data[0] if data else None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _thread(bead: str, row: dict) -> Thread | None:
        document = stored_thread(row)
        if document is None:
            return None
        try:
            return thread_from_document(document)
        except ThreadDocumentError as exc:  # never read as empty: the next write would replace it
            raise IntakeStoreError(str(exc), bead=bead, operation="read_thread") from exc

    @staticmethod
    def _outbox(bead: str, row: dict) -> OutboxDocument | None:
        document = stored_outbox(row)
        if document is None:
            return None
        try:
            return outbox_from_document(document)
        except OutboxDocumentError as exc:  # never read as empty: the records may name sent posts
            raise IntakeStoreError(str(exc), bead=bead, operation="read_outbox") from exc

    @staticmethod
    def _proposal(bead: str, row: dict) -> Proposal | None:
        document = stored_proposal(row)
        if document is None:
            return None
        try:
            return proposal_from_document(document)
        except ProposalDocumentError as exc:  # never read as empty: the next write would replace it
            raise IntakeStoreError(str(exc), bead=bead, operation="read_proposal") from exc

    def _check(self, result: Any, operation: str, bead: str, *, prefix: str = "") -> None:
        if result.returncode:
            raise IntakeStoreError(
                f"{prefix}{self._error_line(result)}",
                bead=bead,
                operation=operation,
                returncode=result.returncode,
            )

    @staticmethod
    def _views(rows: Any) -> tuple[BeadView, ...]:
        if not isinstance(rows, list):
            return ()
        return tuple(bead_view(row) for row in rows if isinstance(row, dict))

    def _edge_ids(self, bead: str, *, direction: str, type_: str = "tracks") -> tuple[str, ...]:
        rows = self._edges(bead, direction=direction, type_=type_)
        if not isinstance(rows, list):
            return ()
        return tuple(sorted(str(r.get("id", "")) for r in rows if isinstance(r, dict)))

    def _edges(self, bead: str, *, direction: str, type_: str) -> Any:
        """The beads ``bead`` points at (``down``) or that point at it (``up``) over ``type_``
        edges, as ``bd dep list`` rows: the one dependency read every hold and tracking query
        shares, so a sibling store serving the same port from another route overrides only it."""
        return self._routes.dependency_list(bead, direction=direction, type_=type_)

    def _set_document(
        self, bead: str, key: str, document: Any, *, row: dict, actor: str, operation: str
    ) -> None:
        """Rewrite the metadata key ``key`` of ``bead`` whole with ``document``. ``row`` is the
        bead's row the caller just read (a sibling store compares against it)."""
        result = self._routes.issue_set_metadata_document(
            bead, key, document, actor=actor, capture=True
        )
        self._check(result, operation, bead)


__all__ = ["BdReportStore", "ReportRoutes"]
