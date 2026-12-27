"""Lifecycle events and best-effort flow metrics used by ``bh work``.

All reads and emissions retain their historical failure semantics: missing event data skips the
affected metric, negative durations are discarded, and callers may wrap the complete emission so
telemetry can never block a merge.  ``beadhive.work`` re-exports these names for compatibility.
"""

from __future__ import annotations

import datetime
import importlib
import re

from . import bd, bd_cli, otel, work_logic, work_next
from .config_consumer_ports import work_settings as config
from .work_guards import first


def hive(entry) -> str:
    return str(entry.get("prefix", "") or "")


def validation_result(rc: int, retryable_exit: int = 75) -> str:
    if getattr(rc, "bypassed", False):
        return "bypassed"
    if rc == 0:
        return "pass"
    if rc == retryable_exit:
        return "retryable"
    return "fail"


def parse_ts(value):
    if not value:
        return None
    try:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)
    except (ValueError, TypeError):
        return None


def emit_delta(record_fn, end, start, attrs) -> None:
    if end is None or start is None:
        return
    delta = (end - start).total_seconds()
    if delta >= 0:
        record_fn(delta, attrs)


def flow_events(bead, cwd):
    # Deliberate prefix read: metrics consume the bead's historical dotted-id event stream, not
    # only rows which still carry a parent edge. State-change events are born CLOSED, so the
    # shared seam's include_closed=True is load-bearing: [] means a successful empty history,
    # while None still means the read failed. Transitions a non-writer frame recorded as a
    # comment event (bh-vx6qni.4) join the event beads (:func:`comment_events`).
    rows = bd.child_rows(bead, cwd, ["--include-infra"], include_closed=True)
    if not isinstance(rows, list):
        return None
    events = [
        row for row in rows if isinstance(row, dict) and str(row.get("issue_type") or "") == "event"
    ]
    return work_next.chronological_rows([*events, *comment_events(bead, cwd)])


def comment_events(bead, cwd, *, shared: bool | None = None) -> list[dict]:
    """The state transitions recorded on `bead` as comment events — a label swap plus a
    ``bh:state-event`` comment, written instead of ``bd set-state`` off the writer under
    ``open`` + ``work.integration.mode: shared`` (bh-vx6qni.4) — shaped like the event beads
    set-state writes (:func:`beadhive_core.state_event_from_comment`), so every event reader
    takes both alike. ``[]`` when the comments cannot be read (the event-bead history stands),
    and without a read at all on a hive that does not run that mode (`shared`, resolved by
    :func:`beadhive.write_policy.runs_shared` when not given), where none can exist."""
    if shared is None:
        shared = importlib.import_module("beadhive.write_policy").runs_shared(cwd)
    if not shared:
        return []
    rows = bd_cli.routes(cwd).comment_rows(bead)
    return importlib.import_module("beadhive_core").state_events_from_comments(rows, bead)


# A bounce's feedback comment, exactly as ``ReviewCommands.bounce`` words it.
_BOUNCE_COMMENT = re.compile(r"^changes requested by \S+(:|$)")
_EVENT_REASON = re.compile(r"^Reason: (.*)$", re.MULTILINE)


HISTORY_UNREAD = "its review history could not be read"


def standing_rejection(bead, main, *, reviewer_only=False, rows=None) -> str:
    """The rejection that is `bead`'s latest review result, else ``""``: merge's second net
    (bh-dglmiz). It reads the review history, so a label reading approved does not hide a bounce.

    Rejected when the newest review gate was closed by a bounce, or a transition to
    changes-requested follows the last submit (``review=pending``). A history that cannot be read
    is refused too.

    `reviewer_only` (a molecule finish) counts a reviewer's bounce only: a merge conflict also
    records changes-requested on the epic, and re-running finish is its remedy. There the bounce
    comment is read as well, because ``bd set-state`` records no event when the epic already
    reads changes-requested.

    Gates that cannot be read refuse the land outright (bh-ya4lu5): the bounce may be theirs."""
    is_rejection_reason = importlib.import_module("beadhive_core").is_rejection_reason
    if rows is None:
        rows = work_logic.read_bead_gates(bead, main, include_resolved=True)
        if rows is None:
            work_logic.refuse_unread_gates(bead)
    opened, resolved = work_logic.review_gates(bead, main, rows=rows)
    gates = work_next.chronological_rows([*opened, *resolved])
    newest = [g for g in gates if g.get("created_at") == gates[-1].get("created_at")]
    if newest and all(is_rejection_reason(str(g.get("close_reason") or "")) for g in newest):
        return f"review gate {newest[-1].get('id')}: {newest[-1].get('close_reason')}"
    events = flow_events(bead, main)
    if events is None:
        return HISTORY_UNREAD
    rejected, submitted = "", None
    for event in events:
        destination = work_next.transition_destination(event, "review")
        if destination == work_next.REVIEW_PENDING:
            rejected, submitted = "", parse_ts(event.get("created_at"))
        elif destination == work_next.REVIEW_CHANGES_REQUESTED:
            found = _EVENT_REASON.search(str(event.get("description") or ""))
            reason = found.group(1).strip() if found else ""
            if not reviewer_only or is_rejection_reason(reason):
                rejected = reason or "review=changes-requested"
    if rejected or not reviewer_only:
        return rejected
    comments = bd_cli.routes(main).comment_rows(bead)
    if not isinstance(comments, list):
        return HISTORY_UNREAD
    for row in comments:
        said = str(row.get("text") or "")
        at = parse_ts(row.get("created_at"))
        if _BOUNCE_COMMENT.match(said) and (submitted is None or (at and at > submitted)):
            rejected = said.splitlines()[0]
    return rejected


def rejection_line(bead, rejection, *, submit="", then="merge") -> str:
    """The refusal for `rejection` and the way on from it. `bead` does not read
    changes-requested here, so ``resume`` would refuse: the way on is another review. `submit` is
    what follows ``work submit`` when that is not `bead` (a batch); `then` is the refused verb."""
    if rejection == HISTORY_UNREAD:
        return f"✗ {bead}: {rejection}, so a rejection cannot be ruled out — retry the {then}"
    alias = config.BINARY_ALIAS
    return (
        f"✗ {bead}: the latest review result is a rejection ({rejection}) — run "
        f"`{alias} work submit {submit or bead}`, then `{alias} work approve {bead}`, then {then}"
    )


def event_text(event) -> str:
    return " ".join(
        str(event.get(key) or "") for key in ("title", "description", "reason", "to_state", "state")
    ).lower()


def is_review_pending(event) -> bool:
    return work_next.transition_destination(event, "review") == work_next.REVIEW_PENDING


def is_changes_requested(event) -> bool:
    return work_next.transition_destination(event, "review") == work_next.REVIEW_CHANGES_REQUESTED


def is_dispatch_cause(event, cause: str) -> bool:
    return work_next.transition_destination(event, "dispatch") == cause.replace("_", "-")


def dispatch_cause_count(events, cause: str) -> int:
    from . import state  # loads all of intake: not at startup (bh-iqqfuu)

    if cause not in state.STATE_DIMENSIONS[state.DISPATCH_DIM]:
        raise ValueError(f"unknown dispatch cause: {cause!r}")
    return sum(1 for event in (events or []) if is_dispatch_cause(event, cause))


def record_dispatch_failure(bead, cause: str, reason: str, cwd, *, actor="") -> bool:
    from . import state  # loads all of intake: not at startup (bh-iqqfuu)

    if cause not in state.STATE_DIMENSIONS[state.DISPATCH_DIM]:
        raise ValueError(f"unknown dispatch cause: {cause!r}")
    result = bd_cli.routes(cwd).issue_set_state(
        bead, f"dispatch={cause}", reason=reason, actor=actor
    )
    return result.returncode == 0


def review_pending_at(events):
    for event in work_next.chronological_rows(events):
        if is_review_pending(event):
            return parse_ts(first(event, "created_at", "created"))
    return None


_SUBMITTED_SHA = re.compile(r"\bsubmitted\s+([0-9a-f]{7,40})\b", re.IGNORECASE)
_REVIEW_SHA = re.compile(r"\breview\s+([0-9a-f]{7,40})\b", re.IGNORECASE)


def _sha(pattern, row, fields) -> str:
    text = " ".join(str(row.get(field) or "") for field in fields)
    match = pattern.search(text)
    return match.group(1).lower() if match else ""


def _approved_review_gate(resolved_review):
    """The final gate explicitly resolved as approved; never an earlier bounced round."""
    approved = [gate for gate in resolved_review if work_logic.is_approved_review_gate(gate)]
    ordered = work_next.chronological_rows(
        approved, ("closed_at", "resolved_at", "updated_at", "created_at", "created")
    )
    return ordered[-1] if ordered else None


def _review_pending_for_gate(events, gate):
    """Pending timestamp from the same submitted SHA/review round as ``gate`` when available."""
    pending = [event for event in work_next.chronological_rows(events) if is_review_pending(event)]
    gate_sha = _sha(_REVIEW_SHA, gate or {}, ("description", "reason"))
    if gate_sha:
        matched = [
            event
            for event in pending
            if _sha(_SUBMITTED_SHA, event, ("title", "description", "reason")) == gate_sha
        ]
        if matched:
            return parse_ts(first(matched[-1], "created_at", "created"))
    if len(pending) == 1:
        event_sha = _sha(_SUBMITTED_SHA, pending[0], ("title", "description", "reason"))
        # A singleton is useful legacy evidence only when at least one side lacks a revision.
        # Two explicit, unequal revisions prove these are different review rounds.
        if not gate_sha or not event_sha:
            return parse_ts(first(pending[0], "created_at", "created"))
    return None


def clear_review_label(bead, data, main, actor="") -> None:
    labels = data.get("labels") if isinstance(data, dict) else None
    for label in labels or []:
        if str(label).startswith("review:"):
            bd_cli.routes(main).issue_remove_label(bead, str(label), actor=actor)


def strip_review_pending(row, main, actor) -> int:
    bead = str(row.get("id") or "") if isinstance(row, dict) else ""
    if not bead:
        return 0
    result = bd_cli.routes(main).issue_remove_label(bead, "review:pending", actor=actor)
    return int(result.returncode == 0)


def backfill_stale_review_labels(main, actor="") -> int:
    rows = bd_cli.routes(main).issue_list(status="closed", label="review:pending")
    if not isinstance(rows, list):
        return 0
    return sum(strip_review_pending(row, main, actor) for row in rows)


def stage_recorder(stage):
    return lambda seconds, attrs: otel.record_stage(stage, seconds, attrs)


def emit_cycle(data, attrs) -> None:
    now = datetime.datetime.now(datetime.UTC)
    created = parse_ts(first(data or {}, "created_at", "created"))
    started = parse_ts(first(data or {}, "started_at", "started"))
    emit_delta(otel.record_cycle_time, now, created, attrs)
    emit_delta(otel.record_cycle_time_active, now, started, attrs)


def emit_bead_flow(bead, data, main, attrs, *, rows=None) -> None:
    emit_cycle(data, attrs)
    now = datetime.datetime.now(datetime.UTC)
    started = parse_ts(first(data or {}, "started_at", "started"))

    events = flow_events(bead, main)
    first_pending_at = None
    if events is not None:
        first_pending_at = review_pending_at(events)
        otel.record_rework(sum(1 for event in events if is_changes_requested(event)), attrs)

    open_review, resolved_review = work_logic.review_gates(bead, main, rows=rows)
    all_review = [*open_review, *resolved_review]
    first_gate = next(iter(work_next.chronological_rows(all_review)), None)
    gate = _approved_review_gate(resolved_review)
    gate_closed_at = parse_ts(first(gate or {}, "closed_at", "resolved_at")) if gate else None
    gate_opened_at = parse_ts(first(gate or {}, "created_at", "created")) if gate else None
    first_gate_opened_at = (
        parse_ts(first(first_gate or {}, "created_at", "created")) if first_gate else None
    )
    first_submit = first_pending_at or first_gate_opened_at
    final_round_pending = (
        _review_pending_for_gate(events, gate) if events is not None and gate else None
    ) or gate_opened_at

    emit_delta(stage_recorder("coding"), first_submit, started, attrs)
    emit_delta(stage_recorder("review_wait"), gate_closed_at, final_round_pending, attrs)
    emit_delta(stage_recorder("merge_latency"), now, gate_closed_at, attrs)
