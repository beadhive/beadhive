"""Explicit operator provisioning, durable observation and expiry renewal."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Annotated

import typer

from . import (
    config,
    host_heartbeat,
    hq_authority_ceiling,
    hq_authority_enforce,
    hq_authority_expiry,
    hq_control_plane,
    hq_operator_settings,
    hq_sql_inbox_retention,
)

DURATION_METAVAR = "INTEGER"
"""Help type for :func:`duration_seconds` options: the wire value is integer seconds."""


def _hive_targets():
    """Every registered hive, for the join's writer-placement report (bh-7e01c); ``None``
    (no report) when the config cannot be read — the report never fails a join."""
    from . import registry

    try:
        return registry.all_hive_targets(config.load())
    except Exception:  # noqa: BLE001 - advisory report only
        return None


def duration_seconds(value) -> int:
    """Typer ``parser=`` for integer-seconds options that also accept ``36h`` / ``7d``.

    Public typer API only (bh-q2a2k): ``parser=`` works from typer 0.12 through 0.29+, unlike the
    vendored ``typer._click.types.IntParamType`` + ``click_type=`` that typer 0.29 removed. A bad
    value raises :class:`typer.BadParameter`, so Typer reports a usage error naming the option.
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(hq_authority_ceiling.parse_duration(value))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None


def _operator_mode_scope(command):
    """Resolve ``hq.authority_mode`` from the same ``--operator-settings`` file that selects the
    plane (bh-l4q0s); the signature is preserved for Typer."""

    @functools.wraps(command)
    def wrapped(*args, **kwargs):
        with hq_authority_enforce.operator_settings(kwargs.get("operator_settings")):
            return command(*args, **kwargs)

    return wrapped


def _manifest_document(path, frame):
    """The host manifest ``publish-manifest`` sends: *path* (default ``<hq>/hosts/<frame>.yaml``)
    validated as a :class:`~beadhive.hosts.HostManifest` and dumped exactly as ``bh host init``
    publishes it, so an already-committed manifest is recognised byte for byte."""
    from pydantic import ValidationError
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    from . import hosts

    if path is None:
        if not frame:
            raise hq_control_plane.ControlPlaneError(
                "publish-manifest requires --manifest <file> (the frame's hosts/HOST_ID.yaml) "
                "or --frame HOST_ID with that file under this HQ's hosts/"
            )
        path = hosts.manifest_path(config.hq_dir(), frame)
    try:
        raw = YAML(typ="safe").load(Path(path).read_text())
    except (OSError, YAMLError) as exc:
        raise hq_control_plane.ControlPlaneError(
            f"publish-manifest: cannot read the manifest {path}: {exc}"
        ) from None
    if isinstance(raw, dict) and "state" not in raw:
        raw = {**raw, "state": "active"}
    try:
        document = hosts.HostManifest.model_validate(raw)
    except ValidationError as exc:
        raise hq_control_plane.ControlPlaneError(
            f"publish-manifest: {path} is not a host manifest: {exc.error_count()} invalid field(s)"
        ) from None
    if frame and document.host_id != frame:
        raise hq_control_plane.ControlPlaneError(
            f"publish-manifest: {path} is the manifest of {document.host_id}, not --frame {frame}"
        )
    return document.model_dump(mode="json", exclude_none=True)


@_operator_mode_scope
def authority_cmd(
    action: str = typer.Argument(
        ...,
        help="install, bind, bind-beadyard, grant, observe, rebind, renew (deprecated alias of "
        "rebind), status, check, prune-inbox, mode (show the fleet default authority mode), "
        "mode-signed / mode-trusted (set it), profile (show the fleet trust profile), "
        "profile-open / profile-trusted / profile-verified / profile-attested (publish it), "
        "join (open admission in a trusted fleet; "
        "hq.route api: --record names the signed admission hand-off), sign-admission (hq.route "
        "api operator: review and, with --confirm, sign a frame's admission plan --record), "
        "release-policy <plan|apply> (reviewed per-frame release range, no epoch advance; two "
        "routes, picked by this host's hq.route: api, through hq-service, which verifies the "
        "operator signature before it publishes - for signed publication use this, from the api "
        "operator seat with --operator-key - or sql, with the SQL HQ authority-writer binding; "
        "a Git HQ refuses it), or publish-manifest (hq.route api: publish a host manifest and "
        "rebind onto it in one signed operation, hq-service v0.1.3)",
    ),
    record: Annotated[Path | None, typer.Option("--record")] = None,
    frame: str = typer.Option("", "--frame"),
    public_key: Annotated[Path | None, typer.Option("--public-key")] = None,
    generation: str = typer.Option("", "--generation"),
    expected: str = typer.Option("", "--expected-revision"),
    operator_key: Annotated[Path | None, typer.Option("--operator-key")] = None,
    interpreter: Annotated[Path | None, typer.Option("--interpreter")] = None,
    confirm_server_custody: bool = typer.Option(False, "--confirm-server-custody"),
    server_root: Annotated[Path | None, typer.Option("--server-root")] = None,
    socket_path: Annotated[Path | None, typer.Option("--socket-path")] = None,
    policy_digest: str = typer.Option("", "--policy-digest"),
    role: str = typer.Option("frame", "--role"),
    holder_id: str = typer.Option("", "--holder-id"),
    duration: Annotated[
        int | None,
        typer.Option(
            "--duration",
            parser=duration_seconds,
            metavar=DURATION_METAVAR,
            help="rebind/renew: opt-in expiry, seconds or e.g. 7d / 36h; omitted, the authority "
            "does not expire",
        ),
    ] = None,
    client_interpreter: Annotated[Path | None, typer.Option("--client-interpreter")] = None,
    confirm: bool = typer.Option(False, "--confirm"),
    operator_settings: Annotated[
        str | None,
        typer.Option(
            "--operator-settings",
            help="operator settings file (JSON/YAML); overrides $BH_HQ_OPERATOR_SETTINGS",
        ),
    ] = None,
    max_duration: Annotated[
        str | None,
        typer.Option(
            "--max-duration",
            help="rebind/renew: ceiling for an explicit --duration, seconds or e.g. 7d; overrides "
            "operator settings and $BH_HQ_AUTHORITY_MAX_DURATION (default unlimited)",
        ),
    ] = None,
    min_remaining: Annotated[
        str | None,
        typer.Option(
            "--min-remaining",
            help="check: fail when less than this remains, e.g. 6h; overrides "
            "$BH_HQ_AUTHORITY_MIN_REMAINING",
        ),
    ] = None,
    spec: str = typer.Option(
        "",
        "--spec",
        help="release-policy: range, e.g. 0.28.x, ~0.28, ^0.28.2, 1.x, '0.27 - 0.29' or PEP 440; "
        "normalised before signing; the output shows it as proposed_spec beside the grant's "
        "current_spec. 'none' drops the policy",
    ),
    allow_downgrade: bool = typer.Option(
        False,
        "--allow-downgrade",
        help="release-policy: accept a range that excludes the attested release but admits lower",
    ),
    allow_unknown_readers: bool = typer.Option(
        False,
        "--allow-unknown-readers",
        help="release-policy: waive ALL frames with no (or an unparseable) attested release, "
        "after checking what each one runs: a frame older than 0.29.0 cannot read an authority "
        "that holds a policy. A release attested below 0.29.0 can never be waived",
    ),
    plan_sha256: str = typer.Option(
        "", "--plan-sha256", help="release-policy apply: exact reviewed plan digest"
    ),
    verb: str = typer.Argument("", help="release-policy: plan or apply"),
    plan: bool = typer.Option(
        False,
        "--plan",
        help="rebind / publish-manifest (hq.route api): print hq-service's plan and change "
        "nothing; needs no --confirm or key",
    ),
    manifest: Annotated[
        Path | None,
        typer.Option(
            "--manifest",
            help="publish-manifest: the host manifest file (YAML or JSON) the frame's `bh host "
            "init` wrote; default <hq>/hosts/<--frame>.yaml",
        ),
    ] = None,
) -> None:
    if verb and action != "release-policy":
        # The second positional belongs to release-policy only; keep every other action's
        # usage error (exit 2) for stray arguments, e.g. `mode trusted`.
        raise typer.BadParameter(f"unexpected extra argument ({verb})")
    if plan and action not in {"rebind", "renew", "publish-manifest"}:
        raise typer.BadParameter(f"--plan applies to rebind and publish-manifest, not {action}")
    try:
        # The fleet default rides in the action value (`mode-trusted`), so the published
        # hq.authority operation keeps its parameter list (bh-taa04.3).
        if action == "mode" or action.startswith("mode-"):
            from . import hq_authority_fleet_mode

            result = hq_authority_fleet_mode.mode_cmd(
                action.removeprefix("mode").removeprefix("-"),
                operator_settings=operator_settings,
                operator_key=operator_key,
                confirm=confirm,
                max_duration=max_duration,
            )
            typer.echo(json.dumps(result, sort_keys=True))
            return
        # The fleet trust profile rides in the action value too (`profile-trusted`, bh-bc2rj).
        if action == "profile" or action.startswith("profile-"):
            from . import hq_authority_fleet_mode

            result = hq_authority_fleet_mode.profile_cmd(
                action.removeprefix("profile").removeprefix("-"),
                operator_settings=operator_settings,
                operator_key=operator_key,
                confirm=confirm,
                max_duration=max_duration,
            )
            typer.echo(json.dumps(result, sort_keys=True))
            return
        if action == "join":
            from . import hq_authority_fleet_mode

            result = hq_authority_fleet_mode.join_cmd(
                frame,
                public_key,
                operator_settings=operator_settings,
                operator_key=operator_key,
                confirm=confirm,
                record=record,
                state_dir=config.home() / "state",
                hive_targets=_hive_targets(),
            )
            typer.echo(json.dumps(result, sort_keys=True))
            from . import hq_open_admission

            for line in hq_open_admission.placement_lines(result):
                typer.echo(f"⚠ {line}", err=True)
            return
        if action == "sign-admission":
            # The operator's half of the route=api signed admission (bh-j7pdz): review the
            # frame's admission plan against the current authority and, with --confirm, sign
            # it in place. It calls no write route (the admission route is the frame's own).
            from . import hq_admission_signing, hq_open_admission

            signing_plane = hq_operator_settings.select_plane(operator_settings)
            result = hq_admission_signing.sign(
                record,
                authority=lambda: hq_open_admission.operator_state(signing_plane),
                operator_key=str(operator_key) if operator_key is not None else "",
                confirm=confirm,
                frame=frame,
            )
            typer.echo(json.dumps(result, sort_keys=True))
            return
        if (operator_settings or hq_operator_settings.configured()) and action in {
            "install",
            "bind",
        }:
            raise hq_control_plane.ControlPlaneError(
                f"{hq_operator_settings.ENV} / --operator-settings applies to rebind, renew, "
                "grant, observe, bind-beadyard, status, check and prune-inbox"
            )
        plane = hq_operator_settings.select_plane(operator_settings)
        if action == "status":
            # Per-host, per-process: BH_HQ_AUTHORITY_ENFORCE=false (UNSUPPORTED, bh-6pqul).
            result = hq_authority_expiry.authority_status(plane)
            result = {
                **result,
                # signed is true only when the head's signature verified (docs/HQ.md).
                **hq_authority_expiry.head_signature(plane, result),
                "enforcement": hq_authority_enforce.status(),
            }
        elif action == "check":
            try:
                floor = (
                    hq_authority_expiry.parse_duration(min_remaining, name="--min-remaining")
                    if min_remaining
                    else hq_authority_expiry.min_remaining()
                )
            except ValueError as exc:
                raise hq_control_plane.ControlPlaneError(str(exc)) from None
            healthy, result, message = hq_authority_expiry.check(plane, min_remaining=floor)
            typer.echo(message, err=not healthy)
            typer.echo(json.dumps(result, sort_keys=True))
            if not healthy:
                raise SystemExit(1)
            return
        elif action == "release-policy":
            if verb not in {"plan", "apply"} or not frame:
                raise hq_control_plane.ControlPlaneError(
                    "release-policy requires 'plan' or 'apply' and --frame"
                )
            result = plane.release_policy(
                frame,
                verb,
                spec=spec,
                plan_sha256=plan_sha256,
                operator_key=str(operator_key) if operator_key is not None else "",
                confirm=confirm,
                allow_downgrade=allow_downgrade,
                allow_unknown_readers=allow_unknown_readers,
            )
        elif action in {"rebind", "renew"} and plan:
            # Plan-only (bh-hb75g): hq-service plans the rebind and nothing is written, so no
            # --confirm and no key. The SQL and Git planes publish in one step and have no plan.
            if not hasattr(plane, "rebind_plan"):
                raise hq_control_plane.ControlPlaneError(
                    "rebind --plan needs hq.route api (hq-service plans the rebind)"
                )
            result = plane.rebind_plan(
                expected=expected,
                duration=duration,
                ceiling=hq_authority_ceiling.resolve_ceiling(
                    cli=max_duration, settings=getattr(plane, "authority_max_duration_s", None)
                ),
                frame=frame or None,
            )
            # bh-vjfwrc: say plainly what the frame rebind does to the frame's principal.
            from .hq_rebind_principal import plan_notes

            for line in plan_notes(result if frame else None):
                typer.echo(f"⚠ {line}", err=True)
        elif action == "publish-manifest":
            if not hasattr(plane, "operator_publish_manifest"):
                raise hq_control_plane.ControlPlaneError(
                    "publish-manifest needs hq.route api (hq-service v0.1.3); on the SQL route "
                    "`bh host init` publishes the manifest and `bh hq authority rebind` moves "
                    "the authority onto it"
                )
            result = plane.operator_publish_manifest(
                _manifest_document(manifest, frame),
                plan_only=plan,
                confirm=confirm,
                operator_key=str(operator_key) if operator_key is not None else "",
                expected=expected,
                duration=duration,
                ceiling=hq_authority_ceiling.resolve_ceiling(
                    cli=max_duration, settings=getattr(plane, "authority_max_duration_s", None)
                ),
            )
        elif action == "prune-inbox":
            # Signed-mode inbox retention (bh-ce886): a dry run unless --confirm. The margin
            # comes from hq.sql.inbox_retention_s > $BH_HQ_INBOX_RETENTION > 1 h; a CLI flag
            # would change the published hq.authority operation, so there is none yet.
            if not frame:
                raise hq_control_plane.ControlPlaneError("prune-inbox requires --frame")
            if not hasattr(plane, "prune_inbox"):
                raise hq_control_plane.ControlPlaneError("prune-inbox requires a SQL HQ")
            from .hq_sql_guard import guard_sql_open

            guard_sql_open("prune-inbox", host_only=True, refuse_only=True)
            try:
                retention = hq_sql_inbox_retention.resolve_retention(
                    settings=getattr(plane, "inbox_retention_s", None)
                )
            except ValueError as exc:
                raise hq_control_plane.ControlPlaneError(str(exc)) from None
            result = {
                **plane.prune_inbox(frame, retention_s=retention.seconds, dry_run=not confirm),
                "retention_source": retention.source,
            }
        else:
            if not confirm:
                raise hq_control_plane.ControlPlaneError("operator mutation requires --confirm")
            if action == "install":
                if public_key is None:
                    raise hq_control_plane.ControlPlaneError(
                        "install requires operator --public-key"
                    )
                digest = hq_control_plane.install_guard(
                    config.hq_dir(),
                    public_key.read_text(),
                    generation,
                    interpreter=str(interpreter) if interpreter else None,
                    confirm_server_custody=confirm_server_custody,
                )
                result = {"policy_digest": digest}
            elif action == "bind":
                if server_root is None or socket_path is None or not policy_digest:
                    raise hq_control_plane.ControlPlaneError(
                        "bind requires server root, socket and trusted policy digest"
                    )
                anchor = hq_control_plane.bind_broker(
                    config.hq_dir(),
                    server_root,
                    socket_path,
                    policy_digest,
                    client_interpreter=str(client_interpreter) if client_interpreter else None,
                    role=role,
                )
                result = {"authority_anchor": str(anchor), "role": role}
            else:
                # Key-less publication is trusted-mode only (bh-l4q0s); a key always signs.
                if hq_authority_enforce.key_required(operator_key):
                    raise hq_control_plane.ControlPlaneError(
                        "mutation requires separate --operator-key"
                    )
                key = str(operator_key) if operator_key is not None else ""
                extra = {}
                if action == "grant":
                    if record is None:
                        raise hq_control_plane.ControlPlaneError("grant requires operator --record")
                    data = json.loads(record.read_text())
                    if set(data) != {"authority", "public_key", "desired"}:
                        raise hq_control_plane.ControlPlaneError("unexpected grant fields")
                    sha = plane.grant(
                        host_heartbeat.ObservationAuthority(**data["authority"]),
                        data["public_key"],
                        data["desired"],
                        expected=expected,
                        operator_key=key,
                    )
                elif action == "observe":
                    sha = plane.accept_observation(
                        frame,
                        expected=expected,
                        operator_key=key,
                        holder_identity=holder_id,
                    )
                elif action in {"rebind", "renew"}:
                    # rebind re-signs the current authority against the current config head
                    # (revision + 1, policies re-projected by the plane). Without --duration it
                    # signs the no-expiry sentinel, so it also converts an expiring 0.23.x
                    # authority into a non-expiring one; --duration opts back into expiry under
                    # the ceiling. `renew` is the deprecated alias (bh-qxabp).
                    if action == "renew":
                        typer.echo(
                            "deprecated: 'bh hq authority renew' is now 'bh hq authority rebind' "
                            "(add --duration <7d|36h|seconds> to keep a finite expiry)",
                            err=True,
                        )
                    # Without --duration the authority does not expire (bh-y929l). An explicit
                    # duration is capped by --max-duration, operator-settings
                    # hq.sql.authority_max_duration_s or $BH_HQ_AUTHORITY_MAX_DURATION, else
                    # unlimited (bh-od8ve). Invalid values are refused, never clamped.
                    ceiling = hq_authority_ceiling.resolve_ceiling(
                        cli=max_duration, settings=getattr(plane, "authority_max_duration_s", None)
                    )
                    # --frame (bh-2chzr) also re-binds that frame's grant to the current
                    # hive frame-policy config revision; omitted, grants keep theirs.
                    sha = plane.renew(
                        expected=expected,
                        operator_key=key,
                        duration=duration,
                        ceiling=ceiling,
                        **({"frame": frame} if frame else {}),
                    )
                    kept = getattr(plane, "last_kept_principal_moves", None) if frame else None
                    if kept:
                        # bh-witi14: SQL-only-fleet rebind; the grant now derives another name
                        # but the frame keeps its provisioned principal.
                        from .hq_rebind_principal import KEEP_RELEASE

                        pairs = ", ".join(
                            f"{move['slot']} {move['principal_before']} -> "
                            f"{move['principal_after']}"
                            for move in kept
                        )
                        typer.echo(
                            f"⚠ frame {frame}: the rebind changed the principal its grant "
                            f"derives ({pairs}), but the frame keeps its provisioned principal "
                            "(account, registry row and tables did not move). It can move to "
                            f"hq.route: api only against hq-service {KEEP_RELEASE} or later.",
                            err=True,
                        )
                    # bh-vjfwrc: the frame's principal may have changed; say so and name the
                    # Gateway re-point even to an operator who skipped --plan. bh-fkuzyn: a
                    # service that keeps it gets the frame-client reminder instead.
                    change = getattr(plane, "last_frame_rebind", None) if frame else None
                    if isinstance(change, dict) and change.get("principal_slots"):
                        from .hq_rebind_principal import applied_notes

                        extra = {
                            field: change.get(field)
                            for field in (
                                "principal_before",
                                "principal_after",
                                "principal_changes",
                                "routes_carried",
                                "principals_kept",
                            )
                        }
                        for line in applied_notes(frame, change):
                            typer.echo(f"⚠ {line}", err=True)
                elif action == "bind-beadyard":
                    sha = plane.bind_beadyard(expected=expected, operator_key=key)
                else:
                    raise hq_control_plane.ControlPlaneError("unknown authority action")
                result = {"revision": sha}
                result.update(extra)
        typer.echo(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"authority refused: {exc}", err=True)
        raise typer.Exit(1) from exc
