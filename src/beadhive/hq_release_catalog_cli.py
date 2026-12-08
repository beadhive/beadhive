"""``bh hq release-catalog`` — import, verify and revoke signed release catalog entries.

HIDDEN while frame release ranges are dormant (bh-vfrem): documented in ``docs/HQ.md``. One
command with an action word (like ``bh hq placement``): ``import VERSION``, ``verify
[VERSION|--all]``, ``revoke VERSION --reason``, ``artifacts [VERSION]`` and the one-time
``provision``. Every action but ``provision`` is bound by the separately
credentialed ``hq.sql.release_catalog`` binding (INSERT on ``hq_release_catalog`` only) in the
operator settings file named by ``--operator-settings`` or ``$BH_HQ_OPERATOR_SETTINGS``.
Verification needs the optional extra ``beadhive[release-verify]``; the rest of ``bh`` imports
without it.

``import`` gets the bundle from GitHub's attestation API, keyed by the wheel's sha256, and the
wheel from PyPI, unless ``--bundle`` / ``--wheel`` name local files (air-gapped imports). It also
appends the release's per-artifact rows from the run's build provenance (bh-crgwa7), except when
both are local; ``artifacts`` lists those rows.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Annotated

import typer

from . import hq_operator_settings, hq_release_catalog

__all__ = ["release_catalog_cmd"]

ACTIONS = ("import", "verify", "revoke", "artifacts", "provision")

#: Absolute path of the operator's Ed25519 key, which signs an import on an ``hq.route: api``
#: host (hq-service verifies the signature; a parameter would change the published operation).
OPERATOR_KEY_ENV = "BH_HQ_OPERATOR_KEY"


def _api_route() -> bool:
    """True on an ``hq.route: api`` host: the catalog is served by hq-service, never SQL."""
    from . import hq_control_plane

    return hq_control_plane.host_route() == "api"


def _api_store(operator_key):
    from . import hq_control_plane
    from .hq_release_catalog_api import ApiReleaseCatalogStore

    port = hq_control_plane.host_api_plane().port
    return ApiReleaseCatalogStore(port, operator_key=operator_key)


def _store(operator_settings):
    path = operator_settings or os.environ.get(hq_operator_settings.ENV) or None
    return hq_operator_settings.release_catalog_store(path)


def _operator(operator_settings):
    """The server-local administrative operator (its ``authority_writer`` binding)."""
    from .hq_sql_operator import SqlRuntimeOperator

    if _api_route():
        raise ValueError(
            "provision is server-local: run it on the hq-service host's SQL route, not an "
            "hq.route api host"
        )
    path = operator_settings or os.environ.get(hq_operator_settings.ENV) or None
    if not path:
        raise ValueError(f"provision needs --operator-settings or {hq_operator_settings.ENV}")
    return SqlRuntimeOperator(hq_operator_settings.load_settings(path))


def _verifier():
    from .hq_release_catalog_sigstore import SigstoreBundleVerifier

    return SigstoreBundleVerifier()


def _remote():
    import httpx

    return hq_release_catalog.HttpSource(httpx.Client(timeout=30))


def release_catalog_cmd(
    action: Annotated[str, typer.Argument(help="import, verify, revoke, artifacts or provision")],
    version: Annotated[str, typer.Argument(metavar="[VERSION]", help="PEP 440 version")] = "",
    reason: Annotated[
        str, typer.Option("--reason", help="revoke: why (kept in the tombstone)")
    ] = "",
    all_: Annotated[bool, typer.Option("--all", help="verify: every active entry")] = False,
    bundle: Annotated[
        Path | None,
        typer.Option("--bundle", help="import: local bundle (default: attestation API)"),
    ] = None,
    wheel: Annotated[
        Path | None, typer.Option("--wheel", help="import: local wheel (default: PyPI)")
    ] = None,
    trusted_root: Annotated[
        Path | None,
        typer.Option(
            "--trusted-root",
            help="pinned Sigstore trusted_root.json: verify offline (default: refresh TUF online)",
        ),
    ] = None,
    operator_settings: Annotated[
        str | None,
        typer.Option(
            "--operator-settings",
            help="operator settings file carrying hq.sql.release_catalog; overrides "
            "$BH_HQ_OPERATOR_SETTINGS",
        ),
    ] = None,
) -> None:
    """HIDDEN — the signed release catalog (docs/HQ.md#release-catalog).

    import VERSION [--bundle F] [--wheel F] [--trusted-root F]: verify the release's Sigstore
    bundle, recompute its digest from the wheel and append it.

    verify [VERSION|--all] [--trusted-root F]: re-verify stored bundles with no fetch.

    revoke VERSION --reason TEXT: append a revocation tombstone (a PyPI yank never revokes).

    artifacts [VERSION]: list the per-artifact rows (version, kind, target, sha256, status).

    On an ``hq.route: api`` host, import, verify and artifacts go through hq-service (import is
    signed with the key named by $BH_HQ_OPERATOR_KEY); revoke and provision are not routed there.

    provision: one-time, idempotent creation of the empty catalog table, run with the SERVER-LOCAL
    administrative operator settings (authority_writer with CREATE; not the catalog writer)."""
    try:
        if action not in ACTIONS:
            raise ValueError(f"unknown action {action!r} (expected one of {', '.join(ACTIONS)})")
        if action == "provision":
            if version or all_ or reason or bundle or wheel or trusted_root:
                raise ValueError("provision takes no other arguments")
            result = _operator(operator_settings).provision_release_catalog()
            typer.echo(json.dumps(result, sort_keys=True))
            return
        if action in ("import", "revoke") and (all_ or not version):
            raise ValueError(f"{action} takes a VERSION" + (" and no --all" if all_ else ""))
        if action == "artifacts" and (all_ or trusted_root):
            raise ValueError("artifacts takes an optional VERSION only")
        if action != "import" and (bundle or wheel):
            raise ValueError("--bundle and --wheel apply to import only")
        if action != "revoke" and reason:
            raise ValueError("--reason applies to revoke only")
        if action == "revoke" and not reason:
            raise ValueError("revoke needs --reason")
        if action == "verify" and bool(version) == all_:
            raise ValueError("verify takes a VERSION or --all")
        api = _api_route()
        operator_key = os.environ.get(OPERATOR_KEY_ENV) or None
        if api and action == "import" and not operator_key:
            raise ValueError(f"import on an hq.route api host needs {OPERATOR_KEY_ENV}")
        if action == "import":
            verifier = _verifier()
            source = hq_release_catalog.ComposedSource(_remote, bundle, wheel)
            from . import hq_release_artifact

            result = hq_release_artifact.import_release(
                version,
                source=source,
                verifier=verifier,
                store=_api_store(operator_key) if api else _store(operator_settings),
                trusted_root=trusted_root,
            )
        elif action == "artifacts":
            from . import hq_release_artifact

            store = _api_store(None) if api else _store(operator_settings)
            wanted = hq_release_catalog.normalise_version(version) if version else None
            rows = hq_release_artifact.read_artifacts(
                lambda name: store.rows(wanted, catalog=name), wanted
            )
            result = {"artifacts": [row.as_dict() for row in rows]}
        elif action == "revoke":
            result = hq_release_catalog.revoke_release(
                version, reason, store=_api_store(None) if api else _store(operator_settings)
            )
        else:
            result = hq_release_catalog.verify_rows(
                store=_api_store(None) if api else _store(operator_settings),
                verifier=_verifier(),
                version=version or None,
                trusted_root=trusted_root,
            )
            if result["failed"]:
                typer.echo(json.dumps(result, sort_keys=True))
                raise typer.Exit(1)
        typer.echo(json.dumps(result, sort_keys=True))
    except (hq_release_catalog.CatalogError, ValueError, OSError, RuntimeError) as exc:
        typer.echo(f"release-catalog refused: {exc}", err=True)
        raise typer.Exit(1) from exc
