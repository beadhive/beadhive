"""What a frame rebind does to the frame's SQL principal (bh-vjfwrc).

``sql_principal`` (:mod:`beadhive.hq_sql_signatures`) hashes every authority field but the
beadyard binding, ``config_revision`` included. ``bh hq authority rebind --frame`` moves only
``config_revision``, so it RENAMES the frame's principal. Everything keyed by the old name is
then orphaned: hq-service's registry route (every renewal, evidence post and registration is
refused ``unprovisioned_principal``) and the frame's Gateway binding (``hq-authn.json``).

The current answer is Option B. hq-service v0.1.8 (bh-hq-c9s) carries the
frame's registry route (and its principal-keyed live rows) to the new principal in the
authority publication's own commit, reports it in the plan summary as ``routes_carried``, and
refuses ``rebind_would_orphan_route`` (409) when it cannot. Re-running the frame rebind repairs
a route an earlier rebind orphaned. The principal still changes, so the operator re-points the
frame's Gateway binding to ``principal_after``. Option C (mint the principal once at admission
and carry it, so a rebind never renames it) is planned as bh-fkuzyn.

This module only computes and words that for the api operator path
(:mod:`beadhive.hq_api_operator`). Against an hq-service whose plan carries no
``routes_carried`` (older than v0.1.8, bh-hq-c9s), a principal-changing frame rebind is refused
instead of orphaning the frame.

On the direct-SQL route (bh-hdx4c7) bh itself uses the derived name only once, to name the
account, registry row and session/evidence tables provisioned at admission. Afterwards the frame
logs in as that account and its registry row is found by the authenticated account and matched
to the grant by incarnation (frame, holder, instance, epoch, key). But hq-service fronts the same
registry and keys a frame by the derived name, and ``hq.route`` is per host, so the SQL route
refuses a principal-changing frame rebind (:func:`sql_refusal`) unless the operator asserts
with ``BH_HQ_REBIND_SQL_ONLY_FLEET=1`` that no frame of the HQ is served through hq-service. A
frame rebound that way keeps its provisioned principal, which then differs from the derived one:
it cannot move to ``hq.route: api`` until bh-fkuzyn
(:meth:`beadhive.hq_control_plane.SqlControlPlane._refuse_principal_move`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

#: The hq-service change a principal-changing frame rebind needs, and its release.
SERVICE_FIX = "bh-hq-c9s"
SERVICE_RELEASE = "v0.1.8"
#: The SQL-route fix: with the opt-in a frame rebind keeps its provisioned principal.
SQL_FIX = "bh-hdx4c7"
#: The direct-SQL route's opt-in asserting no frame of the HQ is served through hq-service.
#: An environment variable, not a CLI flag, so the published wire catalog is unchanged in a
#: patch release; set it on the one rebind invocation.
SQL_ONLY_ENV = "BH_HQ_REBIND_SQL_ONLY_FLEET"
SQL_ONLY_FLAG = f"{SQL_ONLY_ENV}=1"
#: The follow-up that stops a rebind from renaming the principal at all.
MINT_ONCE = "bh-fkuzyn"
#: hq-service's refusal when it cannot carry the route (``conformance/operator/v1``).
ORPHAN_CODE = "rebind_would_orphan_route"
#: The Gateway's binding file, keyed by principal.
GATEWAY_BINDING = "hq-authn.json"

SLOTS = ("active", "candidate")


def principal_of(authority: Mapping[str, Any]) -> str:
    """The SQL principal ``authority`` (a grant's ``authority`` mapping) derives, exactly as
    the frame, the plane and hq-service (``store/principal.go``) compute it."""
    from .hq_framelease_contracts import ObservationAuthority
    from .hq_sql_signatures import sql_principal

    fields = ObservationAuthority.__dataclass_fields__
    return sql_principal(
        ObservationAuthority(**{key: authority[key] for key in fields if key in authority})
    )


def _authorities(state: Any, frame: str) -> dict[str, Mapping[str, Any]]:
    """``{slot: authority}`` of ``frame``'s granted slots in an authority ``state``."""
    try:
        entry = (state.get("frames") or {}).get(frame) or {}
    except AttributeError:
        return {}
    out = {}
    for slot in SLOTS:
        grant = entry.get(slot) if isinstance(entry, Mapping) else None
        authority = grant.get("authority") if isinstance(grant, Mapping) else None
        if isinstance(authority, Mapping):
            out[slot] = authority
    return out


def sql_only_fleet_opted_in() -> bool:
    """Whether :data:`SQL_ONLY_ENV` is set truthy (``1``/``true``/``yes``/``on``)."""
    import os

    return os.environ.get(SQL_ONLY_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def state_moves(before: Any, after: Any, frame: str) -> list[dict[str, Any]]:
    """Per granted slot whose derived principal differs between two authority states:
    ``{slot, principal_before, principal_after}``. Both states are known exactly (the SQL
    route builds the next state itself)."""
    old, new = _authorities(before, frame), _authorities(after, frame)
    moves = []
    for slot, authority in new.items():
        if slot not in old:
            continue
        was, now = principal_of(old[slot]), principal_of(authority)
        if was != now:
            moves.append({"slot": slot, "principal_before": was, "principal_after": now})
    return moves


def plan_change(
    plan: Mapping[str, Any],
    frame: str,
    *,
    current: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """What an hq-service frame rebind plan does to the frame's principal.

    ``principal_after`` is computed per granted slot from the plan's record (the NEXT
    authority). The record carries no before-state, so each slot's ``principal_before`` is,
    in order:

    1. the slot's ``routes_carried`` entry (the route's actual principal; it also covers a
       route an earlier rebind already orphaned, whose grant revision no longer moves);
    2. for the FIRST granted slot (active, else candidate), the same authority with the
       summary's ``config_revision_before``, which hq-service reports for exactly that slot
       (``store/operator.go`` ``rebind``: ``records[0]``);
    3. for any other slot, the slot in the CURRENT authority: ``current()`` (called at most
       once, only then) returns the authority state at the plan's head, or ``None`` when it
       cannot be read there;
    4. otherwise unknown (``None``), which counts as a change.

    So a candidate on an older revision while the active is already on the target is judged
    by its own current revision, never by the active's.

    ``carries_routes`` is whether the plan reports ``routes_carried`` at all (hq-service
    v0.1.8, bh-hq-c9s, always does on a frame rebind: an empty list when nothing moves).
    ``apply_refused`` is set when the apply must not go ahead: the principal changes (or may)
    and the service does not carry routes (:func:`orphan_refusal`), or the service would carry
    a route to another principal than bh derives (:func:`disagreement_refusal`). Against a
    service that does not carry routes this also refuses a slot that has no route to orphan
    (a candidate not yet admitted): bh cannot see the registry, and over-refusing is safe."""
    summary = plan.get("summary") if isinstance(plan.get("summary"), Mapping) else {}
    record = plan.get("record") if isinstance(plan.get("record"), Mapping) else {}
    carried = summary.get("routes_carried")
    carries = isinstance(carried, list)
    by_slot = {entry.get("slot"): entry for entry in (carried or []) if isinstance(entry, Mapping)}
    revision_before = summary.get("config_revision_before")
    read: list[Any] = []

    def current_slot(slot):
        if not read:
            read.append(current() if current is not None else None)
        return _authorities(read[0], frame).get(slot)

    slots = []
    for index, (slot, authority) in enumerate(_authorities(record.get("state"), frame).items()):
        after = principal_of(authority)
        was = current_slot(slot) if index and slot not in by_slot else None
        if slot in by_slot and by_slot[slot].get("principal_before"):
            before = str(by_slot[slot]["principal_before"])
        elif index == 0 and isinstance(revision_before, str) and revision_before:
            before = principal_of({**authority, "config_revision": revision_before})
        elif was is not None:
            before = principal_of(was)
        else:
            before = None  # not shown exactly: treat as a change
        slots.append(
            {
                "slot": slot,
                "principal_before": before,
                "principal_after": after,
                "changes": before != after,
                "service_principal_after": by_slot.get(slot, {}).get("principal_after"),
            }
        )
    first = slots[0] if slots else {}
    changes = any(entry["changes"] for entry in slots)
    change: dict[str, Any] = {
        "principal_before": first.get("principal_before"),
        "principal_after": first.get("principal_after"),
        "principal_changes": changes,
        "principal_slots": [
            {key: entry[key] for key in ("slot", "principal_before", "principal_after", "changes")}
            for entry in slots
        ],
        "carries_routes": carries,
        "routes_carried": list(carried) if carries else None,
    }
    disagreeing = [
        entry
        for entry in slots
        if entry["service_principal_after"] not in (None, entry["principal_after"])
    ]
    if disagreeing:
        refused = disagreement_refusal(frame, disagreeing[0])
    elif changes and not carries:
        refused = orphan_refusal(frame, change)
    else:
        refused = None
    change["apply_refused"] = refused
    change["gateway_binding"] = gateway_repoint(change) if changes and not refused else None
    return change


def disagreement_refusal(frame: str, entry: Mapping[str, Any]) -> str:
    """hq-service would carry a route to another principal than the rebound grant derives in
    bh: the Gateway re-point bh would ask for would be wrong, so the apply is refused."""
    return (
        f"rebind --frame {frame} refused: hq-service would carry the {entry['slot']} route to "
        f"{entry['service_principal_after']}, but the rebound grant derives "
        f"{entry['principal_after']} here (sql_principal); nothing was written"
    )


def applied_notes(frame: str, change: Mapping[str, Any] | None) -> list[str]:
    """What an operator must see after a frame rebind APPLIED (stderr), whether or not they ran
    ``--plan`` first: the rename and the Gateway re-point it needs now."""
    if not change or not change.get("principal_changes"):
        return []
    pairs = ", ".join(
        f"{entry['slot']} {entry['principal_before'] or '(unknown)'} -> {entry['principal_after']}"
        for entry in change.get("principal_slots") or []
        if entry.get("changes")
    )
    return [
        f"frame {frame}: its SQL principal changed ({pairs}); hq-service carried its registry "
        f"route. Re-point the frame's Gateway binding ({GATEWAY_BINDING}) to "
        f"{change.get('principal_after')} now, or its calls are not authenticated as its "
        "principal."
    ]


def gateway_repoint(change: Mapping[str, Any]) -> str:
    """The operator's follow-up to a principal-changing frame rebind under Option B."""
    pairs = ", ".join(
        f"{entry['principal_before'] or '(unknown)'} -> {entry['principal_after']}"
        for entry in change.get("principal_slots") or []
        if entry.get("changes")
    )
    return (
        f"the frame's SQL principal changes ({pairs}): sql_principal hashes config_revision. "
        f"hq-service carries the frame's registry route to the new principal "
        f"(routes_carried), but the Gateway binding is keyed by principal: after the apply, "
        f"re-point the frame's Gateway binding ({GATEWAY_BINDING}) to "
        f"{change.get('principal_after')}, or the frame's calls are not authenticated as its "
        f"principal. ({MINT_ONCE} will stop a rebind from renaming the principal.)"
    )


def orphan_refusal(frame: str, change: Mapping[str, Any]) -> str:
    """The refusal of a principal-changing frame rebind against an hq-service that does not
    carry routes (its plan has no ``routes_carried``)."""
    return (
        f"rebind --frame {frame} refused: it would rename the frame's SQL principal "
        f"{change.get('principal_before') or '(unknown)'} -> {change.get('principal_after')} "
        "(sql_principal hashes config_revision), and this hq-service's plan reports no "
        f"routes_carried: it predates hq-service {SERVICE_RELEASE} ({SERVICE_FIX}), so the "
        "frame's registry route would stay "
        "under the old principal and every renewal and publish-registration would be refused "
        f"unprovisioned_principal. Upgrade hq-service to {SERVICE_RELEASE} or later "
        f"({SERVICE_FIX}), then run the rebind again (and re-point the frame's Gateway binding "
        f"to the new principal). Nothing was written."
    )


def sql_refusal(frame: str, moves: list[Mapping[str, Any]]) -> str:
    """The direct-SQL route's refusal of a principal-changing frame rebind without
    :data:`SQL_ONLY_FLAG` (bh-hdx4c7)."""
    pairs = ", ".join(
        f"{move['slot']} {move['principal_before']} -> {move['principal_after']}" for move in moves
    )
    return (
        f"{ORPHAN_CODE}: rebind --frame {frame} would change the SQL principal the frame's grant "
        f"derives ({pairs}; sql_principal hashes config_revision). hq-service keys a frame by "
        "that name, so if this frame is served through hq-service (hq.route: api) the rebind "
        "would orphan its registry route. Where the fleet runs hq-service, rebind the frame "
        f"from an hq.route: api operator host against hq-service {SERVICE_RELEASE} or later "
        f"({SERVICE_FIX}), then re-point the frame's Gateway binding. If no frame of this HQ is "
        f"served through hq-service, re-run it with {SQL_ONLY_FLAG} set: the frame keeps its "
        "provisioned SQL account, registry route and session tables, but cannot move to "
        f"hq.route: api until {MINT_ONCE}. Nothing was changed."
    )


def plan_notes(change: Mapping[str, Any] | None) -> list[str]:
    """Plain-language lines for ``rebind --plan --frame`` (printed to stderr)."""
    if not change:
        return []
    lines = []
    if change.get("apply_refused"):
        lines.append(str(change["apply_refused"]))
    elif change.get("gateway_binding"):
        lines.append(str(change["gateway_binding"]))
    elif not change.get("carries_routes"):
        lines.append(
            "this hq-service's plan reports no routes_carried (it predates hq-service "
            f"{SERVICE_RELEASE}, {SERVICE_FIX}): a "
            "route an earlier frame rebind orphaned is not repaired by it"
        )
    return lines


def caveat(route: str) -> str:
    """The qualification every ``hive_policy_bound`` repair hint carries (bh-vjfwrc)."""
    if route == "sql":
        return (
            "the frame rebind changes the SQL principal the frame's grant derives "
            "(sql_principal hashes config_revision). On the direct-SQL route bh refuses it "
            f"unless {SQL_ONLY_FLAG} asserts no frame of this HQ is served through hq-service "
            f"({SQL_FIX}); the frame then keeps its provisioned SQL account and registry route, "
            f"but cannot move to hq.route: api until {MINT_ONCE}. Where the fleet runs "
            "hq-service, rebind from an hq.route: api operator host instead (hq-service "
            f"{SERVICE_RELEASE} or later, {SERVICE_FIX}) and re-point the frame's Gateway "
            f"binding ({GATEWAY_BINDING})"
        )
    return (
        "the frame rebind renames the frame's SQL principal (sql_principal hashes "
        f"config_revision): it needs hq-service {SERVICE_RELEASE} or later ({SERVICE_FIX}; "
        "bh refuses the apply "
        "against an older one) and afterwards a re-point of the frame's Gateway binding "
        f"({GATEWAY_BINDING}) to the new principal; preview both principals with "
        "`bh hq authority rebind --plan --frame <frame>`"
    )
