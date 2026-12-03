"""This frame's grant and route from hq-service, for liveness on an ``hq.route: api`` host
(bh-65s71, design gaps G1 and G3).

An api host has no SQL frame runtime. What the SQL runtime principal used to give the sender, the
anchor (principal, epoch, holder, instance, carrier) and the grant-bound beat fields, comes from
two hq-service reads instead:

* ``GET /eligibility/{frame}`` (hq-service v0.1.0, ``store/reads.go`` ``EligibilityRead``), bound
  by the adapter to a verified ``GET /authority`` read at the same head. The grant itself is taken
  from the **signed** authority record (``state.frames[frame].active``); the eligibility body must
  carry that same grant and its ``epoch``. The ``principal`` is the service's: the name the
  incarnation was minted under at admission and is registered under in ``hq_principal_registry``
  (hq-service v0.1.9, bh-hq-2n6v, resolves it by the full incarnation key; a frame rebind moves
  the grant's ``config_revision`` but never that name, bh-fkuzyn). It is accepted only with a
  ``route`` (the registry row: carrier, signer fingerprint and, from v0.1.9, instance) whose
  signer is the granted key and whose instance is the grant's. bh never re-derives the
  principal of an existing incarnation from the current grant
  (:func:`~beadhive.hq_sql_signatures.sql_principal` only names a NEW one, at registration).
* ``GET /release-catalog/{catalog}?release_id=&release_digest=`` for the catalog row a release
  policy judges the measured release by (G3), at the verified head.

:class:`ApiFrameAuthority` serves those reads in the shape
:func:`beadhive.heartbeat_report.generate` reads from the SQL runtime
(``_runtime_authority().read_frame_composite()`` and ``read_release_catalog_row``), so the beat a
frame signs is built by the same generator on either route. It opens no SQL connection and never
falls back to SQL.
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .hq_port import FrameAnchor, HqRefused, HqUnavailable

#: Seconds one api read of the frame grant may take end to end.
API_FRAME_TIMEOUT_S = 30.0

#: The carriers ``EligibilityRead.route.carrier`` names (``store/reads.go``).
CARRIERS = ("inbox", "service")

#: A frame principal as hq-service mints it (``store/principal.go`` ``sqlPrincipal``) and as the
#: SQL runtime checks it: ``frame_`` + 20 lowercase hex digits.
PRINCIPAL = re.compile(r"frame_[0-9a-f]{20}")


@dataclass(frozen=True)
class FrameRoute:
    """The frame's route in the attribute shape of the SQL ``PrincipalBinding``.

    ``inbox_table`` holds the service's carrier word (``inbox`` or ``service``), not a table
    name: an api host never addresses the inbox itself."""

    principal: str
    frame_id: str
    holder_identity: str
    instance_ref: str
    epoch: int
    inbox_table: str
    signer_fingerprint: str


@dataclass(frozen=True)
class FrameGrant:
    """One frame's verified active grant and its route, read at one authority head."""

    head: str
    config_head: str
    record: dict
    route: FrameRoute

    @property
    def anchor(self) -> FrameAnchor:
        route = self.route
        return FrameAnchor(
            principal=route.principal,
            frame=route.frame_id,
            epoch=route.epoch,
            holder=route.holder_identity,
            instance=route.instance_ref,
            carrier=route.inbox_table,
            head=self.head,
        )


def frame_grant(eligibility: Any, frame: str) -> FrameGrant:
    """The :class:`FrameGrant` in the adapter's ``read_eligibility`` result for *frame*.

    No active grant is a refusal (``no_current_grant``), and so is a grant with no registry route
    (``unprovisioned_principal``) or a route that is not the granted incarnation's: its signer is
    not the granted key, or its instance (hq-service v0.1.9) not the grant's instance
    (``identity_mismatch``). A body that is not the verified authority's (another frame, grant or
    epoch, or no well-formed principal) is unavailable.

    The session principal is the one the service names (:func:`served_principal`), never one
    recomputed from the grant: after a frame rebind the grant derives another name than the one
    its incarnation is registered under (bh-fkuzyn). hq-service v0.1.7 / v0.1.8 route by the
    derived name and their route carries no ``instance_ref``: without one the served name must
    still be the derived one, exactly as before."""
    try:
        if not isinstance(eligibility, Mapping) or eligibility.get("frame_id") != frame:
            raise HqUnavailable("hq-service eligibility is not this frame's")
        state = eligibility["authority"]["record"]["state"]
        entry = (state.get("frames") or {}).get(frame)
        signed = entry.get("active") if isinstance(entry, Mapping) else None
        served = eligibility.get("active")
        if signed is None and served is None:
            raise HqRefused("no_current_grant", "this frame has no active grant")
        if served != signed:
            raise HqUnavailable("the eligibility grant is not the verified authority's")
        authority = signed["authority"]
        route = eligibility.get("route")
        principal = served_principal(eligibility, authority, frame)
        if route is None:
            raise HqRefused("unprovisioned_principal", "the grant has no registry route")
        carrier = bound_route(route, authority)
        if route.get("instance_ref") is None and principal != _derived(authority):
            # hq-service v0.1.7 / v0.1.8: no registry-bound name, so it must be the derived one.
            raise HqUnavailable("the eligibility route is not the verified grant's incarnation")
        return FrameGrant(
            head=str(eligibility["head"]),
            config_head=str(eligibility["config_head"]),
            record=dict(signed),
            route=FrameRoute(
                principal=principal,
                frame_id=frame,
                holder_identity=str(authority["holder_identity"]),
                instance_ref=str(authority["instance_ref"]),
                epoch=int(authority["epoch"]),
                inbox_table=carrier,
                signer_fingerprint=str(route["signer_fingerprint"]),
            ),
        )
    except (HqRefused, HqUnavailable):
        raise
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HqUnavailable("hq-service eligibility is not a frame grant") from None


def _derived(authority: Mapping[str, Any]) -> str:
    """The principal *authority* derives (:func:`~beadhive.hq_sql_signatures.sql_principal`),
    the name a pre-v0.1.9 hq-service routes the incarnation under."""
    from .hq_framelease_contracts import ObservationAuthority
    from .hq_sql_signatures import sql_principal

    fields = ObservationAuthority.__dataclass_fields__
    return sql_principal(
        ObservationAuthority(**{key: authority.get(key) for key in fields if key in authority})
    )


def served_principal(
    eligibility: Mapping[str, Any], authority: Mapping[str, Any], frame: str
) -> str:
    """The principal the eligibility body names for the granted incarnation (bh-fkuzyn).

    Accepted only for this frame's grant (the signed grant's ``frame_id``) at its epoch (the
    body's ``epoch``), and only when it is a principal name at all (``frame_`` + 20 hex, as
    hq-service mints it and as the session routes' path takes it). The holder is bound by the
    caller: the served grant must be the signed one, holder included, and hq-service resolves
    the name from the registry by frame, holder, instance, epoch and signer (v0.1.9)."""
    if authority.get("frame_id") != frame:
        raise HqUnavailable("the verified grant is not this frame's")
    if eligibility.get("epoch") != authority["epoch"]:
        raise HqUnavailable("the eligibility route is not the verified grant's incarnation")
    principal = eligibility.get("principal")
    if not isinstance(principal, str) or not PRINCIPAL.fullmatch(principal):
        raise HqUnavailable("hq-service names no frame principal for the grant")
    return principal


def bound_route(route: Any, authority: Mapping[str, Any]) -> str:
    """The carrier of the registry ``route`` once it is bound to the granted incarnation: its
    signer is the granted key and, when the route names one (hq-service v0.1.9, which binds
    the principal by it), its instance is the grant's. v0.1.7 / v0.1.8 routes name no
    instance; :func:`frame_grant` then holds their principal to the derived one."""
    if not isinstance(route, Mapping):
        raise HqUnavailable("hq-service names a malformed route")
    carrier = route["carrier"]
    if carrier not in CARRIERS:
        raise HqUnavailable("hq-service names an unknown route carrier")
    if route["signer_fingerprint"] != authority["key_fingerprint"]:
        raise HqRefused("identity_mismatch", "the route signer is not the granted key")
    instance = route.get("instance_ref")
    if instance is not None and instance != authority["instance_ref"]:
        raise HqRefused("identity_mismatch", "the route instance is not the granted instance")
    return str(carrier)


@dataclass(frozen=True)
class _Snapshot:
    documents: tuple


class ApiFrameAuthority:
    """This frame's authority over the HQ port, in the SQL runtime's read shape.

    Stands where :func:`beadhive.heartbeat_report.generate` takes a SQL control plane: it is its
    own ``_runtime_authority()``. Every read is one port call under a fresh
    :data:`API_FRAME_TIMEOUT_S` deadline; any port error propagates (``generate`` reports it as a
    redacted category)."""

    def __init__(self, port: Any, frame: str, *, timeout: float = API_FRAME_TIMEOUT_S) -> None:
        self.port, self.frame = port, frame
        self.operation_timeout = timeout

    def _deadline(self) -> float:
        return time.monotonic() + self.operation_timeout

    def _runtime_authority(self) -> ApiFrameAuthority:
        return self

    def grant(self) -> FrameGrant:
        return frame_grant(
            self.port.read_eligibility(self.frame, deadline=self._deadline()), self.frame
        )

    def load_frame_binding(self, *, expected_head: str | None = None, **_kwargs: Any) -> FrameRoute:
        grant = self.grant()
        if expected_head is not None and grant.head != expected_head:
            raise HqUnavailable("authority moved from the expected head")
        return grant.route

    def read_frame_composite(self, **_kwargs: Any) -> tuple:
        """``(head, None, route, None, record, snapshot, None, None, None)``: the slots
        ``generate`` reads of the SQL composite. The committed config is read through the port
        and must be the one the grant's authority names (head and config head); the observation
        slot is ``None``, so the beat's ``seq`` is only a lower bound and the adapter's renew-seq
        store sets it (:mod:`beadhive.hq_renew_seq`)."""
        from .hq_control_plane import ApiControlPlane

        grant = self.grant()
        config = self.port.read_config(deadline=self._deadline())
        try:
            config_head = config["authority"]["head"]
        except (KeyError, TypeError):
            raise HqUnavailable("hq-service config carries no authority") from None
        snapshot = ApiControlPlane(self.port)._snapshot(config)
        if config_head != grant.head or snapshot.commit_revision != grant.config_head:
            raise HqUnavailable("authority moved between the eligibility and config reads")
        documents = _Snapshot(tuple(snapshot.documents))
        return grant.head, None, grant.route, None, grant.record, documents, None, None, None

    def read_release_catalog_row(self, head: str, catalog: str, measured: dict) -> dict | None:
        return self.port.read_release_catalog_row(
            head, catalog, measured, deadline=self._deadline()
        )

    def read_release_catalog_listing(self, head: str, catalog: str) -> list[dict]:
        """Every row of ``catalog`` (``GET /release-catalog/{catalog}``). The port drops the
        read's own head, so this only finds which release a bare version or digest names: the
        verdict is :meth:`read_release_catalog_row`'s, refused unless read at *head*."""
        return self.port.read_release_catalog(catalog, deadline=self._deadline())
