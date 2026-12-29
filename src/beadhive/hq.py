"""Factory HQ — the one durable central store.

HQ is the aggregation primary (the cross-hive view that supersedes the disposable ``~/.ws/hub``)
that ALSO holds canonical hq-prefixed control-plane beads. A SINGLETON (kind=hq), registered
ONLY in the ws registry under the RESERVED SYNTHETIC IDENTITY ``local/factory/hq`` — LOCAL infra
like the hub/cache (no remote, never a git-workspace provider). It lives at ``config.hq_dir()``.

`ws hq init` stands it up: bd-init the store (prefix ``hq``), register the synthetic identity,
then move the aggregation role onto it (``bd repo add`` every registered hive + sync). The old
``~/.ws/hub`` is subsumed — rebuildable, no data migration (re-add + sync at the new location).

The store is LOCAL unless the user asks for more (bh-73dtoo): with no ``hq.remote`` set and no
``--create``, ``init`` wires nothing, runs no ``gh`` or ``git push`` and contacts no network.

bh-e0y8.2 extends the SAME verb to turn the local-only store into a *distributable* repo: once a
remote is asked for, ``init`` also (idempotently) scaffolds the documented layout (``fleet.yaml`` +
``workspace.toml`` + ``hosts/``), wires the configured ``hq.remote``, and — after a VERIFIED
three-level backup — pushes ``main`` and ``refs/dolt/data`` for the first time. A re-run once the
remote is already configured is a clean no-op (superseding the old "refuse a second `hq init`"
posture, which predates the remote/distribution story): the singleton guard now only prevents
create-time double-registration, not a harmless idempotent re-run. See ``_wire_remote``.

bh-e0y8.4 adds ``hq clone`` — the mirror image, for a SECOND host that has no local HQ at all:
``git clone`` the remote's ``main`` + hydrate bead state from ``refs/dolt/data`` via ``bd
bootstrap`` (the same seam ``hub._fetch_cache`` already uses to hydrate an uncloned hive), then
register the synthetic identity so ``bh hq bd ready`` resolves to it. See ``clone``.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

import typer
from ruamel.yaml import YAML

from . import (
    config,
    config_leak_guard,
    engine,
    git_identity,
    gitworkspace,
    guard,
    hub,
    jsonout,
    registry,
    route,
    safety,
    store_locator,
)
from .adapters import bd_store_selectors, userfile
from .bd import err_line
from .bd import run as run_bd
from .beadyard_identity_file import create_identity
from .dolt_remote import redact_url
from .hq_manifest_publication import HostPublicationError as HostPublicationError
from .hq_manifest_publication import _publish_host_manifest_git as _publish_host_manifest_git
from .identity import resolve_actor
from .run import run

GIT_TIMEOUT = 30.0  # seconds — bounds a git ls-remote/fetch/push so a wedged remote can't hang
BD_TIMEOUT = 120.0  # seconds — matches engine.STATE_TIMEOUT for the bd dolt/status calls below

# fleet.yaml carries only the shared/fleet-truth keys (docs/design/multi-host-model-adr.md):
# host-local keys (worktrees.path, otel.endpoint, identity, dispatch budgets, …) stay out.
_FLEET_KEYS = (
    "schema_version",
    "delimiter",
    "orgs",
    "dimensions",
    "exclude",
    "managed_repos",
    "work",
    "passthrough",
)
# regenerable — pure waste in a backup (bh-e0y8.2 acceptance amendment).
_DOLT_EXCLUDE_DIR = "git-remote-cache"
# Every artifact name inside a dated HQ backup set, in ONE place (bh-areg.1) — shared with
# `hq_restore` (imported lazily there, same precedent as `hq_restore._backup_root`), so backup
# and restore never drift on the artifact name.
#
# bh-5009a dropped the redundant `hq-` prefix from all three: the containing path
# (`backups/hq/<instant>/`) already names the hive, and the un-prefixed names are now identical
# to the migrate root's, so one set of tooling reads either. The pre-bh-5009a names are still
# accepted on the READ side (`hq_restore._find_artifact`) — sets written before this bead are the
# only pre-push backup a host has, and renaming them out of existence is precisely the failure
# this contract exists to prevent.
_DOLT_NATIVE_DIRNAME = "dolt-native"
_JSONL_NAME = "issues.jsonl"
_TAR_NAME = "embeddeddolt.tar.gz"
_LEGACY_ARTIFACT_NAMES = {
    _DOLT_NATIVE_DIRNAME: "hq-dolt-native",
    _JSONL_NAME: "hq-issues.jsonl",
    _TAR_NAME: "hq-embeddeddolt.tar.gz",
}


def init_store() -> None:
    """Core of ``bh hq init`` (no singleton gate, no ``typer.Exit``): stand up the store.

    Reuses ``hub.ensure_store`` to bd-init a durable git+bd store at ``config.hq_dir()`` with
    prefix ``hq`` and registers the reserved synthetic identity. Callers own the singleton
    check — this is the seam ``escalate``'s consent-prompted auto-init calls directly
    (bh-ufne), never a subprocess.

    IT NO LONGER AGGREGATES (bh-89wxf.2), and so it no longer returns a failed-hive list.
    This used to finish with ``hub.sync()`` to "move the aggregation role onto HQ", which is
    the very thing that put a derived per-host aggregate and HQ's authoritative beads on one
    Dolt remote path. Standing up HQ has nothing to do with hydrating the fleet; `bh sync`
    owns that, and lands it in the hub."""
    hq_dir = config.hq_dir()
    hq_dir.parent.mkdir(parents=True, exist_ok=True)
    # The local HQ path is already governed by the host's protected BH_HOME custody.
    # Serialize fresh setup, including its marker and registry registration, by path.
    tag = hashlib.sha256(str(hq_dir.absolute()).encode()).hexdigest()[:20]
    lock_path = hq_dir.parent / f".beadyard-hq-{tag}.lock"
    pending = hq_dir.parent / f".beadyard-hq-{tag}.pending"
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        if hq_dir.is_symlink():
            raise RuntimeError("HQ path cannot be a symlink during identity setup")
        fresh_git = not (hq_dir / ".git").exists()
        if fresh_git and not pending.exists():
            marker_fd = os.open(
                pending,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            try:
                os.fsync(marker_fd)
            finally:
                os.close(marker_fd)
            directory_fd = os.open(hq_dir.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        # Create the store before registration. The durable marker distinguishes
        # a partially created new HQ from an existing, unbound legacy HQ.
        hq = hub.ensure_store(hq_dir, registry.HQ_PREFIX)
        if pending.exists():
            initialized = _git(["branch", "-M", "main"], hq)
            if initialized.returncode:
                raise RuntimeError(f"cannot initialize HQ main branch: {err_line(initialized)}")
            create_identity(hq)
        registry.register(
            registry.HQ_PROVIDER,
            registry.HQ_ORG,
            registry.HQ_REPO,
            registry.HQ_PREFIX,
            registry.HQ_KIND,
        )
        if pending.exists():
            pending.unlink()
            directory_fd = os.open(hq_dir.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        os.close(lock_fd)
    typer.echo(f"✓ Factory HQ store initialized at {hq} (prefix '{registry.HQ_PREFIX}', kind=hq)")


def init(*, dry_run: bool = False, auto: bool = False, create: bool = False) -> None:
    """Stand up the Factory HQ store (first call only) and — idempotently, and only when a
    remote was asked for (``hq.remote`` or ``--create``) — scaffold its distributable layout,
    wire that remote, and push (bh-e0y8.2, bh-73dtoo).

    First call ever (no HQ registered): creates the store (``init_store``), then wires the
    remote, if one was asked for. Every later call: the store already exists — skip straight to
    (idempotent) remote wiring, which itself no-ops once the remote is configured. ``--dry-run``
    previews the pre-push backup plan with zero mutation; against a not-yet-created store it can
    only report that the store itself would be created (there is nothing local yet to back up)."""
    # bh-17eb: self-heal a stale un-migrated host config before validating — an idempotent
    # re-run on a host that already joined a fleet must not hard-fail here, before this host's
    # own `_wire_remote`/`scaffold_layout` even get a chance to run.
    if config.fleet_sql_selected():
        snapshot = config.fleet_snapshot()
        prefix = "DRY-RUN " if dry_run else ""
        typer.echo(f"{prefix}central HQ config attached at revision {snapshot.commit_revision}")
        return
    cfg = config.load_reconciling()
    existing = registry.hive_of_kind(cfg, registry.HQ_KIND)
    if existing is None:
        if dry_run:
            typer.echo(
                f"DRY-RUN would stand up Factory HQ store at {config.hq_dir()} "
                f"(prefix '{registry.HQ_PREFIX}')"
            )
            if not (create or _set_remote(cfg)):
                _say_local(tag="DRY-RUN ")
            return
        init_store()
        cfg = config.load()  # init_store just registered HQ — reload before remote wiring
    else:
        try:
            triplet = registry.hive_key(existing)
        except registry.FleetEntryError as exc:
            typer.echo(f"error: the registered HQ entry is malformed: {exc}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(f"✓ Factory HQ already initialized: {triplet} → {config.hq_dir()} (no-op)")

    _wire_remote(cfg, dry_run=dry_run, auto=auto, create=create)


# ---- bh hq push / bh hq status: publish + report after the first push (bh-z9hl) ----------
#
# `_wire_remote`'s ``engine.push_state`` call above is ONE-SHOT — it fires only on the first-
# wiring path and every later ``bh hq init`` hits the "remote already configured" no-op. There
# was no verb to publish HQ again: keeping it current meant knowing to hand-run ``bh sync`` +
# ``git -C ~/.beadhive/hq push`` + ``cd ~/.beadhive/hq && bd dolt push``, in that order, with
# no CLI surface saying so. ``push`` is that verb; ``status`` is its read-only counterpart.
#
# Both reuse ``safety.scan(hq_dir, fetch=True)`` — the SAME ahead/behind machinery
# ``bh hive sync-remote``/``bh doctor`` already trust — rather than hand-rolling a second ahead/
# behind computation. ``fetch=True`` pays for one real network call (``bd federation status``)
# so the Dolt half's ahead/behind is verified, not guessed; the git half is read from cached
# remote-tracking refs (no implicit ``git fetch`` — matches `doctor`'s zero-surprise-network
# ethos) and is only meaningful once ``main`` carries upstream tracking, which is exactly what
# ``_wire_remote``'s ``-u`` fix above guarantees.


def _hq_dir_or_exit() -> Path:
    hq_dir = config.hq_dir()
    if not (hq_dir / ".beads").is_dir():
        typer.echo(
            f"✗ Factory HQ is not initialized — run `{config.BINARY_ALIAS} hq init` first",
            err=True,
        )
        raise typer.Exit(1)
    return hq_dir


def _hq_main_branch(result: safety.ScanResult):
    return next((b for b in result.branches if b.name == "main"), None)


def _branch_status_line(branch) -> str:
    if branch is None:
        return "no local `main` branch"
    if not branch.has_upstream:
        return "`main` has no upstream tracking configured"
    if branch.ahead and branch.behind:
        return f"`main` diverged from origin/main ({branch.ahead} ahead, {branch.behind} behind)"
    if branch.ahead:
        return f"`main` is {branch.ahead} commit(s) ahead of origin/main"
    if branch.behind:
        return f"`main` is {branch.behind} commit(s) behind origin/main"
    return "`main` is up to date with origin/main"


def _dolt_status_line(dolt) -> str:
    if dolt.status == "clean":
        return "refs/dolt/data is up to date with origin"
    if dolt.status == "ahead":
        return f"refs/dolt/data is {dolt.ahead} commit(s) ahead of origin"
    if dolt.status == "behind":
        return f"refs/dolt/data is {dolt.behind} commit(s) behind origin"
    if dolt.status == "diverged":
        return f"refs/dolt/data diverged from origin ({dolt.ahead} ahead, {dolt.behind} behind)"
    if dolt.status == "no-remote":
        return "no Dolt remote configured"
    if dolt.status == "unknown":
        return f"could not be verified ({dolt.reason or 'unreachable'})"
    return f"refs/dolt/data: {dolt.status}"


# dolt states worth attempting a push for — mirrors `sync_remote._DOLT_PUSHABLE` (the SAME
# vocabulary `bh hive sync-remote` already trusts): "unknown" is bd's embedded engine's default
# (no read-only ahead/behind primitive without `fetch=True`, which `status`/`push` both pass),
# treated as "attempt the idempotent `bd dolt push` and trust its own success/failure".
_DOLT_PUSHABLE = frozenset({"ahead", "diverged", "no-remote", "unknown"})

_HQ_STATUS_SCHEMA_VERSION = 1


def _hq_identity() -> dict[str, str]:
    """The reserved singleton identity, expanded so consumers never parse its ID."""

    return {
        "canonical_id": "/".join(registry.HQ_TRIPLET),
        "provider": registry.HQ_PROVIDER,
        "organization": registry.HQ_ORG,
        "repository": registry.HQ_REPO,
        "prefix": registry.HQ_PREFIX,
        "kind": registry.HQ_KIND,
    }


def _hq_git_status(branch) -> dict[str, object]:
    if branch is None:
        state = "no-main"
    elif not branch.has_upstream:
        state = "no-upstream"
    elif branch.ahead and branch.behind:
        state = "diverged"
    elif branch.ahead:
        state = "ahead"
    elif branch.behind:
        state = "behind"
    else:
        state = "clean"
    return {
        "state": state,
        "ahead": branch.ahead if branch is not None else None,
        "behind": branch.behind if branch is not None else None,
        "has_upstream": branch.has_upstream if branch is not None else None,
        "dirty": branch.dirty if branch is not None else None,
    }


def _hq_remote_status(result: safety.ScanResult) -> dict[str, object]:
    branch = _hq_main_branch(result)
    dolt = result.dolt_ref
    return {
        "configured": result.has_origin,
        "working_tree_dirty": any(item.dirty for item in result.branches),
        "git": _hq_git_status(branch),
        "dolt": {
            "state": dolt.status,
            "ahead": dolt.ahead,
            "behind": dolt.behind,
            "reason": dolt.reason or None,
        },
    }


def _hq_status_revision(observation: dict[str, object]) -> str:
    encoded = json.dumps(observation, sort_keys=True, separators=(",", ":")).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def local_readiness(hq_dir: Path) -> str:
    """Observe only local HQ initialization, without fetching or scanning remote state."""

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    root_descriptor: int | None = None
    state_descriptor: int | None = None
    try:
        root_descriptor = os.open(hq_dir, flags)
        state_descriptor = os.open(".beads", flags, dir_fd=root_descriptor)
    except FileNotFoundError:
        return "hq_not_initialized" if root_descriptor is not None else "hq_path_unavailable"
    except OSError:
        return "hq_path_unavailable"
    finally:
        if state_descriptor is not None:
            os.close(state_descriptor)
        if root_descriptor is not None:
            os.close(root_descriptor)
    return "ready"


def _beads_channel_status(hq_dir: Path, *, local_ready: bool) -> dict[str, str]:
    """Probe retained HQ Beads with a bounded, read-only DB-backed status command."""
    if not local_ready:
        return {"state": "unavailable", "reason_code": "hq_not_initialized"}
    try:
        from . import bd_cli

        result = bd_cli.status_snapshot(hq_dir, timeout=10)
        if result.returncode == 0:
            parsed = json.loads(result.stdout or "null")
            summary = parsed.get("summary") if isinstance(parsed, dict) else None
            count = summary.get("total_issues") if isinstance(summary, dict) else None
            if type(count) is int and count >= 0:
                return {"state": "available", "reason_code": "beads_status_readable"}
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        pass
    return {"state": "unavailable", "reason_code": "beads_status_unavailable"}


def status_payload(*, generated_at: int | None = None) -> dict[str, object]:
    """Build the v1 machine projection for the local Factory HQ singleton.

    This is deliberately an observation, not an action surface.  In particular,
    ``retirement.intent`` is advisory input for a consumer that independently proves plugin
    ownership and local safety; it never authorizes a Beadhive lifecycle transition.
    """

    if config.fleet_sql_selected():
        now = generated_at if generated_at is not None else time.time_ns() // 1_000_000
        hq_dir = config.hq_dir()
        local = local_readiness(hq_dir)
        try:
            snapshot = config.fleet_snapshot()
            config_state = {
                "state": "available",
                "backend_identity": snapshot.backend_identity,
                "revision": snapshot.commit_revision,
                "generation": snapshot.generation,
                "valid_until": snapshot.valid_until,
            }
        except Exception:
            config_state = {"state": "unavailable", "reason_code": "config_sql_unavailable"}
        remote = None
        if local == "ready":
            try:
                remote = _hq_remote_status(safety.scan(hq_dir, fetch=True))
            except OSError:
                pass
        remote_observable = remote is not None
        beads_channel = _beads_channel_status(hq_dir, local_ready=local == "ready")
        observation = {
            "identity": _hq_identity(),
            "cwd": str(hq_dir) if local == "ready" else None,
            "availability": {
                "state": "available" if remote_observable else "unavailable",
                "reason_code": "hq_initialized" if remote_observable else "hq_status_unavailable",
            },
            "coverage": {
                "state": "complete" if remote_observable else "partial",
                "sources": {
                    "identity": {"state": "complete"},
                    "path": {"state": "complete" if local == "ready" else "unavailable"},
                    "status": {"state": "complete" if remote_observable else "unavailable"},
                },
            },
            "remote": remote,
            "retirement": {
                "intent": "retain",
                "reason_code": "hq_available" if remote_observable else "hq_facts_incomplete",
                "advisory": True,
            },
            "config_authority": config_state,
            "beads_channel": beads_channel,
        }
        return jsonout.envelope(
            "hq status",
            _HQ_STATUS_SCHEMA_VERSION,
            {
                "source_revision": _hq_status_revision(observation),
                "generated_at": now,
                "freshness": {
                    "state": (
                        "fresh"
                        if remote_observable and config_state["state"] == "available"
                        else "unknown"
                    ),
                    "as_of": (
                        now if remote_observable and config_state["state"] == "available" else None
                    ),
                },
                **observation,
                "warnings": []
                if config_state["state"] == "available"
                else [
                    {
                        "code": "config_sql_unavailable",
                        "detail": "Committed SQL configuration could not be observed.",
                    }
                ],
            },
        )

    now = generated_at if generated_at is not None else time.time_ns() // 1_000_000
    identity = _hq_identity()
    try:
        hq_dir = config.hq_dir().resolve()
    except (OSError, RuntimeError):
        # Preserve the configured lexical target for diagnostics, but do not call it canonical
        # or let an unreadable path authorize creation/retirement.
        hq_dir = config.hq_dir().absolute()
        path_observable = False
    else:
        path_observable = True

    remote: dict[str, object] | None = None
    warning: dict[str, str] | None = None
    if not path_observable:
        availability = {"state": "unavailable", "reason_code": "hq_path_unavailable"}
        coverage_state = "unavailable"
    else:
        try:
            initialized = stat.S_ISDIR((hq_dir / ".beads").stat().st_mode)
        except FileNotFoundError:
            initialized = False
        except OSError:
            initialized = False
            path_observable = False
        if not path_observable:
            availability = {"state": "unavailable", "reason_code": "hq_path_unavailable"}
            coverage_state = "unavailable"
        elif not initialized:
            availability = {"state": "absent", "reason_code": "hq_not_initialized"}
            coverage_state = "complete"
        else:
            try:
                remote = _hq_remote_status(safety.scan(hq_dir, fetch=True))
            except OSError as exc:
                availability = {
                    "state": "unavailable",
                    "reason_code": "hq_status_unavailable",
                }
                coverage_state = "partial"
                warning = {
                    "code": "hq_status_unavailable",
                    "detail": (str(exc) or "Factory HQ status could not be observed.")[:512],
                }
            else:
                availability = {"state": "available", "reason_code": "hq_initialized"}
                coverage_state = "complete"

    if availability["state"] == "absent" and coverage_state == "complete":
        retirement = {
            "intent": "retire",
            "reason_code": "hq_authoritatively_absent",
            "advisory": True,
        }
    elif availability["state"] == "available":
        retirement = {
            "intent": "retain",
            "reason_code": "hq_available",
            "advisory": True,
        }
    else:
        retirement = {
            "intent": "retain",
            "reason_code": "hq_facts_incomplete",
            "advisory": True,
        }

    coverage = {
        "state": coverage_state,
        "sources": {
            "identity": {"state": "complete"},
            "path": {"state": "complete" if path_observable else "unavailable"},
            "status": {"state": coverage_state},
        },
    }
    observation: dict[str, object] = {
        "identity": identity,
        "cwd": str(hq_dir) if path_observable else None,
        "availability": availability,
        "coverage": coverage,
        "remote": remote,
        "retirement": retirement,
    }
    source_revision = _hq_status_revision(observation)
    return jsonout.envelope(
        "hq status",
        _HQ_STATUS_SCHEMA_VERSION,
        {
            "source_revision": source_revision,
            "generated_at": now,
            "freshness": {
                "state": "fresh" if coverage_state == "complete" else "unknown",
                "as_of": now if coverage_state == "complete" else None,
            },
            **observation,
            "warnings": [warning] if warning is not None else [],
        },
    )


def status(*, as_json: bool = False) -> None:
    """`bh hq status`: read-only ahead/behind report for BOTH halves of HQ against its wired
    remote (bh-z9hl) — the status view nothing previously surfaced (an operator had to `git
    rev-parse main` vs `git ls-remote origin` by hand to find drift). Pays for one real network
    call (`bd federation status`, via `fetch=True`) so the Dolt half's counts are verified."""
    if as_json:
        jsonout.emit(status_payload())
        return

    if config.fleet_sql_selected():
        snapshot = config.fleet_snapshot()
        typer.echo(f"HQ config: committed SQL revision {snapshot.commit_revision}")
        hq_dir = config.hq_dir()
        if local_readiness(hq_dir) != "ready":
            typer.echo("HQ-origin Beads: local store unavailable")
            return
        result = safety.scan(hq_dir, fetch=True)
        typer.echo(f"HQ-origin Beads ({hq_dir})")
        typer.echo(f"  git:  {_branch_status_line(_hq_main_branch(result))}")
        typer.echo(f"  dolt: {_dolt_status_line(result.dolt_ref)}")
        return

    hq_dir = _hq_dir_or_exit()
    result = safety.scan(hq_dir, fetch=True)
    if not result.has_origin:
        typer.echo(
            f"HQ ({hq_dir}) has no remote configured, so it is local to this machine. To add "
            f"one, set hq.remote and run `{config.BINARY_ALIAS} hq init`."
        )
        return

    branch = _hq_main_branch(result)
    dolt = result.dolt_ref
    dirty = any(b.dirty for b in result.branches)

    typer.echo(f"HQ ({hq_dir})")
    typer.echo(f"  git:  {_branch_status_line(branch)}")
    typer.echo(f"  dolt: {_dolt_status_line(dolt)}")
    if dirty:
        typer.echo(
            f"  ⚠ working tree is dirty — `{config.BINARY_ALIAS} hq push` commits it before "
            "publishing"
        )

    git_clean = (
        branch is not None and branch.has_upstream and not branch.ahead and not branch.behind
    )
    dolt_clean = dolt.status == "clean"
    if git_clean and dolt_clean and not dirty:
        typer.echo("✓ HQ is up to date with its remote")
    else:
        typer.echo(f"→ run `{config.BINARY_ALIAS} hq push` to publish")


def _open_admission(host_id: str) -> None:
    """Trusted fleet only (bh-taa04.3): open-admit this frame before it registers, through the
    HQ authority-write binding this host holds (``$BH_HQ_OPERATOR_SETTINGS`` or its own
    anchor). Without one, registration proceeds and the frame waits for a grant as before.

    The fleet trust profile's admission rule decides (bh-sfp9o.4): ``open`` admits on
    registration and ``trusted`` joins, as 0.24.0's trusted fleet does; under ``verified`` /
    ``attested`` (or ``hq.admission_policy: manual``) registration waits for an operator grant
    (:func:`beadhive.hq_admission.join_permitted`)."""
    from . import hq_admission, hq_authority_enforce

    if not hq_authority_enforce.fleet_trusted():
        return
    try:
        profile = hq_authority_enforce.trust_profile()
    except Exception:  # noqa: BLE001 - an unreadable profile never admits
        return
    if not hq_admission.join_permitted(profile):
        return
    from . import host, hq_authority_fleet_mode, hq_open_admission, hq_operator_settings

    try:
        if host.host_id() != host_id:
            return
        plane = hq_operator_settings.select_plane()
        result = hq_open_admission.join(
            plane,
            host_id,
            hq_authority_fleet_mode._local_public_key(),
            hive_targets=_hive_targets(),
        )
        for line in hq_open_admission.placement_lines(result):
            typer.echo(f"⚠ {line}", err=True)
    except (ValueError, OSError, RuntimeError) as exc:
        typer.echo(
            f"⚠ open admission skipped for {host_id}: {exc} (trusted fleet: give this frame HQ "
            "authority-write access, e.g. BH_HQ_OPERATOR_SETTINGS, or run `bh hq authority join "
            f"--frame {host_id} --public-key <key.pub> --confirm` where HQ is writable)",
            err=True,
        )


def _hive_targets():
    """Every registered hive, for a join's writer-placement report (bh-7e01c); ``None`` (no
    report) when the config cannot be read — the report never fails a join."""
    try:
        return registry.all_hive_targets(config.load())
    except Exception:  # noqa: BLE001 - advisory report only
        return None


def _api_route() -> bool:
    """Whether this host is ``hq.route: api``. With no host config there is no api binding but
    ``BH_HQ_ROUTE`` still selects."""
    from .hq_control_plane import host_route
    from .hq_port import configured_route

    try:
        return host_route() == "api"
    except FileNotFoundError:
        return configured_route({}) == "api"


@dataclass(frozen=True)
class HostPublication:
    """What :func:`publish_host_manifest_report` did this run.

    ``changed``: anything was written now (SQL: the registration was written to the inbox;
    api: the join admitted the frame, or the registration was accepted). ``registration`` is
    ``"published"`` (api, accepted now), ``"not-published"`` (api, with ``reason``) or
    ``"submitted"`` (the Git and SQL planes, as before: ``changed`` is their own answer)."""

    changed: bool
    registration: str
    reason: str = ""
    joined: bool = False


def publish_host_manifest(hq_dir: Path, host_id: str, *, attempts: int = 3) -> bool:
    """:func:`publish_host_manifest_report`, reported as whether anything changed; a
    registration this run did not publish is said on stderr."""
    report = publish_host_manifest_report(hq_dir, host_id, attempts=attempts)
    if report.reason:
        typer.echo(f"⚠ registration not published by this run: {report.reason}", err=True)
    return report.changed


def publish_host_manifest_report(
    hq_dir: Path, host_id: str, *, attempts: int = 3
) -> HostPublication:
    """Publish through the selected HQ control-plane binding; in a trusted fleet the frame is
    open-admitted first (:func:`_open_admission`).

    On ``hq.route: api`` (bh-obhfx) the manifest is already committed (``bh host init``
    publishes it through the port), so this is the join: open admission in a trusted fleet,
    reporting whether the frame was admitted now. Then, as on SQL, this incarnation's signed
    registration is published through hq-service (``POST /registrations``, bh-igd1m), which a
    beadyard-bound hive adopt requires (:func:`_api_register`). An api-plane error is raised
    with its allow-list description only (:func:`~beadhive.hq_control_plane.safe_plane_error`),
    never the adapter's text."""
    from .hq_control_plane import (
        HqPlaneRefused,
        HqPlaneUnavailable,
        control_plane,
        safe_plane_error,
    )

    if not _api_route():
        _open_admission(host_id)
        changed = control_plane(hq_dir).publish_registration(host_id, attempts=attempts)
        return HostPublication(changed=bool(changed), registration="submitted")
    plane = control_plane()
    from . import hq_authority_enforce, hq_open_admission

    try:
        # committed, or refused naming the host and the operator publication that serves it
        hq_open_admission.committed_manifest(plane, host_id)
        joined = False
        trusted = hq_authority_enforce.fleet_trusted()
        if trusted:
            from . import hq_authority_fleet_mode

            result = hq_open_admission.join(
                plane,
                host_id,
                hq_authority_fleet_mode._local_public_key(),
                hive_targets=_hive_targets(),
            )
            for line in hq_open_admission.placement_lines(result):
                typer.echo(f"⚠ {line}", err=True)
            joined = bool(result.get("changed"))
    except (HqPlaneUnavailable, HqPlaneRefused) as exc:
        raise safe_plane_error("hq publish", exc) from None
    reason = _api_register(plane, host_id, attempts=attempts, trusted=trusted)
    if reason:
        return HostPublication(joined, "not-published", reason, joined=joined)
    return HostPublication(True, "published", joined=joined)


def _api_register(plane, host_id: str, *, attempts: int, trusted: bool) -> str:
    """Publish this incarnation's registration on an api host: ``""`` when accepted now, else
    why this run did not publish it.

    hq-service keeps ONE registration per incarnation and decides at once, where the SQL
    receiver decides later and drops a repeat there. So a repeat here (``evidence_conflict``)
    is reported, not a failure, which keeps a re-run of ``bh hq publish-registration`` (or
    ``bh host provision --push``) exiting as on SQL. bh cannot read the evidence the service
    holds, so the report does not call it usable. In a trusted fleet a frame the join left
    unadmitted (``no_current_grant``) is reported too; the next run after admission registers.
    Every other refusal raises with the service's code, ``no_current_grant`` in a signed fleet
    included."""
    from .hq_control_plane import HqPlaneRefused

    try:
        plane.publish_registration(host_id, attempts=attempts)
        return ""
    except HqPlaneRefused as exc:
        if exc.code == "evidence_conflict":
            return (
                "hq-service refused it (code=evidence_conflict): this incarnation already holds "
                "registration evidence, which bh cannot read or check. If `bh host adopt` is "
                "refused bound_registration_required, compare the committed "
                f"hosts/{host_id}.yaml with the grant's desired release and caps; only a new "
                "incarnation (epoch) can register again"
            )
        if exc.code == "no_current_grant" and trusted:
            return (
                f"{host_id} has no active grant yet (code=no_current_grant); run "
                f"`{config.BINARY_ALIAS} hq publish-registration` again once the frame is admitted"
            )
        raise


def describe_publication(report: HostPublication) -> tuple[str, str]:
    """``(status, detail)`` for one :class:`HostPublication`: ``done`` when this run wrote
    anything, else ``skipped``. Shared by ``bh hq publish-registration`` and the ``hq publish``
    step of ``bh host provision --push`` so the two never word the same outcome differently."""
    if report.registration == "submitted":  # the Git and SQL planes, unchanged
        return (
            "done" if report.changed else "skipped",
            "host manifest published" if report.changed else "remote already has host manifest",
        )
    # hq.route api (bh-igd1m): say what this run did, and when the registration a bound adopt
    # needs was NOT published by it, why. Neither outcome is a failure.
    joined = "the join wrote to HQ; " if report.joined else ""
    if report.registration == "published":
        return "done", f"{joined}registration published"
    return (
        "done" if report.changed else "skipped",
        f"{joined}registration NOT published by this run: {report.reason}",
    )


def _registration_plane() -> str:
    """Which HQ control plane a registration goes to: ``api``, ``sql`` or ``git``."""
    if _api_route():
        return "api"
    return "sql" if config.fleet_sql_selected() else "git"


def _require_registration_inputs(plane: str) -> tuple[str, Path]:
    """This incarnation's ``host_id`` and HQ directory, refusing (``ValueError``, with the verb
    that fixes it) when what publishing needs is absent: the host identity (``host.yaml``), a
    readable config, and on the Git and SQL planes this host's committed manifest (``bh host
    init``). No hive, bead store or git workspace is a precondition."""
    from . import host

    try:
        host_id = host.host_id()
    except FileNotFoundError:
        raise ValueError(
            f"no host identity on this machine — run `{config.BINARY_ALIAS} config init` first"
        ) from None
    config.load()  # a broken config refuses here, naming its key, before any HQ call
    hq_dir = config.hq_dir()
    if plane == "api":
        return host_id, hq_dir  # hq-service checks the committed manifest on a live run
    if plane == "git" and not (hq_dir / ".git").exists():
        raise ValueError(
            f"no Factory HQ clone at {hq_dir} — run `{config.BINARY_ALIAS} hq clone` first"
        )
    from . import fleet_roster

    try:
        if plane == "sql":
            from .hq_control_plane import control_plane

            control_plane(hq_dir).load_host_manifest(host_id)
        else:
            fleet_roster.load(hq_dir, host_id)
    except FileNotFoundError:
        raise ValueError(
            f"no manifest for this host ({host_id}) in HQ — run `{config.BINARY_ALIAS} host "
            "init --role <role>` first"
        ) from None
    return host_id, hq_dir


def registration_plan(plane: str, host_id: str) -> list[str]:
    """The ordered steps ``bh hq publish-registration`` takes on *plane*, for its plan."""
    from . import hq_authority_enforce

    trusted = hq_authority_enforce.fleet_trusted()
    if plane == "api":
        steps = [f"check that hq-service holds the committed manifest hosts/{host_id}.yaml"]
        if trusted:
            steps.append(f"join: open-admit {host_id} (trusted fleet)")
        steps.append(
            f"POST /registrations: publish the signed registration of {host_id}'s current "
            "incarnation"
        )
        return steps
    steps = [f"open-admit {host_id} (trusted fleet)"] if trusted else []
    target = "HQ's SQL inbox" if plane == "sql" else f"HQ's remote (only hosts/{host_id}.yaml)"
    steps.append(f"publish {host_id}'s registration to {target}")
    return steps


def publish_registration(*, dry_run: bool = False) -> HostPublication | None:
    """``bh hq publish-registration`` (bh-8nla1l): publish this incarnation's registration on
    its own — the one step a beadyard-bound ``bh host adopt`` refused
    ``bound_registration_required`` needs, without the rest of ``bh host provision``.

    It needs only this host's identity, its config, and (Git and SQL planes) its committed
    manifest. No hive store or git workspace is a precondition, so another hive's broken store
    or an operator workstation's unlisted repos cannot block it: in a trusted fleet the join's
    advisory writer-placement report does read the hives, and a failure there is ignored.
    ``--dry-run`` reads the config it validates, prints the plan and writes nothing. Returns the
    publication, or ``None`` for a dry run; raises ``ValueError`` /
    :class:`HostPublicationError` (the CLI turns either into exit 1)."""
    plane = _registration_plane()
    host_id, hq_dir = _require_registration_inputs(plane)
    tag = "DRY-RUN " if dry_run else ""
    typer.echo(f"{tag}{config.BINARY_ALIAS} hq publish-registration — {host_id} (route {plane}):")
    for i, step in enumerate(registration_plan(plane, host_id), start=1):
        typer.echo(f"  {i}. {step}")
    typer.echo("  (runs nothing else: no git workspace update, bead sync, permission fix or adopt)")
    if dry_run:
        typer.echo("\nDRY-RUN — nothing published.")
        return None
    report = publish_host_manifest_report(hq_dir, host_id)
    status, detail = describe_publication(report)
    glyph = "✓" if status == "done" else "•"
    typer.echo(f"\n{glyph} {detail}")
    return report


def _sql_dry_run_line(hq_dir: Path) -> str:
    """What ``bh hq push --dry-run`` says on the SQL route (bh-ilm1ey): whether anything is
    pending, from the remote comparison (one fetch, as the git route's dry run pays) and the
    pusher's flush-pending marker, or that it cannot tell."""
    from . import remote_behind, state_push, state_unpublished

    found = remote_behind.probe(hq_dir, fetch=True)
    try:
        marked = state_push.store_key(hq_dir) in state_unpublished.read_pending()
    except Exception:
        marked = False
    if found.status in ("ahead", "diverged"):
        n = f"{found.ahead} commit(s)" if found.ahead else "commits"
        return f"DRY-RUN: would publish HQ-origin Beads state ({n} pending)"
    if marked:
        return "DRY-RUN: would publish HQ-origin Beads state (a flush is pending)"
    if found.status in ("clean", "behind"):
        return "DRY-RUN: nothing pending; HQ-origin Beads state matches its remote"
    why = f": {found.reason}" if found.reason else ""
    return f"DRY-RUN: cannot tell whether anything is pending ({found.status}{why})"


def push(*, dry_run: bool = False) -> None:
    """`bh hq push`: publish BOTH halves of HQ to its wired remote (bh-z9hl) — the
    discoverable, repeatable counterpart to `_wire_remote`'s one-shot first push. Idempotent:
    reports "nothing to push" cleanly when there's nothing new on either half. Any local
    dirtiness is committed first (mirroring `_wire_remote`'s own scaffold-commit precedent) —
    HQ's tracked content is fleet configuration (fleet.yaml/workspace.toml/hosts/, see
    HQ.md#fleet-writes-after-init), safe to auto-commit, unlike a hive's arbitrary uncommitted
    work.

    IT NO LONGER REFRESHES AN AGGREGATE (bh-89wxf.2), and the `--no-sync` / `--git-only` flags
    added under bh-d5jhc.1 went with the walk they existed to dodge. Publishing HQ has nothing
    to hydrate: what gets pushed is HQ's own hq-prefixed beads plus the git half. The
    cross-hive aggregate is the HUB's, is derived and per-host, and is never pushed by anyone —
    `bh sync` refreshes it. That separation is the whole point of the split: HQ's remote path
    now carries exactly one database, which is bd's own rule for a path."""
    if config.fleet_sql_selected():
        snapshot = config.fleet_snapshot()
        typer.echo(f"HQ config: committed SQL revision {snapshot.commit_revision}")
        hq_dir = config.hq_dir()
        if local_readiness(hq_dir) != "ready":
            typer.echo("HQ Beads: no local store to publish")
            return
        if dry_run:
            typer.echo(_sql_dry_run_line(hq_dir))
            return
        pushed = engine.get_engine(config.load()).push_state(hq_dir, message="hq push")
        if pushed.returncode:
            typer.echo(f"✗ HQ Beads push failed: {err_line(pushed)}", err=True)
            raise typer.Exit(1)
        typer.echo("✓ HQ-origin Beads state published")
        return
    hq_dir = _hq_dir_or_exit()
    already = _git(["remote", "get-url", "origin"], hq_dir)
    if already.returncode != 0:
        typer.echo(
            "✗ HQ has no remote configured — set hq.remote and run "
            f"`{config.BINARY_ALIAS} hq init`",
            err=True,
        )
        raise typer.Exit(1)

    tag = "DRY-RUN " if dry_run else ""
    typer.echo(f"{tag}hq push: publishing HQ (hq-prefixed beads + fleet config)…")
    if not dry_run:
        _commit_if_dirty(hq_dir, "chore(hq): sync local changes")

    result = safety.scan(hq_dir, fetch=True)
    branch = _hq_main_branch(result)
    dolt = result.dolt_ref
    moved = False

    if branch is not None and branch.has_upstream and branch.ahead:
        if dry_run:
            typer.echo(f"  DRY-RUN: would push git main ({branch.ahead} commit(s))")
        else:
            pushed_main = _git(["push", "origin", "main"], hq_dir)
            if pushed_main.returncode:
                typer.echo(f"✗ git push origin main failed: {err_line(pushed_main)}", err=True)
                raise typer.Exit(1)
            typer.echo(f"  ✓ git: pushed main ({branch.ahead} commit(s))")
            moved = True
    else:
        typer.echo("  git: nothing to push (up to date)")

    if dolt.status in _DOLT_PUSHABLE:
        if dry_run:
            typer.echo("  DRY-RUN: would run `bd dolt push`")
        else:
            pushed_dolt = engine.get_engine(config.load()).push_state(hq_dir, message="hq push")
            if pushed_dolt.returncode:
                typer.echo(f"✗ bd dolt push failed: {err_line(pushed_dolt)}", err=True)
                raise typer.Exit(1)
            typer.echo("  ✓ dolt: pushed refs/dolt/data")
            moved = True
    else:
        typer.echo("  dolt: nothing to push (up to date)")

    if dry_run:
        typer.echo("  DRY-RUN: no writes made")
        return
    typer.echo("✓ HQ published" if moved else "✓ HQ already up to date — nothing to push")


# ---- reading HQ itself, now that it is only itself (bh-89wxf.2) -------------
#
# Before the split, `bh hq bd …` and `bh hub bd …` were one code path against one store, and
# the write-guard had to carve an hq-native exception out of a "read-only aggregate" so that
# control-plane writes could land at all. Two stores, two surfaces, and both of those
# complications go away:
#
#   `bh hub bd …`  -> the derived aggregate (`hub.query`)  — reads only, issues no ids.
#   `bh hq  bd …`  -> HQ's own store (here)                — authoritative, writes are normal.
#
# HQ is an ordinary authoritative store now, so it needs no hub guard: it holds hq-prefixed
# beads, `bd create` there mints an hq- id, and a write naming some other hive's id simply
# finds nothing. What it DOES keep is bh-toitp's spawn bounds — those belong to the spawn, not
# to which store it reads (`hub.bounded_bd`).


def passthrough(args):
    """``bh hq bd``: :func:`query` for arguments a person or agent typed (bh-mmmplz).

    It stays on the HQ store (:mod:`beadhive.adapters.bd_store_selectors`), refuses routing flags
    as ``bh bd`` does and asks :func:`guard.hq_write_refusal` before a write. :func:`query`'s
    own callers keep its behaviour."""
    route.reject_inline_flags(args)
    words = guard.bd_command_words(args)
    selector = bd_store_selectors.store_selection(args, words)
    if selector:
        typer.echo(
            f"✗ `{config.BINARY_ALIAS} hq bd` runs on the HQ store only; `{selector}` can reach "
            f"another one.\n  Drop it. For a hive, use "
            f"`{config.BINARY_ALIAS} --hive <hive> bd …`.{_selector_hint(selector)}",
            err=True,
        )
        raise typer.Exit(1)
    overridden = bd_store_selectors.STORE_ENV | set(bd_store_selectors.ROUTING_ENV)
    dropped = sorted(overridden & set(os.environ))
    if dropped:
        typer.echo(f"  ignoring {', '.join(dropped)}: this command runs on HQ.", err=True)
    # An HQ that is not initialized gets query()'s hint, not a verdict about it.
    if (config.hq_dir() / ".beads").is_dir():
        refusal = guard.hq_write_refusal(args)
        if refusal:
            typer.echo(refusal, err=True)
            raise typer.Exit(1)
    query(args, drop_env=bd_store_selectors.STORE_ENV, set_env=bd_store_selectors.ROUTING_ENV)


def _selector_hint(selector: str) -> str:
    if selector == "sql":
        return "\n  An HQ write is one statement with no dotted names, comments or `\\'`."
    if selector.startswith("-") and not selector.startswith("--"):
        return "\n  For text that starts with a dash, write `--description=…`."
    return ""


def query(args, *, drop_env=(), set_env=None):
    """Run a bd command against HQ's OWN store — the authoritative hq-prefixed beads, not the
    cross-hive aggregate. `bh hub bd …` is the cross-hive read."""
    # No GitHub push from HQ's store either (bh-iumi37). The actor only words the refusal, so
    # it is read (from git, at worst) when there is one to word.
    if guard.publish_refusal(args, ""):
        guard.guard_bd(args, resolve_actor())
    hub.bounded_bd(
        config.hq_dir(),
        args,
        label="hq",
        drop_env=drop_env,
        set_env=set_env,
        missing_hint=(
            f"✗ Factory HQ not initialized — run `{config.BINARY_ALIAS} hq init` "
            f"(or `{config.BINARY_ALIAS} hq clone` on a second host) first"
        ),
    )


def intake(extra=None):
    """HQ's OWN untriaged inbox: escalations and reports that ORIGINATE in HQ (`bh escalate`
    files them here), not the fleet-wide cross-hive view.

    THE NAMING DECISION (bh-89wxf.2). `bh hq intake` used to be the director's fleet-wide
    inbox, which was a CROSS-HIVE read wearing HQ's name — one verb quietly carrying two
    scopes. The verb keeps its meaning ("untriaged inbox"); the SURFACE names the scope. The
    fleet-wide view moved to `bh hub intake` (`hub.intake`), and this reads HQ only. Documented
    in docs/HQ.md#intake-naming and docs/HUB.md."""
    from .state import INTAKE_UNTRIAGED

    typer.echo(
        f"HQ-native intake only. For the fleet-wide cross-hive inbox: "
        f"`{config.BINARY_ALIAS} hub intake`.",
        err=True,
    )
    query(["list", "--label", INTAKE_UNTRIAGED, "--status", "open", *(extra or [])])


# ---- bh hq prune-aggregate: the existing-host migration (bh-89wxf.2) --------


def hive_derived_ids(hq_dir: Path) -> list[str]:
    """Every bead in HQ's store that did NOT originate in HQ — i.e. whose id does not carry the
    reserved ``hq-`` prefix. Empty on a clean HQ.

    This is the ASSERTION the acceptance asks for ("a fresh `bh hq push` publishes no
    hive-derived beads — assert this, do not eyeball it") and the worklist for
    :func:`prune_aggregate`, in one function so the check and the fix can never disagree about
    what counts as hive-derived."""
    res = _bd(["list", "--all", "--json"], hq_dir)
    if res.returncode:
        raise typer.Exit(1)
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return []
    beads = data if isinstance(data, list) else data.get("issues", [])
    native = registry.HQ_PREFIX + "-"
    return sorted(str(b["id"]) for b in beads if not str(b.get("id", "")).startswith(native))


_PRUNING = ".pruning-"


def _sweep_pruning_leftovers(root: Path) -> None:
    """Remove the scratch directories of prunes that were killed: named by us for a process that
    is gone. They hold a full HQ export."""
    for left in root.glob(f"{_PRUNING}*-*"):
        pid = left.name.removeprefix(_PRUNING).split("-", 1)[0]
        if not (pid.isdecimal() and left.is_dir()):
            continue
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            shutil.rmtree(left, ignore_errors=True)
        except (OSError, OverflowError):
            continue


def _export_doomed(hq_dir: Path, ids: list[str], dest: Path) -> int:
    """Write what ``bd delete`` of *ids* destroys to *dest* (0600, ``bd import`` JSONL): those
    records, and HQ's other records that name one, whose links and text the delete rewrites.
    Returns the count of the latter. Raises ``OSError``/``ValueError`` if it cannot be complete."""
    named = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, ids))})(?![\w-]|\.\w)")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _sweep_pruning_leftovers(dest.parent)
    mine = f"{_PRUNING}{os.getpid()}-"
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=mine) as scratch:
        whole = Path(scratch) / "all.jsonl"
        res = _bd(["export", "--all", "-o", str(whole)], hq_dir)
        if res.returncode:
            raise OSError(f"bd export failed: {err_line(res)}")
        kept, missing, rewritten = [], set(ids), 0
        # "\n" alone ends a record: a bead's text may hold U+0085, which splitlines() cuts at
        for line in whole.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            key = str(json.loads(line).get("id", ""))
            if key in missing:
                missing.discard(key)
            elif named.search(line):
                rewritten += 1
            else:
                continue
            kept.append(line)
        if missing:
            raise ValueError(f"the export lacks {len(missing)} of them, e.g. {min(missing)}")
        partial = Path(scratch) / "doomed.jsonl"
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("".join(f"{line}\n" for line in kept))
            fh.flush()
            os.fsync(fh.fileno())
        os.link(partial, dest)  # never over an earlier copy
    return rewritten


def _pruned_copy_path() -> Path:
    """A FILE beside the dated HQ backup sets, so no retention (which counts directories) and
    no ``hq restore`` listing ever takes it."""
    from . import backup as backup_mod  # lazy: backup imports this module's BackupTarget shape

    return backup_mod.hq_root() / f"pruned-{backup_mod.stamp()}-{secrets.token_hex(3)}.jsonl"


def prune_aggregate(*, dry_run: bool = False, confirm: bool = False) -> None:
    """Delete the hive-derived beads a pre-split HQ accumulated, leaving HQ holding only its
    own hq-prefixed beads plus the git half.

    THE MIGRATION PATH for an existing host, and the reason it is a real verb rather than a
    line in the release notes: a host whose HQ already carries a hydrated aggregate must end up
    with a clean HQ and a correct hub WITHOUT manual Dolt surgery. The hub half needs nothing —
    it is derived, so `bh sync` builds it (see docs/HUB.md#contract). The HQ half needs these
    rows gone, and `bd delete` is the supported way to remove them: an ordinary bd mutation
    that replicates through `refs/dolt/data` like any other, so a second host picks it up on
    its next pull instead of each host hand-repairing its own copy.

    Deliberately NOT export-hq-beads-and-re-init: that would discard HQ's Dolt lineage and
    leave every other host's clone diverged from a store it can no longer fast-forward to."""
    hq_dir = _hq_dir_or_exit()
    ids = hive_derived_ids(hq_dir)
    if not ids:
        typer.echo("✓ HQ is already clean — no hive-derived beads to prune")
        return
    typer.echo(
        f"HQ at {hq_dir} carries {len(ids)} hive-derived bead(s) (e.g. {', '.join(ids[:5])})"
    )
    copy = _pruned_copy_path()
    if dry_run or not confirm:
        typer.echo(
            f"  DRY-RUN: would `bd delete` all {len(ids)}. Re-run with --confirm to apply.\n"
            f"  Would delete: {', '.join(ids)}\n"
            f"  They are first copied to a new pruned-*.jsonl file in {copy.parent}.\n"
            "  Each is meant to be a derived copy of a bead that lives in its own hive "
            f"(`{config.BINARY_ALIAS} sync` rebuilds the cross-hive view); an edit made only on "
            "HQ's copy survives only in that file."
        )
        return
    try:
        rewritten = _export_doomed(hq_dir, ids, copy)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        typer.echo(f"✗ could not copy them first, so nothing was deleted: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(
        f"  copy of what is deleted: {copy}"
        + (f" (with {rewritten} HQ bead(s) the delete rewrites)" if rewritten else "")
        + f"\n  to undo: bd -C {shlex.quote(str(hq_dir))} import --allow-stale "
        + shlex.quote(str(copy))
        + "\n  (an undo run later overwrites any newer edit to the beads in the copy)"
    )
    res = _bd(["delete", *ids, "--force"], hq_dir)
    if res.returncode:
        typer.echo(f"✗ bd delete failed: {err_line(res)}", err=True)
        raise typer.Exit(1)
    remaining = hive_derived_ids(hq_dir)
    if remaining:
        typer.echo(
            f"✗ {len(remaining)} hive-derived bead(s) survived the prune "
            f"(e.g. {', '.join(remaining[:5])}) — HQ is NOT clean",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(
        f"✓ pruned {len(ids)} hive-derived bead(s) — HQ now holds only its own "
        f"'{registry.HQ_PREFIX}-' beads. Publish with `{config.BINARY_ALIAS} hq push`."
    )


# ---- the HQ address: stated, or asked for, never derived (bh-m9qdh8) ---------


def no_address_message() -> str:
    """Why `hq clone` and `host provision` stopped, and how to give them an address."""
    bh = config.BINARY_ALIAS
    return (
        f"no HQ address is set — {bh} never guesses one, and nothing was changed or contacted.\n"
        f"  Ask the HQ's operator for it, then: {bh} config set hq.remote <owner>/<repo>\n"
        "  For an unattended install, put `hq.remote: <owner>/<repo>` in the answers file "
        f"({bh} host provision --answers <file>)."
    )


def ask_remote(*, default: str = "") -> str:
    """Ask a terminal for the HQ's address. Only an address the user already set is offered."""
    return _confirm_remote({}, auto=False, offer=default)


def shown_address(address: str) -> str:
    """An HQ address or origin as it may be printed: credentials removed."""
    if "://" in address:
        return redact_url(address)
    userinfo, at, rest = address.rpartition("@")
    if at and userinfo != "git":  # the scp form: `git@host:path` is the only harmless user
        return f"***@{rest}"
    return address


def _repository(address: str) -> str:
    """What an address or origin points at, so two spellings of one repository compare equal."""
    text = address.strip().rstrip("/").removesuffix(".git")
    if text.startswith("file://"):  # an origin is percent-encoded; a saved path is not
        text = unquote(urlsplit(text).path)
    github = re.fullmatch(
        r"(?:(?:git\+)?(?:ssh|https?)://(?:[^/]*@)?github\.com/|[^/:]*@github\.com:)?"
        r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
        text,
    )
    if github:
        return f"github:{github.group(1).lower()}"
    if text.startswith("/"):
        return str(Path(text).resolve()).removesuffix(".git")
    return re.sub(r"//[^/]*@", "//", text)


def same_repository(address: str, origin: str) -> bool:
    return _repository(address) == _repository(origin)


class HqOriginUnreadable(Exception):
    """An HQ checkout is here but git cannot say what its origin is."""


def hq_origin() -> str:
    """The origin of an HQ checkout already here, as stored (not as ``url.*.insteadOf``
    rewrites it); "" without one. Print it only through :func:`shown_address`."""
    hq_dir = config.hq_dir()
    try:
        if not (hq_dir / ".git").exists():  # never let git answer for a parent repository
            return ""
        found = _git(["remote", "get-url", "origin"], hq_dir)
    except OSError as exc:
        raise HqOriginUnreadable(str(exc)) from None
    if found.returncode == 0:
        # `get-url` proved the repository readable; it answers with the rewritten address
        stored = _git(["config", "--get", "remote.origin.url"], hq_dir)
        return ((stored.stdout if stored.returncode == 0 else found.stdout) or "").strip()
    if found.returncode == 2:  # git's "no such remote"
        return ""
    raise HqOriginUnreadable(err_line(found))


def hq_dir_free(hq_dir: Path) -> bool:
    """Whether `hq clone` may write there: nothing, or an empty folder."""
    try:
        if not hq_dir.exists():
            return True
        return hq_dir.is_dir() and not any(hq_dir.iterdir())
    except OSError:
        return False


# ---- bh hq clone: bootstrap a host with no local HQ (bh-e0y8.4) -------------


def clone(*, auto: bool = False) -> None:
    """Bootstrap a fresh host that has no local HQ: clone ``main`` (fleet.yaml/workspace.toml/
    hosts/) from the configured ``hq.remote`` and hydrate bead state from ``refs/dolt/data`` via
    ``bd bootstrap`` — the mirror image of ``init``'s remote-wiring path. Refuses (never
    clobbers) when ``config.hq_dir()`` holds anything, and (bh-m9qdh8) when no address is set:
    a terminal is asked for one, and none is ever derived.

    Reuses ``_remote_urls`` for the URL and the SAME ``bd bootstrap`` seam
    ``hub._fetch_cache`` already relies on to hydrate an uncloned hive's beads from a fresh git
    clone (``engine.Engine.bootstrap``) — no hand-rolled ``refs/dolt/data`` fetch. Registers the
    reserved synthetic HQ identity on success (mirroring ``init_store``'s create-then-register
    order), so ``bh hq bd ready`` resolves to this store afterward.

    Also reuses ``hub.bootstrap_env()``/``hub.persist_shared_server_mode`` (bh-hpeye) — a second
    host cloning HQ is exactly the "second-host case" ``onboard.py``'s own zero-footprint
    bootstrap branch already activates ``BEADS_DOLT_SHARED_SERVER=1`` for, and HQ is a fleet
    store like any other (`docs/design/dolt-server-mode-adr.md` / bh-ukit.4). Without it this
    bootstrap landed embedded on the cloning host — the same drift ``_fetch_cache`` had."""
    if config.fleet_sql_selected():
        snapshot = config.fleet_snapshot()
        config.reconcile_host_after_fleet()
        typer.echo(f"✓ central HQ config attached at revision {snapshot.commit_revision}")
        return
    hq_dir = config.hq_dir()
    if not hq_dir_free(hq_dir):
        try:
            origin = hq_origin()
            here = f" with origin {shown_address(origin)}" if origin else ""
        except HqOriginUnreadable as exc:
            here = f" (its origin cannot be read: {exc})"
        typer.echo(
            f"✗ {hq_dir} already exists{here} — refusing to clobber it; "
            f"`{config.BINARY_ALIAS} hq clone` is only for a host with no local HQ",
            err=True,
        )
        raise typer.Exit(1)

    cfg = config.load()
    remote = _set_remote(cfg)
    if sys.stdin.isatty() and not auto:
        # an address that carries credentials is not offered back
        remote = ask_remote(default=remote if shown_address(remote) == remote else "")
    if not remote:
        typer.echo(f"✗ {no_address_message()}", err=True)
        raise typer.Exit(1)

    try:
        git_url, _dolt_url = _remote_urls(remote)
    except ValueError as exc:
        typer.echo(f"✗ {exc} (got {shown_address(remote)!r}); nothing was contacted.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"hq clone: cloning {git_url} → {hq_dir}")
    cloned = run(
        ["git", "clone", git_url, str(hq_dir)], check=False, capture=True, timeout=GIT_TIMEOUT
    )
    if cloned.returncode:
        typer.echo(f"✗ git clone {git_url} failed: {err_line(cloned)}", err=True)
        raise typer.Exit(1)

    # Fleet files are present now; reconcile before any engine/registry call reloads config.
    dropped = config.reconcile_host_after_fleet()
    hub._ensure_shared_server_running(hq_dir)
    bootstrapped = engine.get_engine(cfg).bootstrap(hq_dir, env=hub.bootstrap_env())
    if bootstrapped.returncode:
        typer.echo(f"✗ bd bootstrap failed: {err_line(bootstrapped)}", err=True)
        raise typer.Exit(1)
    hub.persist_shared_server_mode(hq_dir)

    registry.register(
        registry.HQ_PROVIDER,
        registry.HQ_ORG,
        registry.HQ_REPO,
        registry.HQ_PREFIX,
        registry.HQ_KIND,
    )
    typer.echo(f"✓ Factory HQ cloned from {git_url} → {hq_dir}")

    # A fleet.yaml just landed, so any FLEET-classified key the host's own config.yaml still
    # carries now COLLIDES with it, making every later `config.load()` raise — i.e. breaking
    # effectively every bh command on a host that just joined a fleet (bh-w2u9). The template
    # ships those keys live because it is written for the host that FOUNDS a fleet via
    # `bh hq init`; a host that CLONES one inherits someone else's fleet.yaml, so its own
    # copies are stale by definition. Reconcile here, at the moment the conflict is created,
    # instead of leaving the operator to discover it on their next unrelated command.
    dropped.extend(config.reconcile_host_after_fleet())
    if dropped:
        typer.echo(
            f"  reconciled host config against the cloned fleet.yaml — dropped "
            f"{len(dropped)} stale fleet key(s): {', '.join(dropped)}"
        )


# ---- remote wiring: scaffold + backup + push (bh-e0y8.2) --------------------


def _git(args: list[str], cwd: Path):
    return run(["git", *args], cwd=str(cwd), check=False, capture=True, timeout=GIT_TIMEOUT)


def _bd(args: list[str], cwd: Path):
    return run_bd(args, cwd, capture=True, timeout=BD_TIMEOUT)


def _set_remote(cfg: dict) -> str:
    """The ``hq.remote`` the user set, or "". Never a derived name, and never a ``gh`` call."""
    return str(config.hq_cfg(cfg).get("remote", "") or "")


def _say_local(*, tag: str = "") -> None:
    """The outcome of ``hq init`` when nobody asked for a remote (bh-73dtoo)."""
    typer.echo(
        f"{tag}✓ this HQ is local, on this machine only: no remote, and nothing was contacted.\n"
        "  That is enough for one machine. To give it a remote on purpose, either set an empty "
        f"repo (`{config.BINARY_ALIAS} config set hq.remote <owner>/<repo>`) and run "
        f"`{config.BINARY_ALIAS} hq init` again, or run `{config.BINARY_ALIAS} hq init --create` "
        "to create a private one."
    )


def _remote_urls(remote: str) -> tuple[str, str]:
    """(git clone URL, bd Dolt remote URL) for ``<owner>/<repo>`` — GitHub, the only provider
    ``config.hq_remote`` can derive today (mirrors ``hub._hive_url``'s github fallback). bd's
    Dolt-on-git-ref transport needs its own ``git+ssh://`` scheme (verified against a real bd
    binary), distinct from git's scp-like clone form."""
    if remote.startswith("/") or remote.startswith("file://"):
        parsed = urlsplit(remote) if remote.startswith("file://") else None
        if parsed and (parsed.netloc not in {"", "localhost"} or parsed.query or parsed.fragment):
            raise ValueError("HQ file remote must identify one local absolute Git repository")
        path = Path(unquote(parsed.path) if parsed else remote)
        if not path.is_absolute() or "\n" in str(path) or "\r" in str(path):
            raise ValueError("HQ local remote must be an absolute repository path")
        canonical = path.resolve()
        return canonical.as_uri(), "git+" + canonical.as_uri()
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", remote) or any(
        part in {".", ".."} for part in remote.split("/")
    ):
        raise ValueError(
            "unsupported HQ remote; use owner/repo or an explicit local/file repository"
        )
    return f"git@github.com:{remote}.git", f"git+ssh://git@github.com/{remote}.git"


def _confirm_remote(cfg: dict, *, auto: bool, offer: str | None = None) -> str:
    """Resolve HQ's remote, CONFIRMING it with the operator rather than acting on a guess.

    Wiring HQ's remote is a one-way fleet decision — it pushes ``main`` + ``refs/dolt/data``
    and fixes which HQ this fleet answers to — so the derived owner is a SUGGESTION offered as
    the prompt default, never a value taken silently (bh-mw97). ``--auto`` (and any non-TTY,
    where there is nobody to ask) takes the derived value as-is, which is the CI/headless
    path. Returns "" only when derivation missed AND we could not ask.

    With *offer* (:func:`ask_remote`, for joining an HQ) the caller has already established
    there is a terminal: nothing is derived and only *offer* is suggested."""
    if offer is None:
        derived = config.hq_remote(cfg)
        if auto or not sys.stdin.isatty():
            return derived
        typer.echo(
            "HQ remote — the fleet-wide Factory HQ repo this host pushes to. It must already "
            "exist and be EMPTY."
        )
        default = derived or None
    else:
        typer.echo("HQ address — the <owner>/<repo> the HQ's operator gave you.")
        default = offer
    # an empty offer must not print as `[]`; `hq init`'s prompt is unchanged
    shown = {} if offer is None else {"show_default": bool(offer)}
    answer = typer.prompt("  <owner>/<repo>", default=default, **shown)
    return str(answer or "").strip()


# A 404 is the ONLY probe failure `--create` may answer by creating the repo. Auth failures
# ("Permission denied (publickey)") and network failures ("Could not resolve hostname") must
# keep failing loudly — creating a repo because the network blinked would be the wrong repair.
_MISSING_REPO_MARKERS = ("repository not found", "does not exist", "not found")


def _remote_missing(probe) -> bool:
    """True when the ls-remote failure specifically means "no such repo"."""
    blob = f"{probe.stdout or ''}{probe.stderr or ''}".lower()
    return any(marker in blob for marker in _MISSING_REPO_MARKERS)


def _should_create(remote: str, *, auto: bool, create: bool) -> bool:
    """Whether to create the missing repo: explicit ``--create``, else an interactive offer.

    ``--auto`` never creates on its own (bh-aee3) — a headless run that invents repositories
    because a name was typo'd is strictly worse than one that fails. Non-TTY likewise falls
    through to the existing hard failure: there is nobody to ask."""
    if create:
        return True
    if auto or not sys.stdin.isatty():
        return False
    return typer.confirm(f"  {remote} does not exist — create it private and empty?", default=False)


def _create_repo(remote: str, *, dry_run: bool) -> bool:
    """Create ``remote`` as a PRIVATE, EMPTY GitHub repo. Returns False on failure.

    Deliberately no ``--source``/``--push`` (bh-aee3). Empty is the requirement, not a
    shortcut: ``_wire_remote`` below owns the first push — backup, scaffold, ``remote add``,
    ``push main``, ``bd dolt push`` — and it refuses any remote that already carries refs. A
    seeded repo would abort that path, skip ``_take_backup``, and (because ``--source`` adds
    ``origin`` itself) make the whole wiring step a silent no-op."""
    if dry_run:
        typer.echo(f"  DRY-RUN: would create {remote} as a private, empty repo")
        return False
    typer.echo(f"  creating {remote} (private, empty)…")
    done = run(
        ["gh", "repo", "create", remote, "--private"],
        check=False,
        capture=True,
        timeout=GIT_TIMEOUT,
    )
    if done.returncode != 0:
        typer.echo(f"✗ gh repo create {remote} failed: {err_line(done)}", err=True)
        return False
    typer.echo(f"  ✓ created {remote}")
    return True


def _wire_remote(
    cfg: dict, *, dry_run: bool = False, auto: bool = False, create: bool = False
) -> None:
    """Idempotently scaffold HQ's distributable layout, add its git remote, and push ``main`` +
    ``refs/dolt/data`` — the FIRST time only. Nothing at all unless ``hq.remote`` is set or
    ``create`` is passed. A no-op once the remote is already configured;
    refuses (never force-pushes) when the remote is unreachable or already carries content.
    Before the very first push, takes and verifies a three-level backup (``_take_backup``) — the
    highest-value backup point in HQ's lifecycle, since giving a database a remote is what makes
    a schema migration a one-way fleet decision (bh-e0y8.2's acceptance amendment)."""
    hq_dir = config.hq_dir()
    if not (hq_dir / ".beads").is_dir():
        return  # no local store yet (fresh --dry-run) — nothing to wire

    already = _git(["remote", "get-url", "origin"], hq_dir)
    if already.returncode == 0:
        typer.echo(f"✓ HQ remote already configured ({(already.stdout or '').strip()}) — no-op")
        return

    if not (create or _set_remote(cfg)):
        _say_local(tag="DRY-RUN " if dry_run else "")
        return

    # with --create and no hq.remote, the derived `<gh login>/beadhive-hq` is the suggestion
    remote = _confirm_remote(cfg, auto=auto)
    if not remote:
        typer.echo(
            "  (hq.remote is unset and unresolvable — skipping remote wiring; set one with "
            f"`{config.BINARY_ALIAS} config set hq.remote <owner>/beadhive-hq`)"
        )
        return

    git_url, dolt_url = _remote_urls(remote)
    tag = "DRY-RUN " if dry_run else ""
    typer.echo(f"{tag}hq init: wiring remote {git_url}")

    # Reachability + diverging-content refusal — BEFORE any backup/push; never force-pushes.
    # Scoped to refs/heads/* (the code branch our non-force `git push origin main` could
    # actually conflict with) — NOT refs/dolt/data, which lives outside refs/heads/* entirely
    # and is exactly what backup level 3 below exists to protect when it's already present on
    # an otherwise-fresh remote (bh-e0y8.2 amendment).
    probe = _git(["ls-remote", "--heads", git_url], hq_dir)
    if probe.returncode != 0 and _remote_missing(probe):
        if _should_create(remote, auto=auto, create=create):
            created = _create_repo(remote, dry_run=dry_run)
            if dry_run:
                # Nothing was created, so there is no reachable remote to go on previewing
                # against — stop at 0 (a preview that reports failure is a lie).
                typer.echo("  DRY-RUN: stopping here — the remote does not exist yet")
                return
            if not created:
                raise typer.Exit(1)
            probe = _git(["ls-remote", "--heads", git_url], hq_dir)
    if probe.returncode != 0:
        hint = ""
        if _remote_missing(probe):
            hint = " — pass --create to create it private and empty"
        typer.echo(
            f"✗ HQ remote {git_url} is unreachable — refusing to push: {err_line(probe)}{hint}",
            err=True,
        )
        raise typer.Exit(1)
    if (probe.stdout or "").strip():
        typer.echo(
            f"✗ HQ remote {git_url} already has content — refusing to push over it (never "
            "force-pushes); point hq.remote at an empty repo, or reconcile manually.",
            err=True,
        )
        raise typer.Exit(1)

    plan = _take_backup(hq_dir, git_url, cfg, dry_run=dry_run)
    _print_backup_plan(plan)
    if dry_run:
        typer.echo(
            "  DRY-RUN: would write fleet.yaml/workspace.toml/hosts/, add remote origin, "
            "push main + refs/dolt/data"
        )
        return
    if not plan.ok:
        typer.echo("✗ pre-push backup could not be verified — refusing to push", err=True)
        raise typer.Exit(1)
    _prune_hq_backups_best_effort(cfg)

    for path in scaffold_layout(hq_dir, cfg):
        typer.echo(f"  ✓ wrote {path.relative_to(hq_dir)}")
    config.reconcile_host_after_fleet()
    _commit_if_dirty(hq_dir, "chore(hq): scaffold fleet.yaml/workspace.toml/hosts/")

    add_origin = _git(["remote", "add", "origin", git_url], hq_dir)
    if add_origin.returncode:
        typer.echo(f"✗ git remote add origin failed: {err_line(add_origin)}", err=True)
        raise typer.Exit(1)
    # -u: this is the FIRST push ever for this remote, so main has no upstream tracking yet —
    # without it, a bare `git push`/`git pull` in ~/.beadhive/hq fails until someone runs
    # `push -u` by hand (bh-z9hl), and `safety.scan`'s ahead/behind detection (which every
    # `bh hq status`/`bh hq push` call below and `bh doctor`'s fleet-health section reads)
    # depends on `%(upstream:short)` being set at all — with no upstream it reports
    # `has_upstream=False` forever, silently hiding drift.
    push_main = _git(["push", "-u", "origin", "main"], hq_dir)
    if push_main.returncode:
        typer.echo(f"✗ git push origin main failed: {err_line(push_main)}", err=True)
        raise typer.Exit(1)

    with config_leak_guard.guarded(hq_dir):  # bd 1.3.0 would commit sync.remote (bh-j75nl)
        remote_add = _bd(["dolt", "remote", "add", "origin", dolt_url], hq_dir)
    if remote_add.returncode:
        typer.echo(f"✗ bd dolt remote add failed: {err_line(remote_add)}", err=True)
        raise typer.Exit(1)
    pushed = engine.get_engine(cfg).push_state(hq_dir, message="hq init: first push")
    if pushed.returncode:
        typer.echo(f"✗ bd dolt push failed: {err_line(pushed)}", err=True)
        raise typer.Exit(1)

    typer.echo(f"✓ HQ remote wired ({git_url}) — pushed main + refs/dolt/data")


def _commit_if_dirty(hq_dir: Path, message: str) -> None:
    # The checkout is a Git mirror of HQ documents. Validate every canonical
    # source before git add/commit, including unchanged files that a later push
    # would otherwise carry as a usable fleet view.
    from .hq_document_validation import check_publication_plugin_settings, validate_document
    from .modules.config.domain.ports import FleetConfigDocument

    candidates = [hq_dir / "fleet.yaml", hq_dir / "allowed_signers"]
    candidates.extend(sorted(hq_dir.glob("workspace*.toml")))
    candidates.extend(sorted((hq_dir / "hosts").glob("*.yaml")))
    candidates.extend(sorted((hq_dir / "hives").glob("*/*/*.yaml")))
    for path in candidates:
        if path.is_file():
            validate_document(path.relative_to(hq_dir).as_posix(), path.read_text())
    fleet = hq_dir / "fleet.yaml"
    if fleet.is_file():  # this commit publishes it: check the plugin settings it changes
        committed = _git(["show", "HEAD:fleet.yaml"], hq_dir)
        check_publication_plugin_settings(
            (FleetConfigDocument("fleet.yaml", fleet.read_text()),),
            ()
            if committed.returncode
            else (FleetConfigDocument("fleet.yaml", committed.stdout or ""),),
        )
    status = _git(["status", "--porcelain"], hq_dir)
    if not (status.stdout or "").strip():
        return
    _git(["add", "-A"], hq_dir)
    _git(["commit", "-m", message], hq_dir)


# ---- layout scaffold: fleet.yaml + workspace.toml + hosts/ ------------------


def scaffold_layout(hq_dir: Path, cfg: dict) -> list[Path]:
    """Write fleet.yaml + workspace.toml + allowed_signers + hosts/ into ``hq_dir`` —
    idempotent, only writes what's missing. Returns the paths actually written (empty ⇒ layout
    already complete).

    ``allowed_signers`` (bh-ijd4) is the fleet's trusted PUBLIC SSH keys, and HQ is its only
    sane home: it is the operator's by construction and is already the durable central store
    every host clones. Scaffolded EMPTY (comment header only) — bh never invents a trusted key;
    each host enrolls its own public key here when it runs ``bh host identity``."""
    from .hq_document_validation import validate_document

    fleet = hq_dir / "fleet.yaml"
    workspace = hq_dir / "workspace.toml"
    signers = hq_dir / git_identity.ALLOWED_SIGNERS
    fleet_content = _fleet_yaml(cfg) if not fleet.exists() else ""
    workspace_content = _workspace_toml(cfg) if not workspace.exists() else ""
    signers_content = (
        "# Fleet-wide trusted SSH signers (bh). One `<principal> <key>` per line;\n"
        "# hosts append their own PUBLIC key here as they are provisioned.\n"
    )
    # Preflight all scaffold candidates together, before creating any file.
    if not fleet.exists():
        validate_document("fleet.yaml", fleet_content)
    if not workspace.exists():
        validate_document("workspace.toml", workspace_content)
    if not signers.exists():
        validate_document("allowed_signers", signers_content)
    written: list[Path] = []
    if not fleet.exists():
        userfile.write_text(fleet, fleet_content)
        written.append(fleet)
    if not workspace.exists():
        userfile.write_text(workspace, workspace_content)
        written.append(workspace)
    if not signers.exists():
        userfile.write_text(signers, signers_content)
        written.append(signers)
    hosts = hq_dir / "hosts"
    hosts.mkdir(exist_ok=True)
    readme = hosts / "README.md"
    if not readme.exists():
        readme.write_text(
            "# hosts/\n\nPer-host manifests land here as `<host_id>.yaml` — the fleet/host "
            "config split (sub-molecule II).\n"
        )
        written.append(readme)
    return written


def _fleet_yaml(cfg: dict) -> str:
    import io

    subset = {k: cfg[k] for k in _FLEET_KEYS if k in cfg}
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    buf = io.StringIO()
    yaml.dump(subset, buf)
    return buf.getvalue()


def _workspace_toml(cfg: dict) -> str:
    """git-workspace providers are fleet truth (the clone PATH stays host-local) — copy the
    operator's own workspace*.toml content when resolvable, else a placeholder a later host can
    fill in. git-workspace is a required dep (bh-hsus.4), not a config toggle, so this reads
    `config_paths` unconditionally rather than gating on an enabled flag."""
    for source in gitworkspace.workspace_sources(cfg):
        return source.content
    return "# git-workspace providers — none configured on this host yet.\n"


# ---- three-level pre-push backup (bh-e0y8.2 acceptance amendment) -----------


@dataclass
class BackupTarget:
    """One backup level's outcome (or plan preview, on ``--dry-run``)."""

    name: str
    path: str = ""
    size_bytes: int = 0
    verified: bool = False
    detail: str = ""


@dataclass
class BackupPlan:
    dry_run: bool
    targets: list[BackupTarget] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.targets) and all(t.verified for t in self.targets)


def _backup_root(cfg: dict) -> Path:
    """``$BH_HOME/backups/hq`` — defined in :mod:`backup`, which owns the consolidated layout
    (bh-5009a), and re-exported here so the call sites that already say ``hq._backup_root``
    resolve to ONE definition rather than a second copy that can drift. The pre-bh-5009a
    ``~/.beadhive/hq-backups/`` is still READ (``backup._hq_backup_dirs``,
    ``hq_restore.list_backups``) so a host that hasn't run ``bh backup migrate-layout`` keeps a
    working restore."""
    from . import backup as backup_mod  # lazy: backup imports this module's BackupTarget shape

    return backup_mod.hq_root(cfg)


def _take_backup(hq_dir: Path, git_url: str, cfg: dict, *, dry_run: bool) -> BackupPlan:
    """Three-level pre-push backup: (1) a portable JSONL interchange export, (2) a full-
    fidelity copy of the local Dolt store (branches, history, working set), and (3) — only
    when the remote already carries one — a copy of its existing ``refs/dolt/data`` kept
    outside ``refs/dolt/`` so dolt's own ref-globbing never sees it. Each level is VERIFIED,
    not merely written. ``dry_run`` previews targets/sizes with zero writes.

    Level (2) picks its OWN mechanism from a FILESYSTEM FACT, never a ``bd dolt status`` mode
    inference (bh-areg.1): when the embedded store directory is actually there
    (:func:`store_locator.has_embedded_store`), tar it — exactly as before, byte-for-byte
    unchanged for an embedded HQ. Otherwise (owned/shared/external — the store isn't under
    ``.beads/`` at all, bh-u562.1 finding 8) take the backup OVER THE CONNECTION instead
    (:func:`_backup_dolt_native`) rather than trying to locate a directory to tar: a
    directory-tar approach hard-blocks a future mode where the store lives on another host
    entirely, and a connection-oriented backup costs nothing extra here (bh-areg.1's design
    constraint)."""
    from . import backup as backup_mod

    # bh-5009a: a full instant, not the pre-existing date-only name. Two wiring events on the
    # same day used to land in ONE directory, silently overwriting the earlier set's artifacts
    # — the newest-N retention window counted 1 where the operator had taken 2.
    backup_dir = _backup_root(cfg) / backup_mod.stamp()
    plan = BackupPlan(dry_run=dry_run)
    plan.targets.append(_backup_jsonl(hq_dir, backup_dir, cfg, dry_run=dry_run))
    if store_locator.has_embedded_store(hq_dir):
        plan.targets.append(_backup_tar(hq_dir, backup_dir, dry_run=dry_run))
    else:
        plan.targets.append(_backup_dolt_native(hq_dir, backup_dir, cfg, dry_run=dry_run))
    plan.targets.append(_backup_remote_ref(hq_dir, git_url, dry_run=dry_run))
    if not dry_run:
        backup_mod.write_manifest(
            backup_dir,
            kind="hq-prepush",
            hive=f"{registry.HQ_PROVIDER}/{registry.HQ_ORG}/{registry.HQ_REPO}",
            prefix=registry.HQ_PREFIX,
            verified=plan.ok,
            artifacts={t.name: t.size_bytes for t in plan.targets if t.path and t.size_bytes},
            issue_count=_issue_count(hq_dir),
            git_url=git_url,
        )
    return plan


def _print_backup_plan(plan: BackupPlan) -> None:
    tag = "DRY-RUN " if plan.dry_run else ""
    typer.echo(f"  {tag}pre-push backup:")
    for t in plan.targets:
        mark = "○" if plan.dry_run else ("✓" if t.verified else "✗")
        size = f" ({t.size_bytes:,}B)" if t.size_bytes else ""
        where = f" {t.path}" if t.path else ""
        typer.echo(f"    {mark} {t.name}{where}{size} — {t.detail}")
    # A backup nobody knows how to consume is a false sense of safety: three green checkmarks
    # at the most dangerous moment in HQ's lifecycle, with recovery left to a future operator
    # under duress. Name the restore path here, while the artifacts are on screen (bh-cmqp.1).
    if not plan.dry_run:
        typer.echo(
            f"    restore with `{config.BINARY_ALIAS} hq restore --list`, then "
            f"`{config.BINARY_ALIAS} hq restore --confirm`"
        )


def _prune_hq_backups_best_effort(cfg: dict) -> None:
    """Keep-N prune of ``_backup_root``'s dated directories, right after a NEW one is taken
    and verified (bh-cmqp.2) — never before ``plan.ok`` is confirmed. Best-effort: a pruning
    failure (permissions, a half-removed dir) must never turn a successful, verified backup +
    push into a hard failure, so this only ever echoes what happened, never raises."""
    from . import backup as backup_mod

    try:
        result = backup_mod.prune_hq_backups(cfg)
    except OSError as exc:
        typer.echo(f"  (hq-backups prune skipped: {exc})")
        return
    if result.removed:
        typer.echo(
            f"  pruned {len(result.removed)} old hq-backups "
            f"({', '.join(result.removed)}) — {result.reclaimed_bytes:,}B reclaimed"
        )


def _issue_count(hq_dir: Path) -> int:
    """HQ's own reported issue count (``bd status``), independent of the JSONL export itself —
    the cross-check the amendment requires. -1 when it can't be determined."""
    res = _bd(["status", "--json", "--no-activity"], hq_dir)
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        return -1
    return int((data.get("summary") or {}).get("total_issues", -1))


def _backup_jsonl(hq_dir: Path, backup_dir: Path, cfg: dict, *, dry_run: bool) -> BackupTarget:
    out = backup_dir / _JSONL_NAME
    if dry_run:
        return BackupTarget(
            name="jsonl-export",
            path=str(out),
            detail="would `bd export` + verify line count == reported issue count",
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    res = engine.get_engine(cfg).export_jsonl(hq_dir, out)
    if res.returncode or not out.exists():
        return BackupTarget(
            name="jsonl-export", path=str(out), detail=f"bd export failed: {err_line(res)}"
        )
    lines = sum(1 for _ in out.open())
    count = _issue_count(hq_dir)
    verified = count >= 0 and lines == count
    detail = (
        f"{lines} lines (bd reports {count} issues)"
        if count >= 0
        else f"{lines} lines (issue count unverifiable)"
    )
    return BackupTarget(
        name="jsonl-export",
        path=str(out),
        size_bytes=out.stat().st_size,
        verified=verified,
        detail=detail,
    )


def _absent_store_reason(hq_dir: Path) -> str:
    """Why the embedded store directory isn't there — the difference between a refusal that
    explains itself and one that reads as a bug.

    A plain filesystem-fact message, never a ``bd dolt status`` mode probe (bh-areg.1): that
    probe's own JSON shape is ambiguous by mode (bh-u562.1 finding 9 — it omits the ``mode``
    key entirely for owned and local-external), so asking it here would either wrongly claim
    "bd could not report" for a mode that in fact answered fine, or mislabel one non-embedded
    mode as another. Only ever reached on the miss path — this bead's caller
    (``_take_backup``) already routes a non-embedded HQ to :func:`_backup_dolt_native`
    instead, so this now only fires for an HQ that looks embedded from the outside but whose
    store directory is missing or unreadable (or a direct/test call)."""
    return (
        f"no {store_locator.embedded_store_dir(hq_dir)} directory — either HQ's dolt engine "
        "is not in embedded mode, or the embedded store is missing/broken"
    )


def _backup_tar(hq_dir: Path, backup_dir: Path, *, dry_run: bool) -> BackupTarget:
    src = store_locator.embedded_store_dir(hq_dir)
    out = backup_dir / _TAR_NAME
    # NOT verified, and checked before the dry-run branch so the preview can't promise a
    # tarball the real run would refuse to take. This is the only level carrying branches,
    # history and working set — the JSONL level is the format-independent FLOOR, not a
    # substitute (see hq_restore's module docstring). Reporting verified=True here handed the
    # operator a green checkmark on an empty backup and let `plan.ok` wave the first push
    # through, which is exactly the "three green checkmarks and nothing to restore from"
    # failure this backup exists to prevent (bh-kobw).
    if not src.is_dir():
        return BackupTarget(
            name="embeddeddolt-tar", path=str(out), detail=_absent_store_reason(hq_dir)
        )
    if dry_run:
        size = sum(f.stat().st_size for f in src.rglob("*") if f.is_file())
        return BackupTarget(
            name="embeddeddolt-tar",
            path=str(out),
            size_bytes=size,
            detail=f"would tar {src} (excluding {_DOLT_EXCLUDE_DIR}/) + verify listing",
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tf:
        tf.add(
            src,
            arcname="embeddeddolt",
            filter=lambda ti: None if _DOLT_EXCLUDE_DIR in Path(ti.name).parts else ti,
        )
    try:
        with tarfile.open(out, "r:gz") as tf:
            names = tf.getnames()
        verified = bool(names)
    except tarfile.TarError:
        names, verified = [], False
    return BackupTarget(
        name="embeddeddolt-tar",
        path=str(out),
        size_bytes=out.stat().st_size,
        verified=verified,
        detail=f"{len(names)} entries",
    )


def _backup_dolt_native(
    hq_dir: Path, backup_dir: Path, cfg: dict, *, dry_run: bool
) -> BackupTarget:
    """The full-fidelity level for a NON-embedded dolt engine (owned/shared/external,
    bh-u562.1) — over the CONNECTION (``bd backup add`` + ``bd backup sync``, wrapping Dolt's
    own ``CALL DOLT_BACKUP``) rather than locating and tarring a directory on local disk. This
    is bh-areg.1's binding design constraint: a directory-tar approach works for embedded/
    owned/(future local-colocated) but hard-blocks a future mode where the store lives on
    another host entirely — you cannot tar a directory on a machine you can't reach. Asking
    the connected engine for a backup costs nothing extra for THIS bead's target mode (shared)
    and keeps working unchanged if the store ever moves off this host.

    Verified the same way the tar level is: NOT by trusting ``bd``'s exit code alone (measured
    against a real bd binary — ``bd backup add``/``sync`` both fail cleanly, non-zero exit,
    against an empty or missing store, but "the command exited 0" and "something restorable
    actually landed on disk" are two different claims, and conflating them is exactly bh-kobw's
    shape) — by re-checking the destination actually holds real content afterward."""
    out = backup_dir / _DOLT_NATIVE_DIRNAME
    if dry_run:
        return BackupTarget(
            name="dolt-native-backup",
            path=str(out),
            detail="would `bd backup add` + `bd backup sync` (Dolt-native, over the connection)",
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    res = engine.get_engine(cfg).backup(hq_dir, out)
    if res.returncode:
        return BackupTarget(
            name="dolt-native-backup", path=str(out), detail=f"bd backup failed: {err_line(res)}"
        )
    size = sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) if out.is_dir() else 0
    verified = size > 0
    detail = f"{size:,}B" if verified else "bd backup reported success but wrote nothing"
    return BackupTarget(
        name="dolt-native-backup", path=str(out), size_bytes=size, verified=verified, detail=detail
    )


def _ref_safe(text: str) -> str:
    """Sanitize a string into a valid single git ref *component* (no `~^: ?*[\\`, no leading
    dot, collapsed runs of disallowed chars)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "unknown"


def _bd_version() -> str:
    res = run_bd(["--version"], None, capture=True, timeout=GIT_TIMEOUT, hive_aware=False)
    tokens = (res.stdout or res.stderr or "").split()
    # "bd version HEAD-af076b6 (Homebrew)" -> "HEAD-af076b6"; tolerate any other shape.
    raw = tokens[2] if len(tokens) >= 3 else (tokens[-1] if tokens else "unknown")
    return _ref_safe(raw)


def _schema_version(hq_dir: Path) -> str:
    """Best-effort schema marker for the backup ref name: bd exposes no dedicated read-only
    "Dolt migration counter" in embedded mode, so this reads the ``schema_version`` field ``bd
    doctor --json`` reports even from its embedded-mode "unsupported" response (verified against
    a real bd binary) — stable and machine-readable, if not the exact migration ordinal."""
    res = _bd(["doctor", "--json"], hq_dir)
    try:
        data = json.loads(res.stdout or "{}")
    except ValueError:
        data = {}
    return _ref_safe(str(data.get("schema_version", "unknown")))


def _backup_ref_name(hq_dir: Path) -> str:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    return f"refs/backup/dolt-data-schema-{_schema_version(hq_dir)}-bd-{_bd_version()}-{today}"


def _backup_remote_ref(hq_dir: Path, git_url: str, *, dry_run: bool) -> BackupTarget:
    """Copy any PRE-EXISTING ``refs/dolt/data`` on the remote to a backup ref kept outside
    ``refs/dolt/`` before it could ever be overwritten. A freshly-created remote (the common
    case for HQ's first push) has none — that's trivially "verified", nothing to do."""
    probe = _git(["ls-remote", git_url, "refs/dolt/data"], hq_dir)
    sha = (
        (probe.stdout or "").split()[0]
        if probe.returncode == 0 and (probe.stdout or "").strip()
        else ""
    )
    if not sha:
        return BackupTarget(
            name="remote-dolt-data-ref",
            verified=True,
            detail="no pre-existing refs/dolt/data on the remote — nothing to back up",
        )
    backup_ref = _backup_ref_name(hq_dir)
    if dry_run:
        return BackupTarget(
            name="remote-dolt-data-ref",
            path=backup_ref,
            detail=f"would copy refs/dolt/data ({sha[:12]}) → {backup_ref}",
        )
    tmp_ref = "refs/hq-backup-tmp"
    fetched = _git(["fetch", git_url, f"refs/dolt/data:{tmp_ref}"], hq_dir)
    if fetched.returncode:
        return BackupTarget(
            name="remote-dolt-data-ref",
            path=backup_ref,
            detail=f"fetch of existing refs/dolt/data failed: {err_line(fetched)}",
        )
    pushed = _git(["push", git_url, f"{tmp_ref}:{backup_ref}"], hq_dir)
    _git(["update-ref", "-d", tmp_ref], hq_dir)  # local temp ref is scratch — always clean up
    if pushed.returncode:
        return BackupTarget(
            name="remote-dolt-data-ref",
            path=backup_ref,
            detail=f"push of backup ref failed: {err_line(pushed)}",
        )
    verify = _git(["ls-remote", git_url, backup_ref], hq_dir)
    verified = verify.returncode == 0 and sha in (verify.stdout or "")
    return BackupTarget(
        name="remote-dolt-data-ref",
        path=backup_ref,
        verified=verified,
        detail=f"copied {sha[:12]} → {backup_ref}",
    )
