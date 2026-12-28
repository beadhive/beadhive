"""Review approval and bounce: Beadhive policy over the pinned Beads v1.3 session.

Beadhive owns only the review policy here — which gate an actor may resolve, which review
transitions are allowed, and how each outcome reads to an operator. Durable issue behavior is
Beads': the bead read, the review-label cleanup and the bounce feedback comment travel over
:class:`beadhive_beads_client.BeadsSession`.

Beads v1.3 has no gate lookup/create/resolve route and no state-dimension route (the
``work.gate.*`` and ``work.state.update`` rows of the installed operation matrix are
``cli-compatibility``). Those two concerns are therefore narrow ports — :class:`GateOperations`
and :class:`StateOperations` — that the compatibility shell implements over its named CLI routes.
Gate semantics are never fabricated from generic issue operations: no generic close stands in
for a gate resolution, and nothing here creates a gate.

``GATE_ROUTES`` and ``STATE_ROUTES`` are resolved through :mod:`beadhive_core.routing`'s explicit
table (bh-l5sxi.1) rather than as bare literals: selecting each name through
:meth:`~beadhive_core.routing.RoutingTable.select_cli` fails at import time if the installed
matrix ever reclassifies one of these operations away from ``cli-compatibility`` — the day that
happens, this module's ports are the wrong seam, not a silently stale constant.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Literal, Protocol

from bd_api_v0_client.models import (
    AddCommentRequest,
    IssueDetails,
    IssuePatchBody,
    UpdateIssueRequest,
)
from bd_api_v0_client.types import UNSET
from beadhive_beads_client import (
    BeadsSession,
    IncompatibleService,
    IndeterminateWrite,
    ServiceProblem,
    SessionTimeout,
)
from beadhive_beads_client.service import ServiceError

from .gates import GateKind, classify_gate, reads_like_review, unmarked_security
from .routing import default_table

#: Operation-matrix rows the ports stand in for. Every one must stay a named CLI route; a test
#: fails if the installed matrix ever reclassifies one (the port would then be the wrong seam).
GATE_ROUTES = tuple(
    default_table().select_cli(name).name for name in ("work.gate.lookup", "work.gate.resolve")
)
STATE_ROUTES = tuple(default_table().select_cli(name).name for name in ("work.state.update",))

#: Capabilities a review session must negotiate before any read or write is attempted.
REVIEW_CAPABILITIES = frozenset(
    {
        "project.enforce",
        "issues.get",
        "issues.list",
        "ready.list",
        "issues.update",
        "issues.addComment",
    }
)

REVIEW_DIMENSION = "review"
CHANGES_REQUESTED = "changes-requested"
APPROVED = "approved"

# A batch review gate names every member after the group: `review <sha> batch <group>: a, b`.
_BATCH_MEMBERS = re.compile(r"review [0-9a-f]{7,40} batch [^:\n]+: (?P<members>[^\n]+)")
# How a bounce words the gate it closes (:meth:`ReviewCommands.bounce`), and the older spelling.
_REJECTION_PREFIXES = ("changes requested", "changes-requested")
_WARDEN_PREFIX = "warden/"
_RELEASER_PREFIX = "releaser/"

SelfReviewPolicy = Literal["hard", "advise"]


# ---- ports ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Gate:
    """One gate row as the compatibility route reports it."""

    id: str
    status: str
    description: str = ""
    reason: str = ""
    await_type: str = ""
    #: Why the store says it was closed: the FIRST close wins, so this names who closed it.
    close_reason: str = ""
    created_at: str = ""

    @property
    def is_open(self) -> bool:
        return self.status == "open"

    @property
    def kind(self) -> GateKind:
        return classify_gate(self.description, reason=self.reason, await_type=self.await_type)

    @property
    def is_review(self) -> bool:
        return self.kind == "review"

    @property
    def is_security(self) -> bool:
        return self.kind == "security"

    @property
    def is_release_hold(self) -> bool:
        return self.kind == "release-hold"

    @property
    def is_intake_hold(self) -> bool:
        return self.kind == "intake-hold"


class GateLookupFailed(RuntimeError):
    """The gate route could not list the gates naming a bead."""


class GateResolveFailed(RuntimeError):
    """The gate route refused or failed to resolve one gate."""

    def __init__(self, gate_id: str, exit_code: int = 1, detail: str = "") -> None:
        self.gate_id = gate_id
        self.exit_code = exit_code or 1
        super().__init__(detail or f"gate {gate_id} was not resolved")


class SessionUnavailable(RuntimeError):
    """The shell could not provide a Beads session for this hive (e.g. it cannot be served).

    Session factories raise it (or the client's ``ServiceError``) instead of starting a
    service: the core never owns ``bd serve``.
    """


class StateUpdateFailed(RuntimeError):
    """The state-dimension route did not record a transition."""

    def __init__(self, exit_code: int = 1, detail: str = "") -> None:
        self.exit_code = exit_code or 1
        super().__init__(detail or "state transition was not recorded")


class GateOperations(Protocol):
    """The only way this core reaches gates (``work.gate.lookup`` / ``work.gate.resolve``)."""

    def gates_for(self, bead: str) -> Sequence[Gate]:
        """Every gate — open and resolved — whose description names ``bead`` as a whole id.

        Raises :class:`GateLookupFailed` when the lookup itself fails; an empty result must mean
        "no gates", never "could not tell".
        """
        ...

    def resolve(self, gate_id: str, *, reason: str, actor: str) -> None:
        """Resolve one gate attributed to ``actor``; raise :class:`GateResolveFailed`."""
        ...


class StateOperations(Protocol):
    """Record a Beadhive state-dimension transition (``work.state.update``).

    The CLI route writes the transition event *and* the ``<dimension>:<value>`` label
    atomically; rework metrics and dispatch retry detection read those events, so the
    transition must not be reproduced as a bare HTTP label write.
    """

    def set_state(
        self, bead: str, dimension: str, value: str, *, reason: str, actor: str
    ) -> None: ...


class StateLabels(Protocol):
    """The two already-allowed writes :class:`CommentEventStates` records a transition with: the
    ``<dimension>:<value>`` label cache and a bead comment. Each write raises
    :class:`StateUpdateFailed` when it is refused or fails."""

    def labels(self, bead: str) -> Sequence[str]: ...

    def add_label(self, bead: str, label: str, *, actor: str) -> None: ...

    def remove_label(self, bead: str, label: str, *, actor: str) -> None: ...

    def add_comment(self, bead: str, text: str, *, actor: str) -> None: ...


#: The first line of a state-transition comment (:func:`state_event_comment`).
STATE_EVENT_MARKER = "bh:state-event"
_STATE_EVENT_HEAD = re.compile(
    rf"^{re.escape(STATE_EVENT_MARKER)} (?P<dimension>[a-z0-9_-]+)=(?P<value>[a-z0-9_-]+)$"
)
_EVENT_FIELD = re.compile(r"^(?P<name>Reason|Sha|Actor|At): ?(?P<value>.*)$")
_SUBMITTED_SHA = re.compile(r"\bsubmitted ([0-9a-f]{7,40})\b")


def state_event_comment(
    dimension: str, value: str, *, reason: str, actor: str, at: str, sha: str = ""
) -> str:
    """The comment text recording one ``<dimension>=<value>`` transition: the event ``bd
    set-state`` would write as a child event bead, carried by a comment instead.

    Its second line is the event bead's own title (``State change: review → pending``), so a
    reader that classifies event beads by title classifies the parsed comment identically
    (:func:`state_event_from_comment`)."""
    lines = [
        f"{STATE_EVENT_MARKER} {dimension}={value}",
        f"State change: {dimension} → {value}",
        f"Reason: {' '.join(reason.split())}",
    ]
    if sha:
        lines.append(f"Sha: {sha}")
    lines += [f"Actor: {actor}", f"At: {at}"]
    return "\n".join(lines)


def state_event_from_comment(comment: Mapping[str, object], bead: str = "") -> dict | None:
    """The event-bead-shaped row a state-transition comment records, or ``None`` for any other
    comment. Its ``title`` / ``description`` / ``created_at`` match what ``bd set-state`` writes
    on its event bead, so event readers take both sources alike; ``source`` is ``comment``."""
    text = str(comment.get("text") or "")
    head, _, rest = text.partition("\n")
    match = _STATE_EVENT_HEAD.match(head.strip())
    if match is None:
        return None
    dimension, value = match["dimension"], match["value"]
    fields: dict[str, str] = {}
    for line in rest.splitlines():
        found = _EVENT_FIELD.match(line.strip())
        if found and found["name"] not in fields:
            fields[found["name"]] = found["value"].strip()
    reason = fields.get("Reason", "")
    description = f"Set {dimension} to {value}" + (f"\n\nReason: {reason}" if reason else "")
    owner = str(comment.get("issue_id") or bead)
    return {
        "id": f"{owner}#comment-{comment.get('id') or ''}",
        "issue_type": "event",
        "source": "comment",
        "parent": owner,
        "title": f"State change: {dimension} → {value}",
        "description": description,
        "sha": fields.get("Sha", ""),
        "actor": fields.get("Actor", "") or str(comment.get("author") or ""),
        "created_at": fields.get("At", "") or str(comment.get("created_at") or ""),
        "status": "closed",
    }


def state_events_from_comments(comments: object, bead: str = "") -> list[dict]:
    """Every state-transition event in a ``bd comments <bead> --json`` result (``[]`` for
    anything that is not a list)."""
    if not isinstance(comments, list):
        return []
    events = (state_event_from_comment(row, bead) for row in comments if isinstance(row, Mapping))
    return [event for event in events if event is not None]


class CommentEventStates:
    """``StateOperations`` that records a transition WITHOUT ``bd set-state``: a
    ``<dimension>:<value>`` label swap plus a bead comment carrying the event (state, sha,
    actor, time, reason). bh-vx6qni.4, amendment 1.

    ``bd set-state`` writes its event as a CHILD event bead (``<bead>.N``): a child create, which
    no replica may make until frame-scoped child ids exist (gastownhall/beads#4796). A non-writer
    frame under ``open`` + ``work.integration.mode: shared`` therefore records review state with
    two writes it is already allowed: the label (which ``bd state`` reads) and the comment (which
    the event readers parse with :func:`state_event_from_comment`). The shell selects this port
    only there; a writer, and every other mode, keeps the set-state route.

    The writes run label add, stale-label removal, then the comment. When one fails, the writes
    already made are undone (best effort) before :class:`StateUpdateFailed` is raised, so a
    refused transition does not leave the bead reading the new state without its event."""

    def __init__(
        self,
        labels: StateLabels,
        *,
        clock: Callable[[], str],
        sha_of: Callable[[str], str] | None = None,
    ) -> None:
        self._labels = labels
        self._clock = clock
        self._sha_of = sha_of

    def set_state(self, bead: str, dimension: str, value: str, *, reason: str, actor: str) -> None:
        label = f"{dimension}:{value}"
        current = list(self._labels.labels(bead))
        # An approval never removes a rejection, whenever that rejection landed (bh-dglmiz).
        kept = {label}
        if (dimension, value) == (REVIEW_DIMENSION, APPROVED):
            kept.add(f"{REVIEW_DIMENSION}:{CHANGES_REQUESTED}")
        stale = [old for old in current if old.startswith(f"{dimension}:") and old not in kept]
        done: list[tuple[str, str]] = []
        try:
            if label not in current:
                self._labels.add_label(bead, label, actor=actor)
                done.append(("added", label))
            for old in stale:
                self._labels.remove_label(bead, old, actor=actor)
                done.append(("removed", old))
            text = state_event_comment(
                dimension,
                value,
                reason=reason,
                actor=actor,
                at=self._clock(),
                sha=self._sha(bead, reason),
            )
            self._labels.add_comment(bead, text, actor=actor)
        except StateUpdateFailed:
            self._undo(bead, done, actor)
            raise

    def _sha(self, bead: str, reason: str) -> str:
        """The reviewed commit: the submit reason's ``submitted <sha>``, else ``sha_of``."""
        submitted = _SUBMITTED_SHA.search(reason)
        if submitted:
            return submitted.group(1)
        if self._sha_of is None:
            return ""
        try:
            return self._sha_of(bead)
        except Exception:  # noqa: BLE001 - the sha is context for the event, never a refusal
            return ""

    def _undo(self, bead: str, done: Sequence[tuple[str, str]], actor: str) -> None:
        for step, label in reversed(done):
            try:
                if step == "added":
                    self._labels.remove_label(bead, label, actor=actor)
                else:
                    self._labels.add_label(bead, label, actor=actor)
            except StateUpdateFailed:
                pass


class ReviewObserver(Protocol):
    """Observer notification for completed review transitions and advisory policy hits."""

    def transition(self, name: str, attributes: Mapping[str, str]) -> None: ...

    def self_review_advised(self, *, bead: str, actor: str, author: str, policy: str) -> None: ...


class NullObserver:
    def transition(self, name: str, attributes: Mapping[str, str]) -> None:
        return None

    def self_review_advised(self, *, bead: str, actor: str, author: str, policy: str) -> None:
        return None


# ---- results -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Notice:
    """One operator-facing line; ``error`` routes it to stderr."""

    text: str
    error: bool = False


@dataclass(frozen=True)
class ReviewOutcome:
    action: str
    bead: str
    actor: str
    gates: tuple[str, ...] = ()
    notices: tuple[Notice, ...] = ()


class ReviewFailed(Exception):
    """A fail-closed refusal. ``notices`` carries every line to show, the error last."""

    def __init__(self, notices: Sequence[Notice], exit_code: int = 1) -> None:
        self.notices = tuple(notices)
        self.exit_code = exit_code or 1
        super().__init__(self.notices[-1].text if self.notices else "review failed")


@dataclass(frozen=True)
class ReviewPolicy:
    """Shell-resolved policy inputs (the core never reads config or environment)."""

    cli_name: str = "bh"
    self_review: SelfReviewPolicy = "hard"
    #: Record ``review:approved`` on every approval, not only when it clears a
    #: changes-requested bounce. The shell sets it where review state is a label swap plus a
    #: comment event (a non-writer frame under open + shared, bh-vx6qni.6), so the approval is
    #: an event and the stale ``review:pending`` label is swapped out with it.
    record_approval: bool = False
    #: Some host on this hive may record approvals (``record_approval``), so a bounce also
    #: removes ``review:approved``: whoever writes last, one side removes it (bh-dglmiz).
    shared_state: bool = False


SessionFactory = Callable[[], AbstractContextManager[BeadsSession]]


def is_warden(actor: str) -> bool:
    return actor.startswith(_WARDEN_PREFIX)


def is_releaser(actor: str) -> bool:
    return actor.startswith(_RELEASER_PREFIX)


def person_of(name: str) -> str:
    """The person part of a seat identity (``dev/alice`` -> ``alice``)."""
    return name.split("/", 1)[1] if "/" in name else name


def review_state(labels: Sequence[str]) -> str:
    """The ``review`` dimension value carried by the bead's ``review:<value>`` label. A rejection
    wins over any other value beside it (two writers' labels can both land)."""
    prefix = f"{REVIEW_DIMENSION}:"
    values = [label[len(prefix) :] for label in labels if label.startswith(prefix)]
    return CHANGES_REQUESTED if CHANGES_REQUESTED in values else next(iter(values), "")


def is_rejection_reason(reason: str) -> bool:
    """Whether a gate close reason (or a state event's reason) is a reviewer's bounce."""
    return reason.strip().lower().startswith(_REJECTION_PREFIXES)


def _gate_members(bead: str, gates: Sequence[Gate]) -> list[str]:
    """``bead``, then every other bead a batch review gate among ``gates`` names."""
    members = [bead]
    for gate in gates:
        for match in _BATCH_MEMBERS.finditer(gate.description):
            members += [name.strip() for name in match["members"].split(",") if name.strip()]
    return list(dict.fromkeys(members))


def _labels(issue: IssueDetails) -> list[str]:
    return [str(label) for label in issue.labels] if issue.labels is not UNSET else []


def _text(value: object) -> str:
    return "" if value is UNSET or value is None else str(value)


# ---- handlers ------------------------------------------------------------------------------


@dataclass
class _Run:
    """Notice accumulator for one command; ``fail`` raises with everything said so far."""

    notices: list[Notice] = field(default_factory=list)

    def say(self, text: str, *, error: bool = False) -> None:
        self.notices.append(Notice(text, error))

    def fail(self, text: str, exit_code: int = 1) -> ReviewFailed:
        return ReviewFailed([*self.notices, Notice(text, True)], exit_code)


class ReviewCommands:
    """Thin ``approve`` / ``bounce`` handlers.

    Every guard read (context, bead, gates) happens before the first mutation, so a context,
    lookup or transition refusal leaves nothing half-done. Writes run in a fixed order and stop
    at the first failure; an ambiguous write is reported, never replayed.

    A rejection wins over an approval in every order, on any route and from any host on one bead
    server (bh-dglmiz), without a lock. The write that decides is the bounce adding
    ``review:changes-requested``: ``approve`` never removes that label, so once it lands the bead
    is rejected. The bead's ``revision`` cannot guard this (bd does not move it on a label edit).
    ``approve`` reports the outcome from what it reads back: who closed each gate
    (``gate resolve`` succeeds on a closed gate), and the labels after its last write.
    """

    def __init__(
        self,
        open_session: SessionFactory,
        gates: GateOperations,
        states: StateOperations,
        *,
        observer: ReviewObserver | None = None,
        policy: ReviewPolicy | None = None,
    ) -> None:
        self._open_session = open_session
        self._gates = gates
        self._states = states
        self._observer = observer or NullObserver()
        self._policy = policy or ReviewPolicy()

    # -- approve --

    def approve(self, bead: str, actor: str) -> ReviewOutcome:
        run = _Run()
        self._require_actor(run, actor, "approve")
        with self._session(run) as session:
            issue = self._read_open(run, session, bead)
            gates = self._lookup(run, bead)
            open_review = [gate for gate in gates if gate.is_review and gate.is_open]
            cleared = self._clear_assurance_gate(run, bead, actor, gates, open_review)
            if cleared is not None:
                return cleared
            if not open_review:
                self._refuse_intake_hold(run, bead, gates)
                bounced = self._bounced_under(issue, gates)
                bounced += self._lookalikes(gates, self._policy.cli_name)
                raise run.fail(f"✗ no open review gate for {bead} — nothing to approve{bounced}")
            self._guard_human(run, bead, open_review)
            self._guard_self_review(run, bead, actor, _text(issue.assignee).strip())
            self._guard_not_rejected(run, bead, _labels(issue))
            resolved = self._resolve_all(run, bead, open_review, f"approved by {actor}", actor)
            already = self._confirm_approved(run, session, bead, actor, resolved)
            self._clear_review_state(run, session, bead, actor, record=not already)
            self._confirm_not_rejected(run, session, bead, actor, _gate_members(bead, open_review))
        if already:
            run.say(f"✓ {bead} was already {already} — nothing more to approve")
        else:
            self._observer.transition("approved", {"bh.review.gate": "human"})
            run.say(f"✓ approved {bead}: resolved review gate(s) {', '.join(resolved)} as {actor}")
        return ReviewOutcome("approve", bead, actor, tuple(resolved), tuple(run.notices))

    @staticmethod
    def _bounced_under(issue: IssueDetails, gates: Sequence[Gate]) -> str:
        """What a refusal for want of an open gate adds when a bounce is why there is none."""
        if review_state(_labels(issue)) not in ("pending", CHANGES_REQUESTED):
            return ""
        reviews = [g for g in gates if g.is_review]
        last = max((g.created_at for g in reviews), default="")
        newest = [g for g in reviews if g.created_at == last]
        # An earlier round's bounce does not count: a resubmit opened a newer gate since.
        if not newest or not all(is_rejection_reason(g.close_reason) for g in newest):
            return ""
        return f" (the review changed: gate {newest[-1].id}: {newest[-1].close_reason})"

    @staticmethod
    def _lookalikes(gates: Sequence[Gate], cli: str) -> str:
        """What a refusal for want of a review gate adds when an open gate only reads like one:
        which, why it is not one, and how it is closed (bh-ngsnbe)."""
        found = [
            gate
            for gate in gates
            if gate.is_open and gate.kind == "other" and reads_like_review(gate.description)
        ]
        said = ""
        marked = [g.id for g in found if unmarked_security(g.description, g.reason)]
        for gate_id in marked:
            said += (
                f" (open gate {gate_id} looks like a security gate but lacks the `security:` "
                "marker, so no approve closes it; a warden reads it and then closes it by hand "
                "through `bd`'s gate commands)"
            )
        ids = [g.id for g in found if g.id not in marked]
        if ids:
            resolve = f"`BH_BD_PASS_ENABLED=1 {cli} bd gate resolve <id>`"
            said += (
                f" (open gate(s) {', '.join(ids)} read like review gates but are not: the "
                f"reason is not exactly what `{cli} work submit` writes, so no approve closes "
                f"them; read each, then {resolve} once what it waits for is done)"
            )
        return said

    @staticmethod
    def _changed(run: _Run, bead: str, why: str) -> ReviewFailed:
        return run.fail(
            f"✗ {bead}: the review changed — {why}. Not approved; a rejected bead needs a "
            "resubmit before it can be approved."
        )

    def _guard_not_rejected(self, run: _Run, bead: str, labels: Sequence[str]) -> None:
        if review_state(labels) == CHANGES_REQUESTED:
            raise self._changed(run, bead, f"{bead} is review:{CHANGES_REQUESTED}")

    def _confirm_approved(
        self, run: _Run, session: BeadsSession, bead: str, actor: str, gate_ids: Sequence[str]
    ) -> str:
        """Read the resolved gates back. Refuses unless every one was closed by an approval, and
        returns the close reason when another approval closed them all, else ``""``.

        A gate is read as the issue it is, by id over the open session: the gate listing costs
        more with every gate the hive has ever had."""
        others = []
        for gate_id in gate_ids:
            row = self._read(run, session, gate_id)
            if _text(row.status) != "closed":
                raise run.fail(
                    f"✗ review gate {gate_id} for {bead} does not read back closed — outcome "
                    "unknown; read the gate before retrying"
                )
            reason = _text(row.close_reason).strip()
            if not reason.lower().startswith(APPROVED):
                why = f"gate {gate_id} was closed first: {reason or 'no reason recorded'}"
                raise self._changed(run, bead, why)
            if reason != f"approved by {actor}":
                others.append(reason)
        return others[0] if len(others) == len(gate_ids) else ""

    def _confirm_not_rejected(
        self,
        run: _Run,
        session: BeadsSession,
        bead: str,
        actor: str,
        members: Sequence[str],
    ) -> None:
        """The last store calls of an approval: no bead its gates cover has been rejected."""
        for member in members:
            labels = _labels(self._read(run, session, member))
            if review_state(labels) != CHANGES_REQUESTED:
                continue
            if f"{REVIEW_DIMENSION}:{APPROVED}" in _labels(self._read(run, session, bead)):
                self._drop_approved(run, session, bead, actor)
            raise self._changed(run, bead, f"{member} was bounced while it was being approved")

    def _drop_approved(self, run: _Run, session: BeadsSession, bead: str, actor: str) -> None:
        patch = IssuePatchBody(remove_labels=[f"{REVIEW_DIMENSION}:{APPROVED}"])
        request = UpdateIssueRequest(actor=actor, patch=patch)
        self._write(
            run, bead, "approved label cleanup", lambda: session.update_issue(bead, request)
        )

    def _clear_assurance_gate(
        self,
        run: _Run,
        bead: str,
        actor: str,
        gates: Sequence[Gate],
        open_review: Sequence[Gate],
    ) -> ReviewOutcome | None:
        """Resolve a warden-owned security gate or a releaser-owned release-hold gate.

        Handled when its owner is clearing it, or when it is the only thing left open — so a
        non-owner hits the owner-only refusal instead of a misleading "no review gate".
        """
        security = next((gate for gate in gates if gate.is_security and gate.is_open), None)
        if security is not None and (is_warden(actor) or not open_review):
            if not is_warden(actor):
                raise run.fail(
                    f"✗ security gate {security.id or '?'} is warden-only to resolve — "
                    f"{actor!r} is not a warden (warden/<name>).\n"
                    "  The security:* gate is the Assurance verdict (secret-scan / SBOM / "
                    "policy-as-code); it blocks the merge in parallel with review until a warden "
                    "clears it."
                )
            self._resolve_one(
                run,
                security,
                f"security cleared by {actor}",
                actor,
                f"✗ failed to resolve security gate {security.id} for {bead}",
            )
            self._observer.transition("security_cleared", {"bh.assurance.gate": "security"})
            run.say(f"✓ cleared {bead}: resolved security gate {security.id} as {actor}")
            return ReviewOutcome("approve", bead, actor, (security.id,), tuple(run.notices))
        hold = next((gate for gate in gates if gate.is_release_hold and gate.is_open), None)
        if hold is not None and (is_releaser(actor) or not open_review):
            if not is_releaser(actor):
                raise run.fail(
                    f"✗ release-hold gate {hold.id or '?'} is releaser-only to resolve — "
                    f"{actor!r} is not a releaser (releaser/<name>).\n"
                    "  The release-hold: gate holds a release:breaking change out of the current "
                    "release window; only the releaser seat clears it for merge."
                )
            self._resolve_one(
                run,
                hold,
                f"release-hold cleared by {actor}",
                actor,
                f"✗ failed to resolve release-hold gate {hold.id} for {bead}",
            )
            run.say(f"✓ cleared {bead}: resolved release-hold gate {hold.id} as {actor}")
            return ReviewOutcome("approve", bead, actor, (hold.id,), tuple(run.notices))
        return None

    def _refuse_intake_hold(self, run: _Run, bead: str, gates: Sequence[Gate]) -> None:
        """No seat resolves an ``intake-hold:`` gate through ``approve``.

        The hold keeps a bound report out of ``bd ready`` for the life of its delivery; only the
        intake module's held close resolves it, as bookkeeping. A warden or releaser is refused
        exactly like a developer, so the owner-only wording of the assurance gates never applies.
        """
        hold = next((gate for gate in gates if gate.is_intake_hold and gate.is_open), None)
        if hold is not None:
            raise run.fail(
                f"✗ intake-hold gate {hold.id or '?'} is not a seat's to resolve — no seat "
                f"(developer, warden, releaser, ...) can clear it with "
                f"`{self._policy.cli_name} work approve`.\n"
                "  The intake-hold: gate holds a bound report out of dispatch until its delivery "
                "completes; only the intake module's close resolves it."
            )

    def _guard_human(self, run: _Run, bead: str, open_review: Sequence[Gate]) -> None:
        non_human = next(
            (gate for gate in open_review if (gate.await_type or "human") != "human"), None
        )
        if non_human is not None:
            raise run.fail(
                f"✗ {bead}'s review gate is a {non_human.await_type} gate — resolve it through "
                f"its own channel (CI / PR merge), not `{self._policy.cli_name} work approve`"
            )

    def _guard_self_review(self, run: _Run, bead: str, actor: str, author: str) -> None:
        if not author or person_of(actor) != person_of(author):
            return
        policy = self._policy.self_review
        if policy != "advise":
            raise run.fail(
                f"✗ {bead}: self-review blocked — {actor!r} authored this bead "
                f"(as {author!r}); the reviewer cross-seat policy is `hard` (default). A "
                "different seat/person must approve; set "
                "`work.dispatch.reviewer_cross_seat: advise` to opt back into a warning."
            )
        self._observer.self_review_advised(bead=bead, actor=actor, author=author, policy=policy)
        run.say(
            f"⚠ {bead}: self-review — {actor!r} authored this bead (as {author!r}). "
            "Advisory only (reviewer cross-seat policy explicitly set to `advise`); the "
            "default `hard` policy would block this.",
            error=True,
        )

    def _clear_review_state(
        self, run: _Run, session: BeadsSession, bead: str, actor: str, *, record: bool
    ) -> None:
        """Record the approval, or drop stale ``review:*`` labels. Never removes
        ``review:changes-requested``: a bead carrying it is refused here.

        ``record`` is false when another approval closed the gates and owns that record. Re-reads
        the bead so the label update carries the revision current after the gate resolutions.
        """
        issue = self._read(run, session, bead)
        labels = _labels(issue)
        self._guard_not_rejected(run, bead, labels)
        if self._policy.record_approval:
            if record:
                self._set_state(run, bead, APPROVED, f"approved by {actor}", actor)
            return
        stale = [label for label in labels if label.startswith(f"{REVIEW_DIMENSION}:")]
        if not stale:
            return
        request = UpdateIssueRequest(
            actor=actor,
            patch=IssuePatchBody(remove_labels=stale),
            expected_version=issue.revision,
        )
        self._write(run, bead, "review label cleanup", lambda: session.update_issue(bead, request))

    # -- bounce --

    def bounce(self, bead: str, actor: str, reason: str = "") -> ReviewOutcome:
        run = _Run()
        self._require_actor(run, actor, "bounce")
        reason = reason.strip()
        feedback = f"changes requested by {actor}" + (f": {reason}" if reason else "")
        with self._session(run) as session:
            self._read_open(run, session, bead)
            open_review = [
                gate for gate in self._lookup(run, bead) if gate.is_review and gate.is_open
            ]
            if not open_review:
                run.say(
                    f"⚠ {bead}: no open review gate to resolve — recording the bounce anyway",
                    error=True,
                )
            resolved = self._resolve_all(run, bead, open_review, feedback, actor)
            self._set_state(
                run,
                bead,
                CHANGES_REQUESTED,
                feedback,
                actor,
                failure=f"✗ failed to set review state on {bead}",
            )
            if self._policy.shared_state:
                self._drop_approved(run, session, bead, actor)
            comment = AddCommentRequest(author=actor, text=feedback)
            self._write(run, bead, "feedback comment", lambda: session.add_comment(bead, comment))
        self._observer.transition("changes_requested", {"bh.review.gate": "human"})
        run.say(
            f"✓ bounced {bead} (review=changes-requested) as {actor} — developer picks it "
            f"up with `{self._policy.cli_name} work resume {bead}`"
        )
        return ReviewOutcome("bounce", bead, actor, tuple(resolved), tuple(run.notices))

    # -- shared steps --

    @staticmethod
    def _require_actor(run: _Run, actor: str, action: str) -> None:
        if not actor.strip():
            raise run.fail(f"✗ no actor identity resolved for {action} — pass --as <seat>/<name>")

    def _session(self, run: _Run) -> AbstractContextManager[BeadsSession]:
        try:
            return _Opened(self._open_session(), run)
        except (IncompatibleService, ServiceError, SessionUnavailable, OSError, ValueError) as exc:
            raise run.fail(f"✗ Beads service unavailable: {exc}") from exc

    def _read(self, run: _Run, session: BeadsSession, bead: str) -> IssueDetails:
        try:
            return session.get_issue(bead)
        except ServiceProblem as exc:
            if exc.problem.code == "not_found":
                raise run.fail(f"✗ no such bead: {bead}") from exc
            raise run.fail(f"✗ Beads refused reading {bead}: {exc}") from exc
        except (SessionTimeout, IncompatibleService, RuntimeError) as exc:
            raise run.fail(f"✗ could not read {bead} from Beads: {exc}") from exc

    def _read_open(self, run: _Run, session: BeadsSession, bead: str) -> IssueDetails:
        issue = self._read(run, session, bead)
        if _text(issue.status) == "closed":
            raise run.fail(f"✗ bead {bead} is closed")
        return issue

    def _lookup(self, run: _Run, bead: str) -> list[Gate]:
        try:
            return list(self._gates.gates_for(bead))
        except GateLookupFailed as exc:
            raise run.fail(f"✗ could not list gates for {bead}: {exc}") from exc

    def _resolve_one(self, run: _Run, gate: Gate, reason: str, actor: str, failure: str) -> None:
        try:
            self._gates.resolve(gate.id, reason=reason, actor=actor)
        except GateResolveFailed as exc:
            raise run.fail(
                f"{failure} — outcome unknown; read the gate before retrying", exc.exit_code
            ) from exc

    def _resolve_all(
        self, run: _Run, bead: str, gates: Sequence[Gate], reason: str, actor: str
    ) -> list[str]:
        """Resolve EVERY open review gate — never first-match a possibly stale duplicate."""
        resolved = []
        for gate in gates:
            failure = f"✗ failed to resolve review gate {gate.id} for {bead}"
            self._resolve_one(run, gate, reason, actor, failure)
            resolved.append(gate.id)
        return resolved

    def _set_state(
        self,
        run: _Run,
        bead: str,
        value: str,
        reason: str,
        actor: str,
        *,
        failure: str = "",
    ) -> None:
        try:
            self._states.set_state(bead, REVIEW_DIMENSION, value, reason=reason, actor=actor)
        except StateUpdateFailed as exc:
            text = failure or f"✗ failed to set review={value} on {bead}"
            raise run.fail(
                f"{text} — outcome unknown; read the bead before retrying", exc.exit_code
            ) from exc

    def _write(self, run: _Run, bead: str, what: str, call: Callable[[], object]) -> None:
        try:
            call()
        except IndeterminateWrite as exc:
            raise run.fail(
                f"✗ {what} on {bead}: outcome unknown — the write may have committed; read the "
                "bead before retrying (never replayed automatically)"
            ) from exc
        except ServiceProblem as exc:
            raise run.fail(f"✗ {what} on {bead} refused by Beads: {exc}") from exc
        except (SessionTimeout, IncompatibleService, RuntimeError) as exc:
            raise run.fail(
                f"✗ {what} on {bead} failed: {exc} — outcome unknown; read the bead before retrying"
            ) from exc


class _Opened(AbstractContextManager[BeadsSession]):
    """Enter a factory-made session, mapping a failed negotiation to a fail-closed refusal."""

    def __init__(self, manager: AbstractContextManager[BeadsSession], run: _Run) -> None:
        self._manager = manager
        self._run = run

    def __enter__(self) -> BeadsSession:
        try:
            return self._manager.__enter__()
        except (IncompatibleService, ServiceError, SessionUnavailable, OSError, ValueError) as exc:
            raise self._run.fail(f"✗ Beads service unavailable: {exc}") from exc

    def __exit__(self, *exc: object) -> bool | None:
        return self._manager.__exit__(*exc)  # type: ignore[arg-type]
