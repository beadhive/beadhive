"""`ws doctor` — status + diagnostics.

Shows providers / orgs / hives / repo counts (config + git-workspace), then warns
about config drift and untracked or unrecognized folders under the workspace root.
Informational: always exits 0.

Data-collection is separated from rendering section by section: each section has a
pure ``_data_*`` builder that returns a structured (JSON-able) fragment and a
``_render_*`` that echoes it verbatim. ``doctor_payload()`` assembles the whole
structured dict (exposed as the ``beadhive://doctor`` MCP resource); ``doctor()`` renders
the SAME builders, so the human text output is unchanged.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import typer

from . import (
    bd,
    channels,
    config,
    config_leak_guard,
    daemon_supervisor,
    doctor_ram,
    dolt_health,
    fleet,
    gitauth,
    gitworkspace,
    guard,
    hitch_plugin,
    hive,
    hive_repair,
    hive_schema,
    host,
    host_fence,
    install_plane,
    jsonout,
    metadata,
    otel,
    path_duplicates,
    private_paths,
    registry,
    safety,
    store_locator,
    transport_locator,
    validate_probe,
    worktree,
)
from . import fleet_roster as hosts
from .bootstrap.build_verify import BUILD_VERIFY_NONE_BOUND, collect_build_verify_diagnostics
from .bootstrap.removed_impact_backends import removed_backend_warnings
from .config_work_settings import attest_config
from .identity import workspace_mode, workspace_root
from .kernel.plugins import DiagnosticSeverity
from .modules.config.domain.runtime_names import validate_runtime_name
from .run import run


def _tripletful(entries) -> list:
    """`entries` minus provider/org/repo-less ones (bh-n2gj1). Silent: the report-level entry
    points (`_collect`, `warning_messages`, `show`) already warn per dropped entry via
    `_skip_tripletless`; this keeps every per-section collector safe when called directly."""
    kept = []
    for e in entries or []:
        try:
            registry.entry_triplet(e)
        except registry.FleetEntryError:
            continue
        kept.append(e)
    return kept


def _fleet_safe(fn):
    """Decorate a `cfg`-first section collector so a triplet-less `managed_repos` entry is
    dropped (read-only diagnostics) instead of raising a bare `KeyError` (bh-n2gj1)."""

    @functools.wraps(fn)
    def wrapper(cfg, *args, **kwargs):
        if isinstance(cfg, dict) and cfg.get("managed_repos"):
            cfg = {**cfg, "managed_repos": _tripletful(cfg["managed_repos"])}
        return fn(cfg, *args, **kwargs)

    return wrapper


def _tracked(root: Path):
    """'provider/org/repo' set tracked by git-workspace, or None if unavailable."""
    res = run(["git", "workspace", "list"], check=False, capture=True)
    if res.returncode != 0:
        return None
    out = set()
    prefix = str(root) + "/"
    for line in res.stdout.splitlines():
        s = line.strip()
        if s.startswith(prefix):
            s = s[len(prefix) :]
        parts = s.split("/")
        if len(parts) >= 3:
            out.add("/".join(parts[:3]))
    return out


def _scan(root: Path, providers):
    """Walk <provider>/<org>/<repo> under recognized provider dirs.

    Returns (git_repos, nonrepo_dirs, unknown_top) — the first two as 'p/o/r' keys.
    """
    git_repos, nonrepo, unknown_top = set(), set(), []
    if not root.is_dir():
        return git_repos, nonrepo, unknown_top

    def dirs(p):
        return sorted(c for c in p.iterdir() if c.is_dir() and not c.name.startswith("."))

    for prov in dirs(root):
        if prov.name not in providers:
            unknown_top.append(prov.name)
            continue
        for org in dirs(prov):
            for repo in dirs(org):
                key = f"{prov.name}/{org.name}/{repo.name}"
                (git_repos if (repo / ".git").exists() else nonrepo).add(key)
    return git_repos, nonrepo, unknown_top


# ---- overview sections (shared by `doctor` and `config show`) ----------------
# Each section is a pure `_data_*` builder + a `_render_*` echoer, so the payload
# and the text render consume the SAME data.


def _data_config(cfg, root) -> dict:
    """Config section: root ownership, seed state, and git-workspace sources.

    `git_workspace.enabled` was a manual on/off flag; bh-hsus.4 deleted it (git-workspace is
    now a required dep, always active), so `"enabled"` here means "at least one
    `workspace*.toml` source resolved" rather than a config toggle — the JSON shape is
    unchanged, only what the field measures is. Seed state is actionable only for an internal
    root; external roots remain operator-owned and are never offered for mutation."""
    sql = config.fleet_sql_selected()
    sources = [
        str(source.path) if source.path is not None else f"sql:{source.name}@{source.revision}"
        for source in gitworkspace.workspace_sources(cfg)
    ]
    mode = workspace_mode(str(root))
    return {
        "config_path": str(config.config_path()),
        "workspace_root": str(root),
        "workspace_mode": mode,
        "workspace_seeded": sql or mode != "internal" or gitworkspace.is_seeded(root),
        "git_workspace": {"enabled": bool(sources), "sources": sources},
    }


def _render_config(d: dict) -> None:
    typer.echo("# Config")
    typer.echo(f"  config: {d['config_path']}")
    typer.echo(f"  workspace root: {d['workspace_root']} ({d['workspace_mode']})")
    if d["workspace_mode"] == "internal" and not d["workspace_seeded"]:
        typer.echo(
            "  ⚠ managed workspace root missing or unseeded — `bh doctor` offers to create it"
        )
    if d["git_workspace"]["enabled"]:
        src = ", ".join(d["git_workspace"]["sources"])
        typer.echo(f"  git-workspace: {src}")
    else:
        typer.echo("  git-workspace: NO workspace*.toml found")


def _data_providers(cfg) -> list[dict]:
    """Providers section: effective providers with their source (config / git-workspace / both)."""
    cfg_provs = set(cfg.get("providers", []) or [])
    gw_provs = gitworkspace.providers(cfg)
    items = []
    for p in registry.effective_providers(cfg):
        src = (
            "both"
            if p in cfg_provs and p in gw_provs
            else "config"
            if p in cfg_provs
            else "git-workspace"
        )
        items.append({"name": p, "source": src})
    return items


def _render_providers(items: list[dict]) -> None:
    typer.echo("\n# Providers")
    for p in items:
        typer.echo(f"  provider:{p['name']}  ({p['source']})")


def _data_orgs(cfg) -> list[dict]:
    """Orgs section: each org's code label, policy, source, and exclusion flag."""
    cfg_orgs = cfg.get("orgs", {}) or {}
    gw_orgs = gitworkspace.orgs(cfg)
    excluded_orgs = set((cfg.get("exclude", {}) or {}).get("orgs", []) or [])
    items = []
    for o in sorted(set(cfg_orgs) | gw_orgs):
        code = registry.org_code(cfg, o)
        code_str = f"{code} (explicit)" if code else f"{registry.sanitize(o)[:2]} (auto)"
        src = (
            "both"
            if o in cfg_orgs and o in gw_orgs
            else "config"
            if o in cfg_orgs
            else "git-workspace"
        )
        items.append(
            {
                "org": o,
                "code": code_str,
                "policy": registry.org_policy(cfg, o),
                "source": src,
                "excluded": o in excluded_orgs,
            }
        )
    return items


def _render_orgs(items: list[dict]) -> None:
    typer.echo("\n# Orgs")
    for o in items:
        excl = " [excluded]" if o["excluded"] else ""
        typer.echo(
            f"  org:{o['org']}  code={o['code']}  policy={o['policy']}  ({o['source']}){excl}"
        )


@_fleet_safe
def _data_hives(cfg) -> list[dict]:
    """Hives section: the registered hives as prefix + provider/org/repo + kind."""
    hives = cfg.get("managed_repos", []) or []
    return [
        {
            "prefix": e["prefix"],
            "provider": e["provider"],
            "org": e["org"],
            "repo": e["repo"],
            "kind": e["kind"],
            "validation_bypass": config.validation_bypass_enabled(cfg, e),
        }
        for e in hives
    ]


def _render_hives(items: list[dict]) -> None:
    typer.echo(f"\n# Hives ({len(items)})")
    for e in items:
        bypass = "  ⚠ VALIDATION BYPASSED" if e.get("validation_bypass") else ""
        typer.echo(f"  {e['prefix']}\t{e['provider']}/{e['org']}/{e['repo']} ({e['kind']}){bypass}")


def _overview(cfg, root):
    """The Config/Providers/Orgs/Hives header — the part doctor and `config show` share."""
    _render_config(_data_config(cfg, root))
    _render_providers(_data_providers(cfg))
    _render_orgs(_data_orgs(cfg))
    _render_hives(_data_hives(cfg))


# ---- config-only render sections (just `config show`) -----------------------


def _section_dimensions(cfg):
    dims = cfg.get("dimensions", {}) or {}
    typer.echo(f"\n# Dimensions ({len(dims)})")
    for k, v in dims.items():
        v = v or {}
        vals = v.get("values")
        if vals is None:
            kind = "open"
        elif vals:
            kind = f"closed: {', '.join(str(x) for x in vals)}"
        else:
            kind = "closed (reserved)"
        desc = v.get("description", "")
        typer.echo(f"  {k}:  {kind}" + (f"  — {desc}" if desc else ""))


def _section_exclude(cfg):
    ex = cfg.get("exclude", {}) or {}
    typer.echo("\n# Exclude")
    typer.echo(f"  orgs:  {', '.join(ex.get('orgs', []) or []) or '(none)'}")
    typer.echo(f"  repos: {', '.join(ex.get('repos', []) or []) or '(none)'}")


def _section_dolt(cfg):
    typer.echo("\n# Dolt")
    typer.echo(f"  backend: {_render_literal_value('dolt.backend', cfg)}")


def _render_literal_value(dotted: str, cfg) -> str:
    """*dotted*'s declared value, annotated ``(INVALID ...; effective: ...)`` when it falls
    outside its schema Literal's range (bh-aidze) — never rendered plainly as if it were in
    effect, the exact confusion that let `dolt.backend: shared-server` read as applied while
    doing nothing."""
    from .modules.config import contracts as config_schema

    found, value = config._descend(cfg, dotted.split("."))
    declared = value if found else "(unset)"
    if not found:
        return declared
    choices = config_schema.literal_choices(dotted)
    if choices is None or value in choices:
        return str(declared)
    effective = config_schema.field_default(dotted)
    allowed = "/".join(str(c) for c in choices)
    return f"{declared}  (INVALID — not one of {allowed}; effective: {effective!r})"


def _section_config_problems(cfg):
    """`# Config problems` (bh-aidze, `config show`-only): every persisted value outside its
    schema Literal's declared range, in one place — the generalization of `_section_dolt`'s
    inline annotation, covering every OTHER Literal-typed key a hand-edit or a pre-fix
    `bh config set` could have drifted the same way `dolt.backend` did. Silent (renders
    nothing, not even the header) when the config is fully clean, matching the
    silent-unless-drifted convention `_section_store_engine` already uses."""
    violations = config.literal_violations(cfg)
    if not violations:
        return
    typer.echo(f"\n# Config problems ({len(violations)})")
    for v in violations:
        allowed = "/".join(str(c) for c in v["choices"])
        typer.echo(
            f"  ⚠ {v['key']} = {v['value']!r}  (INVALID — not one of {allowed}; "
            f"effective: {v['default']!r})"
        )


def _section_provenance():
    """`# Provenance` (bh-e0y8.6, `config show`-only): label every fleet/host key with its
    origin layer, so a surprising value in the merged view is traceable back to the file that
    set it — the confusion layered config invites without this."""
    provenance = config.key_provenance()
    typer.echo(f"\n# Provenance ({len(provenance)})")
    if not provenance:
        typer.echo("  (no fleet.yaml or host config.yaml keys)")
        return
    width = max(len(k) for k in provenance)
    for key in sorted(provenance):
        typer.echo(f"  {key:<{width}}  {provenance[key]}")


# ---- worktrees section (shared by `doctor` and `config show`) ---------------


def _legacy_temp_root_warnings(cfg) -> list[str]:
    """macOS still has worktrees under the purge-exposed ``$TMPDIR`` root (bh-uwlsw)."""
    message = config.legacy_temp_warning(cfg)
    return [message] if message else []


def _data_worktrees(cfg) -> dict:
    """Worktrees section: effective bead/session branches, root, ephemerality, init-rule count."""
    w = config.worktrees_cfg(cfg)
    # Show the EFFECTIVE branches (templates are suffixes; wt/ is always prepended).
    bead = worktree.apply_prefix(w.get("bead_branch", "bead/{kind}/{id}"))
    session = worktree.apply_prefix(w.get("session_branch", "session/{ts}-{rand}"))
    return {
        "ephemeral": config.worktrees_ephemeral(cfg),
        "root": str(config.worktrees_root(cfg)),
        "bead": bead,
        "session": session,
        "rmdir_empty": w.get("rmdir_empty", True),
        "init_rules": len(w.get("init", []) or []),
    }


def _render_worktrees(d: dict) -> None:
    typer.echo("\n# Worktrees")
    typer.echo(f"  ephemeral: {str(d['ephemeral']).lower()}")
    in_temp = config.under_os_temp(Path(d["root"]))
    note = "  (OS temp, session-scoped)" if in_temp else "  (disk; sandbox grants on)"
    typer.echo(f"  root: {d['root']}{note}")
    typer.echo("  branch prefix: wt/  (all managed worktree branches)")
    typer.echo(f"  bead:    {d['bead']}")
    typer.echo("  branch:  wt/<name>  (--branch is prefixed, not a full override)")
    typer.echo(f"  session: {d['session']}")
    typer.echo(f"  rmdir_empty: {str(d['rmdir_empty']).lower()}")
    typer.echo(f"  init rules: {d['init_rules']} global")


def _section_worktrees(cfg):
    """Render the worktrees section (config show + doctor entry point)."""
    _render_worktrees(_data_worktrees(cfg))


# ---- molecule branches section ----------------------------------------------

# Bead-id charset observed across the live corpus (bh-xi0m1 review): lowercase
# letters/digits, hyphen-joined words (`bh-merge-slot`), dot-joined child suffixes
# (`bh-5sizy.3`). Epic ids come from git branch names — free text a hostile branch
# could set to something like `bh-x\` to break out of the quoted string literal this
# server treats backslash as an escape in (no NO_BACKSLASH_ESCAPES sql_mode). Anything
# outside this charset is dropped rather than quoted, so nothing unvetted reaches the
# query text — same rule as store_locator.sanitize_database_name / bulk_schema_versions.
_EPIC_ID_RE = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)*")


def _bulk_epic_closed(
    candidates: list[tuple[dict, Path, str]], prefix: str
) -> dict[tuple[str, str], bool]:
    """SHAPE A (bh-xi0m1) for stage 2: every server-mode hive's epic-closed check in ONE
    cross-database query, keyed by ``(str(hive_dir), branch)`` so the per-item fallback below
    can thread the answer straight in — the same ``probed=`` shape
    ``dolt_health.bulk_schema_versions`` -> ``hive_schema.refresh_with_detail`` uses.

    CLASSIFICATION (fleet.py's step 2, done here rather than assumed): `bh bd sql -q "DESCRIBE
    issues"` shows `status` as a plain, indexed `varchar(32)` column with `Extra: ""` — no
    generated/virtual expression — and `bd close` mutates it directly. Nothing server-side
    derives it, so this is the same value `bd show` already reads, asked once per hive instead
    of once per branch. `fleet.py` itself names `issues.status` as the canonical shape-A stored
    column.

    PARTIAL BY CONSTRUCTION, like `bulk_schema_versions`: embedded-mode hives have no database
    on the shared server to qualify (`bd sql` refuses them outright), so they're excluded here
    and the caller falls back to the per-hive `bd show` path for them — same for a hive whose
    recorded database name doesn't round-trip through `sanitize_database_name` (unrecorded or
    unsafe), or an epic id outside `_EPIC_ID_RE` (branch names are free text, so a hostile one
    falls back to shape B rather than being quoted into the query). A missing key means
    UNANSWERED, never "open"."""
    server_items = [
        (e, main, branch)
        for e, main, branch in candidates
        if not store_locator.is_embedded_mode(main)
    ]
    if not server_items:
        return {}
    by_db: dict[str, tuple[Path, list[tuple[Path, str, str]]]] = {}
    for _e, main, branch in server_items:
        db = store_locator.recorded_server_database(main)
        if not db or db != store_locator.sanitize_database_name(db):
            continue  # unrecorded / unsafe name — falls back to shape B for this branch
        epic_id = branch[len(prefix) :]
        if not _EPIC_ID_RE.fullmatch(epic_id):
            continue  # outside the vetted charset — falls back to shape B for this branch
        by_db.setdefault(db, (main, []))[1].append((main, branch, epic_id))
    if not by_db:
        return {}
    conn = next(iter(by_db.values()))[0]
    clauses = []
    for db, (_main, rows) in by_db.items():
        ids = sorted({eid for _m, _b, eid in rows})
        quoted = ",".join("'" + i.replace("'", "''") + "'" for i in ids)
        clauses.append(f"SELECT '{db}' AS db, id, status FROM {db}.issues WHERE id IN ({quoted})")
    rows = fleet.sql_rows(fleet.sql(conn, " UNION ALL ".join(clauses)))
    if not isinstance(rows, list):
        return {}
    status_by_db_id = {
        (str(r["db"]), str(r["id"])): r.get("status") == "closed"
        for r in rows
        if isinstance(r, dict) and "db" in r and "id" in r
    }
    return {
        (str(main), branch): status_by_db_id[(db, epic_id)]
        for db, (_main, rows) in by_db.items()
        for main, branch, epic_id in rows
        if (db, epic_id) in status_by_db_id
    }


def _orphan_container_branches(cfg):
    """Container branches `wt/bead/epic/<epic>` whose epic is closed — i.e. a molecule landed but
    its branch wasn't deleted. `ws work merge --molecule` / `finish` deletes the branch best-effort
    (warns, never fails), so a rare delete failure leaves a stale ref. Returns
    [(hive_prefix, branch), …]. A branch whose epic is still open is an active molecule, not an
    orphan, so it's skipped."""
    prefix = f"{worktree._BEAD_PREFIX}epic/"  # wt/bead/epic/

    def _branches(e) -> list[tuple[dict, Path, str]]:
        """One hive's container branches. Cheap (bh-7fen2 measured 20 for-each-ref at 0.12s
        total) — fanned out only so the expensive per-branch stage below gets a flat list.
        STAYS SHAPE B (bh-xi0m1): this is per-hive git, not a bead-store read at all, so no
        bulk query covers it — fleet.py's shape A is scoped to reads the shared Dolt server can
        answer, and a local `refs/heads/...` listing isn't one."""
        main = registry.hive_dir(e)
        res = run(
            [
                "git",
                "-C",
                str(main),
                "for-each-ref",
                "--format=%(refname:short)",
                f"refs/heads/{prefix}",
            ],
            check=False,
            capture=True,
        )
        if res.returncode != 0:
            return []
        return [(e, main, branch) for branch in (res.stdout or "").split()]

    entries = cfg.get("managed_repos", []) or []
    candidates = [item for group in fleet.fanout(_branches, entries) for item in group]

    # SHAPE A (bh-xi0m1): resolves every server-mode hive's epic-closed check in ONE query.
    bulk = _bulk_epic_closed(candidates, prefix)

    def _closed(item: tuple[dict, Path, str]) -> tuple[str, str] | None:
        e, main, branch = item
        answer = bulk.get((str(main), branch))
        if answer is None:
            # unanswered by the bulk pass (embedded-mode hive, or excluded above) — SHAPE B
            # fallback, same as before this bead.
            bead = bd.show(branch[len(prefix) :], main)
            answer = bool(bead and bead.get("status") == "closed")
        return (str(e["prefix"]), branch) if answer else None

    # Only items the bulk pass left unanswered still spawn a `bd show`; everything else is a
    # dict lookup inside `_closed`. SHAPE B (`fleet.fanout`) still runs over every candidate so
    # order is preserved (`orphans` stays in registry order) — bulk-answered items just return
    # instantly instead of forking a process.
    return [hit for hit in fleet.fanout(_closed, candidates) if hit is not None]


def _data_molecules(cfg) -> dict:
    """Molecule-branches section: orphaned container branches (closed epic, undeleted ref)."""
    return {"orphaned": [{"prefix": p, "branch": b} for p, b in _orphan_container_branches(cfg)]}


def _render_molecules(d: dict) -> None:
    orphaned = d["orphaned"]
    typer.echo(f"\n# Molecule branches ({len(orphaned)} orphaned)")
    if not orphaned:
        typer.echo("  ✓ none")
        return
    for o in orphaned:
        typer.echo(f"  ⚠ {o['prefix']}\t{o['branch']} (epic closed — delete manually)")


def _section_molecules(cfg):
    """Render the molecule-branches section."""
    _render_molecules(_data_molecules(cfg))


def _orphan_safety_ref_warnings(cfg) -> list[str]:
    """Name recovery refs whose encoded bead no longer resolves.

    This is deliberately diagnostic only. A missing bead never turns a ref into prune authority;
    it makes the ref harder to reason about, so doctor surfaces the exact name for a human.
    """

    def _scan(entry) -> list[str]:
        main = registry.hive_dir(entry)
        refs = worktree.safety_refs(entry)
        if not any(ref.bead_id for ref in refs):
            return []
        # One exact-id read per hive for just the beads the refs encode (bh-uk7zw2): its size
        # follows the ref count, never the hive's bead count. A failed store read is
        # inconclusive, so it emits no orphan claim rather than manufacturing one.
        ids = ",".join(dict.fromkeys(ref.bead_id for ref in refs if ref.bead_id))
        rows = bd.json(
            ["list", "--id", ids, "--all", "--include-infra", "--limit", "0", "--brief"], main
        )
        if not isinstance(rows, list):
            return []
        resolved = {
            str(row.get("id") or "") for row in rows if isinstance(row, dict) and row.get("id")
        }
        prefix = str(entry.get("prefix") or f"{entry.get('org')}/{entry.get('repo')}")
        return [
            f"hive '{prefix}' has orphaned safety ref {ref.name} at {ref.sha[:12]}: "
            f"encoded bead {ref.bead_id} does not resolve. Diagnostic only — this is not "
            "prune authority; inspect the recovery ref before deleting it"
            for ref in refs
            if ref.bead_id and ref.bead_id not in resolved
        ]

    entries = cfg.get("managed_repos", []) or []
    return [warning for group in fleet.fanout(_scan, entries) for warning in group]


# ---- prefix mismatches section (bh-6h1m) ------------------------------------
# A hive's registry prefix (managed_repos[*].prefix) and its beads-DB issue prefix (`bd config
# get issue_prefix`) are tracked separately — nothing keeps them in sync, and the generic
# Warnings bucket buries this actionable case among unrelated noise. This is its OWN section
# with the exact `hive repair` remediation command, per hive, so it can't get lost.


@_fleet_safe
def _data_prefix_mismatches(cfg) -> list[dict]:
    """Registered hives whose registry prefix disagrees with their beads-DB issue_prefix.

    Only checked for hives with a local checkout carrying `.beads/` — a missing checkout or an
    unreadable issue_prefix is silently skipped here (the generic Warnings section already flags
    a missing checkout; there is nothing to compare without one).

    SHAPE A (bh-a8sox), with a shape-B fallback — re-tested against bh-0gvs3's classification,
    which had applied "config resolution is layered" to config reads AS A CLASS and never
    checked it against this key: `bd config get issue_prefix` (cmd/bd/config.go) is not a
    YAML-only key and has no derivation layered on top — it falls straight through to
    `SELECT value FROM config WHERE key = 'issue_prefix'` against the sql-server-backed store
    (see `dolt_health.bulk_issue_prefixes`'s classification note for the full trace through
    bd's own source). `issue_prefix` is a stored row, the same shape as `schema_migrations`'s
    version, so ONE cross-database query replaces what was 14 `bd config get` spawns
    (~565ms each, 7.91s summed — this section's own measured share of that; see
    docs/design/read-path-source-measurement.md for the before/after).
    Embedded-mode hives have no database on the shared server to qualify and stay on the
    per-hive `bd config get` under shape B, same fallback shape as `bulk_schema_versions`."""
    root = Path(workspace_root())
    entries = [
        (e, root / e["provider"] / e["org"] / e["repo"]) for e in cfg.get("managed_repos", []) or []
    ]
    entries = [(e, path) for e, path in entries if (path / ".beads").is_dir()]
    if not entries:
        return []

    # RECORDED, never derived (bh-g5ujg's rule — see `bulk_schema_versions`'s caller in this
    # module for the same reasoning): `server_database` falls back to a guess for a keyless
    # hive, and a guessed name that names no database on the server fails the UNION for every
    # hive in it. Asking only for what is written down keeps one broken hive's blast radius to
    # that hive; it drops to the per-hive fallback below like any other unanswered hive.
    bulk = dolt_health.bulk_issue_prefixes(
        [
            (path, store_locator.recorded_server_database(path))
            for _e, path in entries
            if not store_locator.is_embedded_mode(path)
        ]
    )

    def _classify(e: dict, raw_db_prefix: str) -> dict | None:
        try:
            registry_prefix = hive_repair.normalize_prefix(str(e["prefix"]))
            db_prefix = hive_repair.normalize_prefix(raw_db_prefix)
        except hive_repair.RepairError:
            return None  # an unparseable prefix on either side isn't THIS check's problem to fix
        if registry_prefix == db_prefix:
            return None
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        remediation = (
            f"{config.BINARY_ALIAS} hive repair --hive {hive_id} --prefix {registry_prefix} --yes"
        )
        return {
            "hive": hive_id,
            "registry_prefix": registry_prefix,
            "db_prefix": db_prefix,
            # Suggests reconciling the DB onto the registry's (deliberately configured)
            # value — still just a suggestion: --prefix can target either side, or a third.
            "remediation": remediation,
        }

    def _one_fallback(item: tuple[dict, Path]) -> dict | None:
        e, path = item
        db = bd.json(["config", "get", "issue_prefix"], path)
        if not isinstance(db, dict) or "value" not in db:
            return None
        return _classify(e, str(db["value"]))

    fallback = [(e, path) for e, path in entries if path not in bulk]
    # The remaining `bd config get` spawns (embedded-mode hives, plus any server-mode hive the
    # bulk query didn't answer for) are independent, read-only, and store-bound (bh-3qo60: 15
    # hives = 4.39s sequential) — shape B, same as before, just over a smaller `entries`.
    fallback_paths = [path for _e, path in fallback]
    fallback_results = dict(zip(fallback_paths, fleet.fanout(_one_fallback, fallback), strict=True))

    # Input order is preserved (`entries` order), so the reported list stays deterministic
    # regardless of which hives came from the bulk read vs. the fallback fan-out.
    results = [
        _classify(e, bulk[path]) if path in bulk else fallback_results[path] for e, path in entries
    ]
    return [m for m in results if m is not None]


def _render_prefix_mismatches(mismatches: list[dict]) -> None:
    typer.echo(f"\n# Prefix mismatches ({len(mismatches)})")
    if not mismatches:
        typer.echo("  ✓ none")
        return
    for m in mismatches:
        typer.echo(f"  ⚠ {m['hive']}: registry='{m['registry_prefix']}' db='{m['db_prefix']}'")
        typer.echo(f"    fix: {m['remediation']}")


def _section_prefix_mismatches(cfg):
    """Render the prefix-mismatches section."""
    _render_prefix_mismatches(_data_prefix_mismatches(cfg))


# ---- HQ Dolt remotes (bh-b1scz.7) ---------------------------------------------
# Compares each hive's HQ descriptor (managed_repos[].dolt_remote) with bd's own registration:
# read-only, local (`bd dolt remote list`), and silent for a fleet that declares none. Object
# stores have no read-only ahead/behind, so their sync state is reported as unknown — never
# inferred from, or described as, refs/dolt/data.


def _data_hq_remotes(cfg) -> list[dict]:
    from . import dolt_remote_reconcile

    rows = []
    for entry in registry.hives(cfg):
        if not entry.get("dolt_remote"):
            continue
        try:
            report = dolt_remote_reconcile.reconcile_hive(
                entry, cfg, dry_run=True, check_credentials=False
            )
        except Exception as exc:  # noqa: BLE001 - a diagnostic row, never a doctor crash
            report = dolt_remote_reconcile.HiveRemoteReport(
                dolt_remote_reconcile._hive_label(entry),
                dolt_remote_reconcile.Outcome.ERROR,
                detail=f"{type(exc).__name__} while comparing (details withheld)",
            )
        rows.append(report.to_json())
    return rows


def _render_hq_remotes(rows: list[dict]) -> None:
    if not rows:
        return
    typer.echo(f"\n# HQ Dolt remotes ({len(rows)})")
    for row in rows:
        good = row["outcome"] in {"in-sync", "no-local-store"}
        glyph = "✓" if good else "⚠"
        typer.echo(f"  {glyph} {row['hive']}: {row['outcome']} — HQ {row['desired']}")
        if row["actual"] and not good:
            typer.echo(f"    registered: {row['actual']}")
        if row["outcome"] == "would-add":
            typer.echo(f"    fix: bh hive remote {row['hive']} --reconcile")
        elif not good and row["detail"]:
            typer.echo(f"    {row['detail']}")
        for caveat in row["caveats"]:
            typer.echo(f"    note: {caveat}")


# ---- node_id section (bh-y85rj) ----------------------------------------------
# bd's own `bd reclaim --help`: a lease is only meaningful on the replica that granted it, and
# reclaim SKIPS a lease another replica granted (unless --any-replica) — but only when node_id
# is set. Unset, that cross-replica guard is simply off. node_id is per-HOST (this hive runs
# `dolt.shared-server = true`, and every client of ONE shared sql-server is ONE replica that
# must share a value), lives in `~/.config/bd/config.yaml` (never a hive-tracked file), and is
# only worth guarding once a hive's store can actually reach a second host — i.e. has a Dolt
# remote wired (`sync.remote`). A host with no remote-wired hive sees a quiet ✓ line, matching
# the Store Engine section's "no new noise for a fleet that never needed this" bar.


@_fleet_safe
def _data_node_id(cfg) -> dict:
    """This host's resolved node_id (env override first, then the persisted config value —
    mirroring how bd itself resolves it) plus every registered hive whose store has a Dolt
    remote wired, i.e. is reachable from a second host and so actually needs the guard."""
    remote_hives: list[str] = []
    probe_cwd: Path | None = None
    for e in cfg.get("managed_repos", []) or []:
        path = registry.hive_dir(e)
        if not (path / ".beads").is_dir():
            continue
        probe_cwd = probe_cwd or path
        # `bd.sync_remote` reads `.beads/config.yaml` directly — the same answer `bd config get
        # sync.remote --json` gave, without the ~470 ms process start it charged per hive
        # (bh-i6e5g: 15 of those spawns were 7.0 s of a 46 s warm doctor).
        if bd.sync_remote(path):
            remote_hives.append(f"{e['provider']}/{e['org']}/{e['repo']}")

    env_value = os.environ.get("BEADS_NODE_ID", "").strip()
    cfg_value = ""
    if not env_value:
        data = bd.json(["config", "get", "node_id"], probe_cwd or Path(workspace_root()))
        if isinstance(data, dict):
            cfg_value = str(data.get("value") or "").strip()
    resolved = env_value or cfg_value

    remediation = ""
    if not resolved and remote_hives:
        remediation = f"{config.BINARY_ALIAS} hive repair --hive {remote_hives[0]} --node-id --yes"
    return {
        "resolved": resolved,
        "source": "BEADS_NODE_ID" if env_value else ("config" if cfg_value else ""),
        "remote_hives": remote_hives,
        "remediation": remediation,
    }


def _render_node_id(d: dict) -> None:
    typer.echo("\n# Node ID")
    if d["resolved"]:
        typer.echo(f"  ✓ node_id='{d['resolved']}' ({d['source']})")
        return
    if not d["remote_hives"]:
        typer.echo("  ✓ unset (no remote-wired hive on this host needs it yet)")
        return
    typer.echo("  ✗ node_id UNSET — the reclaim replica guard is OFF for these remote-wired hives:")
    for h in d["remote_hives"]:
        typer.echo(f"    - {h}")
    typer.echo(f"    fix: {d['remediation']}")


def _section_node_id(cfg):
    """Render the node_id section."""
    _render_node_id(_data_node_id(cfg))


# ---- beads.role section (bh-f3blt) -------------------------------------------
# bd routes on `beads.role` (git config) and falls back to a remote-shape heuristic when it's
# unset — its own doctor already warns "beads.role not configured (GH#2950)". bh knows the
# authoritative answer per hive (the registry `kind`, not remote shape), so this section maps
# it explicitly (`hive_repair.expected_role`) and flags a hive whose actual value disagrees or
# is missing. Only DRIFT is listed (an already-correct hive is silent), same shape as the
# Prefix Mismatches section above.


@_fleet_safe
def _data_beads_role(cfg) -> list[dict]:
    """Registered hives whose `beads.role` is unset or disagrees with what their registry
    `kind` maps to. A hive with no local checkout/`.beads` is reported UNRESOLVABLE
    (`actual=None`) rather than silently skipped or left to borrow whatever value the process
    happens to be sitting in — that misreport (bh-s08me evidence #5) is exactly the bug this
    function used to have.

    The read goes through `bd.beads_role`, which asks git for the git-config-backed key
    directly (6 ms) instead of paying a ~470 ms `bd config get` per hive (bh-i6e5g). Its
    process cwd is pinned to the hive exactly as `bd.run(pin_process_cwd=True)` pinned it:
    `-C <path>` ALONE resolves git config off the process's REAL cwd, so every hive but the one
    `bh doctor` runs from would otherwise report the RUNNER's own value (bh-s08me)."""
    findings = []
    for e in cfg.get("managed_repos", []) or []:
        path = registry.hive_dir(e)
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        kind = str(e.get("kind", ""))
        expected = hive_repair.expected_role(kind)
        if not (path / ".beads").is_dir():
            findings.append(
                {
                    "hive": hive_id,
                    "kind": kind,
                    "expected": expected,
                    "actual": None,
                    "remediation": f"no local checkout at {path} — clone it before repairing",
                }
            )
            continue
        actual = bd.beads_role(path)
        if actual is None:  # unreadable (not a git repo, no git) — same skip as before
            continue
        if actual == expected:
            continue
        findings.append(
            {
                "hive": hive_id,
                "kind": kind,
                "expected": expected,
                "actual": actual,
                "remediation": f"{config.BINARY_ALIAS} hive repair --hive {hive_id} --role --yes",
            }
        )
    return findings


def _render_beads_role(findings: list[dict]) -> None:
    typer.echo(f"\n# beads.role ({len(findings)})")
    if not findings:
        typer.echo("  ✓ none")
        return
    for f in findings:
        if f["actual"] is None:
            actual = "unresolvable (no local checkout)"
        elif f["actual"]:
            actual = f"'{f['actual']}'"
        else:
            actual = "unset"
        typer.echo(f"  ⚠ {f['hive']}: kind={f['kind']} expected='{f['expected']}' actual={actual}")
        typer.echo(f"    fix: {f['remediation']}")


def _section_beads_role(cfg):
    """Render the beads.role section."""
    _render_beads_role(_data_beads_role(cfg))


# ---- unpublished hives (bh-sj2bf, docs/design/local-only-hives.md R9) -------------------------
# A registered hive whose bead database was never published (origin has no refs/dolt/data) and
# that is not marked local-only fences every other frame's hives-ready, and a second-host onboard
# would mint a divergent database. Detection probes the network (one `git ls-remote` per hive
# with a local store), so it lives here, never in the conformance job. Silent — no header — when
# there is nothing to report; a probe that cannot answer is never reported as unpublished.


def _origin_dolt_data_state(path: Path) -> bool | None:
    """True/False when `git ls-remote origin refs/dolt/data` answers, None when it cannot."""
    res = run(
        ["git", "ls-remote", "origin", "refs/dolt/data"], cwd=str(path), check=False, capture=True
    )
    if getattr(res, "returncode", 1) != 0:
        return None
    return bool((getattr(res, "stdout", "") or "").strip())


@_fleet_safe
def _data_unpublished(cfg) -> list[dict]:
    """Registered hives that are unpublished and not local-only: not ``kind: hq``; no
    ``local_only``, ``dolt_remote`` or ``stores``; a local store on this host; and origin
    definitively carrying no ``refs/dolt/data``."""
    findings = []
    for e in registry.hives(cfg):
        if e.get("local_only") or e.get("dolt_remote") or e.get("stores"):
            continue
        path = registry.hive_dir(e)
        if not (path / ".beads").is_dir():
            continue
        if _origin_dolt_data_state(path) is not False:
            continue
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        prefix = str(e.get("prefix", ""))
        findings.append(
            {
                "hive": hive_id,
                "prefix": prefix,
                "remediation": [
                    f"push access confirmed: {config.BINARY_ALIAS} hive replicate {prefix}",
                    f"push denied, or an external hive: {config.BINARY_ALIAS} hive repair "
                    f"--hive {hive_id} --local-only --yes",
                    "push access unknown: fix gh/auth and re-run; never guess",
                ],
            }
        )
    return findings


def _render_unpublished(findings: list[dict]) -> None:
    if not findings:
        return
    typer.echo(f"\n# registered hive is unpublished and not local-only ({len(findings)})")
    for f in findings:
        typer.echo(f"  ⚠ {f['hive']} (prefix {f['prefix']}): origin has no refs/dolt/data")
        for line in f["remediation"]:
            typer.echo(f"    fix ({line})")


# ---- unpublished bead state (bh-aagebe) ---------------------------------------------------
# The push log's newest outcome per store: a failed push with no success after it, shown as
# "state unpublished since <time> (<last error>)" until the next successful push. Silent when
# nothing is unpublished. Read from the log tail only; no dolt call.


@_fleet_safe
def _data_state_unpublished(cfg) -> list[dict]:
    from . import state_push, state_unpublished

    names: dict[str, str] = {}
    for e in registry.hives(cfg):
        try:
            names[state_push.store_key(registry.hive_dir(e))] = (
                f"{e['provider']}/{e['org']}/{e['repo']}"
            )
        except Exception:
            continue
    return [
        {
            "hive": names.get(u.store, f"store {u.store}"),
            "since": u.since.isoformat(timespec="seconds"),
            "error": u.error,
            "line": u.line(),
        }
        for u in state_unpublished.current()
    ]


def _render_state_unpublished(findings: list[dict]) -> None:
    if not findings:
        return
    typer.echo(f"\n# bead state not published ({len(findings)})")
    for f in findings:
        typer.echo(f"  ⚠ {f['hive']}: {f['line']}")


# ---- remote behind local (bh-ilm1ey) -------------------------------------------------------
# Each hive's store and HQ's, compared with the remote: commits not pushed and how long ago the
# last push was. Silent when every store is in sync or under the hive.sync.behind_* thresholds.
# The commit count needs a network fetch, so it only runs with hive.sync.behind_fetch on.


@_fleet_safe
def _data_remote_behind(cfg) -> list[dict]:
    import datetime

    from . import remote_behind, state_push

    now = datetime.datetime.now(datetime.UTC)
    targets = [
        (f"{e['provider']}/{e['org']}/{e['repo']}", registry.hive_dir(e))
        for e in registry.hives(cfg)
    ]
    targets.append(("HQ", config.hq_dir()))
    rows = []
    for label, path in targets:
        try:
            if not (path / ".beads").is_dir():
                continue
            found = remote_behind.evaluate(
                cfg,
                label=label,
                store=state_push.store_key(path),
                path=path,
                now=now,
            )
        except Exception:
            continue
        if found is not None:
            rows.append({"store": label, "commits": found.commits, "line": found.line()})
    return rows


def _render_remote_behind(findings: list[dict]) -> None:
    if not findings:
        return
    typer.echo(f"\n# remote behind local ({len(findings)})")
    for f in findings:
        typer.echo(f"  ⚠ {f['store']}: {f['line']}")


# ---- bd routing section (bh-5lpl9.1) -------------------------------------------
# bd falls back to its actor-based `routing.mode auto` heuristic when `routing.mode` is unset;
# bh routes by subject and visibility instead (docs/design/beads-methodology-divergence-adr.md),
# so a hive with `work.beads.explicit_routing` on must DECLARE bd's routing
# (`hive_repair.EXPECTED_ROUTING`). Silent — no header at all — when no hive opts in, so a fleet
# that never enables the key sees byte-identical doctor output. Only drift is listed.


@_fleet_safe
def _data_beads_routing(cfg) -> list[dict]:
    """Opted-in hives whose `.beads/config.yaml` leaves `routing.mode` / `routing.default` unset
    or different from `hive_repair.EXPECTED_ROUTING`. Reads the file directly (no bd process).
    A hive with no readable config is reported unresolvable (`actual=None`), never skipped."""
    findings = []
    for e in registry.hives(cfg):
        if not config.beads_explicit_routing(cfg, e):
            continue
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        current = hive_repair.read_routing(registry.hive_dir(e))
        drift = None if current is None else hive_repair.routing_drift(current)
        if drift == {}:
            continue
        findings.append(
            {
                "hive": hive_id,
                "actual": drift,
                "expected": dict(hive_repair.EXPECTED_ROUTING),
                "remediation": (
                    f"{config.BINARY_ALIAS} -r {hive_id} bd config set routing.mode explicit && "
                    f"{config.BINARY_ALIAS} -r {hive_id} bd config set routing.default ."
                ),
            }
        )
    return findings


def _render_beads_routing(findings: list[dict]) -> None:
    if not findings:
        return
    typer.echo(f"\n# bd routing ({len(findings)})")
    for f in findings:
        if f["actual"] is None:
            typer.echo(f"  ⚠ {f['hive']}: unresolvable (no readable .beads/config.yaml)")
        else:
            got = ", ".join(f"{k}='{v}'" if v else f"{k} unset" for k, v in f["actual"].items())
            typer.echo(f"  ⚠ {f['hive']}: {got} (expected routing.mode='explicit', default='.')")
        typer.echo(f"    fix: {f['remediation']}")


# ---- intake holds section (bh-eo8br) ---------------------------------------------------
# A bound external report carries an open `intake-hold:` gate for its whole life, which keeps it out
# of `bd ready` (external-intake-module-adr.md section 7). This section compares each hive's bound
# reports with its open holds: an open report without one (it could be offered as work), a hold
# left open on a closed report (a crash between the forced close and the resolve), and a hold that
# blocks no bound report. Only a hive whose public store binds a tracker adapter can import a
# report, so only those hives are read (two bd reads each); every other hive costs nothing and a
# fleet that binds none sees no section at all. Read-only: the remediation line is the exact
# command, and the module's `sweep_holds(repair=True)` is what an intake verb repairs with.


def _hold_remediation(hive_id: str, finding) -> str:
    from .modules.intake import HoldFindingKind

    bd_cmd = f"{config.BINARY_ALIAS} -r {hive_id} bd"
    if finding.kind is HoldFindingKind.MISSING:
        return (
            f"{bd_cmd} gate create --blocks {finding.report} --type human --reason "
            '"intake-hold: external report, never work"'
        )
    if finding.kind is HoldFindingKind.UNRESOLVED:
        return f"{bd_cmd} gate resolve {finding.gate}"
    return f"{bd_cmd} show {finding.gate} — resolve it by hand if nothing needs the hold"


@_fleet_safe
def _data_intake_holds(cfg) -> list[dict]:
    """One row per finding across the hives whose public store binds a tracker adapter and that
    have a local checkout (an uncloned hive is skipped).

    The sweep reads on the ``bd`` CLI whatever ``work.beads.route`` says (bh-9o12j): a diagnostic
    must not fail, or need a running Beads service, on the thing it diagnoses."""
    from . import intake_services
    from .bootstrap.tracker_readiness import has_binding

    findings: list[dict] = []
    for e in registry.hives(cfg):
        path = registry.hive_dir(e)
        if not has_binding([e]) or not path.is_dir():
            continue
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        for f in intake_services.sweep_holds(path, cli_only=True).findings:
            findings.append(
                {
                    "hive": hive_id,
                    "kind": f.kind.value,
                    "report": f.report,
                    "gate": f.gate,
                    "detail": f.detail,
                    "repairable": f.repairable,
                    "remediation": _hold_remediation(hive_id, f),
                }
            )
    return findings


def _render_intake_holds(findings: list[dict]) -> None:
    if not findings:  # silent when unused, like the tracker adapters section
        return
    typer.echo(f"\n# Intake holds ({len(findings)})")
    for f in findings:
        typer.echo(f"  ⚠ {f['hive']}: {f['kind']} — {f['detail']}")
        typer.echo(f"    fix: {f['remediation']}")


# ---- intake report end states section (bh-cd03d, bh-c0x0i, bh-qwv0t) ------------------------
# The invalid report states docs/INTAKE-LIFECYCLE.md lists beyond the hold: a closed bound report
# whose issue is still open (`closed_open_issue`), a report closed while its completion comment
# was abandoned so the reporter was never told (`notification_behind`), and a rejected report that
# still carries a `delivery` value (`stray_delivery`). Read-only. The stray reads only the bead
# store; the other two need the outbox and a wired tracker plugin, so they are silent when either
# is off. A hive with a closed bound report costs at most ONE issue listing for the whole run, and
# a hive with none costs no tracker request. The remediation line is the exact command.


def _end_state_row(hive_id: str, kind: str, report: str, detail: str, fix: str, **extra) -> dict:
    return {
        "hive": hive_id,
        "kind": kind,
        "report": report,
        "detail": detail,
        "remediation": fix,
        **extra,
    }


def _stray_rows(hive_id: str, path) -> list[dict]:
    from . import intake_services

    bh = f"{config.BINARY_ALIAS} -r {hive_id}"
    fix = f"{bh} work delivery sweep --repair  (a bare `sweep` is the dry run)"
    return [
        _end_state_row(
            hive_id,
            "stray_delivery",
            f.report,
            f"{f.report} is rejected but carries delivery:{f.delivery}",
            fix,
            delivery=f.delivery,
        )
        for f in intake_services.sweep_delivery(path, cli_only=True).findings
    ]


def _closed_open_fix(hive_id: str, f) -> str:
    bh = f"{config.BINARY_ALIAS} -r {hive_id}"
    if f.repair == "backfill-close":
        return f"{bh} work outbox backfill-close --dry-run, then without --dry-run"
    if f.repair == "outbox send":
        return f"approve and send the drafted close {f.pending}: {bh} work outbox show {f.pending}"
    return f"{bh} work outbox draft {f.report} --text '<reply>' (backfill-close does not cover it)"


def _outbox_end_state_rows(cfg, e, hive_id: str, path) -> list[dict]:
    from . import intake_services

    call = intake_services.outbox_call(
        cfg, e, path, lambda port: port.end_states(), hive=hive_id, cli_only=True
    )
    if call.code:
        if call.reason == "tracker_error":  # the one listing failed: say so, never guess
            return [
                _end_state_row(
                    hive_id,
                    "issue_listing_failed",
                    "",
                    call.error,
                    "retry `bh doctor`; no closed report was checked against its issue",
                )
            ]
        return []  # intake, outbox or the tracker plugin is off: quiet
    found = call.value
    if found is None:
        return []
    bh = f"{config.BINARY_ALIAS} -r {hive_id}"
    rows = [
        _end_state_row(
            hive_id,
            "closed_open_issue",
            f.report,
            f"{f.report} is closed but its issue {f.issue_url} is still open"
            + (f" (delivery:{f.delivery})" if f.delivery else ""),
            _closed_open_fix(hive_id, f),
            issue=f.issue_url,
            repair=f.repair,
            delivery=f.delivery,
            pending=f.pending,
        )
        for f in found.closed_open
    ]
    rows += [
        _end_state_row(
            hive_id,
            "notification_behind",
            f.report,
            f"{f.report} closed at delivery:{f.delivery} with notified:{f.notified or 'none'}; "
            f"its completion comment {f.record} was abandoned, so the reporter was never told",
            f"{bh} work outbox draft {f.report} --text '<reply>', then backfill-close; "
            "or leave it if the silence was deliberate",
            delivery=f.delivery,
            notified=f.notified,
            record=f.record,
        )
        for f in found.behind
    ]
    return rows


@_fleet_safe
def _data_intake_reports(cfg) -> list[dict]:
    """One row per finding across the hives whose public store binds a tracker adapter and that
    have a local checkout. Reads on the ``bd`` CLI whatever ``work.beads.route`` says (bh-9o12j)."""
    from .bootstrap.tracker_readiness import has_binding

    rows: list[dict] = []
    for e in registry.hives(cfg):
        path = registry.hive_dir(e)
        if not has_binding([e]) or not path.is_dir():
            continue
        hive_id = f"{e['provider']}/{e['org']}/{e['repo']}"
        rows += _stray_rows(hive_id, path)
        rows += _outbox_end_state_rows(cfg, e, hive_id, path)
    return rows


def _render_intake_reports(rows: list[dict]) -> None:
    if not rows:  # silent when unused
        return
    typer.echo(f"\n# Intake report end states ({len(rows)})")
    for r in rows:
        typer.echo(f"  ⚠ {r['hive']}: {r['kind']} — {r['detail']}")
        typer.echo(f"    fix: {r['remediation']}")


# ---- bead stores section (bh-lniwf.7) -------------------------------------------
# Partitioned hives (managed_repos[*].stores, docs/design/two-store-scope-adr.md) show EACH store:
# scope, local root, prefix, transport, authority, sync direction and honest health. Health never
# claims more than a local read can prove: a store on an HQ remote descriptor (S3 and friends) has
# no Git ref to compare, so its remote state is `unknown` — and the epoch fence is advisory for it
# (bh-tfapu). Silent (no header) when no hive declares stores, so an unpartitioned fleet sees
# byte-identical doctor output. No network: the remote half is never probed here.


def _data_stores(cfg) -> list[dict]:
    from . import store_target

    rows: list[dict] = []
    for e in registry.hives(cfg):
        if e.get("stores") is None:
            continue
        hive_id = registry.hive_key(e)
        try:
            targets = store_target.all_stores(e)
        except store_target.StoreResolutionError as exc:
            rows.append({"hive": hive_id, "scope": "?", "error": str(exc)})
            continue
        for t in targets:
            row = t.describe()
            present = t.beads_dir.is_dir()
            if not present:
                health = "missing"
            elif t.transport == store_target.TRANSPORT_DESCRIPTOR:
                health = "unknown"
            else:
                health = "present"
            row["health"] = health
            row["health_detail"] = (
                "not initialized locally"
                if not present
                else (
                    "remote is an HQ descriptor: no read-only ahead/behind proof; fence advisory"
                    if health == "unknown"
                    else "local store present; remote state is not probed by doctor"
                )
            )
            rows.append(row)
    return rows


def _render_stores(rows: list[dict]) -> None:
    if not rows:
        return
    typer.echo(f"\n# bead stores ({len(rows)})")
    for r in rows:
        if "error" in r:
            typer.echo(f"  ✗ {r['hive']}: {r['error']}")
            continue
        mark = "✓" if r["health"] == "present" else "⚠"
        typer.echo(
            f"  {mark} {r['hive']} [{r['scope']}] prefix={r['prefix']} root={r['beads_dir']} "
            f"transport={r['transport']} remote={r['remote'] or '-'} "
            f"authority={r['authority']} sync={r['sync']} health={r['health']}"
        )
        typer.echo(f"    {r['health_detail']}")


# ---- store engine section (bh-areg.3) ----------------------------------------
# "Nothing in bh knows a store engine can be DOWN" — embedded mode has no liveness question
# (in-process engine); mode (a) — bd's shared `dolt sql-server` — can be down, wedged, or on
# the wrong port, and nothing reported that before this. Silent (renders NOTHING, not even the
# header) when every registered hive is embedded and nothing has drifted, so a fleet that has
# never migrated sees byte-identical `bh doctor` output — the acceptance bar this section is
# held to ("no new noise for users who never migrate"), matching the Seats section's own "an
# optional integration that complains when unused is not optional" precedent.
#
# Down-behavior, CHOSEN and documented here (bh-areg.3's acceptance bar): a down/unreachable
# shared server is reported LOUDLY (⚠ + the exact remedy) but bh does NOT auto-start it and
# does NOT fall back to embedded — falling back would silently point two engines (bd's server,
# and a resurrected embedded store) at what an operator believes is ONE store, with no way to
# tell which one wrote last. bh has no daemon in the dolt lifecycle path under mode (a)
# (bh-u562.1's GO verdict) — `bd dolt start` is the correct remedy, and bd's own verbs already
# hard-fail with that exact hint (bh-u562.1 finding 2, shared mode: 0.32s, legible error). This
# section only reports; it never mutates or restarts anything. See docs/DOLT.md's "Store
# engine liveness" section for the full per-verb-class writeup.


def _data_store_engine(cfg) -> dict:
    """Store-engine liveness across registered hives.

    Reads each hive's PERSISTED `dolt_mode` (`store_locator`, zero subprocess — never a
    `bd dolt status` probe, per this bead's own constraint) and probes the shared endpoint AT
    MOST ONCE regardless of how many hives are server-mode: mode (a) is one `dolt sql-server`
    per HOST, shared by every hive's own database on it, so N server-mode hives cost one probe,
    not N.
    """
    server_mode_hives: list[str] = []
    mismatches: list[dict] = []
    for e in cfg.get("managed_repos", []) or []:
        path = registry.hive_dir(e)
        if not (path / ".beads").is_dir():
            continue
        if store_locator.dolt_mode(path) == "server":
            server_mode_hives.append(str(e["prefix"]))
        reason = dolt_health.mismatch_reason(path)
        if reason:
            mismatches.append({"prefix": str(e["prefix"]), "reason": reason})

    # A zombie makes this section relevant on its own (bh-hqmcl): the orphan on beadhive-factory
    # survived a host wipe, so it outlived every hive that would otherwise have put a row here.
    # A server nothing claims is exactly the one that must not be silent.
    running = _data_running_servers()
    if not server_mode_hives and not mismatches and not running["zombies"]:
        return {"relevant": False}

    probe = dolt_health.probe_shared_server() if server_mode_hives else None
    srv_host, port = dolt_health.server_endpoint()
    data = {
        "relevant": True,
        "endpoint": {"host": srv_host, "port": port},
        "server_mode_hives": server_mode_hives,
        "reachable": probe.reachable if probe else None,
        "detail": probe.detail if probe else None,
        "mismatches": mismatches,
        "running": running,
    }
    # bh-gaytj: opt-in (dolt.server_credentials) value-free check that the RUNNING server has
    # the credentials it needs; absent from the payload when unconfigured.
    from . import dolt_server_credentials

    inspected = dolt_server_credentials.inspect(cfg)
    if inspected.configured:
        data["server_credentials"] = {
            **inspected.as_dict(),
            "lines": dolt_server_credentials.render_inspection(inspected),
        }
    return data


def _render_store_engine(d: dict) -> None:
    if not d["relevant"]:
        return
    typer.echo("\n# Store Engine")
    if d["server_mode_hives"]:
        host, port = d["endpoint"]["host"], d["endpoint"]["port"]
        hives = ", ".join(d["server_mode_hives"])
        if d["reachable"]:
            typer.echo(f"  shared server {host}:{port}: ✓ reachable  (hives: {hives})")
        else:
            typer.echo(f"  shared server {host}:{port}: ✗ UNREACHABLE  (hives: {hives})")
            typer.echo(f"    {d['detail']}")
            typer.echo(
                "    bd verbs against these hives will hard-fail until it's back — start it "
                "with `bd dolt start` (bh does not auto-start it or fall back to embedded)"
            )
    for m in d["mismatches"]:
        typer.echo(f"  ⚠ {m['prefix']}: {m['reason']}")
    _render_running_servers(d.get("running") or {})
    for line in (d.get("server_credentials") or {}).get("lines", []):
        typer.echo(f"  {line}")


# A ZOMBIE ANSWERS THE PROBE ABOVE (bh-hqmcl). The reachability line is a fact about a PORT, and
# the orphan on this host kept LISTENing on 3308 for three days with its datadir unlinked — so
# "✓ reachable" was true and useless. These lines answer what the operator actually needs: WHICH
# servers are running, what each one serves, whether that directory still exists, and — when the
# three sources of truth disagree — which one bh believes.
#
# `bh doctor` because that is where the bead's own notes put it ("WHAT WOULD HAVE HELPED: a bh
# doctor line reporting every running dolt server, which datadir it serves, whether that datadir
# still exists, and whether bd considers it managed or external"), and because a fact nobody
# routinely looks at is a fact nobody has. The two orphans found on 2026-08-08 were found only
# because stopping the shared server required enumerating processes by hand.


def _data_running_servers() -> dict:
    """Inventory + three-way reconciliation of this host's dolt servers (bh-hqmcl)."""
    rec = dolt_health.reconcile()
    return {
        "backend": rec.backend,
        "shared_server_dir": rec.shared_server_dir,
        "shared_server_dir_exists": rec.shared_server_dir_exists,
        "authoritative": rec.authoritative,
        "detail": rec.detail,
        "servers": [s.as_dict() for s in rec.servers],
        "zombies": [s.as_dict() for s in rec.servers if not s.datadir_exists],
    }


def _render_running_servers(d: dict) -> None:
    if not d:
        return
    servers = d.get("servers") or []
    typer.echo(f"  dolt servers on this host: {len(servers)}")
    for s in servers:
        mark = "✓" if s["datadir_exists"] else "✗"
        gone = "" if s["datadir_exists"] else "  ← DATADIR IS GONE (zombie: it still answers)"
        typer.echo(f"    {mark} pid {s['pid']:>7}  [{s['role']}]  {s['datadir'] or '?'}{gone}")
        if not s["datadir_exists"] and s["config_path"]:
            typer.echo(f"        started from: {s['config_path']}")
    typer.echo(
        f"  reconciliation: dolt.backend={d['backend']}, shared-server dir "
        f"{'present' if d['shared_server_dir_exists'] else 'ABSENT'} ({d['shared_server_dir']})"
    )
    typer.echo(f"    authoritative: {d['authoritative']} — {d['detail']}")
    if d.get("zombies"):
        typer.echo(
            "    a zombie is NOT stopped by `bd dolt stop` (bd calls the shared server "
            '"external" and refuses) — identify it by /proc/<pid>/cwd and SIGTERM the pid.'
        )


def _section_store_engine(cfg):
    """Render the store-engine section."""
    _render_store_engine(_data_store_engine(cfg))


# ---- dispatch section (bh-e7r9q.6) --------------------------------------------
# "bh host list prints one word — stale — and both hosts on this fleet show it right now."
# Under HUMAN operation staleness is harmless (the next verb renews); under UNATTENDED
# operation a stale executor is EITHER a dead dispatcher OR a lease that lapsed while work was
# in flight, and those need different operator responses. This section is what tells them
# apart, reading through `dispatch_status.compute_status` — the SAME function `bh host dispatch
# status` renders — so doctor never re-derives "is it healthy" and the two can never disagree.
#
# Silent (renders NOTHING, not even the header) when dispatch has never been enabled on this
# host for any registered hive, matching the Store Engine / Seats sections' own
# no-noise-for-non-users bar.


def _data_dispatch(cfg) -> dict:
    """One row per hive where a dispatch backend is (or was) installed, each carrying the four
    checks bh-e7r9q.6 exists to make: `dead` (supervised but not running), `lease_lost`
    (running but this host does not hold the lease), `lease_expiring_soon`, and `stalled`
    (running, leased, but no pass recorded within `host.dispatch.stale_after_seconds`)."""
    from . import dispatch_status

    stale_after = config.dispatch_stale_after_seconds(cfg)
    rows = []
    for status in dispatch_status.compute_status_all(cfg):
        if not status.installed and status.state != dispatch_status.STATE_ERROR:
            continue
        stale_seconds = status.stale_since_seconds()
        stalled = (
            status.running
            and status.state == dispatch_status.STATE_RUNNING_HEALTHY
            and stale_seconds is not None
            and stale_seconds > stale_after
        )
        rows.append(
            {
                "hive": status.hive,
                "state": status.state,
                "dead": status.state == dispatch_status.STATE_ENABLED_STOPPED,
                "lease_lost": status.state == dispatch_status.STATE_RUNNING_WITHOUT_LEASE,
                "lease_expiring_soon": status.lease_expiring_soon,
                "stalled": stalled,
                "stale_seconds": stale_seconds,
                "last_pass_at": status.last_pass_at,
                "detail": status.detail,
            }
        )
    return {"relevant": bool(rows), "hives": rows}


def _render_dispatch(d: dict) -> None:
    if not d["relevant"]:
        return
    typer.echo("\n# Unattended Dispatch")
    for row in d["hives"]:
        if row.get("state") == "error":
            typer.echo(f"  ✗ {row['hive']}: ERROR — {row['detail']}")
            continue
        if row.get("state") == "delegated":
            typer.echo(f"  ✓ {row['hive']}: delegated (loop: gc)")
            typer.echo(
                f"  ⚠ {row['hive']}: a bh dispatch service is still installed but the loop is "
                f"delegated — `bh host dispatch disable --hive {row['hive']}` to remove it"
            )
            continue
        if row["dead"]:
            typer.echo(
                f"  ✗ {row['hive']}: DEAD — supervised but not running "
                f"(`bh host dispatch status --hive {row['hive']}` for detail; "
                f"`bh host dispatch enable --hive {row['hive']}` to restart it)"
            )
            continue
        if row["lease_lost"]:
            typer.echo(
                f"  ✗ {row['hive']}: RUNNING WITHOUT THE LEASE — either a correct multi-host "
                f"handoff or a lapsed lease mid-flight; `bh host dispatch status --hive "
                f"{row['hive']}` distinguishes them"
            )
            continue
        if row["stalled"]:
            minutes = int((row["stale_seconds"] or 0) // 60)
            typer.echo(
                f"  ⚠ {row['hive']}: no pass recorded in {minutes}m — "
                f"`bh host dispatch logs --hive {row['hive']}` to see what it last did"
            )
        if row["lease_expiring_soon"]:
            typer.echo(f"  ⚠ {row['hive']}: lease expiring soon")
        if not (row["stalled"] or row["lease_expiring_soon"]):
            typer.echo(f"  ✓ {row['hive']}: healthy")


def _section_dispatch(cfg):
    """Render the dispatch section."""
    _render_dispatch(_data_dispatch(cfg))


def _data_host_daemon(cfg) -> dict:
    """Host-wide daemon diagnostics, separate from per-hive dispatch supervision."""
    if not daemon_supervisor.configured(cfg):
        return {
            "configured": False,
            "state": "not-configured",
            "healthy": False,
            "detail": "host.daemon.enabled=false",
        }
    try:
        data = {"configured": True, **daemon_supervisor.daemon_service_status().payload()}
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        data = {
            "configured": True,
            "state": "diagnostics-unavailable",
            "healthy": False,
            "detail": str(exc),
        }
    verifier = _data_daemon_verifier(cfg)
    if verifier:
        data["verifier_problems"] = verifier
    failover = _data_failover_policy(cfg)
    if failover is not None:
        data["failover_policy"] = failover
    return data


def _data_daemon_verifier(cfg) -> list[str]:
    """The bearer verifier named with its provisioning recipe when missing or temporary."""
    return daemon_supervisor.verifier_problems(cfg or {})


def _data_failover_policy(cfg) -> dict | None:
    """The director failover loop's ``failover_after`` policy (bh-4biq8), only on a host that
    runs the loop (``host.daemon.failover.enabled``; off by default, so silent elsewhere).

    Reads HQ data through the director credential, as the loop does: refused rows (below the
    executor floor or a hard bound — never clamped) and floor warnings, so an operator sees
    which default the loop fell back to."""
    failover = (((cfg or {}).get("host") or {}).get("daemon") or {}).get("failover") or {}
    if not isinstance(failover, dict) or failover.get("enabled") is not True:
        return None
    from . import hq_operator_settings
    from .failover_policy import effective

    try:
        director = hq_operator_settings.placement_director(failover.get("operator_settings"))
        policy = director.failover_policy()
    except (OSError, RuntimeError, ValueError) as exc:
        return {"state": "unavailable", "detail": str(exc)}
    return {
        "state": "refused" if policy.refusals else "ok",
        **policy.as_dict(),
        "effective": effective(policy),
        "spread": _data_placement_spread(director, failover),
    }


def _data_placement_spread(director, failover: dict) -> dict:
    """Hive primaries per eligible executor (bh-zncqo): warns past
    ``host.daemon.failover.max_primary_spread`` (default 2). Read-only, from one verified survey."""
    from .placement_spread import DEFAULT_MAX_SPREAD, primary_holdings, spread_report

    try:
        threshold = failover.get("max_primary_spread", DEFAULT_MAX_SPREAD)
        survey = director.survey()
        frames = [
            frame
            for frame, entry in ((survey.state or {}).get("frames") or {}).items()
            if ((entry or {}).get("active") or {}).get("state") == "active"
            and not (entry["active"].get("cordoned"))
        ]
        return {
            "state": "ok",
            **spread_report(primary_holdings(survey.placements, frames), threshold).as_dict(),
        }
    except (OSError, RuntimeError, ValueError) as exc:
        return {"state": "unavailable", "detail": str(exc)}


def _render_host_daemon(d: dict) -> None:
    typer.echo("\n# Host Daemon")
    if not d["configured"]:
        typer.echo(f"  - {d['detail']}")
        return
    for problem in d.get("verifier_problems", ()):
        typer.echo(f"  ✗ verifier: {problem}")
    if d["state"] == "diagnostics-unavailable":
        typer.echo(f"  ! diagnostics unavailable: {d['detail']}")
        _render_failover_policy(d.get("failover_policy"))
        return
    glyph = "✓" if d["healthy"] else "!"
    readiness = d["readiness"]
    typer.echo(f"  {glyph} {d['state']}: {readiness['detail']}")
    supervisor = d["supervisor"]
    typer.echo(
        f"    supervisor: {supervisor['backend']} ({supervisor['capability']}) — "
        f"{supervisor['detail']}"
    )
    if supervisor["supported"]:
        typer.echo(f"    start: {d['guidance']['start']}")
    else:
        typer.echo(f"    lifecycle handoff: {supervisor['handoff']}")
    typer.echo(f"    status: {d['guidance']['status']}")
    typer.echo(f"    logs: {d['guidance']['logs']}")
    typer.echo(f"    control: {d['guidance']['control']}")
    _render_failover_policy(d.get("failover_policy"))


def _render_failover_policy(d: dict | None) -> None:
    if d is None:
        return
    if d["state"] == "unavailable":
        typer.echo(f"  ! failover policy unavailable: {d['detail']}")
        return
    glyph = "✓" if d["state"] == "ok" and not d["warnings"] else "!"
    after = ", ".join(f"{role} {secs:g} s" for role, secs in d["defaults"].items())
    typer.echo(
        f"  {glyph} failover policy: {after}; executor floor {d['executor_floor_s']:g} s"
        + ("" if d["provisioned"] else " (policy table not provisioned: code defaults)")
    )
    for line in d["refusals"]:
        typer.echo(f"    ✗ {line}; its default applies")
    for line in d["warnings"]:
        typer.echo(f"    ! {line}")
    _render_placement_spread(d.get("spread"))


def _render_placement_spread(d: dict | None) -> None:
    if d is None:
        return
    if d["state"] == "unavailable":
        typer.echo(f"    ! placement spread unavailable: {d['detail']}")
    elif d["lopsided"]:
        typer.echo(f"    ! {d['detail']}")
    else:
        counts = ", ".join(f"{f} {n}" for f, n in d["counts"].items()) or "no executors"
        typer.echo(f"    ✓ placement spread: {counts} (spread {d['spread']} <= {d['threshold']})")


# ---- per-group auth section (bh-4y0r.3) -------------------------------------


def _data_group_auth(cfg) -> dict:
    """Per-repo-group auth section: a read-only git-config introspection table (identity,
    signing key, insteadOf alias, includeIf scoping) plus warnings for missing/shared auth.
    bh never writes global git config — see `gitauth`."""
    rows = gitauth.group_auth_table(cfg)
    return {"groups": rows, "warnings": gitauth.group_auth_warnings(rows)}


def _render_group_auth(d: dict) -> None:
    typer.echo(f"\n# Repo-group auth ({len(d['groups'])} groups)")
    for r in d["groups"]:
        scoped = "scoped" if r["scoped"] else "global (unscoped)"
        signing = r["signingkey"] or "(none)"
        alias = r["insteadof_alias"] or "(none)"
        typer.echo(
            f"  {r['path']}/{r['account']}: {r['name']} <{r['email']}>  "
            f"signingkey={signing}  insteadOf={alias}  [{scoped}]"
        )
    for w in d["warnings"]:
        typer.echo(f"  ⚠ {w}")


def _data_authority_expiry() -> dict:
    """HQ authority expiry: WARN inside the lead time, FAIL when expired or config-unbound."""
    from .hq_authority_expiry import doctor_data

    return doctor_data()


def _render_authority_expiry(d: dict) -> None:
    if d["level"] == "skip":
        return
    typer.echo("\n# HQ authority expiry")
    glyph = {"ok": "✓", "warn": "⚠ WARN", "fail": "✗ FAIL"}[d["level"]]
    typer.echo(f"  {glyph} {d['detail']}")
    if d.get("mode"):
        typer.echo(f"    authority mode: {d['mode']}")


def _data_trust_profile(cfg) -> dict | None:
    """The fleet trust profile: the effective profile and every override on one line, and the
    effective admission rule (trust-profiles ADR section 2, bh-bc2rj, bh-sfp9o.4)."""
    from . import hq_authority_enforce, hq_trust_profile

    hq = config.hq_cfg(cfg)
    asked = any(hq.get(key) for key in ("trust_profile", "admission_policy", "authority_mode"))
    # a profile learned from an HQ read is itself evidence that this host has an HQ
    if not (asked or hq_trust_profile.learned() or config.hq_configured(cfg)):
        return None  # no HQ, so no fleet to admit anything to (bh-73dtoo)
    try:
        profile = hq_authority_enforce.trust_profile(cfg)
    except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
        return {"level": "warn", "line": f"trust profile unreadable: {exc}", "notes": []}
    return hq_trust_profile.doctor_data(profile)


def _render_trust_profile(d: dict) -> None:
    typer.echo("\n# HQ trust profile")
    glyph = "⚠ WARN" if d["level"] == "warn" else "✓"
    typer.echo(f"  {glyph} {d['line']}")
    if d.get("admission"):
        typer.echo(f"    admission: {d['admission']}")
    for note in d.get("notes", ()):
        typer.echo(f"    {note}")


def _data_write_policy(cfg) -> dict:
    """The off-primary write policy per hive and its readiness warnings (trust-profiles ADR
    section 4, bh-sxhnq)."""
    from . import write_policy

    try:
        return write_policy.doctor_data(cfg)
    except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
        return {"level": "warn", "error": f"write policy unreadable: {exc}", "hives": []}


def _render_write_policy(d: dict) -> None:
    from . import write_policy

    typer.echo("\n# Write policy")
    if d.get("error"):
        typer.echo(f"  ⚠ WARN {d['error']}")
        return
    for line in write_policy.doctor_lines(d):
        typer.echo(line)


def _data_hq_route() -> dict | None:
    """This host's HQ route, hq-service-host mark and ``hq.sql`` status (bh-d9anb). ``None``
    without a configured HQ."""
    from .hq_sql_guard import doctor_data

    return doctor_data()


def _render_hq_route(d: dict) -> None:
    typer.echo("\n# HQ route")
    glyph = "✓" if d["level"] == "ok" else "⚠ WARN"
    typer.echo(f"  {glyph} hq.route: {d['route']}")
    typer.echo(f"    hq.service_host: {'true' if d['service_host'] else 'false'}")
    typer.echo(f"    hq.sql: {'present' if d['sql_block'] else 'absent'}")
    typer.echo(f"    hq.sql_guard: {d['mode'] if d['explicit'] else 'unset'}")
    if d["level"] != "ok":
        typer.echo(f"    {d['detail']}")


def _section_group_auth(cfg):
    """Render the per-group auth section."""
    _render_group_auth(_data_group_auth(cfg))


# ---- MCP section ------------------------------------------------------------


def _plugin_declares_server(cfg) -> bool:
    """True when the installed marketplace clone's bh plugin declares mcpServers.bh."""
    try:
        mcp_path = config._plugin_root(cfg) / ".mcp.json"
        if not mcp_path.is_file():
            return False
        data = json.loads(mcp_path.read_text())
        return "bh" in (data.get("mcpServers") or {})
    except Exception:  # noqa: BLE001
        return False


def _data_mcp(cfg=None) -> dict:
    """MCP section: fastmcp (core dep) importability, plugin declaration, and preflight hints."""
    try:
        import fastmcp  # noqa: F401

        mcp_extra = True
    except ImportError:
        mcp_extra = False
    plugin_declares = _plugin_declares_server(cfg)
    return {
        "mcp_extra": mcp_extra,
        "plugin_declares_server": plugin_declares,
        # Legacy alias kept for backward compatibility with callers that read
        # fastmcp_available from the beadhive://doctor payload.
        "fastmcp_available": mcp_extra,
    }


def _render_mcp(d: dict) -> None:
    typer.echo("\n# MCP")
    if d["mcp_extra"] and d["plugin_declares_server"]:
        typer.echo("  fastmcp: available")
        typer.echo("  plugin declares server: yes")
    elif d["mcp_extra"] and not d["plugin_declares_server"]:
        typer.echo("  fastmcp: available")
        typer.echo("  plugin declares server: no (run: claude plugin update)")
    else:
        typer.echo("  fastmcp: unavailable")
        # Same seam as the stale-snapshot hint below (bh-jmw0). Two call sites emitting a
        # hand-written command is precisely how bh-tccp became the fifth instance of its shape:
        # one got fixed, the other kept the old wording. Fix the seam, not the string.
        for line in install_plane.advice():
            typer.echo(f"  {line}")
        typer.echo("  hint: fastmcp is a core dependency — a broken install makes the")
        typer.echo("        bundled ws server silently fail to register")
        if d["plugin_declares_server"]:
            typer.echo("  plugin declares server: yes")


def _section_mcp(cfg=None):
    """Report MCP extra availability and plugin server declaration."""
    _render_mcp(_data_mcp(cfg))


# ---- Harness section (bh-tx2hp) ----------------------------------------------
# "No role skill exists without the plugin" — a host provisioned before this bead landed, or
# one whose plugin was later removed, has no OTHER durable check that would ever catch it
# (`bh host provision`'s own `harness plugin` step only runs the day provisioning runs). Silent
# unless THIS host's own registered role implies it runs a seat at all (mirrors the Seats
# section's "an optional integration that complains when unused is not optional" convention) —
# a viewer (a human's laptop, never primary) or a host with no role registered yet reports
# nothing here.


def _this_host_manifest() -> hosts.HostManifest | None:
    """This machine's HQ manifest, or ``None`` when it has not been registered yet."""
    try:
        host_id = host.host_id()
    except FileNotFoundError:
        return None
    hq_dir = config.hq_dir()
    if not config.fleet_sql_selected() and not (hq_dir / ".beads").is_dir():
        return None
    try:
        return hosts.load(hq_dir, host_id)
    except (FileNotFoundError, hosts.ManifestError):
        return None


def _this_host_role(cfg) -> str | None:
    """This machine's registered role, if its local HQ manifest is available."""
    manifest = _this_host_manifest()
    return manifest.role if manifest is not None else None


def _data_harness_plugin(cfg=None) -> dict | None:
    """Whether this host's Claude Code harness plugin (``bh@beadhive``) is installed — ``None``
    (no section) unless :func:`_this_host_role` is one of
    :data:`beadhive.host_provision.SEAT_ROLES`."""
    from . import host_provision  # lazy: avoids a doctor<->host_provision import cycle

    role = _this_host_role(cfg)
    if role not in host_provision.SEAT_ROLES:
        return None
    plugin = config.claude_plugin_name(cfg)
    if shutil.which("claude") is None:
        return {
            "role": role,
            "plugin": plugin,
            "installed": False,
            "detail": "no `claude` CLI on PATH — this host cannot run a Claude Code seat",
        }
    installed = hive._is_plugin_installed(plugin)
    detail = (
        f"'{plugin}' installed"
        if installed
        else f"'{plugin}' NOT installed — no role skill exists for a seat launched here; run: "
        f"claude plugin marketplace add {config.REMOTE_MARKETPLACE} && "
        f"claude plugin install {plugin}@beadhive"
    )
    return {"role": role, "plugin": plugin, "installed": installed, "detail": detail}


def _render_harness_plugin(d: dict | None) -> None:
    """Render the Harness section — entirely absent when `_data_harness_plugin` returned None."""
    if d is None:
        return
    typer.echo(f"\n# Harness (role={d['role']})")
    glyph = "✓" if d["installed"] else "✗"
    typer.echo(f"  {glyph} {d['detail']}")


def _section_harness_plugin(cfg=None):
    """Render the Harness section (doctor entry point)."""
    _render_harness_plugin(_data_harness_plugin(cfg))


# ---- seats section (bh-og0q.4) -----------------------------------------------
# "Which seats can THIS host run" — rides hitch_plugin's Plugin.readiness hook (the SAME hook
# `bh hive ready` consumes via `hive_ready._plugin_checks`), not a bespoke doctor-only check.
# hitch is optional (ADR Amendment 2): disabled or absent, this section renders NOTHING — no
# header, no line — stronger than `bh hive ready`'s own "na" convention, per this bead's own
# acceptance bar ("an optional integration that complains when unused is not optional").


def _data_seats(cfg, *, full: bool = False) -> dict | None:
    """Seats section data: the hitch plugin's own `(state, detail)` readiness reading, or
    ``None`` when hitch is disabled/absent — the render step stays silent in that case.

    ``full=False`` (the default, bh-gqfrm) skips the 7-way `hitch profile preflight` fanout
    (~2.7s, the largest warm section of `bh doctor` — docs/BH_DATA_PIPELINE.md §4.1) and only
    checks that hitch itself is usable (on PATH, repo configured, catalog present); the ``detail``
    string says explicitly that per-seat checks were skipped and how to get them (`--seats`), so
    a clean HUMAN report never reads as "and every seat was checked". Pass ``full=True`` for the
    complete per-seat breakdown (bh doctor --seats).

    ``seats_checked`` (bh-gqfrm, review round 2) is the MACHINE-readable twin of that same fact —
    a bare ``state: "ok"`` cannot distinguish "hitch usable, every seat verified" from "hitch
    usable, seats never looked at", and `detail` is prose an MCP/JSON consumer should not have to
    string-match to recover a meaning this payload already knows. It is exactly ``full`` — the
    caller's own request, not a re-derived guess — so `bh doctor --json` and `--seats --json`
    always carry a field a consumer can branch on instead of parsing English.

    ``state`` deliberately stays ``"ok"`` when ``seats_checked`` is ``False``: it already meant
    "nothing WRONG in what was checked", not "everything possible was checked", before this bead
    — an empty `seat_reports()` (no seat-aligned profiles configured) has always produced
    ``"ok"`` with no per-seat detail either. Reusing that existing reading for "skipped by
    request" keeps one meaning for `state` instead of adding a second, and `seats_checked` is the
    field that now carries the "how thoroughly" question `state` was never able to answer alone.

    No `schema_version` bump (bh-gqfrm): `jsonout`'s own convention is "add a field → same
    version (consumers ignore unknown keys); remove/retype/re-mean a field → bump" — this only
    adds `seats_checked` and leaves `state`/`detail`'s existing meaning untouched."""
    if not hitch_plugin.PLUGIN.enabled(cfg, None):
        return None
    result = (
        hitch_plugin.PLUGIN.readiness(cfg, None)
        if full
        else hitch_plugin.PLUGIN.readiness(cfg, None, full=False)
    )
    if result is None:
        return None
    state, detail = result
    return {"state": state, "detail": detail, "seats_checked": full}


def _render_seats(d: dict | None) -> None:
    """Render the Seats section — entirely absent when `_data_seats` returned None."""
    if d is None:
        return
    typer.echo("\n# Seats (hitch)")
    for line in d["detail"].splitlines():
        typer.echo(f"  {line}")


def _section_seats(cfg, *, full: bool = False):
    """Render the seats section (doctor entry point)."""
    _render_seats(_data_seats(cfg, full=full))


# ---- install-staleness section (bh-9plr) ------------------------------------
# The uv-tool snapshot of beadhive is a point-in-time copy: a src change merged to the source
# checkout does NOT reach the installed `bh` until it is reinstalled, so lifecycle verbs can
# silently run old code. This section compares the RUNNING package against the self-hive source
# and flags the drift, pointing at the one-command reinstall.


def _running_pkg_dir() -> Path:
    """Directory of the RUNNING beadhive package (installed snapshot or dev src checkout)."""
    return Path(__file__).resolve().parent


def _source_pkg_dir(cfg) -> Path | None:
    """`src/beadhive` inside the self-hive checkout, or None.

    The self-hive is the registered hive whose checkout IS the beadhive source repo — detected by
    a `src/beadhive/` package dir plus a pyproject declaring `name = "beadhive"` (no hardcoded
    provider/org/repo). Returns its package dir so its .py can be compared to the running one.
    """
    for e in cfg.get("managed_repos", []) or []:
        main = registry.hive_dir(e)
        pkg = main / "src" / "beadhive"
        pyproj = main / "pyproject.toml"
        if not (pkg.is_dir() and pyproj.is_file()):
            continue
        try:
            if 'name = "beadhive"' in pyproj.read_text():
                return pkg.resolve()
        except OSError:
            continue
    return None


def _hash_pkg(d: Path) -> str:
    """Order-stable content hash of a package's *.py files (path + bytes). A wheel install copies
    sources verbatim, so an in-sync install hashes identically to its source; any src edit diverges.
    """
    h = hashlib.sha256()
    for f in sorted(d.rglob("*.py")):
        h.update(f.relative_to(d).as_posix().encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def _data_install(cfg) -> dict:
    """Install section: installed version + whether the running snapshot lags the self-hive source.

    `stale` is True only when a self-hive source dir is found, we are NOT running from it, and its
    .py content hash differs from the running package's. Running from source (uv run / editable) is
    always current; a missing source checkout means we cannot judge (stale stays False).
    """
    running = _running_pkg_dir()
    source = _source_pkg_dir(cfg)
    from_source = source is not None and running == source
    stale = False
    if source is not None and not from_source:
        try:
            stale = _hash_pkg(running) != _hash_pkg(source)
        except OSError:
            stale = False
    try:
        version = importlib.metadata.version("beadhive")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    from . import repowise_plugin

    repowise = None
    if config.repowise_enabled(cfg):
        repowise = repowise_plugin.capability_error() or "required command flags available"
    return {
        "version": version,
        # The release-channels ADR Decision 3 stamp (bh-6wfosk.3): release_channel,
        # release_channel_stamp and, for an unknown stamp, its raw text.
        **install_plane.release_channel(),
        "running_from": str(running),
        "source_dir": str(source) if source is not None else None,
        "from_source": from_source,
        "stale": stale,
        "pin": _source_pin(source),
        "legacy": _legacy_plane(),
        "repowise": repowise,
        "duplicate_bh": _duplicate_bh_data(),
    }


def _duplicate_bh_data() -> dict | None:
    """The duplicate-`bh` report (bh-ej1845) for the Install section, or None when there is
    only one `bh` on PATH. Never raises: a scan problem must not take doctor down."""
    try:
        report = path_duplicates.detect_on_path()
    except Exception:
        return None
    return report.as_dict() if report.duplicate else None


def _legacy_plane() -> dict | None:
    """Posture-2 advice, or None when there is nothing to say (bh-vmdq.4).

    JOINS SIGNALS THAT ALREADY EXIST rather than adding detection: `install_plane.detect()`
    answers which plane, `setup.probe_tools()` answers which of the four infra tools this
    machine actually has. Neither is new; nothing joined them up.

    Returns None on every plane except PYPI — a managed, containerised or editable install must
    stay SILENT here. Advice that fires where it does not apply is how a report stops being read.

    `unmanaged` names the tools MISSING ON THIS MACHINE, so the recommendation is about the
    operator's own box rather than a generic pitch. An empty list is meaningful and NOT a reason
    to suppress the advice: the tools being present says nothing about their being pinned, which
    is the property the managed path actually adds.
    """
    if install_plane.detect() != install_plane.PYPI:
        return None
    from . import setup as _setup  # lazy: setup pulls in the probe table

    try:
        probed = _setup.probe_tools()
    except OSError:
        probed = {}
    return {"unmanaged": sorted(n for n, r in probed.items() if not r.get("found"))}


def _source_pin(source: Path | None) -> str:
    """The version the SOURCE checkout declares — the pin a reinstall should land on.

    Deliberately not the RUNNING version: in the stale case that is the old one, and pinning to it
    would reinstall the staleness this section exists to report. Mirrors what
    `scripts/release-pin.sh` does — derive the version from the tree rather than type it — so bh
    and the install path cannot disagree about what "the pin" means (bh-jmw0).

    Empty string when unreadable, which `install_plane.describe` renders as an UNPINNED command:
    honest, since bh cannot preserve a pin it could not determine.
    """
    if source is None:
        return ""
    pyproject = source.parents[1] / "pyproject.toml"
    try:
        import tomllib

        return str(tomllib.loads(pyproject.read_text()).get("project", {}).get("version", ""))
    except (OSError, ValueError, KeyError, IndexError):
        return ""


def _render_install(d: dict) -> None:
    typer.echo("\n# Install")
    typer.echo(f"  version: {d['version']}")
    if "release_channel_stamp" in d:
        typer.echo(f"  {install_plane.describe_release_channel(d)}")
    typer.echo(f"  running from: {d['running_from']}")
    if d["from_source"]:
        typer.echo("  ✓ running from source checkout (always current)")
    elif d["source_dir"] is None:
        typer.echo("  source checkout: not found (staleness not checked)")
    elif d["stale"]:
        typer.echo("  ⚠ installed snapshot is STALE — the source checkout has newer changes")
        typer.echo(f"    source: {d['source_dir']}")
        # Was an unconditional `uv tool install --force 'beadhive[otel]'` (bh-jmw0). The TOOL was
        # right — bh comes from uv on every plane — but the advice was not: it dropped the version
        # pin `local-install` derives from the tag, and named one step of the TWO a provisioned
        # host needs, where flake.lock pins the toolchain independently of the release pin.
        for line in install_plane.advice(pin=d["pin"], package_dir=Path(d["running_from"])):
            typer.echo(f"    {line}")
    else:
        typer.echo("  ✓ installed snapshot matches source")
    _render_legacy_plane(d.get("legacy"))
    dup = d.get("duplicate_bh")
    if dup:
        mark = "⚠" if dup["warn"] else "note:"
        typer.echo(f"  {mark} duplicate bh on PATH — {dup['message']}")
        for fix in dup["fixes"]:
            typer.echo(f"    fix: {fix}")
    if d.get("repowise"):
        detail = d["repowise"]
        mark = "✓" if detail == "required command flags available" else "⚠"
        typer.echo(f"  {mark} repowise: {detail}")


def _render_legacy_plane(legacy: dict | None) -> None:
    """The posture-2 line: move off PyPI to the native install, and what managed buys YOU.

    ONE place, ONCE per invocation — it hangs off the Install section rather than repeating
    per-section, because advice a reader meets three times reads as nagging and gets skipped the
    first time on the next run. `None` (any plane but PYPI) prints nothing at all.

    It does NOT promise an automatic migration: the workspace half is `bh-cgcg.3` and is
    unlanded, so the text points at UPGRADING.md, which is honest about which steps are manual.
    Claiming a command that does not exist is worse than admitting a manual step.
    """
    if legacy is None:
        return
    typer.echo("  ⚠ unmanaged install path (PyPI) — bh is installed, its dependencies are not")
    for line in install_plane.MOVE_OFF_PYPI:
        typer.echo(f"    {line.strip()}")
    if legacy["unmanaged"]:
        typer.echo(f"    missing on this machine: {', '.join(legacy['unmanaged'])}")
    else:
        # Present is not the same as pinned, and saying so prevents "I have all four, so this
        # does not apply to me" — which is the reading that keeps a partially-migrated host
        # where it is.
        typer.echo("    all four present, but unpinned — versions are whatever this machine has")
    typer.echo("    the Nix flake (managed path) also pins bd, dolt, gh and git-workspace")
    typer.echo("    migrate: docs/UPGRADING.md — 'Ad-hoc PyPI → the managed path'")


def _section_install(cfg):
    """Render the install-staleness section."""
    _render_install(_data_install(cfg))


# ---- observability section --------------------------------------------------


def _data_observability(cfg) -> dict:
    """Observability section: resolved log settings, OTel enablement + library availability."""
    otel_libs = otel.sdk_importable()
    return {
        "log_format": config.log_format(cfg),
        "log_level": config.log_level(cfg),
        "otel_enabled": config.otel_enabled(cfg),
        "otel_libs": otel_libs,
        "endpoint": config.otel_endpoint(cfg) or None,
    }


def _render_observability(d: dict) -> None:
    typer.echo("\n# Observability")
    typer.echo(f"  log.format: {d['log_format']}")
    typer.echo(f"  log.level: {d['log_level']}")
    typer.echo(f"  otel.enabled: {str(d['otel_enabled']).lower()}")
    if d["otel_libs"]:
        typer.echo("  otel libs: available")
    else:
        typer.echo(
            "  otel libs: unavailable (beadhive[otel]: the Nix flake includes it; a "
            "release-pointer host stages with --extra otel)"
        )
    typer.echo(f"  endpoint: {d['endpoint'] or '(not set)'}")


def _section_observability(cfg):
    """Report resolved log settings and OTel enablement / library availability."""
    _render_observability(_data_observability(cfg))


# ---- fleet health section ---------------------------------------------------


def _data_fleet_health(records: dict[str, metadata.RepoMetadata], git_repos: set[str]) -> dict:
    """Fleet-wide safety and reclamation summary rolled up from the workspace-metadata cache.

    Reads pre-measured ``records`` (one per git repo under recognized provider dirs; the same
    aggregation the Disk Usage section consumes, so each repo is measured at most once per
    ``ws doctor`` — the disk-walk double-scan is gone) and tallies:
    - dirty repos (uncommitted working-tree changes on any branch)
    - repos with unpushed branches (any branch ahead > 0 vs its upstream)
    - repos with unpushed Dolt state (``refs/dolt/data`` ahead/diverged, or local-only with
      no remote copy — Beads' Dolt-backed issue state; tallied separately from git-unpushed
      since a hive can be branch-clean yet still carry unbacked bead state, see safety.py).
    - unknown-state repos (no cache record, or a Dolt state that genuinely could not be
      verified — ``dolt_ref`` status ``"unknown"``, see safety.DoltRefInfo.reason). Counted
      honestly in their own bucket: never folded into clean/green, never rendered as
      confirmed-unpushed.
    - no-origin repos (no remote named ``origin`` — local-only, cannot be re-cloned)
    - stale clones (last commit older than ``safety.MATURITY_STALE_DAYS`` days)
    - reclaimable space (disk_bytes of no-origin OR stale repos; counted once each)

    A repo that is both no-origin and stale is counted in disk only once.
    """
    dirty_count = 0
    unpushed_count = 0
    dolt_unpushed_count = 0
    unknown_count = 0
    no_origin_count = 0
    stale_count = 0
    reclaimable_bytes = 0

    for key in git_repos:
        rec = records.get(key)
        if rec is None:
            # No cache record (e.g. path vanished after scan) — unverifiable, not green.
            unknown_count += 1
            continue

        is_no_origin = not rec.has_origin
        is_dirty = any(b["dirty"] for b in rec.branches)
        has_unpushed = any(b["ahead"] > 0 for b in rec.branches)
        # A record with no dolt_ref at all is unverified, not green.
        dolt_status = rec.dolt_ref.get("status", "unknown")
        has_dolt_unpushed = dolt_status in ("ahead", "diverged") or (
            dolt_status == "no-remote" and rec.has_origin
        )
        # Cache stores age_days=None for a no-commit repo (inf) — inf >= threshold ⇒ stale.
        is_stale = rec.age_days is None or rec.age_days >= safety.MATURITY_STALE_DAYS

        if is_dirty:
            dirty_count += 1
        if has_unpushed:
            unpushed_count += 1
        if has_dolt_unpushed:
            dolt_unpushed_count += 1
        if dolt_status == "unknown":
            unknown_count += 1
        if is_no_origin:
            no_origin_count += 1
        if is_stale:
            stale_count += 1
        if is_no_origin or is_stale:
            reclaimable_bytes += rec.disk_bytes

    return {
        "repos_scanned": len(git_repos),
        "dirty": dirty_count,
        "unpushed": unpushed_count,
        "dolt_unpushed": dolt_unpushed_count,
        "unknown": unknown_count,
        "no_origin": no_origin_count,
        "stale": stale_count,
        "reclaimable_bytes": reclaimable_bytes,
        "stale_threshold_days": safety.MATURITY_STALE_DAYS,
    }


def _render_fleet_health(d: dict) -> None:
    stale_threshold = f"{d['stale_threshold_days']:.0f}d"
    typer.echo(f"\n# Fleet Health ({d['repos_scanned']} repos scanned)")
    typer.echo(f"  dirty repos:          {d['dirty']}")
    typer.echo(f"  unpushed branches:    {d['unpushed']}")
    typer.echo(f"  unpushed dolt state:  {d['dolt_unpushed']}")
    unknown_note = "(no cache record or unverifiable dolt status)"
    typer.echo(f"  unknown state:        {d['unknown']}  {unknown_note}")
    typer.echo(f"  no-origin repos:      {d['no_origin']}")
    typer.echo(f"  stale clones:         {d['stale']}  (>{stale_threshold} since last commit)")
    reclaimable_str = safety.format_bytes(d["reclaimable_bytes"])
    typer.echo(f"  reclaimable space:    {reclaimable_str}  (no-origin or stale)")


def _section_fleet_health(records: dict[str, metadata.RepoMetadata], git_repos: set[str]) -> None:
    """Render the fleet-health section from pre-measured metadata records."""
    _render_fleet_health(_data_fleet_health(records, git_repos))


# ---- inventory + disk usage sections ----------------------------------------


def _render_inventory(d: dict) -> None:
    typer.echo("\n# Inventory (under recognized provider dirs)")
    typer.echo(f"  hives registered:        {d['hives_registered']}")
    typer.echo(f"  git repos on disk:      {d['git_repos_on_disk']}")
    typer.echo(f"  onboarding candidates:  {d['onboarding_candidates']}")
    typer.echo(f"  excluded:               {d['excluded']}")
    if d["untracked_git_repos"] is not None:
        typer.echo(f"  untracked git repos:    {d['untracked_git_repos']}")
    typer.echo(f"  non-repo folders:       {d['non_repo_folders']}")
    typer.echo(f"  unrecognized top dirs:  {d['unrecognized_top_dirs']}")


def _data_disk_usage(hives, root: Path, records) -> dict:
    """Disk-usage section: per-hive disk_bytes (or missing) + the total across present hives."""
    hives = _tripletful(hives)
    entries = []
    total_bytes = 0
    for e in hives:
        path = root / e["provider"] / e["org"] / e["repo"]
        if not path.exists():
            entries.append({"prefix": str(e["prefix"]), "missing": True, "disk_bytes": None})
            continue
        rec = records.get(f"{e['provider']}/{e['org']}/{e['repo']}")
        disk_bytes = rec.disk_bytes if rec is not None else 0
        total_bytes += disk_bytes
        entries.append({"prefix": str(e["prefix"]), "missing": False, "disk_bytes": disk_bytes})
    return {"hives": entries, "total_bytes": total_bytes}


def _read_mount_table(path: Path = Path("/proc/self/mountinfo")) -> list[dict[str, str]]:
    """Read Linux mount identities when available; other platforms use device IDs."""
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return []

    def unescape(value: str) -> str:
        return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), value)

    mounts = []
    for line in lines:
        before, separator, after = line.partition(" - ")
        if not separator:
            continue
        fields = before.split()
        filesystem = after.split()
        if len(fields) < 5 or len(filesystem) < 2:
            continue
        mounts.append(
            {
                "mount_point": unescape(fields[4]),
                "device_id": fields[2],
                "filesystem_type": filesystem[0],
                "device": unescape(filesystem[1]),
            }
        )
    return mounts


def _filesystem_identity(path: Path) -> dict[str, str | None]:
    """Identify the mounted filesystem containing *path* without external utilities."""
    resolved = path.resolve()
    mounts = _read_mount_table()
    matching = []
    for mount in mounts:
        mount_point = Path(mount["mount_point"])
        try:
            resolved.relative_to(mount_point)
        except ValueError:
            continue
        matching.append(mount)
    if matching:
        mount = max(matching, key=lambda row: len(Path(row["mount_point"]).parts))
        return {
            "mount_point": mount["mount_point"],
            "filesystem_type": mount["filesystem_type"],
            "device": mount["device"],
            "device_id": mount["device_id"],
        }

    try:
        device_id = str(os.stat(resolved).st_dev)
    except OSError:
        device_id = None
    mount_point = resolved
    while mount_point != mount_point.parent:
        parent = mount_point.parent
        try:
            if os.stat(parent).st_dev != os.stat(mount_point).st_dev:
                break
        except OSError:
            break
        mount_point = parent
    return {
        "mount_point": str(mount_point),
        "filesystem_type": None,
        "device": None,
        "device_id": device_id,
    }


def _filesystem_capacity(root: Path) -> dict[str, int | str | None]:
    """Return free bytes and filesystem identity for a configured path.

    Persistent worktree roots may not exist until the first claim. In that case use the
    nearest existing parent for the measurement while retaining both paths in the result.
    """
    root = Path(root)
    measured_path = root
    usage = None
    while True:
        try:
            usage = shutil.disk_usage(measured_path)
            break
        except OSError:
            if measured_path == measured_path.parent:
                break
            measured_path = measured_path.parent

    identity = _filesystem_identity(measured_path)
    return {
        "root": str(root),
        "measured_path": str(measured_path),
        **identity,
        "free_bytes": usage.free if usage is not None else None,
    }


def _data_worktree_disk_usage(cfg) -> dict:
    """Managed-worktree footprint plus the capacity of its and the root filesystem.

    The linked worktree directories are measured separately from the primary clone and its
    shared ``.git`` object store counted by :func:`_data_disk_usage`. Filesystem readings carry
    their measured path and mount identity so ephemeral roots (often tmpfs) are not described
    as host-root disk capacity. The result is data only: alert policy and rendering belong to
    their respective consumers.
    """
    entries = {
        str(entry["prefix"]): {
            "prefix": str(entry["prefix"]),
            "worktree_bytes": 0,
            "worktree_count": 0,
        }
        for entry in cfg.get("managed_repos", []) or []
    }
    by_filesystem: dict[str, dict] = {}
    identity_by_parent: dict[Path, dict] = {}
    for prefix, path, _branch in worktree.managed(cfg):
        entry = entries.setdefault(
            prefix, {"prefix": prefix, "worktree_bytes": 0, "worktree_count": 0}
        )
        size = safety._measure_disk_usage(path)
        entry["worktree_bytes"] += size
        entry["worktree_count"] += 1
        parent = Path(path).parent
        identity = identity_by_parent.get(parent)
        if identity is None:
            identity = identity_by_parent[parent] = _filesystem_identity(parent)
        slot = by_filesystem.setdefault(
            str(identity["mount_point"]),
            {
                "mount_point": identity["mount_point"],
                "filesystem_type": identity["filesystem_type"],
                "device": identity["device"],
                "worktree_count": 0,
                "worktree_bytes": 0,
            },
        )
        slot["worktree_count"] += 1
        slot["worktree_bytes"] += size

    worktree_filesystem = _filesystem_capacity(config.worktrees_root(cfg))
    host_root_filesystem = _filesystem_capacity(Path("/"))

    hives = list(entries.values())
    return {
        "hives": hives,
        "total_worktree_bytes": sum(entry["worktree_bytes"] for entry in hives),
        # Compatibility alias: historically this was the configured worktree root's free
        # space, despite callers and alerts sometimes describing it as host disk capacity.
        "disk_free_bytes": worktree_filesystem["free_bytes"],
        "worktree_filesystem": worktree_filesystem,
        "host_root_filesystem": host_root_filesystem,
        # bh-qbu9t: live count + size per mounted filesystem, against the host-wide cap.
        "total_worktree_count": sum(entry["worktree_count"] for entry in hives),
        "filesystems": sorted(by_filesystem.values(), key=lambda row: row["mount_point"]),
        "max_live": config.worktrees_max_live(cfg),
    }


def _data_ram_backed(cfg, meminfo_path: Path | None = None) -> dict:
    """RAM-backed (tmpfs/ramfs) storage under the roots bh puts memory-hungry state in, plus
    swap (bh-01asp). Detection is :func:`config.statfs_type`; reporting is :mod:`doctor_ram`."""
    import tempfile

    return doctor_ram.collect(
        [
            # verify-* clean checkouts (validation) live under the worktrees root: one row.
            ("worktrees", Path(config.worktrees_root(cfg))),
            ("tmpdir", Path(tempfile.gettempdir())),
            ("bh_home", Path(config.home())),
            ("bh_cache", Path(config.cache_dir())),
            ("bh_hub", Path(config.hub_dir())),
            # without an HQ, configured or on disk, there is no HQ state to report (bh-73dtoo)
            *(
                [("bh_hq", Path(config.hq_dir()))]
                if Path(config.hq_dir()).exists() or config.hq_configured(cfg)
                else []
            ),
        ],
        statfs_type=config.statfs_type,
        threshold_bytes=config.worktrees_ram_warn_bytes(cfg),
        allow_tmpfs=config.worktrees_allow_tmpfs(cfg),
        meminfo_path=meminfo_path,
    )


def _render_worktree_disk_usage(d: dict) -> None:
    cap = d.get("max_live") or 0
    limit = f" (cap {cap})" if cap else " (no cap)"
    typer.echo(f"\n# Worktrees (by filesystem): {d['total_worktree_count']} live{limit}")
    for fs in d["filesystems"]:
        kind = fs["filesystem_type"] or "?"
        typer.echo(
            f"  {fs['mount_point']:<24}  {kind:<8}  {fs['worktree_count']:>4} worktree(s)  "
            f"{safety.format_bytes(fs['worktree_bytes'])}"
        )
    if not d["filesystems"]:
        typer.echo("  (no managed worktrees)")
    if cap and d["total_worktree_count"] >= cap:
        typer.echo(
            f"  ⚠ at the live-worktree cap — run `{config.BINARY_ALIAS} worktree prune` "
            "or finish/abandon stale beads"
        )


def _render_disk_usage(d: dict) -> None:
    typer.echo("\n# Disk Usage (by hive)")
    for e in d["hives"]:
        if e["missing"]:
            typer.echo(f"  {e['prefix']:<12}  (missing)")
            continue
        typer.echo(f"  {e['prefix']:<12}  {safety.format_bytes(e['disk_bytes'])}")
    if d["hives"]:
        typer.echo(f"  {'total':<12}  {safety.format_bytes(d['total_bytes'])}")


# ---- warnings section -------------------------------------------------------


def _local_commits_while_not_primary(cfg, entry, path: Path) -> tuple[int, str]:
    """``(count, holder)`` of local ``refs/dolt/data`` commits made after the CURRENT lease
    holder's adoption, for a hive `entry` this host does not currently hold the lease for —
    the doctor-side counterpart of ``prepush.check_fence``'s pre-push refusal (bh-ytbb.12),
    sharing the SAME local-only primacy read (``guard.primary_state``) so the two can never
    disagree about who is primary.

    Direct ``bd`` — invoked outside ``bh`` entirely — bypasses the multi-host guard
    completely; bh cannot intercept it. ``bh bd`` no longer shares that bypass
    (bh-edvs' :func:`guard.bd_write_refusal` gates it at the passthrough seam with the same
    lease check ``guard_primary`` uses for ``bh work``'s own write verbs, carved out only for
    the intake tier's bare, unparented ``bd create``, bh-lkbas), so this warning's remaining
    reason to exist is RAW ``bd``: surface local writes an operator built on a host that was
    already not primary, before they discover it only at push time (bounded exposure, but an
    hour of wasted work either way — see the bead description).

    Bounded on purpose: only commits dated after the current holder's ``adopted_at`` count —
    i.e. commits made strictly after primacy demonstrably passed elsewhere, not "everything
    ever committed locally that outran the last push" (which a healthy single-host workflow
    racks up constantly between pushes and would false-positive on every hive). Checked in
    both places ``refs/dolt/data`` can live (``prepush.py``'s module docstring): the hive's
    own checkout (a non-embedded Dolt storage shape) and any existing bd-embedded
    git-transport bare repo (``transport_locator.transport_repos`` — absent until a first push,
    which is fine: see that module's docstring for why the gap is harmless). Both are purely
    local reads — no ``ls-remote``, no fetch, no HQ round trip."""
    state = guard.primary_state(cfg=cfg, entry=entry)
    if state is None:
        return 0, ""  # multi-host not in force for this hive — nothing to check
    _prefix, this_host, lease = state
    if lease.held_by(this_host):
        return 0, ""  # this host IS primary — its local writes are the authoritative ones
    total = 0
    for repo in (path, *transport_locator.transport_repos(path)):
        res = hive.run(
            ["git", "rev-list", "--count", f"--since={lease.adopted_at}", host_fence.DATA_REF],
            cwd=str(repo),
            check=False,
            capture=True,
        )
        if getattr(res, "returncode", 1) != 0:
            continue  # no local refs/dolt/data here (the common embedded-engine checkout case)
        try:
            total += int((getattr(res, "stdout", "") or "0").strip() or 0)
        except ValueError:
            pass
    return total, (lease.host_id or "nobody")


def _adopt_incomplete_warning(
    cfg, entry, path: Path, fence_status: dict | None = None
) -> str | None:
    """ "Adopt incomplete" (``placement_ahead``) on a cut-over hive, with its recovery command
    (bh-4c7p4, ADR §2): placement names a higher epoch than the hive's ``bh_writer``.

    Dormant unless an in-data fence adapter is registered for the hive
    (:func:`host_adopt.fence_data_for`, M1) AND the remote head carries ``bh_writer`` — a
    legacy hive never reports it. Placement is this host's cached lease (the same local read
    the guard uses), so a host sees the half-state its own interrupted adopt left behind even
    with HQ unreachable. Never fatal: a read failure is simply no finding.

    ``fence_status`` is the hive's :func:`_writer_fence_status` when the caller already has it:
    that probe fetched and read ``bh_writer`` at the remote head, so its writer is used instead
    of a second fetch (bh-uk7zw2)."""
    from . import host_adopt, writer_adopt

    prefix = str(entry.get("prefix", ""))
    try:
        if fence_status is not None:
            frame = fence_status.get("writer") if fence_status.get("cut_over") else None
            writer = (
                writer_adopt.WriterRow(str(frame), int(fence_status["epoch"])) if frame else None
            )
        else:
            data = host_adopt.fence_data_for(prefix, path)
            if data is None:
                return None
            writer = data.remote_writer()
        state = guard.primary_state(cfg=cfg, entry=entry)
    except Exception:  # noqa: BLE001 — doctor reports findings; it never crashes on a probe
        return None
    if writer is None or state is None:
        return None
    _prefix, this_host, lease = state
    placement = writer_adopt.PlacementView(frame=lease.host_id, epoch=lease.epoch)
    report = writer_adopt.adopt_report(prefix, placement, writer)
    return report.describe(host_id=this_host) if report is not None else None


#: ``(prefix, hive dir) -> (monotonic stamp, status)``: the writer-fence section and its warnings
#: read one status per doctor run, not two (each costs a fetch plus a handful of reads).
_FENCE_STATUS_TTL = 30.0
_fence_status_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}


def _writer_fence_status(cfg, entry, path: Path) -> dict | None:
    """The writer-fence status of a hive whose LOCAL data is cut over (bh-oarxp, ADR §2
    "Detection"): ``{hive, epoch, cutover {commit, ref sha}, fence_audit (stale_marks,
    epoch_regressed, placement_ahead, late writes), trigger_count}`` — the same payload
    ``bh hive fence status`` prints. ``None`` for every legacy hive (the data switch,
    :func:`host_adopt.fence_data_for`, answers no adapter), so a fleet with no cut-over hive
    pays nothing beyond the probe the adopt-incomplete check already makes. Placement is this
    host's cached lease (the guard's local read). The reads go through
    :func:`beadhive.fence_data.read_only` (bh-6kjvwd). Never raises: an unreadable part is a
    finding."""
    from . import fence_cutover, fence_data, fence_orphan, host_adopt, writer_adopt

    prefix = str(entry.get("prefix", ""))
    key = (prefix, str(path))
    now = time.monotonic()
    hit = _fence_status_cache.get(key)
    if hit is not None and now - hit[0] < _FENCE_STATUS_TTL:
        return hit[1]
    result: dict | None = None
    try:
        node = host_adopt.fence_data_for(prefix, path)
    except Exception:  # noqa: BLE001 — the resolver never raises; belt and braces for doctor
        node = None
    if isinstance(node, fence_data.FenceNode):
        node = fence_data.read_only(node)
        placement = None
        note: list[str] = []
        try:
            state = guard.primary_state(cfg=cfg, entry=entry)
            if state is not None:
                lease = state[2]
                placement = writer_adopt.PlacementView(frame=lease.host_id, epoch=lease.epoch)
        except Exception as exc:  # noqa: BLE001
            note.append(f"cached placement unreadable: {exc}")
        result = fence_cutover.status(node, prefix=prefix, placement=placement).as_dict()
        if result.get("cut_over"):
            # Unmerged orphans a superseded frame diverted to (bh-4z3oz): the status just
            # fetched, so this is a read of the remote-tracking branches only.
            try:
                result["orphans"] = [
                    o.as_dict() for o in fence_orphan.list_orphans(node, fetch=False)
                ]
            except Exception as exc:  # noqa: BLE001 — an unreadable part is a finding
                note.append(f"orphan branches unreadable: {exc}")
        result["findings"] = note + list(result["findings"])
    _fence_status_cache[key] = (now, result)
    return result


def _writer_fence_warnings(status: dict | None) -> list[str]:
    """Doctor warnings for one :func:`_writer_fence_status`. ``placement_ahead`` is left to
    :func:`_adopt_incomplete_warning`, which carries its recovery command."""
    if not status:
        return []
    hive = status["hive"]
    return [
        f"hive '{hive}': writer fence — {finding}"
        for finding in status.get("findings") or []
        if not str(finding).startswith("placement_ahead")
    ] + [
        f"hive '{hive}': unmerged orphan {o['branch']} (frame {o['frame']}, epoch {o['epoch']})"
        f" — on the writer: bh hive fence orphan-merge {hive} --branch {o['branch']}"
        for o in status.get("orphans") or []
    ]


#: Worker cap for the writer-fence section's per-hive reads (bh-6kjvwd): each hive costs one
#: fetch plus about fifteen ``bd sql`` reads, independent of every other hive's. Below
#: ``fleet.MAX_WORKERS`` on purpose: 8 and 16 measured the same wall time on a 28-hive factory
#: (the reads contend for the shared server and the CPU), and 8 spawns half the processes.
_FENCE_WORKERS = 8


@_fleet_safe
def _fence_statuses(cfg, probe) -> list[dict | None]:
    """``probe(cfg, entry, path)`` for every managed hive checked out on this host, fanned out
    under :data:`_FENCE_WORKERS` (bh-6kjvwd); results keep ``managed_repos`` order."""
    root = Path(workspace_root())
    hives = [
        (e, path)
        for e in cfg.get("managed_repos", []) or []
        if (path := root / e["provider"] / e["org"] / e["repo"]).exists()
    ]
    return fleet.fanout(lambda hive: probe(cfg, *hive), hives, workers=_FENCE_WORKERS)


@_fleet_safe
def _data_writer_fence(cfg, fence_probe=None) -> list[dict]:
    """Writer-fence section: one :func:`_writer_fence_status` per hive cut over on this host.

    SHAPE B (``fleet.fanout``): a hive's status is a fetch of its own remote plus reads of its
    own store, nothing the shared server holds for the fleet, so the hives run side by side
    under :data:`_FENCE_WORKERS`; the rows keep ``managed_repos`` order. ``fence_probe`` is the
    doctor run's shared probe, so the warnings section reuses its results (bh-uk7zw2)."""
    probe = fence_probe or _writer_fence_status
    return [status for status in _fence_statuses(cfg, probe) if status is not None]


def _render_writer_fence(items: list[dict]) -> None:
    if not items:
        return
    from . import fence_cutover

    typer.echo("\n# Writer fence (cut-over hives)")
    for item in items:
        for line in fence_cutover.render_status(item):
            typer.echo(f"  {line}")


_forward_cache: dict[tuple[str, str], tuple[float, dict | None]] = {}


def _forward_status(cfg, entry, path: Path) -> dict | None:
    """The forward write path for one hive on this frame (bh-g7dlo, ADR §3 condition 16).

    Forwarder side (``host.forward.enabled``): the checkout's marker — forwarding to whom, or
    refused and why. Primary side (``host.forward.serve.enabled``): for a cut-over hive in
    server mode, :func:`beadhive.hive_forward.primary_report` — the watched globals, the
    read-only ``DOLT_ROOT_PATH`` and forwarder grant conformance. ``None`` when neither applies
    (forwarding is opt-in per frame), so a frame that never opted in pays nothing. Never
    raises: an unreadable part is a finding."""
    from . import fence_data, hive_forward, host_adopt

    raw = ((cfg or {}).get("host") or {}).get("forward") or {}
    serve_on = bool((raw.get("serve") or {}).get("enabled"))
    if not raw.get("enabled") and not serve_on:
        return None
    prefix = str(entry.get("prefix", ""))
    key = (prefix, str(path))
    now = time.monotonic()
    hit = _forward_cache.get(key)
    if hit is not None and now - hit[0] < _FENCE_STATUS_TTL:
        return hit[1]
    result: dict | None = None
    marker = hive_forward.read_marker(path) if raw.get("enabled") else None
    if marker is not None:
        result = {"hive": prefix, "side": "forwarder", **marker.as_dict()}
        result["findings"] = (
            [] if marker.state == "forwarding" else [f"forwarding refused: {marker.reason}"]
        )
    elif serve_on:
        try:
            node = host_adopt.fence_data_for(prefix, path)
        except Exception:  # noqa: BLE001 — the resolver never raises; belt and braces
            node = None
        if isinstance(node, fence_data.FenceNode) and isinstance(
            node.engine, fence_data.BdServerEngine
        ):
            try:
                settings = hive_forward.serve_settings(cfg)
                rows = node.query("SELECT database() AS d")
                database = str(next(iter(rows[0].values()))) if rows else ""
                report = hive_forward.primary_report(
                    node.engine, database=database, settings=settings
                )
            except Exception as exc:  # noqa: BLE001 — doctor degrades, it never crashes
                report = {"findings": [f"forward primary checks unreadable: {exc}"]}
            result = {"hive": prefix, "side": "primary", **report}
    _forward_cache[key] = (now, result)
    return result


def _forward_warnings(status: dict | None) -> list[str]:
    if not status:
        return []
    return [
        f"hive '{status['hive']}': forward path — {finding}"
        for finding in status.get("findings") or []
    ]


@_fleet_safe
def _data_forward(cfg) -> list[dict]:
    """Forward-path section: one :func:`_forward_status` per hive it applies to."""
    root = Path(workspace_root())
    out = []
    for e in cfg.get("managed_repos", []) or []:
        path = root / e["provider"] / e["org"] / e["repo"]
        if not path.exists():
            continue
        status = _forward_status(cfg, e, path)
        if status is not None:
            out.append(status)
    return out


def _render_forward(items: list[dict]) -> None:
    if not items:
        return
    from . import hive_forward_cli

    typer.echo("\n# Forward write path")
    for item in items:
        if item.get("side") == "forwarder":
            state = item.get("state")
            if state == "forwarding":
                ep = item.get("endpoint") or {}
                typer.echo(
                    f"  ✓ {item['hive']}: forwarding to {item.get('frame')}@{item.get('epoch')} "
                    f"({ep.get('host')}:{ep.get('port')} as {ep.get('user')})"
                )
            else:
                typer.echo(f"  ✗ {item['hive']}: forwarding REFUSED — {item.get('reason')}")
        elif "globals" in item:
            for line in hive_forward_cli.render_primary(item["hive"], item):
                typer.echo(f"  {line}")
        else:
            for finding in item.get("findings") or []:
                typer.echo(f"  ✗ {item['hive']}: {finding}")


def _split_brain_lineage_warning(entry, path: Path) -> str | None:
    """Split-brain, named as such (bh-s9cdk): local and origin's embedded-Dolt histories share
    NO COMMON ANCESTOR — two unrelated DAGs, not the row-level conflict or behind-the-remote
    non-fast-forward `bd`'s own messages describe at sync time (see `dolt_health`'s module
    section). Surfaced here, in `bh doctor`, so it is visible BEFORE the day something attempts
    to converge them — `bd stats`/`bd list` agree on both sides regardless, so nothing else in
    a routine health check would ever notice.

    Embedded mode only (`store_locator.has_embedded_store`): the git-transport shape
    (`refs/dolt/data`) already gets its own ahead/behind/diverged classification from
    `safety._scan_dolt_ref`, which a real `git merge-base` can equally answer "no common
    ancestor" for — out of scope here, which is specifically the embedded-Dolt gap the triage
    for this bead named (dolt_health.py / hive_ready.py / doctor.py all had none).

    Local-only, no fetch (`dolt_health.probe_embedded_lineage`'s own contract) — a host that
    has never pushed/pulled against the diverged remote reports `LINEAGE_UNKNOWN` here, same as
    every other doctor check that cannot verify something without a network round trip it isn't
    willing to pay for. Returns `None` for every non-split-brain outcome."""
    if not store_locator.has_embedded_store(path):
        return None
    db_dir = store_locator.embedded_database_dir(path)
    probed = dolt_health.probe_embedded_lineage(db_dir)
    if probed.status != dolt_health.LINEAGE_SPLIT_BRAIN:
        return None
    prefix = str(entry.get("prefix", "")) or f"{entry.get('org')}/{entry.get('repo')}"
    return (
        f"hive '{prefix}': SPLIT-BRAIN — {probed.detail}. Local and origin's Dolt histories "
        "share no common ancestor: this is NOT a row-level merge conflict and NOT a "
        "behind-the-remote non-fast-forward — a merge or pull here cannot succeed. "
        f"{dolt_health.SPLIT_BRAIN_RECOVERY}"
    )


# ---- home layout drift (bh-cmqp.3) -------------------------------------------
# docs/design/beadhive-home-layout-contract.md is the source of truth for what belongs at the
# top level of `config.home()` and how each entry is classified (durable / regenerable /
# machine-local / artifact). This is the code half of that contract: the fixed entries below,
# plus the independently relocatable stores resolved from their own accessors, are the ONLY
# things `config.home()` should hold — anything else is drift the doc hasn't accounted for.
# Update the doc and this set together when the layout changes.
_KNOWN_HOME_ENTRIES = frozenset(
    {
        "config.yaml",
        "config.yaml.bak",
        "host.yaml",
        "labels.md",
        "docker-compose.yml",
        "docker-compose.otel.yml",
        ".env",
        ".env.example",
        "setup-state.json",
        "backups",
        "retros",
        # The Rust `bh` shim's per-version Python payload environments (bh-dtlxfa): regenerable,
        # rebuilt by the shim on its next run if removed.
        "payload",
        # The Rust `bh` shim's opt-in per-invocation fallback counter (bh-fveysw):
        # `native/counter.on` (marker) and `native/invocations.log[.1]`. Regenerable KPI data.
        "native",
        # migrate-storage's own bookkeeping — small, machine-local, written at the top level.
        # Classified here (and in the contract doc) by bh-5009a: relocating
        # `storage-migrate-backups/` under `backups/` left these two as the only unexplained
        # entries doctor was flagging on a real host, which is a doc gap, not drift.
        "storage-migrate-locks",
        "storage-migrate-state.json",
        # Pre-bh-5009a backup roots. Still READ (`backup.legacy_roots`) and relocated on demand
        # by `bh backup migrate-layout`, so a host that hasn't run it yet isn't drift either.
        "hq-backups",
        "storage-migrate-backups",
        # The release-pointer host runtime (docs/HOST-RUNTIME.md, "Layout"; bh-yc4ooz): the
        # release store, its pointers, record, lock and settings, the launcher, the `<bin>`
        # entry-point links, and adopt's own record and unit backups (bh-2x5kma).
        "releases",
        "current",
        "previous",
        "switch.json",
        "switch.lock",
        "runtime.json",
        # Named here only to classify it: the launcher's start mode is its one writer.
        "start-history.json",
        "launcher",
        "bin",
        "adopt",
    }
)


def _configurable_home_entries(cfg) -> set[str]:
    """Basenames of the independently relocatable stores (hq, hub, cache, hitch, and —
    worktrees) that currently resolve under `config.home()`. Each
    honours its own override (`$BH_HQ`, `hitch.root`, `worktrees.path`, …), so its expected
    name is read from the accessor rather than assumed; one relocated elsewhere just drops out
    of this set instead of tripping a false positive."""
    home = config.home()
    candidates = [
        config.hq_dir(),
        config.hub_dir(),
        config.cache_dir(),
        config.hitch_config_dir_root(cfg),
    ]
    # Always classify the root (bh-uwlsw): on macOS the ephemeral default is the disk root under
    # home. A root under the OS temp dir simply drops out below (not a home entry).
    candidates.append(config.worktrees_root(cfg))
    names = set()
    for p in candidates:
        try:
            names.add(p.relative_to(home).parts[0])
        except ValueError:
            pass  # relocated outside home() by an override — not a home entry at all
    return names


def _legacy_worktrees_root(cfg) -> Path | None:
    """The pre-`worktrees.path` default root (`config.home() / "worktrees"` —
    `worktrees_root`'s own fallback) when it still exists on disk but the CURRENTLY active
    persistent root is a different directory: orphaned content left behind when a host
    set/changed `worktrees.path` without migrating what was already there. See
    docs/design/beadhive-home-layout-contract.md's Migration section for cleanup steps."""
    legacy = config.home() / "worktrees"
    active = config.worktrees_root(cfg)
    return legacy if legacy != active and legacy.is_dir() else None


def _data_layout(cfg) -> dict:
    """Layout-drift findings against docs/design/beadhive-home-layout-contract.md: top-level
    `config.home()` entries the doc doesn't account for, and the specific wt/-vs-worktrees/
    drift a `worktrees.path` change can leave orphaned on disk."""
    home = config.home()
    legacy = _legacy_worktrees_root(cfg)
    unclassified: list[str] = []
    if home.is_dir():
        known = _KNOWN_HOME_ENTRIES | _configurable_home_entries(cfg)
        unclassified = sorted(
            p.name
            for p in home.iterdir()
            # the legacy worktrees root gets its own, more actionable warning below —
            # don't also report it as a generic unclassified entry
            if p.name not in known and p != legacy
        )
    roots = {config.worktrees_root(cfg)}
    if legacy:
        roots.add(legacy)
    stray_worktree_dirs = sorted(
        str(path)
        for root in roots
        if root.is_dir()
        for path in root.glob("*/*/*/*")
        if path.is_dir() and not (path / ".git").exists()
    )
    return {
        "unclassified": unclassified,
        "legacy_worktrees_root": str(legacy) if legacy else None,
        "stray_worktree_dirs": stray_worktree_dirs,
    }


def _epoch_fence_posture_warning(cfg, entry, path: Path) -> str | None:
    """Expose the strongest posture current bd can actually enforce.

    Once a hive has a host lease, the original hook-based atomic claim is false on every
    current bd transport: bd forces ``core.hooksPath=/dev/null``. Managed pushes still fail
    closed at their sequenced CAS boundary, but doctor must keep the residual window and raw
    bypass visible rather than letting a healthy lease imply atomic authority.
    """
    from . import guard

    if guard.primary_state(cfg=cfg, entry=entry) is None:
        return None
    prefix = str(entry.get("prefix") or "?")
    return (
        f"hive '{prefix}': atomic epoch-fence posture is UNENFORCEABLE with current bd — "
        "bd disables Git hooks in its Dolt transport. Beadhive-managed pushes reserve "
        "refs/bh/epoch by remote CAS before data and verify it afterward, but the CAS→push "
        "window is not atomic and a takeover there may let data land before detection. "
        "Direct raw `bd dolt push` bypasses bh entirely; publish only through "
        f"`{config.BINARY_ALIAS} hive sync remotes --push` and reconcile immediately if postflight "
        "reports DATA MAY HAVE LANDED."
    )


def _disabled_attest_key_warnings(cfg, hives) -> list[str]:
    """Report resolved disabled attest lanes, including expired fail-closed metadata."""
    targets = list(hives) or [None]
    warnings = []
    for entry in targets:
        label = f"hive '{entry.get('prefix', '?')}'" if entry is not None else "global work policy"
        for key in config.attest_config(cfg, entry).keys:
            if key.enabled:
                continue
            expiry = key.disabled_until.isoformat() if key.disabled_until else ""
            if key.is_disabled():
                until = f" until {expiry}" if expiry else " with no expiry"
                warnings.append(
                    f"{label}: attest key '{key.name}' is DISABLED{until} — {key.disabled_reason}"
                )
            else:
                warnings.append(
                    f"{label}: attest key '{key.name}' has an expired disable ({expiry}) — "
                    "it runs fail-closed now; set enabled: true or remove stale metadata"
                )
    return warnings


def _removed_backend_doctor_warnings(cfg, hives) -> list[str]:
    """Removed-backend notices per hive (global policy when no hive)."""
    targets = list(hives) or [None]
    warnings: list[str] = []
    for entry in targets:
        label = f"hive '{entry.get('prefix', '?')}'" if entry is not None else "global work policy"
        warnings += [
            f"{label}: {message}"
            for message in removed_backend_warnings(config.attest_config(cfg, entry), cfg)
        ]
    return warnings


@_fleet_safe
def _data_warnings(
    cfg,
    root: Path,
    hives,
    git_repos,
    nonrepo,
    unknown_top,
    untracked,
    *,
    fence: bool = True,
    fence_probe=None,
):
    """Warnings section: config drift, prefix collisions, untracked/unrecognized folders,
    and per-hive checkout/beads/grant issues. Excluded orgs are out of scope — skipped.

    ``fence=False`` leaves out the findings of the per-hive writer-fence probe (writer fence,
    unmerged orphans, adopt incomplete): a fetch plus a history read per cut-over hive, which
    is the writer_fence section's cost, not this one's (bh-uk7zw2). ``fence_probe`` is the
    doctor run's shared probe (default :func:`_writer_fence_status`), so one report fetches
    each hive once."""
    fence_probe = fence_probe or _writer_fence_status
    # Factory HQ is a control-plane store, not a hive checkout.  Callers historically
    # passed raw managed_repos here, so make that boundary explicit before applying
    # hive diagnostics.
    hives = [e for e in _tripletful(hives) if str(e.get("kind", "")) != registry.HQ_KIND]
    manifest = _this_host_manifest()
    declared_remote_only = list(manifest.remote_only_hives) if manifest is not None else []
    known_prefixes = {str(e["prefix"]) for e in hives}
    remote_only = set(declared_remote_only) & known_prefixes

    cfg_orgs = cfg.get("orgs", {}) or {}
    gw_orgs = gitworkspace.orgs(cfg)
    excluded_orgs = set((cfg.get("exclude", {}) or {}).get("orgs", []) or [])

    def _not_excluded(key):
        return not registry.is_excluded(cfg, *key.split("/"))

    warns = []
    warns += [
        f"config: {v['key']} = {v['value']!r} is not one of "
        f"{'/'.join(str(c) for c in v['choices'])} (using default {v['default']!r})"
        for v in config.literal_violations(cfg)
    ]
    warns += _disabled_attest_key_warnings(cfg, hives)
    warns += _removed_backend_doctor_warnings(cfg, hives)
    # BH_HQ_AUTHORITY_ENFORCE=false: UNSUPPORTED dev-only per-host switch (bh-6pqul).
    from . import hq_authority_enforce

    warns += hq_authority_enforce.doctor_warnings()
    layout = _data_layout(cfg)
    warns += [
        f"unrecognized ~/.beadhive entry not in the layout contract "
        f"(docs/design/beadhive-home-layout-contract.md): {name}"
        for name in layout["unclassified"]
    ]
    if layout["legacy_worktrees_root"]:
        warns.append(
            f"legacy worktrees root {layout['legacy_worktrees_root']} still exists but "
            f"worktrees.path now points elsewhere ({config.worktrees_root(cfg)}) — see "
            "docs/design/beadhive-home-layout-contract.md (Migration: wt/ vs worktrees/ "
            "drift) for cleanup steps"
        )
    warns += [
        f"stray worktree-shaped directory is not registered with Git: {path}"
        for path in layout["stray_worktree_dirs"]
    ]
    for o in sorted(gw_orgs - set(cfg_orgs) - excluded_orgs):
        warns.append(
            f"org '{o}' from git-workspace not in config.yaml "
            f"(using auto code '{registry.sanitize(o)[:2]}', policy personal)"
        )
    warns += [f"required-org prefix: {v}" for v in registry.required_violations(cfg)]
    warns += [
        f"host manifest remote_only_hives has unknown hive prefix: {prefix}"
        for prefix in sorted(set(declared_remote_only) - known_prefixes)
    ]
    warns += [
        f"host manifest remote_only_hives repeats hive prefix: {prefix}"
        for prefix in sorted({p for p in declared_remote_only if declared_remote_only.count(p) > 1})
    ]
    by_prefix = {}
    for e in hives:
        by_prefix.setdefault(str(e["prefix"]), []).append(f"{e['org']}/{e['repo']}")
    warns += [
        f"prefix collision '{pref}': {', '.join(rs)}"
        for pref, rs in by_prefix.items()
        if len(rs) > 1
    ]
    warns += [
        f"git repo not tracked by git-workspace: {k}" for k in sorted(untracked) if _not_excluded(k)
    ]
    warns += [f"folder with no git repo: {k}" for k in sorted(nonrepo) if _not_excluded(k)]
    warns += [
        f"unrecognized top-level folder (not a known provider): {d}" for d in sorted(unknown_top)
    ]
    warns += [
        f"workspace-lock path nested deeper than <group>/<org>/<repo> "
        f"(orca discover_repos won't find it): {p}"
        for p in sorted(gitworkspace.deep_nested_paths(cfg))
    ]
    # The writer-fence probe is the per-hive cost here (a fetch plus a history read per cut-over
    # hive), so the hives this loop would probe are probed up front, side by side under
    # :data:`_FENCE_WORKERS` (bh-uk7zw2), in the same shape as the writer_fence section.
    fence_hives = [
        (e, path)
        for e in hives
        if fence
        and str(e["prefix"]) not in remote_only
        and (path := root / e["provider"] / e["org"] / e["repo"]).exists()
    ]
    fence_statuses = {
        (str(e["prefix"]), str(path)): status
        for (e, path), status in zip(
            fence_hives,
            fleet.fanout(lambda hive: fence_probe(cfg, *hive), fence_hives, workers=_FENCE_WORKERS),
            strict=True,
        )
    }
    for e in hives:
        path = root / e["provider"] / e["org"] / e["repo"]
        if str(e["prefix"]) in remote_only:
            continue
        if not config.validate_cmd_is_configured(cfg, e):
            cmd = config.validate_cmd(cfg, e)
            # bh-l44i: RESOLVE the default (follow `just <recipe>`'s own justfile deps) instead
            # of pattern-matching the string — only a fully-resolved, provably test-free graph
            # warns; unresolvable (no checkout yet, no justfile, non-`just` command) stays quiet.
            probe = validate_probe.probe_validate_cmd(cmd, path if path.exists() else None)
            if probe is True:
                warns.append(
                    f"hive '{e['prefix']}' validate_cmd defaults to {cmd!r}, which does not "
                    "look like it runs tests — set work.validate_cmd explicitly if that's "
                    "intentional (a compile-only default silently lets test regressions "
                    "merge clean)"
                )
        try:
            validate_runtime_name(config.work_runtime(cfg, e))
        except ValueError as exc:
            warns.append(f"hive '{e['prefix']}' work.runtime: {exc}")
        if not path.exists():
            warns.append(f"hive '{e['prefix']}' has no local checkout at {path}")
        elif not (path / ".beads").is_dir():
            warns.append(f"hive '{e['prefix']}' has no .beads/ (not initialized)")
        elif (
            config.worktrees_root_needs_grant(cfg)
            and hive.grant_is_current(cfg, path, e["provider"], e["org"], e["repo"]) is False
        ):
            warns.append(
                f"hive '{e['prefix']}' sandbox grant is stale (worktrees root moved) "
                f"— re-run: {config.BINARY_ALIAS} hive init --claude"
            )
        if path.exists() and registry.furnish_of(e) == "none":
            # Furnish drift: a declared zero-footprint hive whose scaffolding is nonetheless
            # tracked in git (e.g. furnished before the declaration flipped, or committed
            # by hand) — the declaration and the repo disagree.
            tracked = hive.run(
                ["git", "ls-files", "--", ".beads"],
                cwd=str(path),
                check=False,
                capture=True,
            )
            if (getattr(tracked, "stdout", "") or "").strip():
                warns.append(
                    f"hive '{e['prefix']}' declared zero-footprint (furnish: none) but "
                    f".beads/ is tracked in git — declare it with "
                    f"`{config.BINARY_ALIAS} hive onboard --furnish`, or untrack .beads/"
                )
        if path.exists():
            warns += _legacy_validation_warnings(e, path)
            if (path / ".beads").is_dir():
                fence_posture = _epoch_fence_posture_warning(cfg, e, path)
                if fence_posture:
                    warns.append(fence_posture)
            n_commits, holder = _local_commits_while_not_primary(cfg, e, path)
            if n_commits:
                warns.append(
                    f"hive '{e['prefix']}': {n_commits} local commits made while not primary "
                    f"(current primary: {holder}) — direct `bd` bypasses the multi-host guard "
                    "and raw `bd dolt push` bypasses epoch-fence enforcement too; treat this "
                    "local state as unconfirmed and DO NOT publish it until you re-adopt this "
                    f"host or coordinate with {holder} through the managed sync path"
                )
            leak = config_leak_guard.leak_finding(e, path)
            if leak:
                warns.append(f"hive '{e['prefix']}': {leak}")
            split_brain = _split_brain_lineage_warning(e, path)
            if split_brain:
                warns.append(split_brain)
            if fence:
                status = fence_statuses.get((str(e["prefix"]), str(path)))
                adopt_incomplete = _adopt_incomplete_warning(cfg, e, path, status)
                if adopt_incomplete:
                    warns.append(adopt_incomplete)
                warns += _writer_fence_warnings(status)
            warns += _forward_warnings(_forward_status(cfg, e, path))
    # First: a missing required binary makes everything derived from it untrustworthy, so the
    # operator should read that before any finding it could have manufactured (bh-7m2h9).
    warns = _missing_required_dep_warnings() + warns
    warns += _hq_ahead_warnings(cfg)
    warns += _bd_dolt_fix_warnings()
    warns += _bd_schema_skew_warnings(cfg, hives, root)
    warns += _devshell_only_warnings()
    warns += _disarmed_signing_gate_warnings(cfg, hives)
    warns += _orphaned_dolt_server_warnings()
    warns += _channel_drift_warnings(cfg, hives)
    warns += _orphan_safety_ref_warnings(cfg)
    warns += _legacy_temp_root_warnings(cfg)
    warns += doctor_ram.warnings(_data_ram_backed(cfg))
    return warns


def _legacy_validation_warnings(entry: dict, path: Path) -> list[str]:
    """Report the read-only two-root inventory, including safe cleanup candidates."""
    prefix = str(entry.get("prefix", "")) or f"{entry.get('org')}/{entry.get('repo')}"
    findings = private_paths.inventory_private_state(path)
    by_kind: dict[str, list[str]] = {}
    for finding in findings:
        by_kind.setdefault(finding.kind, []).append(str(finding.path))
    warnings = []
    if legacy := by_kind.pop("legacy_path", []):
        warnings.append(
            f"hive '{prefix}' retains legacy Beadhive private state ({', '.join(legacy)}). "
            "Bh reads compatibility inputs only in the bounded 0.16.x and 0.17.x window; "
            "canonical "
            f"state is below .git/{private_paths.GIT_PRIVATE_DIRNAME}/ and "
            f"{private_paths.REPO_PRIVATE_DIRNAME}/. Verify the migration, then follow "
            "docs/UPGRADING.md before removing legacy copies; fallback is removed in 0.18.0."
        )
    labels = {
        "abandoned_validation_run": "abandoned validation runs",
        "abandoned_validation_artifact": "artifacts from abandoned validation runs",
        "orphaned_validation_artifact": "validation artifacts without manifests",
        "stale_claim": "claims without registered Git worktrees",
        "build_leftover": "build scratch owned by dead processes",
        "release_leftover": "release control records owned by dead processes",
        "release_artifact_leftover": "release logs without live control owners",
    }
    for kind, paths in sorted(by_kind.items()):
        if kind.startswith("protected_"):
            warnings.append(
                f"hive '{prefix}' has PROTECTED private state with unmeasurable ownership "
                f"({kind.removeprefix('protected_').replace('_', ' ')}): {', '.join(paths)}. "
                "This is not a deletion candidate; repair or establish ownership before any "
                "cleanup (docs/design/private-path-inventory.md)."
            )
        else:
            warnings.append(
                f"hive '{prefix}' has cleanup candidates — "
                f"{labels.get(kind, kind.replace('_', ' '))}: {', '.join(paths)}. "
                "This doctor inventory is read-only; re-check ownership and follow "
                "docs/design/private-path-inventory.md before cleanup."
            )
    return warnings


def _skip_tripletless(cfg) -> tuple[dict, list[str]]:
    """`cfg` with provider/org/repo-less `managed_repos` entries dropped, plus one doctor warning
    per dropped entry. A report spanning the whole fleet must not die on one malformed entry:
    the raw `e['provider']` indexing below would KeyError the entire run (bh-n2gj1)."""
    kept: list = []
    warns: list[str] = []
    for e in cfg.get("managed_repos", []) or []:
        try:
            registry.entry_triplet(e)
        except registry.FleetEntryError as exc:
            warns.append(f"skipped malformed fleet entry: {exc}")
            continue
        kept.append(e)
    return {**cfg, "managed_repos": kept}, warns


def warning_messages(cfg: dict | None = None) -> list[str]:
    """Return active doctor warnings without rendering the complete report.

    This is the source boundary for agent-facing alerts.  It reuses
    ``_data_warnings`` so the two surfaces cannot grow divergent warning rules.
    """
    cfg, skipped = _skip_tripletless(config.load() if cfg is None else cfg)
    root = Path(workspace_root())
    hives = cfg.get("managed_repos", []) or []
    git_repos, nonrepo, unknown_top = _scan(root, registry.effective_providers(cfg))
    tracked = _tracked(root)
    untracked = (git_repos - tracked) if tracked is not None else set()
    return skipped + _data_warnings(cfg, root, hives, git_repos, nonrepo, unknown_top, untracked)


_ADR = "docs/design/release-channel-branches-adr.md"


def _channel_off_tag_warning(prefix: str, name: str, d: dict) -> str:
    """The unambiguous half: a channel branch sitting where no release tag is (bh-7daa6.6).

    No threshold, no tuning, no judgement call. Both workflows only ever fast-forward the branch to
    a tag they have just verified is published, so a channel that is not ON a release tag was moved
    by something that is not the automation — a hand-push, or a promotion that pushed the wrong
    thing — and every guarantee the channel makes to an installer is void until someone reconciles
    it. The message says exactly that, names the sha so it can be diffed against `git tag`, and
    stops: the ADR's Decision 1 makes these branches forward-only, so bh has no correct automatic
    repair to offer and inventing one would be the second thing to keep correct.

    Deliberately NOT flagged as a false positive: the publish-gate window (ADR Consequence 2) leaves
    `latest` naming the PREVIOUS release, which is still a release tag. This never fires on it.
    """
    return (
        f"hive '{prefix}': release channel '{name}' points at {d['channels'][name]['sha'][:9]}, "
        f"which carries no release tag — a channel is only ever fast-forwarded to a published "
        f"release, so this was moved outside the automation and its guarantee to anyone installing "
        f"from '{name}' is void; reconcile it out of band (see {_ADR}, Decision 1 — the channels "
        f"are forward-only, so bh will not move it for you)"
    )


def _channel_stale_warning(prefix: str, d: dict, why: str) -> str:
    """The tunable half: `stable` has trailed `latest` long enough to stop looking like a soak."""
    ch = d["channels"]
    return (
        f"hive '{prefix}': release channel 'stable' is {d['behind_releases']} release(s) behind "
        f"'latest' ({ch['stable']['tag']} → {ch['latest']['tag']}) and {why} — promote it "
        f"(`promote-stable.yml`) or decide not to; an unpromoted 'stable' is the hardcoded-pin "
        f"problem relocated rather than solved ({_ADR}, Decision 2)"
    )


def _channel_drift_warnings(cfg, hives) -> list[str]:
    """Report a channel branch that has stopped tracking its release line (bh-7daa6.6).

    **Why `bh doctor` and not a scheduled CI job** — the bead asked for one, with a reason:

    1. **The ADR already decided it** (Decision 2: "`bh-7daa6.6` puts it in `bh doctor`"), and
       Consequence 5 leans on that. Re-litigating a binding record inside its own implementation
       bead is how a decision quietly becomes a suggestion.
    2. **A scheduled workflow is itself a thing that rots silently** — GitHub disables `schedule:`
       triggers in a public repo after 60 days without repository activity, and a scheduled run's
       failure notifications go to the last committer, who is not necessarily anyone who can
       promote. A rot detector whose own failure mode is "stopped running, told nobody" is a
       peculiar answer to rot.
    3. **doctor structurally cannot gate.** This module always exits 0 (see its docstring), so
       "reports, never gates" is a property of the placement rather than a promise in a comment. A
       CI job is one `required_status_check` away from blocking a release — and blocking on a
       lagging `stable` would block on the channel doing its job.
    4. **It is already the right audience.** Only someone with a beadhive checkout can promote
       `stable`; a downstream installer told `stable` is 20 days stale can do nothing with that.
       Iterating registered hives (rather than hardcoding beadhive) means the check follows the
       convention, not this repo — and `channels.scan` returns None for every repo not using it, so
       a workspace with no channel repo pays two `for-each-ref` calls and prints nothing.

    The acknowledged cost is that doctor is pull-based: nobody is *told*, they have to look. That is
    the trade the ADR took, and the off-tag half is durable under it — an off-tag channel stays
    off-tag until someone fixes it, so the finding waits rather than expiring.

    Lives in the warnings section rather than as its own `# Release channels` block on purpose:
    warnings is the aggregated, counted list a reader actually scans, and a state-only section
    would print for every user on every run to say nothing is wrong.
    """
    warns: list[str] = []
    for e in hives:
        path = registry.hive_dir(e)
        if not (path / ".git").exists():
            continue
        d = channels.scan(path)
        if d is None:
            continue
        prefix = str(e.get("prefix", "")) or f"{e.get('org')}/{e.get('repo')}"
        warns += [_channel_off_tag_warning(prefix, name, d) for name in d["off_tag"]]
        if d["off_tag"] or not d["behind_releases"]:
            # Off-tag already reported and there is no meaningful position in the release order to
            # measure lag from; a channel that is level is nothing to say.
            continue
        max_days = config.release_channel_stale_days(cfg, e)
        max_releases = config.release_channel_stale_releases(cfg, e)
        reasons = []
        if max_days and d["behind_days"] >= max_days:
            reasons.append(
                f"the oldest unpromoted release {d['oldest_unpromoted']} has been sitting for "
                f"{int(d['behind_days'])} days (release.channel_stale_days={max_days})"
            )
        if max_releases and d["behind_releases"] >= max_releases:
            reasons.append(f"release.channel_stale_releases={max_releases}")
        if reasons:
            warns.append(_channel_stale_warning(prefix, d, " and ".join(reasons)))
    return warns


def _disarmed_signing_gate_warnings(cfg, hives) -> list[str]:
    """Name hives whose signing gate is OFF on a host that could actually enforce it (bh-y3lp).

    Defect A of that bead: bh HAS a merge-time signature gate, `work.enforce_signing` defaults
    FALSE, and so the protection never ran — the only thing that noticed two unsigned commits
    was GitHub's branch rule, at push time, 31 commits and roughly a day later.

    The default is NOT flipped, and that stays deliberate: verification needs
    `gpg.ssh.allowedsignersfile` pointing at a real file with this host's key enrolled, and
    without one git reports even a perfectly-signed commit as N or U — never G — so a default
    of `true` would refuse EVERY merge on an unprepared fleet (see
    `config_schema.WorkConfig.enforce_signing`). The gap this closes is narrower: a host that
    HAS the full trust chain is one for which the gate costs nothing, and leaving it disarmed
    THERE is the state that produced the bug. So this fires only when
    `git_identity.signing_summary()` says this host's commits would verify as G — never as
    noise on a host that could not enforce it anyway."""
    from . import git_identity

    ok, _detail = git_identity.signing_summary()
    if not ok:
        return []  # this host can't verify its own signatures; arming the gate would only block
    disarmed = sorted(
        str(e.get("prefix") or "?")
        for e in hives
        if isinstance(e, dict) and not config.enforce_signing(cfg, e)
    )
    if not disarmed:
        return []
    return [
        f"{len(disarmed)} hive(s) have `work.enforce_signing` OFF on a host whose signatures "
        f"verify as G: {', '.join(disarmed)} — the merge-time signature gate exists and is "
        f"disarmed, so an unsigned commit is caught by the forge at push time (if at all) "
        f"instead of at merge. Arm it: "
        f"`{config.BINARY_ALIAS} config set work.enforce_signing true`"
    ]


def _orphaned_dolt_server_warnings() -> list[str]:
    """Name a running dolt sql-server whose data directory has been DELETED (bh-xonqg).

    Measured on beadhive-factory: a server started 2026-08-05 survived a deliberate host
    wipe-and-reinstall, its datadir was unlinked underneath it, and it kept LISTENING on
    127.0.0.1:3308 for ~30 hours. Every client that checks liveness by connecting saw a
    healthy server and then operated against files that no longer exist — surfacing as a hang,
    or as "no beads database found", neither of which points at the process.

    The check is deliberately NOT "does the port answer", because that is the thing that
    lied. Linux keeps a deleted cwd visible as ``/proc/<pid>/cwd -> <path> (deleted)``, which
    is a direct filesystem fact about the running process rather than an inference from its
    behaviour. Best-effort and Linux-only: a platform without ``/proc`` returns nothing rather
    than guessing, and this stays silent on a healthy host.

    Detection only — this does NOT reconcile config/filesystem/process or make provisioning
    idempotent across a wipe (both still open on bh-xonqg). Detection is the part that turns
    30 hours into a `bh doctor` line."""
    import re
    import shutil
    import subprocess

    proc = Path("/proc")
    if not proc.is_dir() or not shutil.which("pgrep"):
        return []  # not Linux, or no way to enumerate — say nothing rather than guess
    res = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["pgrep", "-f", "dolt sql-server"], capture_output=True, text=True, check=False
    )
    orphans: list[str] = []
    for pid in (res.stdout or "").split():
        if not re.fullmatch(r"\d+", pid):
            continue
        try:
            cwd = (proc / pid / "cwd").resolve(strict=False)
        except OSError:
            continue  # another user's process, or it exited between listing and reading
        # A deleted cwd resolves to a path that no longer exists — the zombie's signature.
        if not cwd.exists():
            orphans.append(f"pid {pid} (datadir {cwd} is gone)")
    if not orphans:
        return []
    return [
        f"{len(orphans)} dolt sql-server process(es) are running on a DELETED data directory: "
        f"{'; '.join(orphans)} — the port still accepts connections, so clients see a healthy "
        f"server and then operate against files that no longer exist (hangs, or 'no beads "
        f"database found'). This survives a host wipe. Stop the process, then re-provision "
        f"the store: `{config.BINARY_ALIAS} host provision`"
    ]


def _missing_required_dep_warnings() -> list[str]:
    """Name every ALWAYS-required dep that is not resolvable on PATH (bh-7m2h9).

    Doctor used to die here instead of reporting it: `bd` off PATH raised FileNotFoundError out
    of the first read that went through it, so the one tool whose job is diagnosing a broken seat
    was the one that failed with a traceback on a broken seat. `run.run` now hands a `check=False`
    caller exit 127 rather than raising, which stops the crash — but a silent 127 would only turn
    a loud failure into a quiet wrong answer, and that already cost a survey a FALSE finding (a
    hive reported as missing a checkout, which was really doctor dying before it could evaluate
    the check). So the absence is stated outright, ahead of anything derived from it.

    Local and cheap, matching this section's rule that nothing here does a remote round trip.
    """
    import shutil

    from . import deps

    missing = [d for d in deps.always_required() if not shutil.which(d.binary)]
    if not missing:
        return []
    profile_bin = Path.home() / ".nix-profile" / "bin"
    out = []
    for d in missing:
        where = (
            f" — it IS installed at {profile_bin / d.binary}, so this is a PATH problem, not a "
            f"missing install: add {profile_bin} to PATH"
            if (profile_bin / d.binary).exists()
            else " — install it (`bh setup check` lists the toolchain and how to get it)"
        )
        out.append(
            f"required dep '{d.binary}' is NOT on PATH{where}. Every check that reads through "
            f"it is unreliable until this is fixed — treat the rest of this report as partial"
        )
    return out


def _devshell_only_warnings() -> list[str]:
    """Surface deps reachable ONLY from inside this `nix develop` shell (bh-ytqc).

    Measured on beadhive-factory 2026-08-05, right after a SUCCESSFUL `just local-install`:
    `bh setup check` reported 4 of 4 inside `nix develop` and 0 OF 4 outside it. That state is
    invisible from where you are standing — the tools are plainly there — and surfaces much
    later as an unattended job (cron, systemd, `ssh host bh sync`) failing with tools "missing"
    that a human can see. `nix develop` stays a supported entry point for local-install, so bh
    has to NAME this rather than leave it to be rediscovered.

    Local and cheap, matching this section's rule that nothing here does a remote round trip:
    `shutil.which` against the current PATH plus one `.exists()` per dep. `~/.nix-profile/bin`
    is the directory that SURVIVES leaving the shell — it is already on a provisioned host's
    PATH — so a dep resolvable now and absent from there is exactly one that vanishes on exit.
    """
    import os
    import shutil

    from . import deps

    if not os.environ.get("IN_NIX_SHELL"):
        return []
    profile_bin = Path.home() / ".nix-profile" / "bin"
    stranded = [
        d.binary
        for d in deps.always_required()
        if shutil.which(d.binary) and not (profile_bin / d.binary).exists()
    ]
    if not stranded:
        return []
    return [
        f"{len(stranded)} dep(s) are visible only inside this `nix develop` shell and NOT in "
        f"{profile_bin}: {', '.join(stranded)} — cron, systemd units and `ssh <host> "
        f"{config.BINARY_ALIAS} sync` all get the bare PATH and will report them missing. "
        f"Install the toolchain into the user profile: `nix profile install .#default` "
        f"(what `just local-install` step 1 now runs)"
    ]


def _bd_schema_skew_warnings(cfg, hives, root: Path) -> list[str]:
    """Surface a hive whose recorded bd schema version is AHEAD of what THIS host's bd
    supports (`bh-wnly`) — the preflight bh-00cq's own 306MB-clone-then-fails-to-open incident
    argued for.

    `bh doctor` is this bead's chosen refresh trigger (see `hive_schema`'s module docstring for
    why, over `bh hive sync` / every write-shaped `bh work` verb): for every registered hive
    with a local checkout — this loop already exists just above, for other per-hive checks —
    probe its real schema version (`dolt_health.probe_raw_schema_version`, never the two decoy
    `schema_version` fields the module docstring warns about) and persist it
    (`hive_schema.refresh`). A probe failure this run still reads back whatever was PREVIOUSLY
    recorded (`hive_schema.try_load`) rather than going silent — `is_stale` marks that reading
    as unverified-since rather than a fresh green light (AC4).

    Local and cheap (module docstring's cost note): the embedded-mode probe is a direct `dolt
    sql` against an on-disk directory this host already has, no network involved — the same
    cost class as the `git ls-files` / grant checks this loop already pays per hive.

    Guarded on a real HQ existing FIRST, before anything else runs: `hive_schema` reads/writes
    live under `hq_dir`, so with no HQ there is nowhere to persist or compare against and this
    whole check is a no-op by construction — same "na" posture `hive_ready`'s sibling check
    takes. This also keeps every OTHER `bh doctor` test (furnish drift, validate_cmd, ...) that
    doesn't set up an HQ from paying a real `bd`/`dolt` subprocess cost it has nothing to do
    with.

    `is_stale(record)` is consulted UNCONDITIONALLY, not only when an advisory already fired —
    a review-caught AC4 regression: staleness matters most precisely when it's the ONLY signal
    (this run's re-probe failed, and the last CONFIRMED value showed no skew) — that is exactly
    "a newer bd on another host may have advanced the real store since, and we can't tell right
    now", which must never render as silence (a false all-clear), not just as a footnote on an
    already-detected skew.

    ENTRIES ARE FILTERED *BEFORE* THE LOCAL PROBE (bh-zzoek): with nothing to compare against —
    no registered hive has a local checkout — there is nothing this whole check can say, so it
    must not pay `local_bd_schema_version`'s cold cost (the ~5-7s throwaway `bd init`,
    `dolt_health._scratch_probe_local_version`) to learn an answer no comparison will use. This
    is the literal "does doctor need the value at all" question `bh-zzoek` asked: only when
    there's a hive to compare against does it. A live fleet with a real HQ almost always has at
    least one such hive (this repo's own fleet does, 20/20 as of that bead), so this is a
    correctness fix for the genuinely-empty case, not a measured win on today's numbers."""
    hq_dir = config.hq_dir()
    if not (hq_dir / ".beads").is_dir():
        return []

    hives = _tripletful(hives)
    _paths = [(e, root / e["provider"] / e["org"] / e["repo"]) for e in hives]
    entries = [(e, path) for e, path in _paths if (path / ".beads").is_dir()]
    if not entries:
        return []

    local = dolt_health.local_bd_schema_version()
    if local.version is None and local.reason_code in dolt_health.PROBE_FAILURE_REASONS:
        # bd is installed but the isolated scratch probe failed (bh-nzprm1): name it once
        # rather than going silent, then stop — there is still nothing to compare against.
        return [f"\u26a0 local bd schema version: {local.detail}"]
    if local.version is None:
        return []  # can't judge what THIS bd supports — nothing to compare (dolt_fix_advisory's
        # own precedent: stay silent rather than warn off an unconfirmed premise)

    # SHAPE A (bh-0gvs3): every server-mode hive's `schema_migrations` version in ONE
    # cross-database query — measured 14 hives in 0.267s against ~280ms per `bd sql` spawn.
    # `schema_migrations` is a stored table and the per-hive path already reads it with
    # `bd sql`, so this is the same query asked once instead of N times, with no bd-side
    # derivation to reimplement (see dolt_health.bulk_schema_versions' classification note).
    # PARTIAL BY CONSTRUCTION: embedded-mode hives are absent and fall back to shape B below.
    # RECORDED, never derived (bh-g5ujg's rule, and bh-td8t9 backfilled the fleet so this is
    # not a narrower set in practice): `server_database` FALLS BACK to `dolt_database` for a
    # keyless hive, and for a hive whose metadata is unreadable that fallback is the directory
    # name — a guess. A guessed name that names no database on the server fails the UNION, and
    # one bad hive would drop every hive back to the per-hive path. Asking only for what is
    # written down keeps a broken hive's blast radius to that hive.
    bulk = dolt_health.bulk_schema_versions(
        [
            (path, store_locator.recorded_server_database(path))
            for _e, path in entries
            if not store_locator.is_embedded_mode(path)
        ]
    )

    def _probe(item: tuple[dict, Path]) -> tuple[hive_schema.HiveSchemaRecord | None, str | None]:
        e, path = item
        dolt_mode = safety._bd_dolt_mode(str(path))
        # WRITE PATH: `refresh` -> `hive_schema.save` writes ONE file per hive
        # (hives/<provider>/<org>/<repo>.yaml) — no two workers ever target the same path, so
        # there is no file-level race to serialize. The shared, mutable state that IS on this
        # path: `hive_schema`'s module-level `ruamel.yaml.YAML()` (lock-guarded, mirroring
        # config.py's bh-3qo60 fix) AND `host.py`'s own `ruamel.yaml.YAML()` singleton, reached
        # via `refresh` -> `host.host_id()` -> `load()` — a THIRD instance of the same
        # bh-3qo60 pattern, now lock-guarded the same way (`host.py`'s `_yaml_lock`). Both are
        # safe to call from a pool as-is.
        _refreshed, fail_detail = hive_schema.refresh_with_detail(
            path,
            e["provider"],
            e["org"],
            e["repo"],
            hq_dir=hq_dir,
            dolt_mode=dolt_mode,
            probed=bulk.get(path),
        )
        # ALWAYS read back, even on a failed refresh: refresh writes nothing when the probe
        # fails, but a PRIOR record may already be on disk from an earlier successful run —
        # that prior record is still the last known-true observation and must be reported
        # (possibly stale), not discarded just because THIS run's probe didn't confirm it.
        record = hive_schema.try_load(hq_dir, e["provider"], e["org"], e["repo"])
        if record is not None:
            return record, None
        if fail_detail is None and _refreshed is not None:
            # The probe itself succeeded and refresh wrote a record, but the read-back came up
            # empty anyway (e.g. a lost write) — say so instead of rendering "(no detail)" next
            # to a message that claims the hive was never probed.
            fail_detail = (
                "probe succeeded and wrote a record, but reading it back immediately failed"
            )
        return record, fail_detail

    # `_bd_dolt_mode` (`bd dolt status`) and `refresh`'s probe (`bd sql schema_migrations`) are
    # independent, per-hive subprocess calls (bh-ti7ws: 15 hives, 1.84s + 2.41s sequential).
    # Neither goes through `bd.run`/`bd.json` (bh's in-process wrapper) — both call
    # `run.run`/`subprocess.run` directly — so this loop never reads `bd._STRICT_READS`
    # (a ContextVar, invisible to pool workers) and can't silently defeat `bd.strict_reads()`.
    # SHAPE B (`fleet.fanout`): `bd dolt status` is bd's own report on a store, not a row the
    # server serves, so the bulk shape does not apply.
    results = fleet.fanout(_probe, entries)

    warns: list[str] = []
    for (e, _path), (record, fail_detail) in zip(entries, results, strict=True):
        if record is None:
            # NEVER successfully probed for this hive — `hive_schema.refresh` writes nothing on
            # a failed probe, so with no prior record either there is nothing to compare
            # against AND nothing under hq/hives for this hive. Silence here is exactly the
            # bh-j50yv failure mode: a fully-onboarded hive that reads as "doesn't exist" to
            # anything (e.g. QM) that enumerates the fleet from hq/hives. Say so.
            warns.append(
                f"\u26a0 hive '{e['prefix']}': schema version could not be probed "
                f"({fail_detail or 'no detail'}) and no prior observation is recorded \u2014 "
                "this hive is NOT represented under hq/hives yet"
            )
            continue

        advisory = dolt_health.schema_skew_advisory(str(e["prefix"]), local, record.schema_version)
        stale = hive_schema.is_stale(record)
        if not advisory and not stale:
            continue  # confirmed recently, no skew — a genuine, timestamped all-clear

        age_days = hive_schema.age_seconds(record) / 86400.0
        if advisory:
            if local.reason_code == dolt_health.REASON_FALLBACK:
                advisory += " [this bd's version is a known-version-table fallback, not measured]"
            if stale:
                advisory += (
                    f" [recorded {age_days:.1f}d ago and this run's re-probe failed — "
                    "unverified since; the real gap may be larger]"
                )
            warns.append(advisory)
            continue

        # No CONFIRMED skew, but the record is stale (this run's re-probe failed, and the last
        # verified read is old) — the central AC4 case: say so, don't stay silent.
        warns.append(
            f"⚠ hive '{e['prefix']}': recorded schema version v{record.schema_version} was "
            f"last confirmed {age_days:.1f}d ago and this run's re-probe failed — unverified "
            f"since against this bd's v{local.version}; the real gap may be larger than known"
        )
    return warns


def _bd_dolt_fix_warnings() -> list[str]:
    """Surface a `bd` whose EMBEDDED dolt predates the beads#4770 fix (bh-gnqc).

    Also reported by `bh setup check`, and deliberately repeated here: setup check is a
    once-then-cached gate, so an operator who passed it before upgrading bd never sees that
    warning again. The bug shows up as bead sync HANGING, and `doctor` is what someone runs
    when something is stuck — so it has to be visible from here too.

    Local and cheap: reuses the same probe/parse `setup` already performs (a single
    `bd --version`), no network and no store access, matching this section's rule that nothing
    here does a remote round trip."""
    from . import deps
    from . import setup as setup_mod

    # The bd ROW, not a hand-written copy of it (bh-hsus.3): a doctor that re-declares how to
    # probe bd is one more place for that fact to drift from the table everything else reads.
    probe = setup_mod.probe_one(*setup_mod.probe_row(deps.by_name("bd")))
    advisory = setup_mod.dolt_fix_advisory(probe.get("version"))
    if not advisory:
        return []
    # Collapse to one line: this section is a flat list, and the multi-line form belongs to
    # `setup check`, where there is room to lay the escapes out.
    return [
        f"bd {probe['version']} embeds dolt < {setup_mod.DOLT_FIX_VERSION} — `bd dolt pull` can "
        f"hang indefinitely on a large store (beads#4770); run "
        f"`{config.BINARY_ALIAS} setup check` for the fix options"
    ]


def _hq_ahead_warnings(cfg) -> list[str]:
    """Surface HQ's git half being ahead of its wired remote (bh-z9hl's acceptance: `bh doctor`
    or `bh hive ready` must show a drifted HQ, not just `bh hq status`). Read-only, no network:
    `safety.scan(hq_dir)` (default `fetch=False`) reads cached remote-tracking refs only —
    matching every other check in this section (see `_local_commits_while_not_primary`'s own
    "no ls-remote, no fetch, no HQ round trip" rule). The Dolt half needs a real network fetch
    to verify (`bd federation status`) and is deliberately left to `bh hq status`/`bh hq push`
    instead of paying that cost on every `bh doctor` run."""
    if registry.hive_of_kind(cfg, registry.HQ_KIND) is None:
        return []
    hq_dir = config.hq_dir()
    if not (hq_dir / ".git").exists():
        return []
    branch = next((b for b in safety.scan(hq_dir).branches if b.name == "main"), None)
    if branch is None or not branch.has_upstream or not branch.ahead:
        return []
    return [
        f"HQ ({hq_dir}): main is {branch.ahead} commit(s) ahead of origin/main (as of the last "
        f"fetch) — run `{config.BINARY_ALIAS} hq push`"
    ]


def _render_warnings(warns: list[str]) -> None:
    typer.echo(f"\n# Warnings ({len(warns)})")
    for w in warns:
        typer.echo(f"  ⚠ {w}")
    if not warns:
        typer.echo("  ✓ none")


# ---- collect + payload + render ---------------------------------------------


def _timed(timings: dict, key: str, fn, *args, **kwargs):
    """Call ``fn`` and record its wall-clock cost into ``timings[key]`` (ms, monotonic clock).

    The only instrumentation `_collect` gets: no spans, no context, just a stopwatch around
    each section builder so `bh-13spb.1` can attribute doctor's total without guessing.
    """
    t0 = time.monotonic()
    result = fn(*args, **kwargs)
    timings[key] = round((time.monotonic() - t0) * 1000, 3)
    return result


def _duplicate_bh_warnings() -> list[str]:
    """One warning when several `bh` are on PATH: which wins and how to remove the other
    (bh-ej1845). Empty for the common single-`bh` host."""
    try:
        report = path_duplicates.detect_on_path()
    except Exception:  # a warning source must never take doctor down
        return []
    # A shadowed copy behind a native matching `bh` is a setup-check note, not a doctor
    # warning: doctor's list is for things to act on.
    if not report.duplicate or not report.warn:
        return []
    parts = [f"duplicate bh on PATH: {report.message}", *(f"fix: {f}" for f in report.fixes)]
    return [" | ".join(parts)]


def _stale_process_warnings() -> list[str]:
    """One warning per live bh process or installed unit running an older release than this
    CLI (bh-3n5p1h): ``bh --version`` names the CLI only. Unknown versions say nothing."""
    from . import process_versions

    return process_versions.stale_warnings()


def _wedged_push_lock_warnings(cfg) -> list[str]:
    """One warning per store whose push lock is held past the push timeout by a process with no
    bd/dolt child (bh-hm1jnw): every later push of that store queues behind it. Names the
    holder's pid; reports only, never kills or breaks the lock."""
    try:
        from . import state_push

        wedged = state_push.wedged_locks()
    except Exception:  # a warning source must never take doctor down
        return []
    if not wedged:
        return []
    names: dict[str, str] = {}
    for e in registry.hives(cfg):
        try:
            names[state_push.store_key(registry.hive_dir(e))] = (
                f"{e['provider']}/{e['org']}/{e['repo']}"
            )
        except Exception:
            continue
    return [f"{names[w.store]}: {w.line()}" if w.store in names else w.line() for w in wedged]


def _adopted_unit_warnings() -> list[str]:
    """One warning when this host adopted the release pointer but its daemon unit no longer
    runs the launcher (an older bh's ``bh host daemon install`` overwrote it; bh-2x5kma), or
    no longer restarts unconditionally. ``bh host runtime adopt`` repairs it."""
    try:
        from . import host_runtime_adopt, host_runtime_reader

        return host_runtime_adopt.unit_warnings(host_runtime_reader.default_home())
    except Exception:  # a warning source must never take doctor down
        return []


#: Sections ``bh doctor`` skips unless asked (``--full`` / ``--section``): those whose cost
#: dominates the report on a given host. Empty since bh-6kjvwd fanned ``writer_fence`` out over
#: read-only reads and bh-uk7zw2 shared its probe with ``warnings``. Overridable via
#: ``doctor.skip_sections``.
DEFAULT_SKIP_SECTIONS: tuple[str, ...] = ()

#: Every payload section ``--section`` can select, in render order (``timings`` and the
#: version envelope are not sections).
SECTION_NAMES: tuple[str, ...] = (
    "config",
    "providers",
    "orgs",
    "hives",
    "inventory",
    "disk_usage",
    "worktree_disk_usage",
    "ram_backed",
    "fleet_health",
    "worktrees",
    "molecules",
    "prefix_mismatches",
    "hq_remotes",
    "node_id",
    "beads_role",
    "beads_routing",
    "unpublished",
    "state_unpublished",
    "remote_behind",
    "stores",
    "store_engine",
    "dispatch",
    "host_daemon",
    "group_auth",
    "authority_expiry",
    "trust_profile",
    "write_policy",
    "hq_route",
    "mcp",
    "harness_plugin",
    "seats",
    "intake_holds",
    "intake_reports",
    "install",
    "observability",
    "build_verify",
    "tracker_adapters",
    "link_coverage",
    "writer_fence",
    "forward",
    "validation_routing",
    "validation_broker",
    "run_store_index",
    "warnings",
)


class UnknownSectionError(ValueError):
    """``--section`` named something that is not a doctor section."""


def configured_skip_sections(cfg) -> list[str]:
    """The ``doctor.skip_sections`` list (default :data:`DEFAULT_SKIP_SECTIONS`); unknown names
    are dropped so a stale entry can never hide a real section by accident."""
    section = (cfg or {}).get("doctor") or {}
    raw = section.get("skip_sections") if isinstance(section, dict) else None
    names = list(DEFAULT_SKIP_SECTIONS) if raw is None else [str(n) for n in raw]
    return [n for n in names if n in SECTION_NAMES]


def _skip_reason(name: str, why: str) -> str:
    return f"skipped ({why}; use --full or --section {name})"


def _collect(
    cfg,
    *,
    full_seats: bool = False,
    sections: list[str] | None = None,
    full: bool = False,
) -> dict:
    """Gather the diagnostics dict, section by section, from the shared inputs.

    Which sections run: ``sections`` (``--section``) runs exactly those, ``full`` (``--full``)
    runs every one, otherwise everything except ``doctor.skip_sections`` runs. Every section that
    does NOT run is named in the payload's ``skipped_sections`` map (name -> reason) so a skip is
    never mistaken for a clean result. The shared scan / metadata rollup inputs are computed
    lazily, only when a running section needs them. Pure data: makes no ``typer.echo`` calls,
    returns a JSON-able dict keyed by section, plus a ``timings`` key (section name ->
    milliseconds, plus ``total``) from a monotonic clock.
    """
    cfg, skipped = _skip_tripletless(cfg)
    if sections:
        unknown = [n for n in sections if n not in SECTION_NAMES]
        if unknown:
            raise UnknownSectionError(
                f"unknown doctor section(s): {', '.join(unknown)} "
                f"(valid: {', '.join(SECTION_NAMES)})"
            )
        run = [n for n in SECTION_NAMES if n in sections]
        skip_map = {
            n: _skip_reason(n, "not selected by --section") for n in SECTION_NAMES if n not in run
        }
    else:
        configured = [] if full else configured_skip_sections(cfg)
        run = [n for n in SECTION_NAMES if n not in configured]
        skip_map = {n: _skip_reason(n, "slow; skipped by doctor.skip_sections") for n in configured}
        if "writer_fence" in skip_map and "warnings" in run:
            skip_map["writer_fence"] = _skip_reason(
                "writer_fence",
                "slow; skipped by doctor.skip_sections, its findings left out of warnings too",
            )
    # The writer-fence probe (a fetch plus a history read per cut-over hive) runs at most once
    # per hive per report, shared by writer_fence and warnings (bh-uk7zw2). Warnings leaves its
    # findings out only when the skip list, not --section, dropped writer_fence.
    fence_in_warnings = bool(sections) or "writer_fence" not in skip_map
    fence_memo: dict[tuple[str, str], dict | None] = {}

    def fence_probe(c, entry, path):
        key = (str(entry.get("prefix", "")), str(path))
        if key not in fence_memo:
            fence_memo[key] = _writer_fence_status(c, entry, path)
        return fence_memo[key]

    root = Path(workspace_root())
    hives = cfg.get("managed_repos", []) or []
    timings: dict[str, float] = {}
    t_start = time.monotonic()
    memo: dict[str, object] = {}

    def scan_inputs():
        if "scan" not in memo:
            memo["scan"] = _timed(timings, "scan", _scan, root, registry.effective_providers(cfg))
        return memo["scan"]

    def tracked_set():
        if "tracked" not in memo:
            memo["tracked"] = _timed(timings, "tracked", _tracked, root)
        return memo["tracked"]

    def git_repos_set():
        return scan_inputs()[0]

    def untracked_set():
        tracked = tracked_set()
        return (git_repos_set() - tracked) if tracked is not None else set()

    def records():
        if "records" not in memo:
            hive_keys_on_disk = {
                f"{e['provider']}/{e['org']}/{e['repo']}"
                for e in hives
                if (root / e["provider"] / e["org"] / e["repo"]).exists()
            }
            memo["records"] = _timed(
                timings,
                "metadata_rollup",
                metadata.read_fleet,
                cfg,
                sorted(git_repos_set() | hive_keys_on_disk),
                ttl=metadata.ttl(cfg),
            )
        return memo["records"]

    def inventory():
        hive_keys = {f"{e['provider']}/{e['org']}/{e['repo']}" for e in hives}
        git_repos, nonrepo, unknown_top = scan_inputs()
        tracked = tracked_set()
        universe = tracked if tracked is not None else git_repos
        excluded = {k for k in git_repos if registry.is_excluded(cfg, *k.split("/"))}
        candidates = {
            k
            for k in universe
            if k not in hive_keys and not registry.is_excluded(cfg, *k.split("/"))
        }
        untracked = untracked_set()
        return {
            "hives_registered": len(hive_keys),
            "git_repos_on_disk": len(git_repos),
            "onboarding_candidates": len(candidates),
            "excluded": len(excluded),
            "untracked_git_repos": (len(untracked) if tracked is not None else None),
            "non_repo_folders": len(nonrepo),
            "unrecognized_top_dirs": len(unknown_top),
        }

    def warnings_section():
        git_repos, nonrepo, unknown_top = scan_inputs()
        base = _timed(
            timings,
            "warnings",
            _data_warnings,
            cfg,
            root,
            hives,
            git_repos,
            nonrepo,
            unknown_top,
            untracked_set(),
            fence=fence_in_warnings,
            fence_probe=fence_probe,
        )
        return (
            skipped
            + base
            + _timed(timings, "duplicate_bh", _duplicate_bh_warnings)
            + _timed(timings, "stale_processes", _stale_process_warnings)
            + _timed(timings, "adopted_unit", _adopted_unit_warnings)
            + _timed(timings, "wedged_push_locks", _wedged_push_lock_warnings, cfg)
        )

    # name -> zero-arg builder; each timed under its own name (shared inputs time themselves).
    builders = {
        "config": lambda: _data_config(cfg, root),
        "providers": lambda: _data_providers(cfg),
        "orgs": lambda: _data_orgs(cfg),
        "hives": lambda: _data_hives(cfg),
        "disk_usage": lambda: _data_disk_usage(hives, root, records()),
        "worktree_disk_usage": lambda: _data_worktree_disk_usage(cfg),
        "ram_backed": lambda: _data_ram_backed(cfg),
        "fleet_health": lambda: _data_fleet_health(records(), git_repos_set()),
        "worktrees": lambda: _data_worktrees(cfg),
        "molecules": lambda: _data_molecules(cfg),
        "prefix_mismatches": lambda: _data_prefix_mismatches(cfg),
        "hq_remotes": lambda: _data_hq_remotes(cfg),
        "node_id": lambda: _data_node_id(cfg),
        "beads_role": lambda: _data_beads_role(cfg),
        "beads_routing": lambda: _data_beads_routing(cfg),
        "unpublished": lambda: _data_unpublished(cfg),
        "state_unpublished": lambda: _data_state_unpublished(cfg),
        "remote_behind": lambda: _data_remote_behind(cfg),
        "stores": lambda: _data_stores(cfg),
        "store_engine": lambda: _data_store_engine(cfg),
        "dispatch": lambda: _data_dispatch(cfg),
        "host_daemon": lambda: _data_host_daemon(cfg),
        "group_auth": lambda: _data_group_auth(cfg),
        "authority_expiry": lambda: _data_authority_expiry(),
        "trust_profile": lambda: _data_trust_profile(cfg),
        "write_policy": lambda: _data_write_policy(cfg),
        "hq_route": lambda: _data_hq_route(),
        "mcp": lambda: _data_mcp(cfg),
        "harness_plugin": lambda: _data_harness_plugin(cfg),
        "seats": lambda: _data_seats(cfg, full=full_seats),
        "intake_holds": lambda: _data_intake_holds(cfg),
        "intake_reports": lambda: _data_intake_reports(cfg),
        "install": lambda: _data_install(cfg),
        "observability": lambda: _data_observability(cfg),
        "build_verify": lambda: _data_build_verify(cfg),
        "tracker_adapters": lambda: _data_tracker_adapters(cfg),
        "link_coverage": lambda: _data_link_coverage(cfg),
        "writer_fence": lambda: _data_writer_fence(cfg, fence_probe),
        "forward": lambda: _data_forward(cfg),
        "validation_routing": lambda: _data_validation_routing(cfg),
        "validation_broker": lambda: _data_validation_broker(),
        "run_store_index": lambda: _data_run_store_index(cfg),
    }
    data: dict = {}
    for name in run:
        if name == "inventory":
            data[name] = inventory()
        elif name == "warnings":
            data[name] = warnings_section()
        else:
            data[name] = _timed(timings, name, builders[name])
    for name in ("hq_route", "trust_profile"):
        if data.get(name, {}) is None:
            del data[name]  # no HQ configured: no section, in text or JSON (bh-73dtoo)
    if not sections:
        # list-typed placeholders keep the always-present keys iterable for payload consumers
        # (MCP, alerts); `skipped_sections` below is what says they were NOT checked.
        if "writer_fence" in skip_map:
            data["writer_fence"] = []
        if "warnings" in skip_map:
            data["warnings"] = list(skipped)
            # The per-hive bd schema records `bh hive ready` reads are refreshed by plain
            # `bh doctor`, not by the (skippable) warnings section: keep that refresh on the
            # always-on path. The advisories it returns are dropped here, the records persist.
            _timed(timings, "schema_refresh", _bd_schema_skew_warnings, cfg, hives, root)
    data["skipped_sections"] = skip_map
    timings["total"] = round((time.monotonic() - t_start) * 1000, 3)
    data["timings"] = timings
    return data


def _data_tracker_adapters(cfg) -> list[dict]:
    """One informational row per store, across every hive, that binds a tracker adapter (T2 of
    the tracker.adapter ADR). Empty, with the composition never built, when nothing binds one.
    Offline: no network, no package import, no credential read."""
    from .bootstrap.tracker_readiness import has_binding, tracker_store_rows

    hives = registry.hives(cfg)
    if not has_binding(hives):
        return []
    return [
        row.as_dict()
        for row in tracker_store_rows(
            hives, plugins=cfg.get("plugins"), plugin_kernel=cfg.get("plugin_kernel")
        )
    ]


def _render_tracker_adapters(rows: list[dict]) -> None:
    if not rows:
        return
    typer.echo("\n# Tracker adapters")
    for row in rows:
        glyph = {"info": "✓", "warning": "!", "error": "✗"}.get(row["severity"], "•")
        typer.echo(f"  {glyph} {row['hive']} [{row['scope']}] {row['detail']}")


def _data_link_coverage(cfg) -> list[dict]:
    """One advisory row per registered hive with its CACHED link-coverage ratios
    (``docs/BACKFILL.md`` "Coverage"). Empty, with no cache read, unless
    ``backfill.coverage.enabled``. A cheap read of one small file per hive: it never runs a bd
    export or ``git log``, so it can say ``never computed`` or ``stale`` (unusable cache, or
    measured with other settings) but cannot tell that the inputs moved; that is
    ``bh backfill coverage``."""
    from . import backfill_coverage  # lazy: only an enabled section pays for the import

    rows: list[dict] = []
    for entry in registry.hives(cfg):
        advisory = backfill_coverage.advisory_for(cfg, entry, Path.cwd(), config.home())
        if advisory is None:
            return []
        rows.append({"hive": registry.hive_key(entry), **advisory.to_json()})
    return rows


def _render_link_coverage(rows: list[dict]) -> None:
    if not rows:
        return
    typer.echo("\n# Link coverage (cached)")
    glyph = {"ok": "✓", "warn": "!", "never": "•", "stale": "!"}
    for row in rows:
        if row["ratios"]:
            parts = [
                f"{r['label']} "
                + ("n/a" if r["ratio"] is None else f"{r['ratio'] * 100:.1f}%")
                + f" ({r['linked']}/{r['total']})"
                + (" !" if r["below"] else "")
                for r in row["ratios"]
            ]
            detail = f"{', '.join(parts)} [cached {row['computed_at']}]"
        else:
            detail = row["detail"]
        if row["hint"]:
            detail += f"; {row['hint']}"
        typer.echo(f"  {glyph.get(row['state'], '•')} {row['hive']} {detail}")


def _data_build_verify(cfg) -> list[dict]:
    root = Path.cwd()
    entry = registry.current_hive(cfg)
    attest = attest_config(cfg, entry)
    diagnostics = collect_build_verify_diagnostics(
        str(root), attest, plugin_kernel=cfg.get("plugin_kernel")
    )
    if not diagnostics:  # explicit, never a silent return
        return [
            {
                "code": "skipped",
                "severity": DiagnosticSeverity.INFO.value,
                "plugin_id": "build-verify",
                "detail": BUILD_VERIFY_NONE_BOUND,
            }
        ]
    return [
        {
            "code": diagnostic.code.value,
            "severity": diagnostic.severity.value,
            "plugin_id": diagnostic.plugin_id,
            "detail": diagnostic.detail,
        }
        for diagnostic in diagnostics
    ]


def _render_build_verify(diagnostics: list[dict]) -> None:
    if not diagnostics:
        return
    typer.echo("\n# Build Verification")
    for diagnostic in diagnostics:
        glyph = "✗" if diagnostic["severity"] == DiagnosticSeverity.ERROR.value else "✓"
        typer.echo(
            f"  {glyph} {diagnostic['plugin_id']} {diagnostic['code']}: {diagnostic['detail']}"
        )


def _release_bumps(hive: Path, branch: str = "HEAD") -> dict[str, str]:
    """``{R: B}`` for every ``bump:`` commit B on ``branch`` of ``hive`` and its first parent R
    (the release-exact bar's real bumps).  Empty when git cannot say."""
    import subprocess

    try:
        out = subprocess.run(  # noqa: S603 - fixed argv, no shell
            [
                "git",
                "-C",
                str(hive),
                "log",
                "--format=%H %P",
                "-E",
                "--grep=^bump: version",
                branch,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    found: dict[str, str] = {}
    for line in out.stdout.splitlines() if out.returncode == 0 else ():
        parts = line.split()
        if len(parts) >= 2:
            found[parts[1]] = parts[0]
    return found


def _local_runs(hive: Path):
    """The shadow report's reader of ``hive``'s executed local runs."""
    from . import validation_records
    from .bootstrap.validation_routing_report import LocalRuns

    return LocalRuns(
        runs=lambda tree, cmd_hash: validation_records.matching_runs(
            hive, tree=tree, command_hash=cmd_hash
        ),
        is_green=validation_records.is_qualifying_green,
        infrastructure=validation_records.INFRASTRUCTURE_REASONS,
        release_bumps=lambda: _release_bumps(hive),
    )


def _data_shadow_reports(cfg) -> list[dict]:
    """One shadow agreement report per registered hive that has trust reports."""
    from . import validation_records
    from .bootstrap.validation_routing_report import shadow_for_root

    found = []
    for entry in registry.hives(cfg):
        try:
            hive = registry.hive_dir(entry)
            if not hive.is_dir():
                continue
            report = shadow_for_root(validation_records._validation_root(hive), _local_runs(hive))
        except Exception:  # noqa: BLE001 - a diagnostic never takes doctor down
            continue
        if report is not None:
            found.append({"hive": registry.hive_key(entry), **report.to_json()})
    return found


def _data_capacity_skips(cfg) -> list[dict]:
    """Each registered hive's last ``at capacity N/M`` skip per routing entry, from its route
    ledger (read-only; a hive with none is left out)."""
    from . import validation_records
    from .bootstrap.validation_routing_report import capacity_skips_for_root

    found = []
    for entry in registry.hives(cfg):
        try:
            hive = registry.hive_dir(entry)
            if not hive.is_dir():
                continue
            skips = capacity_skips_for_root(validation_records._validation_root(hive))
        except Exception:  # noqa: BLE001 - a diagnostic never takes doctor down
            continue
        if skips:
            found.append({"hive": registry.hive_key(entry), "skips": skips})
    return found


def _validate_trigger_problems(cfg, host_layer) -> list[str]:
    """Each registered hive whose phase-1 workflow's push trigger does not match the effective
    validate-ref base it relies on (bh-am7yv4), with the one-line fix.  Read-only: the workflow
    file in the hive's checkout; a hive without one (its runs live in another repository) is
    skipped, never guessed."""
    from .modules.config.application import validation_routing as routing_config

    raw = dict(cfg) if isinstance(cfg, dict) else {}
    global_work = raw.get("work") if isinstance(raw.get("work"), dict) else {}
    host_work = host_layer.get("work") if isinstance(host_layer.get("work"), dict) else {}
    found: list[str] = []
    for entry in registry.hives(raw):
        try:
            hive_work = entry.get("work") if isinstance(entry.get("work"), dict) else {}
            checks = routing_config.trigger_checks(global_work, hive_work, host_work=host_work)
            if not checks:
                continue
            hive = registry.hive_dir(entry)
            for workflow, base in checks:
                path = hive / workflow
                if not path.is_file():
                    continue
                for problem in routing_config.validate_trigger_problems(
                    path.read_text(encoding="utf-8"), base, workflow=workflow
                ):
                    found.append(f"`{registry.hive_key(entry)}`: {problem}")
        except Exception:  # noqa: BLE001 - a diagnostic never takes doctor down
            continue
    return found


def _data_validation_routing(cfg) -> dict:
    """The routing table, every inert note, the shadow agreement report (routing ADR item 7) and
    each hive's last capacity skips.

    Read-only and offline (see :mod:`beadhive.bootstrap.validation_routing_report`); silent when
    nothing is configured."""
    from . import config_validate as cv
    from .bootstrap.validation_routing_report import routing_report
    from .config_consumer_ports import work_settings

    try:
        host_layer = config.load_host() or {}
    except Exception:  # noqa: BLE001 - no readable host layer: no host off switch
        host_layer = {}
    raw = dict(cfg) if isinstance(cfg, dict) else {}
    data = routing_report(
        raw,
        host_layer,
        problems=[
            *(p["message"] for p in cv.validation_routing_problems(raw, host=host_layer)),
            *(p["message"] for p in cv.validation_routing_shard_problems(raw, host=host_layer)),
            *_validate_trigger_problems(raw, host_layer),
        ],
        notes=cv.validation_routing_notes(raw, host=host_layer),
        home=work_settings.home(),
    )
    return {
        **data,
        "shadow": _data_shadow_reports(cfg),
        "capacity_skips": _data_capacity_skips(cfg),
    }


def _render_validation_routing(data: dict) -> None:
    from .bootstrap.validation_routing_report import render

    render(typer.echo, data)


def _data_validation_broker() -> dict:
    """Every live local validation broker engine's queued keys (need, wait, short dimensions)
    and running grants (job, bead, pid) on this host, from the queues each engine publishes
    (bh-1473w0). Read-only: a directory read, no probe of the engines themselves."""
    from . import validation_broker_engine

    try:
        return validation_broker_engine.queue_report()
    except Exception as exc:  # noqa: BLE001 - a diagnostic never takes doctor down
        return {"error": str(exc), "engines": [], "queued": 0, "running": 0, "hints": {}}


def _render_validation_broker(data: dict) -> None:
    from . import validation_broker_engine

    if data.get("error"):
        typer.echo(f"\n# Validation broker (local engine queues)\n  unreadable: {data['error']}")
        return
    validation_broker_engine.render_queue_report(data)


#: Manifests re-read per hive by the ``run_store_index`` section (bounded, so doctor stays cheap).
RUN_INDEX_SAMPLE = 64
#: Discrepancies named per hive before the rest are only counted.
RUN_INDEX_SHOWN = 5


def _data_run_store_index(cfg, *, limit: int = RUN_INDEX_SAMPLE, pick=None) -> list[dict]:
    """Per hive with a run index: whether it still matches the manifests (bh-yogi05).

    Read-only and bounded: one directory listing and one index read per hive, plus at most
    ``limit`` manifests re-read (``pick`` injects the sampler; the default is deterministic).
    Silent for a host on the ``filesystem`` adapter and for a hive with no index, and it never
    creates the index or writes a manifest. A drifted index is a warning: lookups verify and
    repair themselves, so drift costs time, not correctness.
    """
    import shlex

    from . import validation_records

    kwargs = {} if pick is None else {"pick": pick}
    found = []
    for entry in registry.hives(cfg):
        try:
            hive = registry.hive_dir(entry)
            if not hive.is_dir():
                continue
            sample = validation_records.run_index_drift(hive, limit=limit, **kwargs)
        except Exception:  # noqa: BLE001 - a diagnostic never takes doctor down
            continue
        if sample is None:
            continue
        found.append(
            {
                "hive": registry.hive_key(entry),
                "ok": sample.consistent,
                "on_disk": sample.on_disk,
                "indexed": sample.indexed,
                "sampled": sample.sampled,
                "drift": [{"run_id": d.run_id, "problem": d.problem} for d in sample.discrepancies],
                "rebuild": validation_records.REBUILD_COMMAND.format(hive=shlex.quote(str(hive))),
            }
        )
    return found


def _render_run_store_index(items: list[dict]) -> None:
    if not items:
        return
    typer.echo("\n# Run-record index")
    for item in items:
        counts = f"{item['indexed']} indexed / {item['on_disk']} on disk, sampled {item['sampled']}"
        if item["ok"]:
            typer.echo(f"  ✓ {item['hive']}: matches the manifests ({counts})")
            continue
        drift = item["drift"]
        typer.echo(f"  ⚠ {item['hive']}: index drift, {len(drift)} run(s) differ ({counts})")
        for d in drift[:RUN_INDEX_SHOWN]:
            typer.echo(f"      {d['run_id']}: {d['problem']}")
        if len(drift) > RUN_INDEX_SHOWN:
            typer.echo(f"      ... and {len(drift) - RUN_INDEX_SHOWN} more")
        typer.echo(f"      rebuild: {item['rebuild']}")


def doctor_payload(
    *, full_seats: bool = False, sections: list[str] | None = None, full: bool = False
) -> dict:
    """Structured `ws doctor` diagnostics — the data layer beneath the text render.

    Returns a JSON-able dict keyed by section (``config``, ``providers``, ``orgs``, ``hives``,
    ``inventory``, ``disk_usage``, ``worktree_disk_usage``, ``ram_backed``, ``fleet_health``,
    ``worktrees``, ``molecules``,
    ``prefix_mismatches``, ``hq_remotes``, ``node_id``, ``beads_role``, ``beads_routing``,
    ``unpublished``, ``stores``, ``group_auth``, ``mcp``, ``harness_plugin``,
    ``seats``, ``intake_holds``, ``intake_reports``,
    ``install``, ``observability``, ``build_verify``, ``tracker_adapters``, ``link_coverage``,
    ``writer_fence``,
    ``forward``, ``validation_routing``, ``validation_broker``, ``trust_profile``,
    ``write_policy``, ``warnings``), plus
    ``timings`` (section name -> milliseconds
    from a monotonic clock, plus ``total`` — bh-8nnh7, metadata for attributing doctor's cost,
    always present regardless of ``--json``/verbosity), under the ``schema_version`` / ``command``
    envelope (:mod:`beadhive.jsonout`). ``seats`` is ``None`` when hitch is disabled/absent
    (bh-og0q.4's silent-when-unused bar) — every other key is always present. By default
    ``seats`` does NOT run the per-seat `hitch profile preflight` fanout (bh-gqfrm) — pass
    ``full_seats=True`` for the complete per-seat breakdown; the cheap default still says
    explicitly that per-seat detail was skipped. ``intake_holds`` (bh-eo8br) is ``[]`` unless a hive
    whose public store binds a tracker adapter has a bound report out of step with its
    ``intake-hold:`` gate. ``intake_reports`` (bh-cd03d, bh-c0x0i, bh-qwv0t) is ``[]`` unless such
    a hive
    has a closed report whose issue is open, one closed with an abandoned completion comment, or a
    rejected report holding a ``delivery`` value. Exposed as the
    ``beadhive://doctor`` MCP resource; ``doctor()`` renders the same builders so the text
    output never drifts from this payload.

    THE ENVELOPE IS ADDED HERE, NOT AT THE CLI EDGE (bh-0olv9.2). Wrapping it inside
    ``doctor_cmd`` would give ``bh doctor --json`` a schema version and leave the MCP resource
    — the same object, read by the same kind of consumer — without one, which is two shapes for
    one payload. This is the only place the object is built, so it is the only place that can
    carry the version.

    Every section runs by default (``doctor.skip_sections`` names any to skip; a skipped
    ``writer_fence`` also leaves its findings out of ``warnings``, bh-uk7zw2): ``full=True`` runs
    everything, ``sections=[...]`` exactly those.
    ``skipped_sections`` (name -> "skipped (... use --full ...)") names every section that did
    not run, so an empty skipped section is never mistaken for a clean one.
    """
    return jsonout.envelope(
        "doctor",
        jsonout.DOCTOR_SCHEMA,
        _collect(config.load(), full_seats=full_seats, sections=sections, full=full),
    )


def show():
    """Pretty-print the resolved config: the doctor overview + config-only sections."""
    cfg, skipped = _skip_tripletless(config.load())
    for msg in skipped:
        typer.echo(f"warning: {msg}", err=True)
    root = Path(workspace_root())
    _overview(cfg, root)
    _section_dimensions(cfg)
    _section_exclude(cfg)
    _section_dolt(cfg)
    _section_worktrees(cfg)
    _section_group_auth(cfg)
    _section_provenance()
    _section_config_problems(cfg)


def _render_timings(timings: dict) -> None:
    """Verbose-only: per-section wall-clock cost from `_collect`'s monotonic stopwatch
    (bh-8nnh7). Silent by default — printing a column of numbers nobody asked for is the
    thing `bh-13spb.1`'s stakes note explicitly rules out."""
    typer.echo("\n# Timings (ms)")
    total = timings.get("total")
    for key, ms in sorted(timings.items(), key=lambda kv: kv[1], reverse=True):
        if key == "total":
            continue
        typer.echo(f"  {ms:>8.1f}  {key}")
    if total is not None:
        typer.echo(f"  {total:>8.1f}  total")


def _is_interactive() -> bool:
    return sys.stdin.isatty()


def _offer_workspace_init(d: dict) -> None:
    """Offer an explicit, interactive seed for an uninitialized bh-owned root."""
    if d["workspace_mode"] != "internal" or d["workspace_seeded"]:
        return
    if not _is_interactive():
        return
    root = d["workspace_root"]
    if not typer.confirm(
        f"internal workspace root {root} is missing or unseeded — create it now?",
        default=True,
    ):
        return
    gitworkspace.ensure_seeded(Path(root))
    typer.echo(f"  ✓ created {root}")


def doctor(
    as_json: bool = False,
    verbose: bool = False,
    seats: bool = False,
    sections: list[str] | None = None,
    full: bool = False,
):
    """Render the `ws doctor` report from the structured payload.

    ``as_json`` emits :func:`doctor_payload` — the SAME object the renders below consume, not a
    parallel assembly of it — and nothing else on stdout (it always carries ``timings``).
    ``verbose`` additionally prints the per-section timings breakdown in text mode.
    ``seats`` (bh-gqfrm) opts into the full per-seat `hitch profile preflight` fanout (~2.7s).
    ``sections`` / ``full`` choose which sections run (:func:`_collect`); a section that did not
    run renders as an explicit "skipped" line, never as a clean one.
    """
    data = doctor_payload(full_seats=seats, sections=sections, full=full)
    if as_json:
        jsonout.emit(data)
        return
    skipped = data.get("skipped_sections") or {}
    renders = (
        ("config", lambda d: _render_config(d)),
        ("providers", lambda d: _render_providers(d)),
        ("orgs", lambda d: _render_orgs(d)),
        ("hives", lambda d: _render_hives(d)),
        ("inventory", lambda d: _render_inventory(d)),
        ("disk_usage", lambda d: _render_disk_usage(d)),
        ("worktree_disk_usage", lambda d: _render_worktree_disk_usage(d)),
        ("ram_backed", lambda d: doctor_ram.render(d)),
        ("fleet_health", lambda d: _render_fleet_health(d)),
        ("worktrees", lambda d: _render_worktrees(d)),
        ("molecules", lambda d: _render_molecules(d)),
        ("prefix_mismatches", lambda d: _render_prefix_mismatches(d)),
        ("hq_remotes", lambda d: _render_hq_remotes(d or [])),
        ("node_id", lambda d: _render_node_id(d)),
        ("beads_role", lambda d: _render_beads_role(d)),
        ("beads_routing", lambda d: _render_beads_routing(d or [])),
        ("unpublished", lambda d: _render_unpublished(d or [])),
        ("state_unpublished", lambda d: _render_state_unpublished(d or [])),
        ("remote_behind", lambda d: _render_remote_behind(d or [])),
        ("stores", lambda d: _render_stores(d or [])),
        ("store_engine", lambda d: _render_store_engine(d)),
        ("dispatch", lambda d: _render_dispatch(d)),
        ("host_daemon", lambda d: _render_host_daemon(d)),
        ("group_auth", lambda d: _render_group_auth(d)),
        ("authority_expiry", lambda d: _render_authority_expiry(d)),
        ("trust_profile", lambda d: _render_trust_profile(d)),
        ("write_policy", lambda d: _render_write_policy(d)),
        ("hq_route", lambda d: _render_hq_route(d)),
        ("mcp", lambda d: _render_mcp(d)),
        ("harness_plugin", lambda d: _render_harness_plugin(d)),
        ("seats", lambda d: _render_seats(d)),
        ("intake_holds", lambda d: _render_intake_holds(d or [])),
        ("intake_reports", lambda d: _render_intake_reports(d or [])),
        ("install", lambda d: _render_install(d)),
        ("observability", lambda d: _render_observability(d)),
        ("build_verify", lambda d: _render_build_verify(d)),
        ("tracker_adapters", lambda d: _render_tracker_adapters(d or [])),
        ("link_coverage", lambda d: _render_link_coverage(d or [])),
        ("writer_fence", lambda d: _render_writer_fence(d or [])),
        ("forward", lambda d: _render_forward(d or [])),
        ("validation_routing", lambda d: _render_validation_routing(d)),
        ("validation_broker", lambda d: _render_validation_broker(d)),
        ("run_store_index", lambda d: _render_run_store_index(d or [])),
        ("warnings", lambda d: _render_warnings(d)),
    )
    for name, render in renders:
        if name in skipped:
            typer.echo(f"\n# {name}\n  {skipped[name]}")
            if name == "warnings" and data.get("warnings"):
                render(data["warnings"])
        elif name in data:
            render(data[name])
    if "config" in data:
        _offer_workspace_init(data["config"])
    if verbose:
        _render_timings(data["timings"])
