"""Advisory notice when a fleet-config publication unbinds SQL HQ authority.

Operator-signed runtime authority is cross-bound to a fleet-config head.  A publication
that changes anything frames enforce (a ``frame_policy``, a managed hive's identity, a host
manifest, ``allowed_signers``, the beadyard identity) fences every frame: eligibility fails
with "HQ config and authority publications are not bound" until the operator renews.  A
publication that changes nothing frames enforce is tolerated (bh-u67ve) and announces
nothing (bh-3h6al); the same shared check decides both.  The publisher holds no key and
cannot re-sign; this module only *reads* and *tells* (stderr), and never fails the publish.
"""

from __future__ import annotations

import importlib
import sys
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class AuthorityProbe:
    """Result of one pre-publish authority read."""

    bound_head: str = ""
    authority_head: str = ""
    frames: int = 0
    #: ``(frame, (grant config_revision, ...))`` for every active and candidate grant, from
    #: the same authority state as ``frames`` (so no extra read).
    frame_grants: tuple = ()
    degraded: bool = False
    #: The latest config head when frames currently accept the authority there (exact or
    #: tolerated), else "". Empty also when the binding could not be read: exact-head
    #: behaviour then applies, so a doubt still announces.
    accepted_head: str = ""
    #: The verified authority-bound snapshot, its signed policies and expiry, used to judge
    #: whether the documents being published are tolerated. None when unread.
    bound_snapshot: object = None
    policies: object = None
    expires_at: float = 0.0


def _say(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001 - an advisory write must never fail the publish
        pass


def _active_frames(state) -> int:
    frames = state.get("frames", {}) if isinstance(state, dict) else {}
    return sum(
        1
        for entry in frames.values()
        if isinstance(entry, dict) and entry.get("active") is not None
    )


def _frame_grants(state) -> tuple:
    """``((frame, (config_revision, ...)), ...)`` over every active AND candidate grant."""
    frames = state.get("frames", {}) if isinstance(state, dict) else {}
    grants = []
    for frame, entry in frames.items():
        if not isinstance(entry, dict):
            continue
        revisions = []
        for slot in ("active", "candidate"):
            record = entry.get(slot)
            if record is None:
                continue
            try:
                revisions.append(str(record["authority"]["config_revision"]))
            except (KeyError, TypeError):
                revisions.append("")  # unreadable grant: never matches, so the frame is listed
        if revisions:
            grants.append((str(frame), tuple(revisions)))
    return tuple(sorted(grants))


#: The two consequences of a fencing publish, kept apart because they need different repairs.
NOT_BOUND = (
    "HQ authority is no longer bound to the config head: hosts on hq.route: api will not see "
    'the new value and eligibility fails "HQ config and authority publications are not bound"'
)
POLICY_BOUND = "frames whose grant names the old config revision fail hive_policy_bound"

#: Where a rebind runs: the publisher holds no operator key and cannot re-sign.
OFF_FRAME = (
    "The publisher holds no operator key and cannot re-sign. Run these OFF-FRAME, on an "
    "operator host (never inside a frame), using the operator-settings binding there "
    "(--operator-key may be omitted in trusted mode):"
)
TAIL = "--operator-key <operator-key-path> --confirm"
NEXT_REVISION = "<revision from `bh hq authority status` after the previous rebind>"


def fenced_frames(probe: AuthorityProbe, documents) -> tuple | None:
    """Frames whose active or candidate grant ``config_revision`` is not the revision of any
    frame policy in the published ``documents`` (the ``hive_policy_bound`` failures), or None
    when that cannot be computed from the probe's data."""
    if probe.bound_snapshot is None or documents is None:
        return None
    try:
        from .hq_hive_policy import project_hive_policies

        current = replace(
            probe.bound_snapshot,
            documents=tuple(documents),
            commit_revision=probe.bound_snapshot.commit_revision,
        )
        clock = getattr(probe.bound_snapshot, "fetched_at", 0.0)
        policies = project_hive_policies(
            current, valid_until=probe.expires_at, now=min(clock, probe.expires_at - 1)
        )
        wanted = {item["config_revision"] for item in policies.values()}
        if len(wanted) != 1:
            return None  # mixed (or no) per-hive revisions: a grant cannot be judged against one
    except Exception:  # noqa: BLE001 - not computable: the caller prints the generic command
        return None
    return tuple(
        frame
        for frame, revisions in probe.frame_grants
        if any(revision not in wanted for revision in revisions)
    )


def rebind_commands(revision: str, frames=None) -> list[str]:
    """The exact repair, in the order it must run.

    Every rebind publishes a new authority head, so only the first command can carry the head
    known now; each later one is told to re-read ``revision`` from ``bh hq authority status``.
    ``--frame`` does what the plain rebind does, so the plain command is dropped once
    ``--frame`` lines follow. ``frames`` None means the list could not be computed."""
    base = "bh hq authority rebind"
    if not frames:
        return [f"{base} --expected-revision {revision} {TAIL}"]
    return [
        f"{base} --frame {frame} --expected-revision {revision if i == 0 else NEXT_REVISION} {TAIL}"
        for i, frame in enumerate(frames)
    ]


def probe_authority(store) -> AuthorityProbe | None:
    """Read the authority's bound config head. None means no HQ authority is configured."""
    settings = getattr(store, "settings", None) or {}
    if not settings.get("runtime"):
        return None
    try:
        # Resolved by name: a static edge would close hq_sql_config -> hq_sql_runtime cycle.
        runtime = importlib.import_module(f"{__package__}.hq_sql_runtime")
        authority = runtime.SqlRuntimeAuthority(settings, broker=store.broker, clock=store.clock)
        head, state, crossref, policies = authority.load_state()
    except Exception:  # noqa: BLE001 - degrade, never fail the publish
        return AuthorityProbe(degraded=True)
    probe = AuthorityProbe(
        bound_head=crossref[2],
        authority_head=head,
        frames=_active_frames(state),
        frame_grants=_frame_grants(state),
    )
    try:
        bound, latest, snapshot = store.authority_binding(
            crossref, policies, expires_at=state["expires_at"]
        )
    except Exception:  # noqa: BLE001 - binding unread: fall back to exact-head notices
        return probe
    if not bound:
        return probe
    return replace(
        probe,
        accepted_head=latest,
        bound_snapshot=snapshot,
        policies=policies,
        expires_at=state["expires_at"],
    )


def caveat(route):
    from .hq_rebind_principal import caveat as _caveat

    return _caveat(route)


def client_cert_note() -> str:
    """The operator client-cert requirement every rebind instruction here carries (bh-vu6vpc)."""
    from .hq_rebind_principal import OPERATOR_CLIENT_CERT

    return OPERATOR_CLIENT_CERT


def _tolerated(probe: AuthorityProbe, documents) -> bool:
    """Whether publishing `documents` keeps the authority bound (the shared frame check).

    The new head descends from the head being replaced by construction (CAS publish), and
    that head is accepted, so ancestry holds; only the content check remains.
    """
    if probe.bound_snapshot is None or documents is None:
        return False
    try:
        from .hq_hive_policy import config_head_tolerated

        current = replace(probe.bound_snapshot, documents=tuple(documents))
        clock = getattr(probe.bound_snapshot, "fetched_at", 0.0)
        return config_head_tolerated(
            probe.bound_snapshot,
            current,
            probe.policies,
            valid_until=probe.expires_at,
            now=min(clock, probe.expires_at - 1),
        )
    except Exception:  # noqa: BLE001 - doubt announces
        return False


def announce_before(probe: AuthorityProbe | None, expected_head: str, documents=None) -> None:
    """Pre-publish notice; only when authority is currently bound to the head being replaced
    and the `documents` being published change something frames enforce."""
    if probe is None:
        return
    if probe.degraded:
        _say(
            "notice: HQ authority could not be read, so whether this publish fences frames and "
            "which ones cannot be determined here. If it does, "
            f"{NOT_BOUND}; {POLICY_BOUND}. Off-frame, read the authority head with "
            "`bh hq authority status`, "
            "then run: bh hq authority rebind --expected-revision <authority head> "
            "--operator-key <operator-key-path> --confirm "
            "(and one --frame <frame> rebind per frame `bh host eligible --hive <prefix>` "
            f"reports as failing hive_policy_bound); {client_cert_note()}."
        )
        return
    if expected_head in (probe.bound_head, probe.accepted_head or None) and not _tolerated(
        probe, documents
    ):
        _say(
            f"notice: this publish will unbind HQ authority for {probe.frames} active "
            f"frame(s) (bound to config head {probe.bound_head}): {NOT_BOUND}. "
            "The remedy is printed after the publish."
        )


def announce_after(probe: AuthorityProbe | None, new_head: str, documents=None) -> None:
    """Post-publish notice with the fenced-frame count and the exact off-frame renew command.

    Silent when the published `documents` are tolerated: frames still accept the authority.
    """
    if probe is None or probe.degraded or not new_head or probe.bound_head == new_head:
        return
    if _tolerated(probe, documents):
        return
    frames = fenced_frames(probe, documents)
    lines = [
        "WARNING: fleet-config publish moved the config head; "
        f"{probe.frames} active frame(s) are fenced: {NOT_BOUND}.",
        f"  authority bound head: {probe.bound_head}",
        f"  new config head:      {new_head}",
        f"  {OFF_FRAME}",
    ]
    commands = rebind_commands(probe.authority_head, frames)
    lines += [f"    {command}" for command in commands]
    lines.append(f"  note: {client_cert_note()}.")
    if frames:
        lines.append(
            f"  {POLICY_BOUND}: the --frame lines above are those frames. Each rebind moves the "
            "authority head, so run them in order and put the revision `bh hq authority "
            "status` then reports in --expected-revision."
        )
        # The operator host's route is what matters; the sql caveat also covers api fleets.
        lines.append(f"  caution: {caveat('sql')}")
    elif frames is None:
        lines.append(
            "  Which frames fail hive_policy_bound cannot be computed here (managed hives carry "
            "different frame_policy revisions (or none): align them in fleet.yaml and republish "
            "before any --frame rebind); after the rebind "
            "check `bh host eligible --hive <prefix>` and rebind any frame it reports with "
            "--frame <frame> (preview: bh hq authority rebind --plan --frame <frame>)."
        )
    else:
        lines.append(
            "  No frame policy changed, so no --frame rebind is needed: this plain rebind is "
            "the whole repair."
        )
    lines.append(
        "  --expected-revision is the authority head (the `revision` field of `bh hq "
        "authority status`), not the new config head."
    )
    _say("\n".join(lines))
