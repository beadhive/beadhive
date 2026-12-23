"""What a frame rebind does to the frame's SQL principal (bh-vjfwrc, bh-fkuzyn).

``sql_principal`` (:mod:`beadhive.hq_sql_signatures`) hashes every authority field but the
beadyard binding, ``config_revision`` included. ``bh hq authority rebind --frame`` moves only
``config_revision``, so it changes the name the grant DERIVES. Whether the frame's actual
principal changes depends on hq-service:

* **v0.1.9 and later (bh-hq-2n6v, "mint once"):** the principal is minted once, when the
  incarnation is registered, and every read resolves it from ``hq_principal_registry`` by the
  incarnation key (frame, holder, instance, epoch, signer). A frame rebind renames nothing and
  writes no route; the plan summary lists ``principals_kept`` ``[{slot, epoch, principal}]`` and
  no ``routes_carried``. No Gateway binding changes. bh frames from 0.44.2 (bh-fkuzyn) take
  their principal from ``GET /eligibility`` (:mod:`beadhive.hq_frame_grant`); an older frame
  re-derives it and is refused ``unprovisioned_principal`` once its grant moves, so every frame
  runs 0.44.2 or later before a principal-changing frame rebind is applied.
* **v0.1.8 (bh-hq-c9s, Option B):** the rebind carries the frame's registry route (and its
  principal-keyed live rows) to the re-derived name in the publication's own commit, reports it
  as ``routes_carried`` and refuses ``rebind_would_orphan_route`` (409) when it cannot. The
  principal changes, so the operator re-points the frame's Gateway binding to
  ``principal_after``.
* **older:** the route stays under the old name and the frame is orphaned, so bh refuses a
  principal-changing frame rebind against a plan with neither field.

This module computes and words that for the api operator path (:mod:`beadhive.hq_api_operator`).

On the direct-SQL route (bh-hdx4c7) bh itself uses the derived name only once, to name the
account, registry row and session/evidence tables provisioned at admission. Afterwards the frame
logs in as that account and its registry row is found by the authenticated account and matched
to the grant by incarnation (frame, holder, instance, epoch, key). That is the registry read
hq-service v0.1.9 does too. But an SQL operator host cannot tell which hq-service (if any) fronts
the registry, nor which bh its api frames run, and v0.1.8 or a pre-0.44.2 frame keys a frame by
the derived name. So the SQL route still refuses a principal-changing frame rebind
(:func:`sql_refusal`) unless the operator asserts with ``BH_HQ_REBIND_SQL_ONLY_FLEET=1`` that no
frame of the HQ is served through hq-service. A frame rebound that way keeps its provisioned
principal, which then differs from the derived one: it can move to ``hq.route: api`` only against
hq-service v0.1.9 or later, with bh 0.44.2 or later on the frame.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

#: The hq-service change that keeps the principal through a frame rebind, and its release.
KEEP_FIX = "bh-hq-2n6v"
KEEP_RELEASE = "v0.1.9"
#: The hq-service change that carries the route to a renamed principal (Option B), and its
#: release.
SERVICE_FIX = "bh-hq-c9s"
SERVICE_RELEASE = "v0.1.8"
#: The SQL-route fix: with the opt-in a frame rebind keeps its provisioned principal.
SQL_FIX = "bh-hdx4c7"
#: The direct-SQL route's opt-in asserting no frame of the HQ is served through hq-service.
#: An environment variable, not a CLI flag, so the published wire catalog is unchanged in a
#: patch release; set it on the one rebind invocation.
SQL_ONLY_ENV = "BH_HQ_REBIND_SQL_ONLY_FLEET"
SQL_ONLY_FLAG = f"{SQL_ONLY_ENV}=1"
#: The bh change whose frames take their principal from hq-service, and its release.
MINT_ONCE = "bh-fkuzyn"
FRAME_CLIENT = "bh 0.44.2"
#: hq-service v0.1.8's refusal when it cannot carry the route (``conformance/operator/v1``).
#: Retired in v0.1.9, which never moves a route.
ORPHAN_CODE = "rebind_would_orphan_route"
#: The direct-SQL route's own refusal code (:func:`sql_refusal`); bh's, not hq-service's.
SQL_CODE = "rebind_changes_derived_principal"
#: The Gateway's binding file, keyed by principal.
GATEWAY_BINDING = "hq-authn.json"

SLOTS = ("active", "candidate")

#: What an operator host on ``hq.route: api`` also needs for a rebind (or any other operator
#: mutation): the Gateway binds the operator routes to the operator kind, so the call must
#: present the operator's client certificate, not the host's own (bh-vu6vpc).
OPERATOR_CLIENT_CERT = (
    "on an hq.route: api operator host the rebind must also present the operator's mTLS "
    "client certificate: set hq.api.operator_cert and hq.api.operator_key (absolute PEM paths) "
    "in that host's config, or it presents the host's own hq.api.client_cert and the Gateway "
    'answers 403 "principal is not bound to this route"'
)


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

    A plan whose summary lists ``principals_kept`` (hq-service v0.1.9, bh-hq-2n6v: a list,
    empty when no slot is routed yet) keeps the frame's principal: see :func:`kept_change`.
    Otherwise the principal follows the name the grant derives (v0.1.8 and older).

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
    and the service neither keeps principals nor carries routes (:func:`orphan_refusal`), or
    the service would carry a route to another principal than bh derives
    (:func:`disagreement_refusal`). Against such an old service this also refuses a slot that
    has no route to orphan (a candidate not yet admitted): bh cannot see the registry, and
    over-refusing is safe."""
    summary = plan.get("summary") if isinstance(plan.get("summary"), Mapping) else {}
    record = plan.get("record") if isinstance(plan.get("record"), Mapping) else {}
    carried = summary.get("routes_carried")
    carries = isinstance(carried, list)
    if isinstance(summary.get("principals_kept"), list):
        return kept_change(summary, record, frame)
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
        "keeps_principals": False,
        "principals_kept": None,
        "derived_moves": [],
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


def kept_change(
    summary: Mapping[str, Any], record: Mapping[str, Any], frame: str
) -> dict[str, Any]:
    """:func:`plan_change` against hq-service v0.1.9 or later (bh-hq-2n6v): the plan lists
    ``principals_kept`` ``[{slot, epoch, principal}]``, the registered principal of each routed
    slot, which the rebind keeps. Nothing is renamed and no Gateway binding changes, so the
    apply is not refused for a principal change and no re-point is advised.

    A routed slot's ``principal_before`` and ``principal_after`` are its kept principal. A slot
    the summary does not list has no route yet (a candidate not yet registered): it is minted
    under the grant it registers with, so its ``principal_after`` is the name the rebound grant
    derives and its ``principal_before`` is unknown (``None``); that is no change either.

    ``derived_moves`` lists each kept slot whose rebound grant DERIVES another name than its
    kept principal: harmless to a frame on bh 0.44.2 or later (bh-fkuzyn), which takes its
    principal from hq-service, but a frame on an older bh re-derives it and is refused
    ``unprovisioned_principal`` (:func:`kept_notes`). A kept entry at another epoch than the
    slot's grant is not this incarnation's, and refuses the apply."""
    kept = [entry for entry in summary["principals_kept"] if isinstance(entry, Mapping)]
    by_slot = {entry.get("slot"): entry for entry in kept if entry.get("principal")}
    carried = summary.get("routes_carried")
    slots, moves, refused = [], [], None
    for slot, authority in _authorities(record.get("state"), frame).items():
        derived = principal_of(authority)
        entry = by_slot.get(slot)
        principal = str(entry["principal"]) if entry else None
        if entry and entry.get("epoch") != authority.get("epoch") and refused is None:
            refused = (
                f"rebind --frame {frame} refused: hq-service would keep the {slot} principal "
                f"{principal} of epoch {entry.get('epoch')}, but the rebound {slot} grant is at "
                f"epoch {authority.get('epoch')}; nothing was written"
            )
        if principal is not None and principal != derived:
            moves.append({"slot": slot, "principal": principal, "derived_principal": derived})
        slots.append(
            {
                "slot": slot,
                "principal_before": principal,
                "principal_after": principal or derived,
                "changes": False,
            }
        )
    first = slots[0] if slots else {}
    return {
        "principal_before": first.get("principal_before"),
        "principal_after": first.get("principal_after"),
        "principal_changes": False,
        "principal_slots": slots,
        "carries_routes": isinstance(carried, list),
        "routes_carried": list(carried) if isinstance(carried, list) else None,
        "keeps_principals": True,
        "principals_kept": [dict(entry) for entry in kept],
        "derived_moves": moves,
        "apply_refused": refused,
        "gateway_binding": None,
    }


def disagreement_refusal(frame: str, entry: Mapping[str, Any]) -> str:
    """hq-service would carry a route to another principal than the rebound grant derives in
    bh: the Gateway re-point bh would ask for would be wrong, so the apply is refused."""
    return (
        f"rebind --frame {frame} refused: hq-service would carry the {entry['slot']} route to "
        f"{entry['service_principal_after']}, but the rebound grant derives "
        f"{entry['principal_after']} here (sql_principal); nothing was written"
    )


def kept_notes(frame: str, change: Mapping[str, Any]) -> list[str]:
    """What an operator must know about a frame rebind hq-service keeps the principal through
    (v0.1.9, bh-hq-2n6v): nothing to re-point, but when the rebound grant derives another name,
    every frame must already run bh 0.44.2 or later (bh-fkuzyn)."""
    kept = ", ".join(
        f"{entry['slot']} {entry['principal_before']}"
        for entry in change.get("principal_slots") or []
        if entry.get("principal_before")
    )
    lines = [
        f"frame {frame}: hq-service keeps the frame's SQL principal through this rebind "
        f"({kept or 'no slot is registered yet'}; hq-service {KEEP_RELEASE}, {KEEP_FIX}): no "
        f"registry route moves and the frame's Gateway binding ({GATEWAY_BINDING}) stays as it is"
    ]
    moves = change.get("derived_moves") or []
    if moves:
        pairs = ", ".join(
            f"{move['slot']} {move['principal']} -> {move['derived_principal']}" for move in moves
        )
        lines.append(
            f"frame {frame}: the rebound grant derives another name than the kept principal "
            f"({pairs}; sql_principal hashes config_revision). A frame on {FRAME_CLIENT} or later "
            f"({MINT_ONCE}) takes its principal from hq-service and is unaffected; a frame on an "
            "older bh re-derives the name and is refused unprovisioned_principal on every "
            f"renewal until it is upgraded. Upgrade every frame to {FRAME_CLIENT} or later "
            "before applying such a rebind"
        )
    return lines


def applied_notes(frame: str, change: Mapping[str, Any] | None) -> list[str]:
    """What an operator must see after a frame rebind APPLIED (stderr), whether or not they ran
    ``--plan`` first: the rename and the Gateway re-point it needs now (v0.1.8), or that the
    principal was kept (v0.1.9) and which frames that still affects."""
    if not change:
        return []
    if change.get("keeps_principals"):
        return kept_notes(frame, change)[1:]  # the kept line is the plan's; the risk stays
    if not change.get("principal_changes"):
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
    """The operator's follow-up to a principal-changing frame rebind on hq-service v0.1.8
    (Option B, bh-hq-c9s)."""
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
        f"principal. (hq-service {KEEP_RELEASE}, {KEEP_FIX}, keeps the principal instead and "
        "needs no re-point.)"
    )


def orphan_refusal(frame: str, change: Mapping[str, Any]) -> str:
    """The refusal of a principal-changing frame rebind against an hq-service that neither
    keeps principals nor carries routes (its plan has no ``principals_kept`` and no
    ``routes_carried``: older than v0.1.8)."""
    return (
        f"rebind --frame {frame} refused: it would rename the frame's SQL principal "
        f"{change.get('principal_before') or '(unknown)'} -> {change.get('principal_after')} "
        "(sql_principal hashes config_revision), and this hq-service's plan reports neither "
        f"principals_kept nor routes_carried: it predates hq-service {SERVICE_RELEASE} "
        f"({SERVICE_FIX}), so the frame's registry route would stay under the old principal and "
        "every renewal and publish-registration would be refused unprovisioned_principal. "
        f"Upgrade hq-service to {KEEP_RELEASE} or later ({KEEP_FIX}: it keeps the frame's "
        f"principal, so no Gateway binding changes) and every frame to {FRAME_CLIENT} or later "
        f"({MINT_ONCE}), then run the rebind again. Nothing was written."
    )


def sql_refusal(frame: str, moves: list[Mapping[str, Any]]) -> str:
    """The direct-SQL route's refusal of a principal-changing frame rebind without
    :data:`SQL_ONLY_FLAG` (bh-hdx4c7). Its code is bh's own (:data:`SQL_CODE`): hq-service
    v0.1.9 retired ``rebind_would_orphan_route``."""
    pairs = ", ".join(
        f"{move['slot']} {move['principal_before']} -> {move['principal_after']}" for move in moves
    )
    return (
        f"{SQL_CODE}: rebind --frame {frame} would change the SQL principal the frame's grant "
        f"derives ({pairs}; sql_principal hashes config_revision). This route keeps the frame's "
        "provisioned principal and registry route, but it cannot tell which hq-service fronts "
        f"that registry: hq-service {SERVICE_RELEASE} and frames on bh older than "
        f"{FRAME_CLIENT.removeprefix('bh ')} key a frame by the derived name, and would no "
        "longer find it. Where the fleet runs hq-service, rebind the frame from an hq.route: "
        f"api operator host: hq-service {KEEP_RELEASE} or later ({KEEP_FIX}) keeps the "
        f"principal (every frame on {FRAME_CLIENT} or later, {MINT_ONCE}, first), "
        f"{SERVICE_RELEASE} ({SERVICE_FIX}) renames it and needs a Gateway binding "
        f"({GATEWAY_BINDING}) re-point. If no frame of this HQ is served through hq-service, "
        f"re-run it with {SQL_ONLY_FLAG} set: the frame keeps its provisioned SQL account, "
        "registry route and session tables; it can move to hq.route: api later only against "
        f"hq-service {KEEP_RELEASE} or later. Nothing was changed."
    )


def plan_notes(change: Mapping[str, Any] | None) -> list[str]:
    """Plain-language lines for ``rebind --plan --frame`` (printed to stderr)."""
    if not change:
        return []
    lines = []
    if change.get("apply_refused"):
        lines.append(str(change["apply_refused"]))
    elif change.get("keeps_principals"):
        lines.extend(kept_notes(str(change.get("frame") or "?"), change))
    elif change.get("gateway_binding"):
        lines.append(str(change["gateway_binding"]))
    elif not change.get("carries_routes"):
        lines.append(
            "this hq-service's plan reports neither principals_kept nor routes_carried (it "
            f"predates hq-service {SERVICE_RELEASE}, {SERVICE_FIX}): a route an earlier frame "
            f"rebind orphaned is not repaired by it; hq-service {KEEP_RELEASE} or later "
            f"({KEEP_FIX}) finds such a route under its first principal without a rebind"
        )
    return lines


def caveat(route: str) -> str:
    """The qualification every ``hive_policy_bound`` repair hint carries (bh-vjfwrc,
    bh-fkuzyn), and the fence notice's caution."""
    service = (
        f"hq-service {KEEP_RELEASE} or later ({KEEP_FIX}) keeps the frame's principal (no "
        f"Gateway binding change), provided every frame runs {FRAME_CLIENT} or later "
        f"({MINT_ONCE}) first; hq-service {SERVICE_RELEASE} ({SERVICE_FIX}) renames it and needs "
        f"a re-point of the frame's Gateway binding ({GATEWAY_BINDING}) afterwards; bh refuses "
        "the apply against an older one"
    )
    if route == "sql":
        return (
            "the frame rebind changes the SQL principal the frame's grant derives "
            "(sql_principal hashes config_revision). On the direct-SQL route bh refuses it "
            f"unless {SQL_ONLY_FLAG} asserts no frame of this HQ is served through hq-service "
            f"({SQL_FIX}); the frame then keeps its provisioned SQL account and registry route, "
            f"and can move to hq.route: api later only against hq-service {KEEP_RELEASE} or "
            "later. Where the fleet runs hq-service, rebind from an hq.route: api operator host "
            f"instead, presenting the operator client certificate (hq.api.operator_cert): {service}"
        )
    return (
        "the frame rebind changes the SQL principal the frame's grant derives (sql_principal "
        f"hashes config_revision): {service}; preview it with "
        f"`bh hq authority rebind --plan --frame <frame>`; {OPERATOR_CLIENT_CERT}"
    )
