"""Canonical fleet/host ownership policy for configuration leaves."""

from __future__ import annotations

from collections.abc import Iterable

from ..contracts import iter_schema_fields

FLEET = "fleet"
HOST = "host"

HOST_PREFIXES: frozenset[str] = frozenset(
    {
        "worktrees.path",
        "otel",
        "work.identity",
        "work.validation_slots",
        "work.validation_priority",
        "work.validation_memory",
        "work.validation_disk",
        "work.agent_admission",
        "work.validation_uv_reclaim",
        # Which run-record store adapter THIS host reads validation runs through (bh-p65vt6):
        # the derived index is a host-local cache, so each frame opts in for itself.
        "work.validation_run_store",
        "work.validation_broker",
        # The host's fnox config path resolves every routing token_ref (routing ADR D1, D9); the
        # rest of `work.validation_routing` is fleet-owned and a host may only turn it off.
        "work.validation_routing.fnox_config",
        "work.dispatch.max_beads_per_session",
        "work.dispatch.auto_budget",
        "beads",
        "hq.path",
        "hq.remote",
        "hq.beadyard_id",
        "hq.authority_anchor",
        "hq.authority_mode",
        "hq.authority_expiry_recheck_s",
        "hq.route",
        "hq.session_via_port",
        "hq.session_dual_write",
        "hq.service_host",
        "hq.sql_guard",
        "hq.api",
        "hq.sql",
        "hq.release_catalog",
        "dolt",
        "git_workspace",
        "log",
        "doctor",
        "observaloop",
        "harness",
        "archive",
        "backup",
        "alerts",
        "metadata",
        "orca",
        "repowise",
        "hitch",
        "herdr",
        # Plugin authority is host-owned (tracker-adapter-plugin-adr.md C2/D4): a fleet push may
        # declare a store binding (`managed_repos`) but can never enable a plugin, a read or a
        # write. The canonical namespaces of the five legacy sections keep their legacy owner.
        "plugin_kernel",
        # External intake is host-owned too: a fleet push can never switch import on, and no
        # intake key can enable or pre-approve a tracker write (external-intake-module-adr.md 15).
        "intake",
        # A tracker pull's commit and re-pull are host-local policy; a fleet push can never turn
        # either on.
        "tracker_sync",
        # The backfill judge runs a host command that may spend API credit with a key from the
        # host's environment; a fleet push can never switch it on (backfill-platform-adr.md 4).
        "backfill",
        "plugins.tracker-github",
        # The XTDB BeadLog store (beadlog-format-adr.md A6): a fleet push can never point a host at
        # a node or switch the store on.
        "plugins.beadlog-xtdb",
        "plugins.herdr",
        "plugins.hitch",
        "plugins.observaloop",
        "plugins.orca",
        "plugins.repowise",
        "host.daemon",
        "host.frame_bridge",
        "host.frame",
        "host.frame_id",
        # The forward write path (bh-g7dlo): which primary hive servers THIS frame forwards to,
        # its own principal there, and whether it serves forwarders. Per frame, never fleet
        # truth (bh-hy2hp): a host file carrying it must not read as a fleet override.
        "host.forward",
        "host.instance_ref",
        "worktrees.allow_tmpfs",
        "worktrees.macos_root",
        "worktrees.macos_use_temp",
        "worktrees.max_live",
        "worktrees.ram_warn_gib",
        # Onboarding policy (bh-m2irb): whether THIS host adopts an existing store's identity.
        "hive.adopt_existing",
        "hive.adopt_probe_timeout",
        # Per-knob trust-profile overrides (bh-bc2rj): host-local, may only tighten.
        "hq.placement_mode",
        "hq.tenure",
        # Elected-tenure cache (bh-ofszz): host-local refresh interval and switch.
        "hq.tenure_refresh",
        "hq.tenure_cache",
        # HQ's own host-local Beads publish timer (bh-8fdm2h): an opt-in on the host that holds
        # HQ's store; a fleet push can never switch it on.
        "hq.sync",
        # Whether THIS frame's bump preflight may stand on the release push's proof of B instead
        # of R's (bh-er64ua, RX.6): host-local so the factory opts in without a fleet publish.
        "release.preflight_defers_to_push",
        # This frame's release lane (bh-7yqvzp): a frame-local hold of its own remote dispatches
        # while its release is in flight, so each frame opts out (or bounds it) on its own.
        "release.lane",
        # The attest keys this frame's `just release` runs itself before the push (bh-wzlj6i):
        # host-local CPU, chosen per frame.
        "release.local_confirm_keys",
        "release.lane_max_hold_seconds",
    }
)

FLEET_PREFIXES: frozenset[str] = frozenset(
    {
        "schema_version",
        "hq.mode",
        "hq.admission_policy",
        "hq.default_authority_mode",
        "hq.trust_profile",
        # The off-primary write policy (bh-sxhnq): a fleet default with per-hive overrides in
        # `managed_repos[].hive`; a host may still tighten `hive.write_policy` (allowlist below).
        "hive.write_policy",
        "hive.readiness_warning",
        "hive.readiness_window",
        # Batch bead sync (bh-midl0): a fleet default with per-hive overrides in
        # `managed_repos[].hive.sync`.
        "hive.sync",
        "delimiter",
        "providers",
        "orgs",
        "exclude",
        "dimensions",
        "passthrough",
        "managed_repos",
        "worktrees",
        "work",
        "release",
        "claude",
        "host",
    }
)

FLEET_HOST_OVERRIDE_ALLOWLIST: frozenset[str] = frozenset(
    # `hive.write_policy` in host.yaml is the bh-bc2rj host override: the trust-profile
    # resolution refuses it when it would loosen (beadhive.write_policy), so any value may sit.
    # `work.integration.mode` is its bh-ktyvw6 sibling: the host may only tighten it (shared ->
    # local); beadhive.integration_mode refuses a loosening value, so any value may sit.
    # The host value merges into cfg unchecked: only integration_mode.for_entry enforces
    # tighten-only, so consumers read the mode through it, never cfg["work"]["integration"].
    # `work.validation_routing.enabled` takes `false` only (routing ADR D1): a host may switch
    # routing off, never on, and never add, remove or reorder a backend. No trust key is here:
    # `work.validation_trust` is global-only (trust ADR section 8).
    {
        "worktrees.ephemeral",
        "hive.write_policy",
        "work.integration.mode",
        "work.validation_routing.enabled",
    }
)

#: Allow-listed fleet keys a host may only set to ``false`` (a one-way escape hatch).
HOST_OVERRIDE_FALSE_ONLY: frozenset[str] = frozenset(
    {"worktrees.ephemeral", "work.validation_routing.enabled"}
)

assert HOST_PREFIXES.isdisjoint(FLEET_PREFIXES), (
    "a prefix cannot be both fleet and host — fix HOST_PREFIXES/FLEET_PREFIXES"
)


def _prefix_match_len(path: str, prefixes: Iterable[str]) -> int:
    lengths = [
        len(prefix) for prefix in prefixes if path == prefix or path.startswith(prefix + ".")
    ]
    return max(lengths, default=-1)


def partition_of(
    path: str,
    *,
    host_prefixes: Iterable[str] = HOST_PREFIXES,
    fleet_prefixes: Iterable[str] = FLEET_PREFIXES,
) -> str | None:
    """Return the owner of *path*, preferring the longest matching prefix."""

    host_len = _prefix_match_len(path, host_prefixes)
    fleet_len = _prefix_match_len(path, fleet_prefixes)
    if host_len < 0 and fleet_len < 0:
        return None
    return HOST if host_len >= fleet_len else FLEET


def is_host_overridable(
    path: str, *, allowlist: Iterable[str] = FLEET_HOST_OVERRIDE_ALLOWLIST
) -> bool:
    """Return whether a fleet-owned path has an explicit host escape hatch."""

    return _prefix_match_len(path, allowlist) >= 0


def host_override_value_allowed(path: str, value: object) -> bool:
    """Return whether a host may set *value* for an allowlisted fleet key.

    ``worktrees.ephemeral`` is a one-way escape hatch: a host may retain
    persistent worktrees when the fleet default is ephemeral, but may not make
    itself more ephemeral than a fleet that requires persistence.
    ``work.validation_routing.enabled`` likewise: a host may switch routing off,
    never on (routing ADR D1).
    """

    if not is_host_overridable(path):
        return False
    return path not in HOST_OVERRIDE_FALSE_ONLY or value is False


def schema_leaf_paths() -> list[str]:
    """Return the canonical model's settable leaf paths."""

    paths = [field.path for field in iter_schema_fields() if "[]" not in field.path]
    # A branch is a dotted proper prefix of another path. Collected from each path's own
    # prefixes, linear in the paths instead of comparing every pair (bh-25fvb: 1.1M string
    # comparisons, about 0.3 s of every ``bh`` import, four times over).
    prefixes = {
        ".".join(parts[:end])
        for path in paths
        for parts in [path.split(".")]
        for end in range(1, len(parts))
    }
    return [path for path in paths if path not in prefixes]


FLEET_KEYS: frozenset[str] = frozenset(
    path for path in schema_leaf_paths() if partition_of(path) == FLEET
)
HOST_KEYS: frozenset[str] = frozenset(
    path for path in schema_leaf_paths() if partition_of(path) == HOST
)

__all__ = (
    "FLEET",
    "FLEET_HOST_OVERRIDE_ALLOWLIST",
    "FLEET_KEYS",
    "FLEET_PREFIXES",
    "HOST",
    "HOST_KEYS",
    "HOST_OVERRIDE_FALSE_ONLY",
    "HOST_PREFIXES",
    "host_override_value_allowed",
    "is_host_overridable",
    "partition_of",
    "schema_leaf_paths",
)
