"""Registry operations over config.yaml: classify, derive prefixes, register hives,
reconcile against git-workspace, report usage, and (re)generate the labels doc.

Ports scripts/labels.sh (classify/prefix/register/repos-sync/report/allowed/docs).
"""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import typer
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString as DQ

from . import config, gitworkspace
from .identity import workspace_identity, workspace_root
from .run import run

PREFIX_SOFT_MAX = 8  # beads' recommended cap (not enforced; doctor hard limit is 20)

# ---- Factory HQ (kind=hq singleton) -----------------------------------------
# HQ is the one durable central store: the aggregation primary that ALSO holds canonical
# hq-prefixed control-plane beads. It is LOCAL infra (like the hub/cache) registered ONLY in
# the ws registry under a RESERVED SYNTHETIC IDENTITY — never a git-workspace provider, so its
# triplet is not a real remote and its on-disk home is config.hq_dir() (see hive_dir's special
# case), NOT the $GIT_WORKSPACE path-derivation.
HQ_KIND = "hq"
HQ_PREFIX = "hq"
HQ_PROVIDER, HQ_ORG, HQ_REPO = "local", "factory", "hq"
HQ_TRIPLET = (HQ_PROVIDER, HQ_ORG, HQ_REPO)


@dataclass(frozen=True)
class BeadHiveResolution:
    """The read-only answer to ``bead id -> registered hive`` discovery.

    ``entry`` is set only for a unique exact match.  A missing result has no
    candidates; an ambiguous one names every registered hive that contains the
    exact bead.  Keeping this typed lets launchers choose their own rendering
    without turning discovery failures into Typer control flow.
    """

    bead: str
    entry: dict | None
    candidates: tuple[dict, ...] = ()

    @property
    def found(self) -> bool:
        return self.entry is not None

    @property
    def ambiguous(self) -> bool:
        return len(self.candidates) > 1


# ---- registry helpers -------------------------------------------------------


def org_code(cfg, org) -> str:
    return (cfg.get("orgs", {}).get(org, {}) or {}).get("code", "") or ""


def org_policy(cfg, org) -> str:
    return (cfg.get("orgs", {}).get(org, {}) or {}).get("policy", "personal")


# ---- hive resolution (for -a / -r routing) ----------------------------------


def hive_dir(entry) -> Path:
    # kind=hq is the Factory HQ store — LOCAL infra that lives at config.hq_dir(), NOT under
    # $GIT_WORKSPACE. Special-case it before the triplet path-derivation (its local/factory/hq
    # identity is synthetic, so the derived $GIT_WORKSPACE path would not exist).
    if str(entry.get("kind", "")) == HQ_KIND:
        return config.hq_dir()
    provider, org, repo = entry_triplet(entry)
    return Path(workspace_root()) / provider / org / repo


def hive_dir_for(cfg, hive: str) -> Path:
    """The hive directory bd should target for a hive-scoped (bead-less) read: the resolved managed
    hive for `--hive`, else the hive owning cwd (via the shared `current_hive` cwd resolver), and
    only then a bare `Path.cwd()` when cwd belongs to no managed hive (bd walks up for `.beads`).
    The read verbs need to point `bd` at a hive without a bead to locate one from."""
    if hive:
        return hive_dir(resolve_hive(cfg, hive))
    entry = current_hive(cfg)
    return hive_dir(entry) if entry is not None else Path.cwd()


def _entry_for_path(cfg, path: Path):
    """Reverse a shadow-root worktree path back to its hive entry via the triplet segments.
    Returns the registered entry, else a synthesized minimal entry from the triplet; None when
    `path` is not a `<provider>/<org>/<repo>/<leaf>` worktree under the shadow root."""
    root = config.root_containing(path)
    if root is None:
        return None
    parts = path.resolve().relative_to(root).parts
    if len(parts) < 4:
        return None
    provider, org, repo = parts[0], parts[1], parts[2]
    entry = find_entry(cfg, provider, org, repo)
    return entry or {"provider": provider, "org": org, "repo": repo, "prefix": repo}


def entry_for_path(cfg, path: Path):
    """Resolve a shadow-worktree path without Git or any other subprocess.

    Unlike :func:`entry_for_dir`, this intentionally does not fall back to
    :func:`identity.workspace_identity`.  It is the no-process seam used by dry-run surfaces;
    callers that also accept a main-clone path can compare against :func:`hive_dir` themselves.
    """

    return _entry_for_path(cfg, path)


def current_hive(cfg):
    """The managed_repos entry owning cwd (the `hive == ""` default), or None when cwd belongs to
    no managed hive. The ONE shared cwd->hive resolver (DRY) — used by `worktree._resolve_entry`
    and `hive_dir_for` alike. Resolves two ways before giving up: a real hive clone under
    `$GIT_WORKSPACE` (via `identity.workspace_identity`), else — for an agent inside an OS-temp
    managed worktree whose path is NOT under `$GIT_WORKSPACE` — by reverse-mapping cwd against the
    shadow worktrees root (`_entry_for_path`). Synthesizes a minimal entry from the triplet when
    the resolved repo isn't registered; returns None only when cwd is a hive nowhere at all."""
    ident = workspace_identity()
    if ident is not None:
        provider, org, repo = ident
        entry = find_entry(cfg, provider, org, repo)
        return entry or {"provider": provider, "org": org, "repo": repo, "prefix": repo}
    cwd = Path.cwd()
    if config.root_containing(cwd) is not None:
        return _entry_for_path(cfg, cwd)
    return None


def entry_for_dir(cfg, cwd):
    """The managed_repos entry owning an EXPLICIT directory `cwd` — the same resolution as
    `current_hive` (workspace identity for a real clone under $GIT_WORKSPACE, else the shadow
    worktrees root) but for a passed dir rather than Path.cwd(). Synthesizes a minimal triplet
    entry when the resolved repo isn't registered; None when `cwd` is a hive nowhere. Used where
    a Typer-free core already carries the hive dir (e.g. plan.file_molecule) and needs its per-hive
    config entry for a layered lookup."""
    ident = workspace_identity(cwd)
    if ident is not None:
        provider, org, repo = ident
        entry = find_entry(cfg, provider, org, repo)
        return entry or {"provider": provider, "org": org, "repo": repo, "prefix": repo}
    return _entry_for_path(cfg, cwd)


def hive_of_kind(cfg, kind):
    """The single managed_repos entry whose ``kind`` matches, or None. The resolver for
    singleton kinds (e.g. kind=hq — the Factory HQ store): locate + guard the one instance.
    Returns the first match if (invalidly) more than one is registered."""
    return next((e for e in cfg.get("managed_repos", []) if str(e.get("kind", "")) == kind), None)


def hives(cfg):
    """Every managed_repos entry that is a real hive — the Factory HQ singleton (kind=hq)
    excluded. The ONE place HQ exclusion lives (bh-pjwn): any iterator that means 'every hive'
    rather than 'every registered entry' should route through this instead of hand-rolling an
    ``entry.get('kind') != HQ_KIND`` filter. `kind` still conflates the upstream-relationship
    axis with the hive-vs-singleton axis (bh-pjwn step 2, not done here) — this only gives the
    exclusion one shared home."""
    return [e for e in cfg.get("managed_repos", []) or [] if str(e.get("kind", "")) != HQ_KIND]


def _bead_exists(entry, bead: str) -> bool:
    """Whether *entry*'s store can read this exact bead.

    Discovery must remain a read-only best-effort operation.  ``bd.show``
    deliberately returns ``None`` for both an absent bead and a store it cannot
    read; either is simply not a positive match here.  Catching an unexpected
    adapter failure preserves that property for an unavailable registered hive.
    """
    try:
        from . import bd

        return bd.show(bead, hive_dir(entry)) is not None
    except (OSError, RuntimeError):
        return False


def public_store_owner(cfg, bead: str):
    """The hive entry whose configured PUBLIC store (``stores.public.prefix``, bh-lniwf.2) owns
    ``bead``'s prefix, else None. Store prefixes are unique fleet-wide, so the prefix alone
    identifies a public projection id. Reads the raw config only (no store, no validation —
    `store_target.configured_stores` validates where a store is actually used)."""
    for entry in hives(cfg):
        stores = entry.get("stores") if hasattr(entry, "get") else None
        public = stores.get("public") if hasattr(stores, "get") else None
        prefix = str(public.get("prefix", "") or "") if hasattr(public, "get") else ""
        if prefix and bead.startswith(f"{prefix}-"):
            return entry
    return None


def public_store_prefixes(cfg) -> frozenset[str]:
    """Every configured PUBLIC store prefix across the fleet (``stores.public.prefix``). Prefixes
    are unique fleet-wide, so this is what lets a bead id be recognised as a public projection id
    without opening any store (intake refuses to bind to one)."""
    prefixes: set[str] = set()
    for entry in hives(cfg):
        stores = entry.get("stores") if hasattr(entry, "get") else None
        public = stores.get("public") if hasattr(stores, "get") else None
        prefix = str(public.get("prefix", "") or "") if hasattr(public, "get") else ""
        if prefix:
            prefixes.add(prefix)
    return frozenset(prefixes)


def resolve_bead_hive(cfg, bead: str, hive: str = "", *, verify: bool = True) -> BeadHiveResolution:
    """Resolve an exact bead id to one registered hive without changing state.

    An explicit hive is authoritative but still must prove it contains the
    exact bead.  Without one, registered prefixes provide a cheap, reliable
    first pass (including multi-hyphen prefixes); any non-unique or unsuccessful
    prefix result falls back to an exact read across every registered hive.
    """
    if public_store_owner(cfg, bead) is not None:
        # A PUBLIC projection id (bh-lniwf.5): its prefix belongs to a configured public store,
        # which bead -> hive discovery never reads. It must not be "found" by an exact read of
        # an internal store either, so a public record can never shadow internal work.
        return BeadHiveResolution(bead, None)

    if hive:
        entry = resolve_hive(cfg, hive)
        return BeadHiveResolution(bead, entry if not verify or _bead_exists(entry, bead) else None)

    entries = tuple(hives(cfg))
    prefix_matches = tuple(
        entry for entry in entries if bead.startswith(f"{str(entry.get('prefix', ''))}-")
    )
    if not verify:
        return BeadHiveResolution(
            bead,
            prefix_matches[0] if len(prefix_matches) == 1 else None,
            prefix_matches,
        )

    prefix_found = tuple(entry for entry in prefix_matches if _bead_exists(entry, bead))
    if len(prefix_found) == 1:
        return BeadHiveResolution(bead, prefix_found[0], prefix_found)

    # Do not infer a hive from the spelling of an id.  A prefix can be stale,
    # overlap another prefix, or name a store that is unavailable; only an exact
    # store read is evidence.  Re-reading prefix candidates is intentional: it
    # gives this fallback one uniform all-hive lookup and no mutable side effect.
    found = tuple(entry for entry in entries if _bead_exists(entry, bead))
    return BeadHiveResolution(bead, found[0] if len(found) == 1 else None, found)


def all_hive_targets(cfg):
    return [(str(e["prefix"]), hive_dir(e)) for e in cfg.get("managed_repos", [])]


def _has_triplet(entry) -> bool:
    return all(entry.get(k) for k in ("provider", "org", "repo"))


def _partial_match(entry, segments: tuple[str, ...], keys: tuple[str, ...]) -> bool:
    """Whether a triplet-less *entry* could be the intended target of a `/`-split hive id: every
    identity field it does carry agrees with the id's segment, and it carries at least one."""
    present = [(entry.get(k), seg) for k, seg in zip(keys, segments, strict=True) if entry.get(k)]
    return bool(present) and all(str(v) == seg for v, seg in present)


def _hive_matches(hives, hive_id, mode):
    """The candidate managed_repos entries for hive_id under `mode` (flexible|prefix|triplet).

    A triplet-less entry (bh-s5721) never poisons the resolution of a different hive: it is
    skipped with a warning. But when it could itself be the intended target (its prefix equals
    the id, or the identity fields it does carry agree with the id), resolution REFUSES with the
    named `FleetEntryError` instead of silently resolving to some other hive."""
    segs = tuple(hive_id.split("/"))

    def by_prefix():
        return [e for e in hives if e.get("prefix") is not None and str(e["prefix"]) == hive_id]

    def by_triplet():
        return [
            e
            for e in hives
            if (
                f"{e['provider']}/{e['org']}/{e['repo']}" == hive_id
                if _has_triplet(e)
                else len(segs) == 3 and _partial_match(e, segs, ("provider", "org", "repo"))
            )
        ]

    def by_orgrepo():
        return [
            e
            for e in hives
            if (
                f"{e['org']}/{e['repo']}" == hive_id
                if e.get("org") and e.get("repo")
                else len(segs) == 2 and _partial_match(e, segs, ("org", "repo"))
            )
        ]

    def by_repo():
        return [e for e in hives if e.get("repo") and str(e["repo"]) == hive_id]

    if mode == "prefix":
        matches = by_prefix()
    elif mode == "triplet":
        matches = by_triplet()
    else:
        matches = by_prefix() or by_triplet() or by_orgrepo() or by_repo()  # flexible
    for e in matches:
        entry_triplet(e)  # the target itself is malformed -> refuse, named
    for e in hives:
        if not _has_triplet(e):
            try:
                entry_triplet(e)
            except FleetEntryError as exc:
                typer.echo(f"warning: skipping malformed fleet entry: {exc}", err=True)
    return matches


def hive_matches(cfg, hive_id):
    """Return registry candidates for *hive_id* without printing or exiting.

    Machine-facing resolvers need the same configured matching policy as :func:`resolve_hive`,
    but must represent missing and ambiguous input as typed data rather than Typer control flow.
    HQ is not a hive source, so the candidate set intentionally routes through :func:`hives`.
    """

    mode = str((cfg.get("git_workspace") or {}).get("hive_match", "flexible"))
    return tuple(_hive_matches(hives(cfg), hive_id, mode))


def _hive_not_found(cfg, hive_id, mode):
    """Print the 'no hive matching' error + next-step hints, then exit(1)."""
    typer.echo(f"✗ no hive matching '{hive_id}' (hive_match={mode})", err=True)
    typer.echo(
        f"  see registered hives:    {config.BINARY_ALIAS} hive list\n"
        f"  see discoverable hives:  {config.BINARY_ALIAS} hive list --available",
        err=True,
    )
    parts = [p for p in hive_id.split("/") if p]
    if len(parts) == 3 and "/".join(parts) == hive_id:
        group, org, repo = parts
        typer.echo(f"  register it:           {config.BINARY_ALIAS} hive add {hive_id}", err=True)
        if org in (cfg.get("orgs", {}) or {}):
            typer.echo(f"  note: org '{org}' is already known in config.yaml", err=True)
    raise typer.Exit(1)


def _hive_ambiguous(hive_id, matches):
    """Print the 'ambiguous hive id' error, then exit(1)."""
    cands = ", ".join(f"{e['org']}/{e['repo']}" for e in matches)
    typer.echo(f"✗ '{hive_id}' is ambiguous: {cands} — qualify with org/repo", err=True)
    raise typer.Exit(1)


def resolve_hive(cfg, hive_id):
    """Find the managed_repos entry for hive_id per `hive_match` (flexible|prefix|triplet)."""
    hives = cfg.get("managed_repos", []) or []
    mode = str((cfg.get("git_workspace") or {}).get("hive_match", "flexible"))
    matches = _hive_matches(hives, hive_id, mode)

    if not matches:
        _hive_not_found(cfg, hive_id, mode)
    if len(matches) > 1:
        _hive_ambiguous(hive_id, matches)
    return matches[0]


def effective_providers(cfg):
    """Provider labels from config, unioned with git-workspace's repo-group paths (each
    `[[provider]]` block's `path` — see gitworkspace.RepoGroup). git-workspace is a required
    dep (bh-hsus.4), not a config toggle, so this always unions in whatever it finds —
    `gitworkspace.providers` degrades gracefully to `set()` when no workspace*.toml exists."""
    from . import gitworkspace

    provs = set(cfg.get("providers", []) or [])
    provs |= gitworkspace.providers(cfg)
    return sorted(provs)


# `release:` is the change's semantic-version impact (breaking|feature|fix) — a code-owned
# CLOSED dimension (bh-k2j8.2), fixed fleet-wide rather than per-hive configurable, because
# release_order.py's ordering (a sibling bead) pivots on the vocabulary being uniform. Mirrors
# state.STATE_DIMENSIONS' "built-in, present regardless of config" pattern.
RELEASE_VALUES: frozenset[str] = frozenset({"breaking", "feature", "fix"})


def closed_dimensions(cfg):
    """{dimension: {allowed values}} for every closed dimension the validator enforces.

    Seeded with ws's built-in intake/outbound state vocabulary (``state.STATE_DIMENSIONS``),
    ``release:``, and the provider-neutral ``complexity:`` routing vocabulary, then unioned with
    every per-hive dimension that declares `values:`. ``complexity:`` is authoritative and cannot
    be extended by config. ``model:`` is deliberately excluded even when config lists values:
    model labels are optional provider/model preferences, not portable capability aliases.
    Other dimensions without `values:` are open and accept anything (e.g. `wave:`)."""
    from .complexity import tier_names
    from .state import STATE_DIMENSIONS  # code-owned intake/outbound state vocabulary

    out = {dim: set(vals) for dim, vals in STATE_DIMENSIONS.items()}
    out["release"] = set(RELEASE_VALUES)
    out["complexity"] = set(tier_names())
    for dim, spec in (cfg.get("dimensions", {}) or {}).items():
        if dim in {"complexity", "model"}:
            continue
        vals = (spec or {}).get("values")
        if vals is not None:
            out.setdefault(dim, set()).update(str(v) for v in vals)
    return out


def hive_key(entry) -> str:
    """`<group>/org/repo` triplet — the ws.metadata cache key for a managed-hive entry. The first
    segment is the repo-group path (`entry['provider']`, a stored config key — not necessarily
    the provider TYPE; see gitworkspace.RepoGroup)."""
    return "/".join(entry_triplet(entry))


class FleetEntryError(ValueError, KeyError):
    """A managed_repos entry lacks its provider/org/repo identity triplet. Also a `KeyError` so
    pre-existing `except KeyError` callers keep working; `__str__` is overridden so the message
    is not repr-quoted the way a bare KeyError would be."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""


def entry_triplet(entry) -> tuple[str, str, str]:
    """`(provider, org, repo)` of a managed-hive entry, or a named `FleetEntryError` listing the
    missing keys and the entry's other identifying fields (bh-p2ptn)."""
    missing = [k for k in ("provider", "org", "repo") if not entry.get(k)]
    if missing:
        known = {k: entry[k] for k in ("prefix", "org", "repo", "provider", "kind") if entry.get(k)}
        raise FleetEntryError(
            f"fleet entry missing {'/'.join(missing)} (provider/org/repo): {known or dict(entry)}"
        )
    return str(entry["provider"]), str(entry["org"]), str(entry["repo"])


def entry_matches_triplet(entry, provider: str, org: str, repo: str) -> bool:
    """Whether *entry* is the registered hive `provider/org/repo`. A triplet-less entry that
    could itself be that hive (the identity fields it carries agree with the triplet) REFUSES
    with the named `FleetEntryError` rather than reading as "not registered"; one that cannot
    be it is simply not a match (bh-s5721)."""
    if _has_triplet(entry):
        return (str(entry["provider"]), str(entry["org"]), str(entry["repo"])) == (
            provider,
            org,
            repo,
        )
    if _partial_match(entry, (provider, org, repo), ("provider", "org", "repo")):
        entry_triplet(entry)
    return False


def _tripletful_warn(entries) -> list:
    """`entries` minus triplet-less ones, each warned about on stderr. Read-only listings only
    (`allowed`, generated docs): nothing deletes or migrates from what they print (bh-s5721)."""
    kept = []
    for e in entries or []:
        try:
            entry_triplet(e)
        except FleetEntryError as exc:
            typer.echo(f"warning: skipping malformed fleet entry: {exc}", err=True)
            continue
        kept.append(e)
    return kept


def _key(e) -> str:
    return hive_key(e)


def sanitize(s: str) -> str:
    s = s.lower()
    s = re.sub(r"[^a-z0-9-]", "-", s)
    s = re.sub(r"-+", "-", s)
    return s.strip("-")


def is_excluded(cfg, group, org, repo) -> bool:
    """`group` is the repo-group path (a hive identity triplet's first segment), matching
    `exclude.repos` entries stored as `<group>/<org>/<repo>`."""
    ex = cfg.get("exclude", {}) or {}
    if org in (ex.get("orgs", []) or []):
        return True
    return f"{group}/{org}/{repo}" in (ex.get("repos", []) or [])


def prefix_taken(cfg, prefix, skip="") -> bool:
    return any(str(e["prefix"]) == prefix and _key(e) != skip for e in cfg.get("managed_repos", []))


def find_entry(cfg, group, org, repo):
    """The managed_repos entry already registered for this hive, or None if unregistered.
    The 'already-configured' signal `hive init` reads to stay non-destructive on re-init.
    `group` is the repo-group path (the triplet's first segment)."""
    key = f"{group}/{org}/{repo}"
    return next((e for e in cfg.get("managed_repos", []) if _key(e) == key), None)


def prefix_collisions(cfg):
    """Prefixes claimed by more than one hive → ``[{prefix, hives:[org/repo, …]}]``.

    The structured form of `repos_sync`'s 'Prefix collisions' section, shared by it and
    the `hive_status` MCP tool so the two never drift."""
    by_prefix: dict[str, list[str]] = {}
    for e in cfg.get("managed_repos", []):
        # org/repo only label the row, so a provider-less entry still collides honestly; a
        # missing key shows as `?` rather than aborting the whole report (bh-s5721).
        by_prefix.setdefault(str(e["prefix"]), []).append(
            f"{e.get('org') or '?'}/{e.get('repo') or '?'}"
        )
    return [{"prefix": pref, "hives": hives} for pref, hives in by_prefix.items() if len(hives) > 1]


def required_prefix_ok(code: str, org: str, repo: str, prefix: str) -> bool:
    """Required-org prefix rule: normally '<code>-*'; the flagship repo (repo == org)
    may use the bare org code (bh-sva7)."""
    if prefix.startswith(f"{code}-"):
        return True
    return repo == org and prefix == code


def required_violations(cfg):
    """Required-org repos whose prefix doesn't start with '<code>-'."""
    out = []
    for e in cfg.get("managed_repos", []):
        if not (e.get("org") and e.get("repo")):
            # Cannot be judged, and a skip would read as "no violation": report it instead.
            out.append(f"malformed fleet entry (missing org/repo): {dict(e)}")
            continue
        org, repo = str(e["org"]), str(e["repo"])
        if org_policy(cfg, org) == "required":
            code = org_code(cfg, org)
            if not required_prefix_ok(code, org, repo, str(e["prefix"])):
                out.append(f"{org}/{repo}: {e['prefix']} != {code}-*")
    return out


# ---- classify ---------------------------------------------------------------


def _classify_offline_fork_upstream(cfg, group, org, repo) -> tuple[str, str]:
    """Offline fork signal first: git-workspace records a fork's parent as [[repo]].upstream in
    the lockfile — no gh/network needed, and it works when the group's path differs from the
    resolved host (bh-rax6). Returns (upstream slug or '', host to probe next — the real host,
    not the path segment, resolved before the github probe). git-workspace is a required dep
    (bh-hsus.4), not a config toggle: `gitworkspace.upstreams` degrades to `{}` when no
    lockfile exists, so this reads it unconditionally rather than gating on an enabled flag."""
    host = group
    up = gitworkspace.upstreams(cfg).get(f"{group}/{org}/{repo}")
    if up:
        return up, host
    host = gitworkspace.provider_host(cfg, group) or group
    return "", host


def _classify_gh_fork_upstream(host, org, repo) -> str:
    """Live gh probe for a fork parent, when the offline lock-file signal found none. '' when the
    host isn't github, gh is unavailable, the probe fails, or the repo isn't a fork."""
    if host != "github" or not shutil.which("gh"):
        return ""
    res = run(
        ["gh", "repo", "view", f"{org}/{repo}", "--json", "isFork,parent"],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return ""
    info = json.loads(res.stdout or "{}")
    if not info.get("isFork"):
        return ""
    p = info.get("parent") or {}
    owner = (p.get("owner") or {}).get("login", "")
    return f"{owner}/{p.get('name', '')}"


def classify(group, org, repo, cfg=None) -> str:
    """excluded | org-native | 'fork upstream=<o>/<r>' | personal-or-prototype.

    `group` is the repo-group path (a hive identity triplet's first segment) — resolved to the
    real provider TYPE via `gitworkspace.provider_host` below, never assumed to equal it
    (generalizes bh-rax6 beyond this one call site)."""
    cfg = cfg if cfg is not None else config.load()
    if (group, org, repo) == HQ_TRIPLET:  # reserved synthetic identity → the HQ singleton
        return HQ_KIND
    if is_excluded(cfg, group, org, repo):
        return "excluded"
    if org_policy(cfg, org) == "required":
        return "org-native"
    upstream, host = _classify_offline_fork_upstream(cfg, group, org, repo)
    if upstream:
        return f"fork upstream={upstream}"
    upstream = _classify_gh_fork_upstream(host, org, repo)
    if upstream:
        return f"fork upstream={upstream}"
    return "personal-or-prototype"


_PUSH_PERMISSIONS = ("ADMIN", "WRITE", "MAINTAIN")
_READ_ONLY_PERMISSIONS = ("READ", "TRIAGE", "NONE")

PUSH_CONFIRMED = "confirmed"
PUSH_DENIED = "denied"
PUSH_UNKNOWN = "unknown"

#: cause categories of an UNKNOWN answer — what the onboard refusal names to the operator
CAUSE_GH_MISSING = "gh-missing"
CAUSE_PROBE_FAILED = "probe-failed"
CAUSE_UNPARSEABLE = "unparseable"
CAUSE_NO_PROBE = "no-probe"


class PushAccess(NamedTuple):
    """Tri-state answer to "can we push to `<org>/<repo>`?" (bh-9eua2).

    `state` is `confirmed` (viewerPermission ADMIN/WRITE/MAINTAIN), `denied` (a definite
    READ/TRIAGE/NONE) or `unknown` (anything that is not a definite answer; `cause` names why).
    Truthiness is `confirmed` only, so a legacy `if has_push_access(...)` stays fail-closed."""

    state: str
    cause: str = ""

    def __bool__(self) -> bool:
        return self.state == PUSH_CONFIRMED


def _unknown(cause: str) -> PushAccess:
    return PushAccess(PUSH_UNKNOWN, cause)


def has_push_access(provider, org, repo) -> PushAccess:
    """Tri-state push access to `<org>/<repo>`: confirmed / denied / unknown.

    Probes GitHub's `viewerPermission` via `gh`. confirmed = ADMIN/WRITE/MAINTAIN; denied = a
    definite READ/TRIAGE/NONE; unknown = no definite answer: gh absent from PATH
    (`gh-missing`), a nonzero exit (`probe-failed`), unparseable JSON or an unrecognised value
    (`unparseable`), or a provider with no probe (`no-probe`). Beads must live on a repo we own
    or nowhere (bh-dhl6), so only `confirmed` may point the beads remote at the repo; callers
    decide what to do with `unknown` (onboard refuses unless the operator opts in)."""
    if provider != "github":
        return _unknown(CAUSE_NO_PROBE)
    if not shutil.which("gh"):
        return _unknown(CAUSE_GH_MISSING)
    res = run(
        ["gh", "repo", "view", f"{org}/{repo}", "--json", "viewerPermission"],
        check=False,
        capture=True,
    )
    if res.returncode != 0:
        return _unknown(CAUSE_PROBE_FAILED)
    try:
        payload = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return _unknown(CAUSE_UNPARSEABLE)
    perm = str((payload if isinstance(payload, dict) else {}).get("viewerPermission", "")).upper()
    if perm in _PUSH_PERMISSIONS:
        return PushAccess(PUSH_CONFIRMED)
    if perm in _READ_ONLY_PERMISSIONS:
        return PushAccess(PUSH_DENIED)
    return _unknown(CAUSE_UNPARSEABLE)


# ---- prefix -----------------------------------------------------------------


def resolve_kind(classification: str, override: str = "") -> tuple[str, str]:
    """(kind, upstream) a classification REGISTERS as — the translation onboard applies,
    shared so `hive classify | hive prefix` composes with what onboard records (bh-skbo).
    An explicit `override` KIND wins untouched. The remaining qd9i contract changes (exit-2
    on a bogus kind, dropping the fork- prefix) stay deferred until bh-3md6 lands."""
    if override:
        return override, ""
    if classification.startswith("fork upstream="):
        return "fork", classification[len("fork upstream=") :]
    if classification == "personal-or-prototype":
        return "prototype", ""
    return classification, ""


def _prefix_for_kind(kind, code, rs, cfg) -> str:
    """The classification -> prefix mapping derive_prefix applies for a given `kind`."""
    if kind == HQ_KIND:
        return HQ_PREFIX  # reserved singleton prefix — never derived from the synthetic repo name
    if kind in ("org-native", "personal"):
        return f"{code}-{rs}"
    if kind in ("prototype", "personal-or-prototype"):
        return rs
    if kind in ("fork", "external"):
        # external generalizes fork (bh-uxam.1) — same prefix family, one fork-* namespace
        # rather than splitting it (both are "we don't own this, we forked+cloned it").
        return f"fork-{rs}"
    # no kind: bare if unique, else code-repo
    return f"{code}-{rs}" if prefix_taken(cfg, rs) else rs


def _prefix_warnings(cfg, group, org, repo, pref) -> list[str]:
    """Advisory (too-long) + blocking (collision) warnings for a derived prefix."""
    warnings = []
    if len(pref) > PREFIX_SOFT_MAX:
        warnings.append(
            f"note: '{pref}' is {len(pref)} chars (>{PREFIX_SOFT_MAX} recommended) "
            f"— consider an override"
        )
    if prefix_taken(cfg, pref, f"{group}/{org}/{repo}"):
        warnings.append(f"warn: prefix '{pref}' already used by another hive — override needed")
    return warnings


def derive_prefix(group, org, repo, kind="", cfg=None):
    """Return (prefix, warnings). Mirrors labels.sh cmd_prefix. `group` is the repo-group path."""
    cfg = cfg if cfg is not None else config.load()
    code = org_code(cfg, org) or sanitize(org)[:2]
    rs = sanitize(repo)
    pref = _prefix_for_kind(kind, code, rs, cfg)
    return pref, _prefix_warnings(cfg, group, org, repo, pref)


# ---- register ---------------------------------------------------------------


def _entry(group, org, repo, prefix, kind, upstream="", furnish="", contribution="", project_id=""):
    """A flow-style mapping with double-quoted scalars (matches the existing layout). `group`
    (the repo-group path) is stored under the `provider` key — that stored config key is
    unchanged; only this local parameter name reflects what the value actually is.

    `contribution` marks a hive as a Contribution-plane target (bh-uxam.1) — today always
    "pull" (upstream is a read rail; nothing yet consumes it as a push/PR target).

    `project_id` is the hive's bead-store identity, recorded only when `hive.adopt_existing`
    read it from the store (bh-m2irb) — never derived, so its absence means "not known"."""
    m = CommentedMap()
    m[DQ("provider")] = DQ(group)
    m[DQ("org")] = DQ(org)
    m[DQ("repo")] = DQ(repo)
    m[DQ("prefix")] = DQ(prefix)
    m[DQ("kind")] = DQ(kind)
    if upstream:
        m[DQ("upstream")] = DQ(upstream)
    if furnish:
        m[DQ("furnish")] = DQ(furnish)
    if contribution:
        m[DQ("contribution")] = DQ(contribution)
    if project_id:
        m[DQ("project_id")] = DQ(project_id)
    m.fa.set_flow_style()
    return m


#: The identity keys `register` writes. Every OTHER key on an existing entry — per-hive
#: overrides, `frame_policy`, the HQ `dolt_remote` descriptor (bh-b1scz.2) — belongs to another
#: owner and is carried across a re-registration instead of being silently dropped.
#: ``project_id`` is register's too (bh-m2irb): it is kept only for the same prefix, never
#: carried onto a changed one.
REGISTER_OWNED_KEYS = frozenset(
    {
        "provider",
        "org",
        "repo",
        "prefix",
        "kind",
        "upstream",
        "furnish",
        "contribution",
        "project_id",
    }
)


def _carry_unowned(entry, prior):
    """``entry`` plus every key of ``prior`` that `register` does not own, in prior order."""
    if not prior:
        return entry
    for k, v in prior.items():
        if str(k) not in REGISTER_OWNED_KEYS and k not in entry:
            entry[k] = v
    return entry


def furnish_of(entry) -> str:
    """The hive's declared footprint: "full" (tracked scaffolding + scaffold commit) or "none"
    (zero-footprint: local-only .beads, nothing committed). A missing key infers the
    pre-furnish behavior — forks were never furnished, everything else was — so existing
    entries keep working with zero migration."""
    v = str((entry or {}).get("furnish", "") or "")
    if v:
        return v
    return "none" if str((entry or {}).get("kind", "")) in ("fork", "external") else "full"


def _managed_repos_base() -> list:
    """The managed_repos entries a register/unregister read-modify-write starts from.

    Gated on whether this host is actually fleet-managed yet (`config.fleet_path().is_file()` —
    it has run `hq init`/`hq clone`), mirroring `config.load()`'s own degradation: no
    fleet.yaml → host-only, exactly the pre-e0y8.5 steady state, so a host that has never
    joined a fleet keeps registering hives exactly as before (register/unregister must NOT be
    the thing that conjures a fleet.yaml into existence — that's `hq init`/`hq clone`'s job).
    Once a real fleet.yaml exists, managed_repos is fleet truth (config_partition.py —
    bh-e0y8.3): read the fleet layer's list, unioned with any NOT-YET-migrated leftovers still
    sitting in the host's own config.yaml (a host that registered hives before it ever had a
    fleet.yaml). Keyed dedup so an identical host-side copy never shadows/duplicates the fleet
    entry it repeats."""
    host_list = list(config.load_host().get("managed_repos", []) or [])
    if not (config.fleet_sql_selected() or config.fleet_path().is_file()):
        return host_list
    fleet_list = list(config.load_fleet().get("managed_repos", []) or [])
    seen = {_key(e) for e in fleet_list}
    return fleet_list + [e for e in host_list if _key(e) not in seen]


def _save_managed_repos(kept) -> None:
    """Persist only managed_repos in the selected fleet or legacy HOST store.

    A selected SQL fleet publishes against the original committed revision; a Git fleet
    writes its local HQ copy. An unbound legacy host keeps its HOST-only behavior. Remove
    a stale HOST managed_repos key only after the selected fleet write succeeds.
    """
    if not (config.fleet_sql_selected() or config.fleet_path().is_file()):
        host_cfg = config.load_host()
        host_cfg["managed_repos"] = CommentedSeq(kept)
        config.save(host_cfg)
        return

    fleet_cfg = config.load_fleet()
    fleet_cfg["managed_repos"] = CommentedSeq(kept)
    config.save_fleet(fleet_cfg)

    host_cfg = config.load_host()
    if "managed_repos" in host_cfg:
        del host_cfg["managed_repos"]
        config.save(host_cfg)


# ---- local-only hives (bh-sj2bf, docs/design/local-only-hives.md) ------------

LOCAL_ONLY_KEY = "local_only"
LOCAL_ONLY_PUSH_DENIED = "push-denied"
LOCAL_ONLY_OPT_IN = "opt-in"
LOCAL_ONLY_EXTERNAL = "external"
LOCAL_ONLY_MIGRATED = "migrated"


def local_only_of(entry) -> dict | None:
    """The entry's ``local_only`` marker as ``{owner_host, reason}``, or None when the hive is
    replicated (the key is absent). Presence is the flag."""
    marker = (entry or {}).get(LOCAL_ONLY_KEY) if hasattr(entry or {}, "get") else None
    if not marker or not hasattr(marker, "get"):
        return None
    return {
        "owner_host": str(marker.get("owner_host", "") or ""),
        "reason": str(marker.get("reason", "") or ""),
    }


def host_label(host_id_: str) -> str:
    """The human label of ``host_id_`` from its HQ host manifest, falling back to the id —
    display only, never an identity (R1)."""
    from . import hosts

    try:
        return str(hosts.load(config.hq_dir(), host_id_).label) or host_id_
    except Exception:  # noqa: BLE001 — display fallback: an unreadable manifest shows the id
        return host_id_


def local_only_blocks(entry, host_id_: str | None) -> bool:
    """Pure: True when the entry is local-only and ``host_id_`` is not (or cannot prove it is)
    its owner. A replicated entry (no marker) never blocks."""
    marker = local_only_of(entry)
    if marker is None:
        return False
    return not (host_id_ and marker["owner_host"] == host_id_)


def local_only_refusal(entry, host_id_: str | None) -> str | None:
    """Why ``host_id_`` may NOT lease or claim this hive's beads, or None when it may.

    None when the entry carries no ``local_only`` marker, or when ``host_id_`` is its owner.
    A host that cannot name itself (``host_id_`` empty/None) cannot prove it is the owner, so
    it is refused (fail closed). Pure apart from the display-only owner label lookup."""
    if not local_only_blocks(entry, host_id_):
        return None
    owner = local_only_of(entry)["owner_host"]
    prefix = str((entry or {}).get("prefix", "") or "")
    return (
        f"hive {prefix} is local-only on host {host_label(owner)} ({owner}); only that host "
        "may lease or claim its beads"
    )


def local_only_marker(owner_host: str, reason: str):
    """The flow-style ``local_only`` mapping register/repair write (never an empty owner)."""
    if not str(owner_host or "").strip():
        raise ValueError("local_only.owner_host must name a host_id — never recorded empty")
    m = CommentedMap()
    m[DQ("owner_host")] = DQ(owner_host)
    m[DQ("reason")] = DQ(reason)
    m.fa.set_flow_style()
    return m


def set_local_only(group, org, repo, marker) -> None:
    """Write (``marker`` a ``{owner_host, reason}`` mapping) or delete (``marker`` None) the
    ``local_only`` key of one registered entry, under the same director registry guard and
    write transaction as :func:`register`. Raises ``LookupError`` when the hive is not
    registered. Every other key of the entry is preserved."""
    from . import guard  # lazy: guard imports registry (avoid an import cycle)
    from .identity import resolve_actor

    guard.guard_hq_registry_write(guard.HQ_FLEET, resolve_actor())
    key = f"{group}/{org}/{repo}"
    scope = (
        config.SCOPE_FLEET
        if config.fleet_sql_selected() or config.fleet_path().is_file()
        else config.SCOPE_HOST
    )
    with config._write_transaction(scope):
        base = _managed_repos_base()
        entry = next((e for e in base if _key(e) == key), None)
        if entry is None:
            raise LookupError(f"{key} is not registered")
        if marker is None:
            if LOCAL_ONLY_KEY in entry:
                del entry[LOCAL_ONLY_KEY]
        else:
            entry[DQ(LOCAL_ONLY_KEY)] = local_only_marker(marker["owner_host"], marker["reason"])
        _save_managed_repos(base)


def register(
    group,
    org,
    repo,
    prefix,
    kind,
    upstream="",
    furnish="",
    contribution="",
    project_id="",
    local_only=None,
):
    """`group` is the repo-group path (a hive identity triplet's first segment).

    `project_id` (bh-m2irb) records the store identity `hive.adopt_existing` read. A
    re-register that passes none keeps the one already recorded for the SAME prefix — a
    project id is never invented, and a changed prefix names a different store.

    ``local_only`` (``{owner_host, reason}``) records the hive as local-only to its owning host
    (bh-sj2bf). Absent, a prior entry's marker is carried across like every key register does
    not own; it is written whatever the config scope, so a host-only registry carries it into
    the fleet when the host joins."""
    from . import guard  # lazy: guard imports registry (avoid an import cycle)
    from .identity import resolve_actor

    # Fleet/managed_repos membership is the director's partition (§2.1); controller is read-only.
    guard.guard_hq_registry_write(guard.HQ_FLEET, resolve_actor())
    key = f"{group}/{org}/{repo}"
    scope = (
        config.SCOPE_FLEET
        if config.fleet_sql_selected() or config.fleet_path().is_file()
        else config.SCOPE_HOST
    )
    with config._write_transaction(scope):
        base = _managed_repos_base()
        prior = next((e for e in base if _key(e) == key), None)
        if not project_id and prior is not None and str(prior.get("prefix", "")) == str(prefix):
            project_id = str(prior.get("project_id", "") or "")
        kept = [e for e in base if _key(e) != key]
        fresh = _entry(group, org, repo, prefix, kind, upstream, furnish, contribution, project_id)
        if local_only is not None:
            fresh[DQ(LOCAL_ONLY_KEY)] = local_only_marker(
                local_only["owner_host"], local_only["reason"]
            )
        kept.append(_carry_unowned(fresh, prior))
        kept.sort(key=lambda e: entry_triplet(e)[1:])
        _save_managed_repos(kept)
    from . import metadata  # lazy: metadata imports registry (avoid an import cycle)

    # host_cfg (not the merged config.load()): metadata's own cache section is host-scoped
    # (config_partition.py), and a host config still carrying an un-migrated fleet key of its
    # own — unrelated to this call — must not turn this best-effort cache hint into a crash.
    metadata.invalidate(config.load_host(), key)  # warm the new repo in the background
    typer.echo(f"✓ registered {org}/{repo} as prefix '{prefix}' (kind={kind})")


def unregister(group, org, repo):
    """Drop this hive's managed_repos entry and persist. Registry-scoped (the inverse of
    register): does NOT touch .beads/labels/the repo — purely config. cwd-free. `group` is the
    repo-group path (a hive identity triplet's first segment)."""
    from . import guard  # lazy: guard imports registry (avoid an import cycle)
    from .identity import resolve_actor

    # Fleet/managed_repos membership is the director's partition (§2.1); controller is read-only.
    guard.guard_hq_registry_write(guard.HQ_FLEET, resolve_actor())
    key = f"{group}/{org}/{repo}"
    scope = (
        config.SCOPE_FLEET
        if config.fleet_sql_selected() or config.fleet_path().is_file()
        else config.SCOPE_HOST
    )
    with config._write_transaction(scope):
        kept = [e for e in _managed_repos_base() if _key(e) != key]
        _save_managed_repos(kept)
    from . import metadata  # lazy: metadata imports registry (avoid an import cycle)

    metadata.invalidate(config.load_host(), key, reload=False)  # repo is gone; drop the entry
    typer.echo(f"✓ unregistered {org}/{repo}")


# ---- repos-sync -------------------------------------------------------------


def _sync_candidates(cfg):
    """Git-workspace repos not yet registered and not excluded — 'bh hive init' targets."""
    have = {_key(e) for e in cfg.get("managed_repos", [])}
    ex = cfg.get("exclude", {}) or {}
    exo = set(ex.get("orgs", []) or [])
    exr = set(ex.get("repos", []) or [])

    typer.echo("# Candidates (in git-workspace, not registered, not excluded) — run 'bh hive init'")
    res = run(["git", "workspace", "list"], check=False, capture=True)
    if res.returncode != 0:
        typer.echo("git-workspace not available — skipping candidate scan.", err=True)
        return
    for line in res.stdout.splitlines():
        parts = line.strip().split("/")
        if len(parts) < 3:
            continue
        group, org, repo = parts[0], parts[1], parts[2]  # first segment = repo-group path
        k = f"{group}/{org}/{repo}"
        if k in have or org in exo or k in exr:
            continue
        typer.echo(f"  {k}")


def _sync_prefix_collisions(cfg):
    typer.echo("# Prefix collisions")
    for col in prefix_collisions(cfg):
        typer.echo(f"  {col['prefix']}: {', '.join(col['hives'])}")


def _sync_required_violations(cfg):
    typer.echo("# Required-org prefix violations")
    for v in required_violations(cfg):
        typer.echo(f"    {v}")


def repos_sync():
    cfg = config.load()
    _sync_candidates(cfg)
    _sync_prefix_collisions(cfg)
    _sync_required_violations(cfg)

    from . import metadata  # lazy: metadata imports registry (avoid an import cycle)

    metadata.invalidate(cfg)  # label sync reconciles the fleet — coarse; next read recomputes


# ---- report -----------------------------------------------------------------


def report():
    """Render label usage without importing the high-level bd adapter at module load.

    bd-seam-justified: registry is imported by bd while bd is imported by validation; taking
    this reporting-only subprocess through bd creates a runtime partial-initialization cycle.
    """
    cfg = config.load()
    res = run(["bd", "label", "list-all", "--json"], check=False, capture=True)
    labels = json.loads(res.stdout or "[]") if res.returncode == 0 else []
    typer.echo("# Usage by dimension")
    # identity triplet + whatever dimensions the config declares
    for dim in ["provider", "org", "repo", *cfg.get("dimensions", {}).keys()]:
        typer.echo(f"## {dim}:")
        rows = [(x["count"], x["label"]) for x in labels if x["label"].startswith(dim + ":")]
        for count, label in sorted(rows, key=lambda x: -x[0]):
            typer.echo(f"  {count}\t{label}")


# ---- allowed ----------------------------------------------------------------


def allowed():
    cfg = config.load()
    vals = set()
    vals.update(f"provider:{p}" for p in effective_providers(cfg))
    vals.update(f"org:{o}" for o in cfg.get("orgs", {}))
    vals.update(f"repo:{e['repo']}" for e in _tripletful_warn(cfg.get("managed_repos", [])))
    for dim, allowed_vals in closed_dimensions(cfg).items():
        vals.update(f"{dim}:{v}" for v in allowed_vals)
    for v in sorted(vals):
        typer.echo(v)


# ---- docs -------------------------------------------------------------------


def _docs_header() -> list[str]:
    return [
        "# Registry & label taxonomy",
        "",
        f"> Generated from `config.yaml` by `{config.BINARY_ALIAS} label docs` — "
        "do not edit by hand.",
        "",
        "Identity = labels `provider:`/`org:`/`repo:` (full names). "
        "Prefix = short stable handle (provider not included).",
        "",
    ]


def _docs_providers(cfg) -> list[str]:
    out = ["## Providers", ""]
    for name in effective_providers(cfg):
        out.append(f"- `provider:{name}`")
    out.append("")
    return out


def _docs_orgs(cfg) -> list[str]:
    out = ["## Orgs", ""]
    for k, v in cfg.get("orgs", {}).items():
        out.append(f"- `org:{k}` — code `{v['code']}`, policy **{v['policy']}**")
    out.append("")
    return out


def _docs_excluded(cfg) -> list[str]:
    out = ["## Excluded (beads ignores)", ""]
    for o in cfg.get("exclude", {}).get("orgs", []) or []:
        out.append(f"- org `{o}`")
    out.append("")
    return out


def _docs_dimensions(cfg) -> list[str]:
    out = ["## Non-identity dimensions", "", "| Dimension | Values | Description |"]
    out.append("|---|---|---|")
    for k, v in cfg.get("dimensions", {}).items():
        vals = v.get("values")
        if vals is None:
            valstr = "_(open)_"
        elif not vals:
            valstr = "_(closed; no values yet)_"
        else:
            valstr = ", ".join(str(x) for x in vals)
        out.append(f"| `{k}:` | {valstr} | {v.get('description', '')} |")
    out.append("")
    return out


def _docs_managed_hives(cfg) -> list[str]:
    hives = cfg.get("managed_repos", [])
    hives = _tripletful_warn(hives)
    out = [f"## Managed hives ({len(hives)})", ""]
    for e in hives:
        extra = str(e["kind"])
        if e.get("upstream"):
            extra += f", fork of {e['upstream']}"
        out.append(f"- `{e['prefix']}` — {e['provider']}/{e['org']}/{e['repo']} ({extra})")
    return out


def docs(sections=None):
    """Write the registry and label taxonomy page. ``sections`` adds generated sections after
    the dimensions (``bh label docs`` passes the projected GitHub label table, bh-hrx2r); each is
    called with the loaded config and returns its markdown lines."""
    cfg = config.load()
    extra = [line for section in sections or () for line in section(cfg)]
    out = [
        *_docs_header(),
        *_docs_providers(cfg),
        *_docs_orgs(cfg),
        *_docs_excluded(cfg),
        *_docs_dimensions(cfg),
        *extra,
        *_docs_managed_hives(cfg),
    ]

    config.docs_path().parent.mkdir(parents=True, exist_ok=True)
    config.docs_path().write_text("\n".join(out) + "\n")
    typer.echo(f"wrote {config.docs_path()}")
