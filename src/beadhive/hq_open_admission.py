"""Open admission in a trusted fleet (bh-taa04.3).

When the fleet default authority mode is ``trusted`` (``bh hq authority mode-trusted``), a
registering frame joins with no operator grant record, no enrollment/observation gate and no
operator key: :func:`join` derives the incarnation entirely from the frame's own committed host
manifest and runtime public key, and writes it ACTIVE in one key-less authority publication
(:meth:`~beadhive.hq_control_plane.GitControlPlane.admit_open` /
:meth:`~beadhive.hq_control_plane.SqlControlPlane.admit_open`). Cordon, drain and retire act on
the record like on any other.

Who writes: the authority publication needs HQ authority-write access (the Git operator anchor
or the SQL ``authority_writer`` binding, e.g. via ``$BH_HQ_OPERATOR_SETTINGS``) — in a trusted
fleet HQ write access is admin by definition. SQL HQ still needs the frame's server-local
principal provisioning (account, inbox and session tables) that is not an authority step.

Trust delta: in a trusted fleet anything that can reach HQ with write access and register can
join. A signed fleet refuses (fail closed) exactly as before.

On an ``hq.route: api`` host (bh-obhfx) the join goes only through the HQ port, with no SQL
login, grant or escrowed secret and no ``authority_writer`` binding: the incarnation is
registered with hq-service (``POST /incarnations``, operator-bound at the Gateway) and the frame
open-admits itself (``POST /admissions/{frame}``, frame-bound); hq-service builds and signs the
grant from the committed manifest. Each step a caller is not bound for is left to the seat that
is (:func:`_join_api`).

Over an operator-signed authority (hq-service v0.1.4, bh-j7pdz) the unsigned admission is
refused, ``operator_signature_required``: the frame then plans its admission and hands the plan
to the operator to sign (:mod:`beadhive.hq_admission_signing`), and a later join applies the
signed plan. The frame stays bound to its own admission route throughout; the operator never
calls it and the operator key never reaches the frame.

Trust profile (bh-sfp9o.4): join admits only where the fleet's admission rule does without a
grant — ``open`` (registration) and ``trusted`` (join), or a trusted fleet default with no
profile named (0.24.0). Under ``verified`` / ``attested``, or a ``hq.admission_policy: manual``
override, join is refused and the frame waits for an operator grant
(:func:`beadhive.hq_admission.join_permitted`).
"""

from __future__ import annotations

from . import hq_authority_enforce
from . import hq_authority_guard as guard
from .hq_control_plane import (
    ControlPlaneError,
    HqPlaneRefused,
    HqPlaneUnavailable,
    open_admission_guard,
)
from .hq_port import HqGatewayForbidden

#: The bare Gateway 403 reasons (no hq-service envelope, so no stable code) that mean "this
#: credential is not the seat for this route", per route of the route=api join. Exact strings
#: from beadhive-gateway v0.1.1 ``internal/gateway/hq_plane.go``: ``authorizeHQ`` answers a
#: principal without the route's scope "principal is not bound to this route", and
#: ``hqKindRefusal`` (``hqScopeKinds``: ``POST /incarnations`` needs an operator, ``POST
#: /admissions/{frame}`` a frame) a principal of another kind "the caller is not bound as
#: <kind>". hq-service itself answers the same mismatch as ``caller_not_bound`` (bh-garne). Any
#: other Gateway 403 (another frame's path, a body host mismatch) is never skipped.
GATEWAY_WRONG_SEAT = {
    "register_incarnation": frozenset(
        {"principal is not bound to this route", "the caller is not bound as the operator"}
    ),
    "admit": frozenset(
        {"principal is not bound to this route", "the caller is not bound as a frame"}
    ),
}

#: Conformance profile an open-admitted frame echoes when the fleet has no other frame to copy.
DEFAULT_PROFILE = "open-admission"
#: Heartbeat audience when the fleet has no other frame to copy and no beadyard identity.
DEFAULT_AUDIENCE = "beadhive"


def _api(plane) -> bool:
    return getattr(plane, "config_backend", None) == "api"


def learn_fleet_default(plane) -> None:
    """On ``hq.route: api``, read the bound config once before the open-admission guard when
    this host has not learned a trusted fleet yet (bh-obx3g): the read observes the committed
    fleet default (:meth:`~beadhive.hq_control_plane.ApiControlPlane._bound_snapshot`), so a
    host pinned ``trusted`` in a fleet whose authority is unsigned learns it with no hand-seeded
    state. A signed-mode host's verifier refuses an unsigned authority first and learns
    nothing; that refusal (``authority_signature``) is raised as is, since it names the fix
    (bh-tat5i). Any other failure is left to the guard, which refuses as before."""
    if not _api(plane) or hq_authority_enforce.fleet_trusted():
        return
    try:
        plane.config_store().load_snapshot()
    except HqPlaneRefused as exc:
        if exc.code == "authority_signature":
            raise
    except (ValueError, OSError):
        return


def operator_state(plane) -> tuple[str, dict]:
    """``(authority head, state)`` read with operator custody, on either plane (the verified
    ``GET /authority`` on an api plane)."""
    if _api(plane):
        head, state, _crossref, _policies = plane.authority_state()
        return head, state or {}
    if hasattr(plane, "_operator_read"):
        head, state, _policy = plane._operator_read()
        return head, state or {}
    head, state, _crossref, _policies = plane._operator().load(deadline=plane._operator_deadline())
    return head, state


def publish_command(host_id: str) -> str:
    """The operator command that publishes ``host_id``'s manifest AND rebinds the authority
    onto it on ``hq.route: api`` (hq-service v0.1.3, bh-hb75g)."""
    return (
        f"bh hq authority publish-manifest --frame {host_id} --manifest <hosts/{host_id}.yaml> "
        "--plan, then the same with --confirm (and --operator-key in a signed fleet)"
    )


def committed_manifest(plane, host_id: str):
    """``host_id``'s committed manifest, as the join needs it.

    On ``hq.route: api`` a manifest hq-service does not serve (never published, or published
    but the authority still pins an older config head, bh-e4aou) is refused naming the
    operator step that fixes it: the signed publication that also rebinds. The exception keeps
    its type (:class:`~beadhive.hq_control_plane.CommittedManifestAbsent`)."""
    from .hq_control_plane import CommittedManifestAbsent

    try:
        return plane.load_host_manifest(host_id)
    except CommittedManifestAbsent as exc:
        if not _api(plane):
            raise
        raise CommittedManifestAbsent(
            f"{exc}: hq-service does not serve it (not published, or published while the "
            "authority still pins an older config head). An operator publishes it and rebinds "
            f"in one step: `{publish_command(host_id)}`; then join again"
        ) from None


def _fingerprint(plane, public_key: str) -> str:
    if hasattr(plane, "_operator_read"):
        from .hq_control_plane import fingerprint

        return fingerprint(public_key)
    from .hq_sql_signatures import fingerprint

    return fingerprint(public_key)


def request(plane, host_id: str, public_key: str) -> tuple:
    """``(authority, public_key, desired, expected)`` for `host_id`'s open admission.

    Identity (frame, holder, instance, beadyard), release and capabilities come from the
    frame's committed host manifest; audience and conformance profile are copied from the
    fleet's existing incarnations (so heartbeats compare like every other frame's), else
    :data:`DEFAULT_AUDIENCE` / :data:`DEFAULT_PROFILE`; the epoch advances the frame's floor.
    """
    from .host_heartbeat_core import ObservationAuthority

    learn_fleet_default(plane)
    open_admission_guard({})
    manifest = committed_manifest(plane, host_id)
    if (
        not manifest.frame_id
        or not manifest.instance_ref
        or manifest.release is None
        or manifest.capabilities is None
    ):
        raise ControlPlaneError(
            "open admission needs a committed frame manifest with frame_id, instance_ref, "
            "release and capabilities (bh host init / bh hq push)"
        )
    if not public_key or not public_key.strip():
        raise ControlPlaneError("open admission needs the frame's runtime public key")
    head, state = operator_state(plane)
    records = [record for _, record in guard.records(state or {"frames": {}})]
    audience = next(
        (record["authority"]["audience"] for record in records),
        manifest.beadyard_id or DEFAULT_AUDIENCE,
    )
    profile = next((record["desired"]["profile"] for record in records), DEFAULT_PROFILE)
    entry = (state.get("frames") or {}).get(manifest.frame_id) or {"epoch_floor": -1}
    try:
        config_revision = plane.config_store().load_snapshot().commit_revision
    except (ValueError, OSError):  # Git HQ without a published config carrier
        config_revision = next(
            (record["authority"]["config_revision"] for record in records), head or "unpublished"
        )
    authority = ObservationAuthority(
        frame_id=manifest.frame_id,
        holder_identity=manifest.host_id,
        instance_ref=manifest.instance_ref,
        key_fingerprint=_fingerprint(plane, public_key),
        epoch=entry["epoch_floor"] + 1,
        audience=audience,
        config_revision=config_revision,
        candidate_expires_at=None,
        beadyard_id=manifest.beadyard_id,
    )
    desired = {
        "declared": True,
        "release": manifest.release.model_dump(),
        "caps": manifest.capabilities.model_dump(),
        "profile": profile,
    }
    return authority, public_key.strip(), desired, head


def admitted(plane, host_id: str) -> bool:
    """Whether `host_id` already holds a live (non-retired) incarnation."""
    _head, state = operator_state(plane)
    for _, record in guard.records(state or {"frames": {}}):
        if record["authority"]["holder_identity"] == host_id and record["state"] != "retired":
            return True
    return False


def admission_guard(profile=None) -> None:
    """Refuse join unless the trust profile's admission rule admits without a grant."""
    from . import hq_admission

    profile = profile if profile is not None else hq_authority_enforce.trust_profile()
    if not hq_admission.join_permitted(profile):
        raise ControlPlaneError(
            f"open admission refused: {hq_admission.join_refusal(profile)}; the operator "
            "grants this frame (`bh hq authority grant` and `bh host` lifecycle admit)"
        )


def join(
    plane,
    host_id: str,
    public_key: str,
    *,
    operator_key: str = "",
    operator: bool = False,
    handoff=None,
    hive_targets=None,
) -> dict:
    """Open-admit `host_id` (idempotent: an already-admitted holder is reported, not rewritten).

    ``operator`` says the caller is known to be the operator seat (it joins a host other than
    its own, which no frame credential may admit): on ``hq.route: api`` it then only registers
    the incarnation. ``handoff`` is the signed admission hand-off file of an ``hq.route: api``
    frame (``bh hq authority join`` passes :func:`~beadhive.hq_admission_signing.default_path`
    unless ``--record`` names one); without it an admission that needs the operator's signature
    is refused, naming that command. Refused unless this process has learned a trusted fleet
    default and the fleet trust profile admits by registration or join
    (:func:`admission_guard`).

    ``hive_targets`` (``registry.all_hive_targets``'s ``(prefix, dir)`` pairs) turns on the
    writer-placement report (:func:`with_prior_placements`, bh-7e01c); ``None`` reports
    nothing."""
    learn_fleet_default(plane)
    open_admission_guard({})
    admission_guard()
    if admitted(plane, host_id):
        return with_prior_placements(
            plane,
            host_id,
            {"host_id": host_id, "admitted": True, "changed": False},
            hive_targets,
        )
    authority, key, desired, expected = request(plane, host_id, public_key)
    if _api(plane):
        return with_prior_placements(
            plane,
            host_id,
            _join_api(
                plane,
                host_id,
                authority,
                key,
                desired,
                expected,
                operator=operator,
                handoff=handoff,
            ),
            hive_targets,
        )
    revision = plane.admit_open(
        authority, key, desired, expected=expected, operator_key=operator_key
    )
    return with_prior_placements(
        plane,
        host_id,
        {
            "host_id": host_id,
            "frame_id": authority.frame_id,
            "admitted": True,
            "changed": True,
            "revision": revision,
            "mode": hq_authority_enforce.mode(),
        },
        hive_targets,
    )


def with_prior_placements(plane, host_id: str, result: dict, hive_targets=None) -> dict:
    """`result` plus ``writer_placements`` when an earlier incarnation of `host_id`'s frame
    still holds hive writer placements (bh-7e01c).

    A join registers a NEW incarnation (a new ``host_id``); every placement stays on the old
    one, and nothing else in the join moves it. This does not move it either — moving a
    placement is the new holder's own two-phase adopt — but it makes the join say so, naming per
    hive the adopt (or the retirement first) that carries it over. Best-effort: a read failure
    leaves `result` unchanged and never fails the join."""
    from . import writer_placement

    if hive_targets is None:
        return result
    try:
        _head, state = operator_state(plane)
        prior = writer_placement.prior_incarnations(state, host_id)
        if not prior:
            return result
        placements, _unreadable = writer_placement.held_by(
            set(prior), plane=plane, targets=hive_targets
        )
    except Exception:  # noqa: BLE001 - advisory: the join itself already happened
        return result
    if not placements:
        return result
    return {
        **result,
        "writer_placements": writer_placement.as_records(placements, prior, new_holder=host_id),
    }


def placement_lines(result) -> list[str]:
    """The operator-facing lines for a join result's ``writer_placements`` (bh-7e01c)."""
    if not isinstance(result, dict):
        return []
    return [
        f"writer placement for {row['hive']} still names prior incarnation {row['holder']} at "
        f"epoch {row['epoch']} ({row['holder_state']}) — {row['recovery']}"
        for row in result.get("writer_placements") or ()
    ]


def _wrong_seat(exc: Exception, method: str) -> bool:
    """Whether `exc` (from the api plane's `method`) says this credential is not the seat for
    that route: hq-service's ``caller_not_bound``, or the Gateway's bare 403 refusing the
    principal's scope or kind before forwarding (:data:`GATEWAY_WRONG_SEAT`)."""
    if isinstance(exc, HqPlaneRefused):
        return exc.code == "caller_not_bound"
    cause = exc.__cause__
    return isinstance(cause, HqGatewayForbidden) and cause.reason in GATEWAY_WRONG_SEAT[method]


def _join_api(
    plane, host_id, authority, key, desired, expected, *, operator=False, handoff=None
) -> dict:
    """Register the incarnation, then open-admit it, through the HQ port only.

    ``POST /incarnations`` is operator-bound and ``POST /admissions/{frame}`` frame-bound
    (hq-service v0.1.0 ``caller_not_bound``; the Gateway from v0.1.1 refuses the wrong kind
    itself, a bare 403), so one credential may hold only one of them. A caller known to be the
    operator (``operator``) only registers. Otherwise the seat is not knowable locally (the
    principal kind lives in the Gateway's binding), so each half a caller is not bound for is
    skipped: a frame skips the registration (the operator registered it), an operator the
    admission (the frame admits itself). A caller bound for neither half is refused. Both
    principal and epoch are derived as hq-service derives them, so the two seats name the same
    incarnation.

    The frame's admission over an operator-signed authority goes through the signed hand-off
    at ``handoff`` (:func:`_signed_admission`)."""
    from .hq_sql_signatures import sql_principal

    principal = sql_principal(authority)
    result = {
        "host_id": host_id,
        "frame_id": authority.frame_id,
        "principal": principal,
        "epoch": authority.epoch,
        "route": "api",
    }
    not_operator = ""
    try:
        plane.register_incarnation(authority, expected=expected)
        result["registered"] = True
    except (HqPlaneRefused, HqPlaneUnavailable) as exc:
        if operator or not _wrong_seat(exc, "register_incarnation"):
            raise
        result["registered"] = False  # not this caller's: the operator registers it
        not_operator = str(exc)
    if operator:
        # The operator registered the incarnation; only the frame can admit itself.
        return {**result, "admitted": False, "changed": True}
    signed = _signed_admission(plane, host_id, authority, key, expected, handoff, result)
    if signed is not None:
        return signed
    try:
        revision = plane.admit_open(authority, key, desired, expected=expected)
    except (HqPlaneRefused, HqPlaneUnavailable) as exc:
        if _signature_required(exc):
            if handoff is None:
                raise ControlPlaneError(
                    f"open admission of {host_id}: {exc}. The authority is operator-signed: run "
                    "`bh hq authority join --confirm` on the frame to plan the signed admission "
                    "for the operator to sign"
                ) from None
            return _plan_signed_admission(
                plane, host_id, authority, key, desired, expected, handoff, result
            )
        if _wrong_seat(exc, "admit"):
            if result["registered"]:
                # An operator registered the incarnation; only the frame can admit itself.
                return {**result, "admitted": False, "changed": True}
            raise ControlPlaneError(
                f"open admission of {host_id}: this hq.api credential is bound for neither "
                f"half of the join (register as the operator: {not_operator}; admit as the "
                f"frame: {exc})"
            ) from exc
        if isinstance(exc, HqPlaneRefused) and exc.code == "incarnation_unprovisioned":
            raise ControlPlaneError(
                f"open admission of {host_id}: incarnation {principal} epoch {authority.epoch} "
                "is not registered with hq-service; an operator-bound caller registers it "
                f"(`bh hq authority join --frame {host_id} --public-key <key.pub> --confirm`), "
                "then the frame joins again"
            ) from None
        raise
    return {
        **result,
        "admitted": True,
        "changed": True,
        "revision": revision,
        "mode": hq_authority_enforce.mode(),
    }


def _signature_required(exc: Exception) -> bool:
    return isinstance(exc, HqPlaneRefused) and exc.code == "operator_signature_required"


#: Why hq-service refuses even to PLAN an admission (``store/admission.go``): it admits a frame
#: only when both its own mode and the committed fleet default are trusted.
SIGNED_FLEET_ADMISSION = (
    "hq-service admits a frame through POST /admissions only in a trusted fleet: it must run "
    "-trusted and the committed fleet.yaml must set hq.default_authority_mode: trusted. A signed "
    "fleet has no route=api join (docs/UPGRADING.md, bead-frame-03)"
)


def _pending(handoff_path, handoff, result) -> dict:
    """The frame's join result while its admission awaits the operator's signature."""
    from . import hq_admission_signing as signing

    return {
        **result,
        **signing.facts(handoff, handoff_path),
        "admitted": False,
        "changed": False,
        "signature_needed": True,
        "next": (
            "the authority is operator-signed, so this admission needs the operator's "
            f"signature before plan_expires_at: copy {handoff_path} to the operator, who runs "
            f"`{signing.sign_command('<file>')}`, copy the signed file back to {handoff_path} "
            "and run `bh hq authority join --confirm` again"
        ),
    }


def _plan_signed_admission(plane, host_id, authority, key, desired, expected, path, result):
    """Plan this frame's admission and record the hand-off for the operator to sign."""
    from . import hq_admission_signing as signing

    try:
        request, plan = plane.plan_admission(authority, key, desired, expected=expected)
    except HqPlaneRefused as exc:
        if _signature_required(exc):
            raise ControlPlaneError(
                f"open admission of {host_id}: {exc}. {SIGNED_FLEET_ADMISSION}"
            ) from None
        raise
    handoff = signing.write_plan(
        path,
        host_id=host_id,
        frame_id=authority.frame_id,
        public_key=key,
        request=request,
        plan=plan,
    )
    return _pending(path, handoff, result)


#: Refusals of a signed admission's apply that void the plan: the frame plans again.
VOID_PLAN = ("stale_revision", "plan_expired", "plan_mismatch", "operator_state_invalid")


def _signed_admission(plane, host_id, authority, key, expected, path, result):
    """Apply the signed hand-off at ``path``, report one still awaiting its signature, or
    ``None`` when there is none for this frame and key (plan or admit afresh)."""
    from . import hq_admission_signing as signing

    if path is None:
        return None
    handoff = signing.load(path)
    if handoff is None or not signing.matches(
        handoff, host_id=host_id, frame_id=authority.frame_id, public_key=key
    ):
        return None
    if not handoff.get("signature"):
        current = handoff["plan"].get("revision") == expected
        if current and not signing.expired(handoff, signing.now()):
            return _pending(path, handoff, result)
        return None  # a stale or lapsed plan nobody signed: plan afresh
    try:
        revision = plane.apply_admission(authority.frame_id, signing.apply_body(handoff))
    except (HqPlaneRefused, HqPlaneUnavailable) as exc:
        code = getattr(exc, "code", None) or next((c for c in VOID_PLAN if c in str(exc)), None)
        if code in VOID_PLAN:
            signing.discard(path)
            raise ControlPlaneError(
                f"open admission of {host_id}: the signed admission plan is void ({exc}); run "
                "`bh hq authority join --confirm` again to plan afresh, and the operator signs "
                "the new plan"
            ) from None
        if code == "operator_signature_invalid":
            signing.discard(path)
            raise ControlPlaneError(
                f"open admission of {host_id}: hq-service does not verify the operator's "
                f"signature ({exc}); the operator signs with the key hq-service verifies "
                "(its -operator-key). Run `bh hq authority join --confirm` again to plan afresh"
            ) from None
        raise
    signing.discard(path)
    return {
        **result,
        "admitted": True,
        "changed": True,
        "signed": True,
        "revision": revision,
        "mode": hq_authority_enforce.mode(),
    }
