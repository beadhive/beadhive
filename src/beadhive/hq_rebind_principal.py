"""What a frame rebind does to the frame's SQL principal (bh-vjfwrc).

``sql_principal`` (:mod:`beadhive.hq_sql_signatures`) hashes every authority field but the
beadyard binding, ``config_revision`` included. ``bh hq authority rebind --frame`` moves only
``config_revision``, so it RENAMES the frame's principal. Everything keyed by the old name is
then orphaned: hq-service's registry route (every renewal, evidence post and registration is
refused ``unprovisioned_principal``) and the frame's Gateway binding (``hq-authn.json``).

The current answer is Option B. hq-service from the release carrying bh-hq-c9s carries the
frame's registry route (and its principal-keyed live rows) to the new principal in the
authority publication's own commit, reports it in the plan summary as ``routes_carried``, and
refuses ``rebind_would_orphan_route`` (409) when it cannot. Re-running the frame rebind repairs
a route an earlier rebind orphaned. The principal still changes, so the operator re-points the
frame's Gateway binding to ``principal_after``. Option C (mint the principal once at admission
and carry it, so a rebind never renames it) is planned as bh-fkuzyn.

This module only computes and words that; the api operator path
(:mod:`beadhive.hq_api_operator`) and the SQL route (:class:`beadhive.hq_control_plane.
SqlControlPlane`) act on it. Against an hq-service whose plan carries no ``routes_carried``
(older than bh-hq-c9s), and always on the direct-SQL route (its real fix is bh-hdx4c7), a
principal-changing frame rebind is refused instead of orphaning the frame.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: The hq-service change a principal-changing frame rebind needs (bh-hq-c9s; the first
#: hq-service release after v0.1.7 that carries it).
SERVICE_FIX = "bh-hq-c9s"
#: The SQL-route follow-up that will carry the route there too.
SQL_FIX = "bh-hdx4c7"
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


def state_moves(before: Any, after: Any, frame: str) -> list[dict[str, Any]]:
    """Per granted slot whose principal differs between two authority states:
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


def plan_change(plan: Mapping[str, Any], frame: str) -> dict[str, Any]:
    """What an hq-service frame rebind plan does to the frame's principal.

    ``principal_after`` is computed from the plan's record (the next authority). The record
    is the NEXT state only, so ``principal_before`` is the same authority with the summary's
    ``config_revision_before`` (a rebind moves nothing else; hq-service reports the first
    granted slot's revision, so a candidate on another revision is judged by it, which can only
    over-report a change). Where the service lists the slot in ``routes_carried`` its
    ``principal_before`` (the route's actual principal) wins: it also covers a route an earlier
    rebind already orphaned, whose grant revision no longer moves.

    ``carries_routes`` is whether the plan reports ``routes_carried`` at all (hq-service with
    bh-hq-c9s always does on a frame rebind, an empty list when nothing moves)."""
    summary = plan.get("summary") if isinstance(plan.get("summary"), Mapping) else {}
    record = plan.get("record") if isinstance(plan.get("record"), Mapping) else {}
    carried = summary.get("routes_carried")
    carries = isinstance(carried, list)
    by_slot = {entry.get("slot"): entry for entry in (carried or []) if isinstance(entry, Mapping)}
    revision_before = summary.get("config_revision_before")
    slots = []
    for slot, authority in _authorities(record.get("state"), frame).items():
        after = principal_of(authority)
        if slot in by_slot and by_slot[slot].get("principal_before"):
            before = str(by_slot[slot]["principal_before"])
        elif isinstance(revision_before, str) and revision_before:
            before = principal_of({**authority, "config_revision": revision_before})
        else:
            before = None  # the service did not say: treat as a change
        served_after = by_slot.get(slot, {}).get("principal_after")
        slots.append(
            {
                "slot": slot,
                "principal_before": before,
                "principal_after": after,
                "changes": before != after,
                "route_carried": slot in by_slot,
                "service_principal_after": served_after,
            }
        )
    first = slots[0] if slots else {}
    changes = any(entry["changes"] for entry in slots)
    change = {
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
    change["gateway_binding"] = gateway_repoint(change) if changes and carries else None
    change["apply_refused"] = orphan_refusal(frame, change) if changes and not carries else None
    change["_disagreement"] = [
        entry
        for entry in slots
        if entry["service_principal_after"] not in (None, entry["principal_after"])
    ]
    return change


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
        f"routes_carried: it predates {SERVICE_FIX}, so the frame's registry route would stay "
        "under the old principal and every renewal and publish-registration would be refused "
        f"unprovisioned_principal. Upgrade hq-service to the release carrying {SERVICE_FIX} "
        "(after v0.1.7), then run the rebind again (and re-point the frame's Gateway binding "
        f"to the new principal). Nothing was written."
    )


def sql_refusal(frame: str, moves: list[Mapping[str, Any]]) -> str:
    """The direct-SQL route's refusal of a principal-changing frame rebind (guard only)."""
    pairs = ", ".join(
        f"{move['slot']} {move['principal_before']} -> {move['principal_after']}" for move in moves
    )
    return (
        f"{ORPHAN_CODE}: rebind --frame {frame} would rename the frame's SQL principal "
        f"({pairs}; sql_principal hashes config_revision) and leave its registry route under "
        f"the old one, orphaning the frame. The direct-SQL route cannot carry the route yet "
        f"({SQL_FIX}). Where the fleet runs hq-service, rebind the frame from an hq.route: api "
        f"operator host against one carrying {SERVICE_FIX}, then re-point the frame's Gateway "
        "binding; otherwise the grant stays on its revision until "
        f"{SQL_FIX} lands. Nothing was changed."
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
            f"this hq-service's plan reports no routes_carried (it predates {SERVICE_FIX}): a "
            "route an earlier frame rebind orphaned is not repaired by it"
        )
    return lines


def caveat(route: str) -> str:
    """The qualification every ``hive_policy_bound`` repair hint carries (bh-vjfwrc)."""
    base = (
        "the frame rebind renames the frame's SQL principal (sql_principal hashes "
        f"config_revision): it needs hq-service carrying {SERVICE_FIX} (bh refuses the apply "
        "against an older one) and afterwards a re-point of the frame's Gateway binding "
        f"({GATEWAY_BINDING}) to the new principal; preview both principals with "
        "`bh hq authority rebind --plan --frame <frame>`"
    )
    if route == "sql":
        return (
            f"{base}. On the direct-SQL route bh refuses a principal-changing frame rebind "
            f"({SQL_FIX}): where the fleet runs hq-service, run it from an hq.route: api "
            "operator host"
        )
    return base
