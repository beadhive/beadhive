"""``bh hq authority mode | mode-signed | mode-trusted``, ``bh hq authority join`` (bh-taa04.3)
and ``bh hq authority profile | profile-<name>`` (the fleet trust profile, bh-bc2rj).

The fleet default authority mode is the fleet-config key ``hq.default_authority_mode`` in the
committed ``fleet.yaml`` (see :mod:`beadhive.hq_authority_enforce` for why that carrier and how
frames learn it). Frames whose ``hq.authority_mode`` is ``inherit`` (the default) follow it.

* Raising to ``trusted`` needs the operator key ONCE: the config publication is followed by a
  signed ``rebind`` on SQL HQ (so signed frames verify the new head and learn the default), and
  the Git config carrier commit is itself operator-signed. Afterwards the operator works
  key-less, frames accept unsigned records, and registering frames join by open admission.
* Lowering to ``signed`` is always allowed (stricter) and removes the key from ``fleet.yaml``.
  Without the key the frames that followed the fleet fall back to signed and fence on the
  unsigned authority until the operator re-signs it (``bh hq authority rebind --operator-key``).
"""

from __future__ import annotations

import os
import time
from io import StringIO
from pathlib import Path

from . import hq_authority_ceiling, hq_operator_settings, hq_trust_profile, trust_profiles
from . import hq_authority_enforce as authority_mode
from .hq_control_plane import ControlPlaneError
from .modules.config.domain.ports import FleetConfigDocument


def _sql(plane) -> bool:
    return hasattr(plane, "_runtime_authority")


def _api(plane) -> bool:
    return getattr(plane, "config_backend", None) == "api"


def _refuse_on_api(plane, *, operator_key, needs_key: bool = False) -> None:
    """The api route does not sign fleet publications yet: a verb given a key, or run on a
    signed host (which needs one), is refused before any request rather than told to pass a key
    this route refuses. A verb that loosens trust is refused by the publication itself
    (:meth:`beadhive.hq_control_plane.ApiConfigStore.publish_snapshot`), like any writer."""
    if _api(plane) and (operator_key or needs_key):
        raise ControlPlaneError(
            "bh does not sign fleet publications on hq.route: api yet, so this verb is refused "
            "here and nothing was requested: run the same command with BH_HQ_ROUTE=sql"
        )


def _refuse_learning_on_api(plane, loosens: bool) -> None:
    """A host learns nothing looser than it knows without the operator key, also when the
    publication itself has nothing looser than the committed config for the rule to refuse."""
    if _api(plane) and loosens:
        raise ControlPlaneError(
            "this host has learned a stricter setting, and taking a looser one needs the "
            "operator key, which bh does not use on hq.route: api yet; nothing was published: "
            "run the same command with BH_HQ_ROUTE=sql"
        )


def with_fleet_default(documents, value: str) -> tuple:
    """`documents` with ``fleet.yaml``'s ``hq.default_authority_mode`` set to `value`
    (``signed`` removes the key, so a fleet back on signed is readable by 0.23.x again, unless
    ``hq.trust_profile``'s authority column is unsigned: then ``signed`` stays explicit, as an
    override of that column, bh-bc2rj)."""
    from ruamel.yaml.comments import CommentedMap

    from .modules.config.adapters.yaml_store import round_trip_yaml

    if value not in authority_mode.FLEET_MODES:
        raise ControlPlaneError(f"fleet authority mode must be signed|trusted (got {value!r})")
    result, found = [], False
    for document in documents:
        if document.path != authority_mode.FLEET_DOCUMENT:
            result.append(document)
            continue
        found = True
        # The config writer's own dumper: any other layout or a folded long string would
        # rewrite untouched lines, and hq-service's YAML allow-list refuses folded strings.
        yaml = round_trip_yaml()
        data = yaml.load(document.content) or CommentedMap()
        hq = data.get("hq")
        if hq is None:
            hq = data["hq"] = CommentedMap()
        if value == "signed" and hq.get(authority_mode.PROFILE_KEY) not in (
            authority_mode.TRUSTED_PROFILES
        ):
            # The profile's own column is already signed: drop the explicit override.
            hq.pop(authority_mode.FLEET_KEY, None)
        else:
            hq[authority_mode.FLEET_KEY] = value
        buffer = StringIO()
        yaml.dump(data, buffer)
        result.append(FleetConfigDocument(document.path, buffer.getvalue()))
    if not found:
        raise ControlPlaneError("committed fleet.yaml unavailable")
    return tuple(result)


def refresh(plane) -> None:
    """Best-effort re-learn of the fleet default through this host's normal verified read."""
    try:
        if not _sql(plane):
            plane.config_store().load_snapshot()  # the carrier read observes the default
        elif plane.settings.get("runtime") is not None:
            timeout = plane.settings["runtime"]["operation_timeout"]
            plane._runtime_authority().read_frame_composite(deadline=time.monotonic() + timeout)
        elif plane.settings.get("authority_writer") is not None:
            _head, state, crossref, policies = plane._operator().load(
                deadline=plane._operator_deadline()
            )
            bound, _latest, snapshot = plane.config_store().authority_binding(
                crossref, policies, expires_at=state["expires_at"]
            )
            if bound and snapshot is not None:
                authority_mode.observe_fleet_default(
                    snapshot, authorised=authority_mode.enforced(), via="operator"
                )
            latest = plane.config_store().load_snapshot()
            authority_mode.observe_fleet_default(latest, authorised=False, via="operator")
    except Exception:  # noqa: BLE001 - reporting falls back to what was learned before
        return


def show(plane) -> dict:
    refresh(plane)
    resolved = authority_mode.resolve(authority_mode._configured_mode())
    committed = None
    try:
        committed = authority_mode.committed_fleet_default(plane.config_store().load_snapshot())
    except Exception:  # noqa: BLE001 - an unreadable head only omits the committed value
        committed = None
    return {
        "mode": resolved.mode,
        "source": resolved.source,
        "pinned": authority_mode.pinned(),
        "fleet_default": authority_mode.fleet_default(),
        "committed_fleet_default": committed,
        "learned": authority_mode.fleet_state(),
    }


def set_fleet_mode(plane, value: str, *, operator_key: str = "", ceiling=None) -> dict:
    """Publish ``hq.default_authority_mode = value`` and make it take effect (see module doc)."""
    if value not in authority_mode.FLEET_MODES:
        raise ControlPlaneError(f"fleet authority mode must be signed|trusted (got {value!r})")
    key = str(operator_key) if operator_key else ""
    _refuse_on_api(plane, operator_key=key, needs_key=authority_mode.key_required(key))
    if value == "trusted" and not key and not _api(plane) and not authority_mode.fleet_trusted():
        raise ControlPlaneError(
            "raising the fleet default to trusted needs the operator key once (--operator-key): "
            "signed frames honour it only from an operator-signed configuration"
        )
    if authority_mode.key_required(key):
        raise ControlPlaneError("mutation requires separate --operator-key")
    store = plane.config_store(operator_key=key or None)
    snapshot = store.load_snapshot()
    published = authority_mode.committed_fleet_default(snapshot) != value
    _refuse_learning_on_api(
        plane, value == "trusted" and not published and not authority_mode.fleet_trusted()
    )
    if published:
        snapshot = store.publish_snapshot(
            with_fleet_default(snapshot.documents, value),
            expected_revision=snapshot.commit_revision,
        )
    rebound = ""
    if _sql(plane) and key and published:
        # SQL fleet config is bound by the signed authority: re-sign it against the new head
        # (no expiry change beyond rebind's default) so signed frames verify and learn it.
        expected = plane._operator().load(deadline=plane._operator_deadline())[0]
        rebound = plane.renew(expected=expected, operator_key=key, duration=None, ceiling=ceiling)
    authority_mode.record_fleet_default(value, head=snapshot.commit_revision, via="operator")
    result = {
        "fleet_default": value,
        "config_revision": snapshot.commit_revision,
        "published": published,
        "rebound": rebound,
    }
    if value == "signed" and published and not key:
        result["note"] = (
            "frames that follow the fleet verify signatures again and fence on unsigned "
            "authority until it is re-signed: bh hq authority rebind --operator-key <key> "
            "--confirm"
        )
    elif not _sql(plane) and not _api(plane) and published:
        result["note"] = (
            "Git HQ frames learn the new default on their next configuration read "
            "(bh hq authority mode on the frame) or when they meet an unsigned record"
        )
    return result


def mode_cmd(value, *, operator_settings=None, operator_key=None, confirm=False, max_duration=None):
    plane = hq_operator_settings.select_plane(operator_settings)
    if not value:
        _refuse_on_api(plane, operator_key=operator_key)
        return show(plane)
    if not confirm:
        raise ControlPlaneError("operator mutation requires --confirm")
    try:
        ceiling = hq_authority_ceiling.resolve_ceiling(
            cli=max_duration, settings=getattr(plane, "authority_max_duration_s", None)
        )
    except ValueError as exc:
        raise ControlPlaneError(str(exc)) from None
    return set_fleet_mode(
        plane,
        value,
        operator_key=str(operator_key) if operator_key is not None else "",
        ceiling=ceiling,
    )


def _local_public_key() -> str:
    from . import host

    key = host.signing_key()
    if not key:
        raise ControlPlaneError("open admission needs this host's runtime signing key")
    public = Path(key + ".pub")
    return (public if public.exists() else Path(key)).read_text()


def join_cmd(
    frame,
    public_key,
    *,
    operator_settings=None,
    operator_key=None,
    confirm=False,
    record=None,
    state_dir=None,
    hive_targets=None,
):
    """``bh hq authority join [--frame <host_id> --public-key <path>] [--record <file>]
    --confirm``. ``--record`` names the signed admission hand-off of an ``hq.route: api`` frame
    (bh-j7pdz; default ``hq-admission-<host_id>.json`` under ``state_dir``, ``$BH_HOME/state``)."""
    from . import host, hq_admission_signing, hq_open_admission

    if not confirm:
        raise ControlPlaneError("operator mutation requires --confirm")
    # Joining a host other than this one is the operator's half only: a frame credential may
    # admit only its own frame (Gateway ``hqOwnFrame``, hq-service ``caller_not_bound``).
    operator = False
    if frame:
        if public_key is None:
            raise ControlPlaneError("join --frame requires the frame's --public-key")
        key_text = Path(public_key).read_text()
        operator = frame != host.host_id_or_none()
    else:
        frame = host.host_id()
        key_text = Path(public_key).read_text() if public_key is not None else _local_public_key()
    plane = _join_plane(operator_settings)
    return hq_open_admission.join(
        plane,
        frame,
        key_text,
        operator_key=str(operator_key) if operator_key else "",
        operator=operator,
        handoff=record
        or (hq_admission_signing.default_path(frame, state_dir) if state_dir else None),
        hive_targets=hive_targets,
    )


# ---- the fleet trust profile (bh-bc2rj) ------------------------------------------------------
#
# ``bh hq authority profile`` / ``profile-<name>``: ``hq.trust_profile`` rides in the same
# committed ``fleet.yaml`` as the fleet default and is published by the same mechanism (see
# :mod:`beadhive.hq_trust_profile` for the carrier and how frames learn it).


def with_profile(documents, value: str) -> tuple:
    """`documents` with ``fleet.yaml``'s ``hq.trust_profile`` set to `value` (``verified``, the
    default, removes the key so the fleet stays readable by bh releases that predate it)."""
    from ruamel.yaml.comments import CommentedMap

    from .modules.config.adapters.yaml_store import round_trip_yaml

    trust_profiles.get(value)
    result, found = [], False
    for document in documents:
        if document.path != authority_mode.FLEET_DOCUMENT:
            result.append(document)
            continue
        found = True
        # The config writer's own dumper: any other layout or a folded long string would
        # rewrite untouched lines, and hq-service's YAML allow-list refuses folded strings.
        yaml = round_trip_yaml()
        data = yaml.load(document.content) or CommentedMap()
        hq = data.get("hq")
        if hq is None:
            hq = data["hq"] = CommentedMap()
        if value == trust_profiles.DEFAULT:
            hq.pop(authority_mode.PROFILE_KEY, None)
        else:
            hq[authority_mode.PROFILE_KEY] = value
        buffer = StringIO()
        yaml.dump(data, buffer)
        result.append(FleetConfigDocument(document.path, buffer.getvalue()))
    if not found:
        raise ControlPlaneError("committed fleet.yaml unavailable")
    return tuple(result)


def show_profile(plane) -> dict:
    refresh(plane)
    try:
        published = (
            hq_trust_profile.committed(plane.config_store().load_snapshot())
            or trust_profiles.DEFAULT
        )
    except Exception:  # noqa: BLE001 - an unreadable head only omits the committed value
        published = None
    return {
        **authority_mode.trust_profile().as_dict(),
        "committed_profile": published,
        "learned": hq_trust_profile.state(),
    }


def set_profile(plane, value: str, *, operator_key: str = "", ceiling=None) -> dict:
    """Publish ``hq.trust_profile = value`` and make it take effect.

    Raising trust (towards ``open``) needs the operator key once, exactly like ``mode-trusted``:
    the SQL publication is followed by a signed ``rebind`` so signed frames verify the new head
    and learn it, and the Git config commit is itself operator-signed. Lowering is always
    allowed."""
    try:
        trust_profiles.get(value)
    except trust_profiles.UnknownProfile as exc:
        raise ControlPlaneError(str(exc)) from None
    key = str(operator_key) if operator_key else ""
    known = hq_trust_profile.current()
    _refuse_on_api(plane, operator_key=key, needs_key=authority_mode.key_required(key))
    if trust_profiles.looser(value, known) and not key and not _api(plane):
        raise ControlPlaneError(
            f"raising the fleet trust profile from {known} to {value} needs the operator key "
            "once (--operator-key): signed frames honour it only from an operator-signed "
            "configuration"
        )
    if authority_mode.key_required(key):
        raise ControlPlaneError("mutation requires separate --operator-key")
    store = plane.config_store(operator_key=key or None)
    snapshot = store.load_snapshot()
    current = hq_trust_profile.committed(snapshot) or trust_profiles.DEFAULT
    published = current != value
    # A value looser than the committed one is left to the publication's rule.
    _refuse_learning_on_api(
        plane, trust_profiles.looser(value, known) and not trust_profiles.looser(value, current)
    )
    if published:
        snapshot = store.publish_snapshot(
            with_profile(snapshot.documents, value), expected_revision=snapshot.commit_revision
        )
    rebound = ""
    if _sql(plane) and key and published:
        expected = plane._operator().load(deadline=plane._operator_deadline())[0]
        rebound = plane.renew(expected=expected, operator_key=key, duration=None, ceiling=ceiling)
    head = snapshot.commit_revision
    hq_trust_profile.record(value, head=head, via="operator")
    authority_mode.record_fleet_default(
        authority_mode.committed_fleet_default(snapshot), head=head, via="operator"
    )
    result = {
        "profile": value,
        "config_revision": head,
        "published": published,
        "rebound": rebound,
        "line": authority_mode.trust_profile().doctor_line(),
    }
    if _sql(plane) and published and not key:
        result["note"] = (
            "a stricter profile is always taken; signed frames verify against the new head "
            "once the operator re-signs authority: bh hq authority rebind --operator-key <key> "
            "--confirm"
        )
    return result


def profile_cmd(
    value, *, operator_settings=None, operator_key=None, confirm=False, max_duration=None
):
    """``bh hq authority profile`` (show) / ``profile-<name> --confirm`` (publish)."""
    plane = hq_operator_settings.select_plane(operator_settings)
    if not value:
        _refuse_on_api(plane, operator_key=operator_key)
        return show_profile(plane)
    if not confirm:
        raise ControlPlaneError("operator mutation requires --confirm")
    try:
        ceiling = hq_authority_ceiling.resolve_ceiling(
            cli=max_duration, settings=getattr(plane, "authority_max_duration_s", None)
        )
    except ValueError as exc:
        raise ControlPlaneError(str(exc)) from None
    return set_profile(
        plane,
        value,
        operator_key=str(operator_key) if operator_key is not None else "",
        ceiling=ceiling,
    )


def _join_plane(operator_settings):
    """The plane a join writes through. On ``hq.route: api`` (bh-obhfx) that is the HQ port
    alone: the Gateway credential is the caller, so an SQL operator binding is refused rather
    than used."""
    from .hq_control_plane import control_plane, host_route

    try:
        api = host_route() == "api"
    except FileNotFoundError:
        api = False
    if not api:
        return hq_operator_settings.select_plane(operator_settings)
    if operator_settings or os.environ.get(hq_operator_settings.ENV):
        raise ControlPlaneError(
            "hq.route is api: join goes through hq-service with this host's hq.api credential; "
            f"an SQL operator binding (--operator-settings / {hq_operator_settings.ENV}) is "
            "not used"
        )
    return control_plane()
