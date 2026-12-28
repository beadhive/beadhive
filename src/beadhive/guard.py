"""ws-layer write-guard for bd verbs forwarded through the hub and the `ws bd` passthrough.

bd has no notion of *where* it is safe to write, so ws gates two footguns bd will not protect
against itself:

  1. `ws hub bd create` (any mutating verb) mints a bead in the hub's READ cache — stranded as a
     permanent orphan. bd repo sync is ADDITIVE (empirically verified,):
     it imports source-hive beads alongside native ones, so a hub-native bead is *never* auto-wiped
     — it persists indefinitely with no source-hive home and no AGF workflow. The hub is a read-only
     cross-hive aggregate; only read verbs make sense there. We **allowlist** reads (simpler and
     safer than chasing a denylist of writes).

     Exception — hq-native (control-plane) writes: when the Factory HQ store IS the aggregate,
     writes that target an existing hq-prefixed bead (e.g. ``bd update hq-123``) are canonical
     control-plane operations and are explicitly allowed. A product-hive bead written directly into
     the aggregate (e.g. ``bd update bc-123`` via ``ws hub bd``) is still refused — that footgun
     stands regardless of additive-sync. The allowlist is extended, not flipped to a denylist.

  2. a GitHub push or sync (`bd github push`, `bd github sync`) would send local beads to an
     upstream project — bd has no sync-eligibility filter, so a broad sync leaks everything. The
     passthrough sends nothing to GitHub for any seat; the one door is `bh contrib publish`, the
     `contributor` seat's job behind a human publication gate (bh-iumi37). Other trackers are not
     guarded.

The guard is a thin gate over beads-native primitives: it decides *whether* a bd invocation is
allowed, and never reimplements bd behavior.
"""

from __future__ import annotations

import contextvars
import importlib
import re
import threading
import time
from contextvars import ContextVar
from pathlib import Path

import typer

from . import config
from .adapters import bd_store_selectors

# Read verbs safe to run against the hub cache (and any read-only aggregate).
READ_VERBS = frozenset({"list", "ready", "show", "stats", "search"})

# The HYDRATION verb — `bd repo add` / `bd repo list` / `bd repo sync`, the multi-repo machinery
# that BUILDS the hub by reading each hive's derived `.beads/issues.jsonl` one-way. It is how the
# aggregate exists at all, so it passes the hub guard even though it mutates the store. It cannot
# strand a bead: nothing it writes originates here, every row it lands carries its source hive's
# prefix, and the next `bh sync` reproduces all of it from the hives' own remotes.
HYDRATION_VERBS = frozenset({"repo"})

#: The trackers the passthrough sends nothing to, each with the flag that keeps its ``sync``
#: pull-only, or "" to admit no ``sync``: GitHub's way to pull is ``bd github pull``. A tracker
#: not listed here passes untouched; one line adds it (``"jira": "--pull"``).
_GATED_TRACKERS = {"github": ""}
#: The tracker subcommands that send no bead upstream. Any other word there, or a flag, is
#: refused: cobra reads an unknown flag's next token as its value and runs what follows.
_TRACKER_SAFE_SUBVERBS = frozenset(
    {"pull", "status", "repos", "projects", "teams", "connect", "init"}
)
#: What may stand beside the pull flag: switches only, so none can swallow it as its value.
_PULL_SYNC_SWITCHES = frozenset(
    {
        "--dry-run",
        "--relations",
        "--pull-if-stale",
        "--prefer-local",
        "--prefer-newer",
        *(f"--prefer-{name}" for name in ("github", "gitlab", "jira", "linear", "ado", "notion")),
    }
)

# Seat convention (mirrors work.py `_guard_seat`): only a contributor seat may publish upstream.
_CONTRIB_PREFIX = "contrib/"

# Assurance plane (roles/RBAC matrix §2.3, bead .33): a `security:*` gate — secret-scan / SBOM /
# policy-as-code — is opened alongside the review gate and blocks the merge in PARALLEL with review
# (the generic open-gate check already refuses a merge while ANY gate naming the bead is open, so a
# change lands only when BOTH the review AND the security gate clear). Only a **warden** seat may
# RESOLVE a security gate; that seat policy lives with `bh work approve` in `beadhive_core.review`
# (bh-bwnys.1). A security gate is identified by a `security:` marker in its bd-gate reason
# (parallel to how the review gate is matched on `reason: review`).
SECURITY_GATE_MARKER = "security:"

# Release plane (bh-k2j8): a `release-hold:` gate holds a `release:breaking` bead out of the current
# release window — filed at planning time when `release.enforce_hold` is on (plan.py), classified
# `release-hold` by `work_logic._gate_kind`, and (like every open gate) blocking the merge. Only a
# **releaser** seat may RESOLVE it (enforced by `beadhive_core.review`). Advisory ordering
# (release_order.py) is the soft counterpart; this gate is the hard one.
RELEASE_HOLD_GATE_MARKER = "release-hold:"


def _gate_is(gate, kind: str) -> bool:
    """Ask the one gate classifier (:mod:`beadhive_core.gates`). The holds are tested in order,
    security first, so a gate carrying two markers is only the stricter one."""
    if not isinstance(gate, dict):
        return False
    return kind == importlib.import_module("beadhive_core.gates").classify_gate(
        str(gate.get("description") or ""), reason=str(gate.get("reason") or "")
    )


def is_release_hold_gate(gate) -> bool:
    """True when a bd gate dict is a `release-hold:` gate — matched on the `release-hold:` marker in
    its reason/description (parallel to `is_security_gate`). Tolerant of the two bd shapes: a
    top-level `reason` field and the `reason: …` tail in `description`."""
    return _gate_is(gate, "release-hold")


# Intake plane (external-intake-module-adr.md section 7): an `intake-hold:` gate holds a bound
# report out of `bd ready` for the life of its delivery. Classified `intake-hold` by
# `work_logic._gate_kind`. NO seat resolves it through `bh work approve` (enforced by
# `beadhive_core.review`); only the intake module's held close resolves it, as bookkeeping.
INTAKE_HOLD_GATE_MARKER = "intake-hold:"


def is_intake_hold_gate(gate) -> bool:
    """True when a bd gate dict is an `intake-hold:` gate — matched on the `intake-hold:` marker in
    its reason/description (parallel to `is_release_hold_gate`). Tolerant of the two bd shapes: a
    top-level `reason` field and the `reason: …` tail in `description`."""
    return _gate_is(gate, "intake-hold")


def is_security_gate(gate) -> bool:
    """True when a bd gate dict is an Assurance `security:*` gate — matched on the `security:`
    marker in its reason/description (parallel to the review gate's `reason: review`). Tolerant of
    the two bd shapes: a top-level `reason` field and the `reason: …` tail in `description`."""
    return _gate_is(gate, "security")


# Control-plane HQ-registry write partitioning (roles/RBAC matrix §2.1, bead .36). The Head Office
# registry (~/.ws/config.yaml) is partitioned by control seat: supervisor (super/) -> policy;
# director (dir/) -> fleet/managed_repos membership; custodian (cust/) -> hive config; controller
# (ctrl/) -> READ ONLY. The supervisor is org-root and, per the §2.1 collapse path, may write every
# partition (a single-hive factory runs just the supervisor, absorbing the other scopes).
_SUPERVISOR_PREFIX = "super/"
_DIRECTOR_PREFIX = "dir/"
_CUSTODIAN_PREFIX = "cust/"
_CONTROLLER_PREFIX = "ctrl/"

HQ_POLICY = "policy"
HQ_FLEET = "fleet"
HQ_HIVE_CONFIG = "hive-config"

# partition -> the control seat prefix that owns it (supervisor is handled separately as org-root).
_HQ_PARTITION_OWNER = {
    HQ_POLICY: _SUPERVISOR_PREFIX,
    HQ_FLEET: _DIRECTOR_PREFIX,
    HQ_HIVE_CONFIG: _CUSTODIAN_PREFIX,
}

# top-level config section -> HQ partition. Fleet membership and fleet-wide governance/policy are
# called out; everything else (per-hive work/otel/dolt/… knobs) is hive config (custodian's scope).
_HQ_SECTION_PARTITION = {
    "managed_repos": HQ_FLEET,
    "orgs": HQ_POLICY,
    "providers": HQ_POLICY,
    "dimensions": HQ_POLICY,
    "exclude": HQ_POLICY,
    "passthrough": HQ_POLICY,
}


def is_controller(actor: str) -> bool:
    """Whether `actor` names a controller seat (ctrl/<name>) — the read-only Control-plane seat
    that observes factory telemetry and never mutates the HQ registry."""
    return actor.startswith(_CONTROLLER_PREFIX)


def _control_prefix(actor: str) -> str:
    """The control-seat prefix `actor` carries (super//dir//cust//ctrl/), or '' for a non-control
    identity (a developer/dispatcher/human — not bound by the control-plane partitioning)."""
    for pfx in (_SUPERVISOR_PREFIX, _DIRECTOR_PREFIX, _CUSTODIAN_PREFIX, _CONTROLLER_PREFIX):
        if actor.startswith(pfx):
            return pfx
    return ""


def hq_partition_of_section(section: str) -> str:
    """The HQ-registry partition a top-level config `section` belongs to; unknown/per-hive
    sections default to hive config (the custodian's scope)."""
    return _HQ_SECTION_PARTITION.get(section, HQ_HIVE_CONFIG)


def guard_controller_readonly(actor: str) -> None:
    """Hard rule (§2.1): the controller (ctrl/) is READ-ONLY over the HQ registry — it observes
    factory telemetry and never mutates the registry, so any HQ-registry write by a controller is
    denied. No-op for every other identity. Raises `typer.Exit(1)` on a controller write."""
    if not is_controller(actor):
        return
    typer.echo(
        f"✗ HQ-registry write denied for {actor!r} — the controller seat (ctrl/) is READ-ONLY "
        "(factory telemetry only, no registry mutation) per the control-plane partitioning (§2.1).",
        err=True,
    )
    raise typer.Exit(1)


def guard_hq_registry_write(partition: str, actor: str) -> None:
    """Control-plane RBAC (§2.1): a write to an HQ-registry `partition` is allowed only for the
    owning control seat (policy->supervisor, fleet->director, hive-config->custodian); the
    supervisor may write any partition (org-root / collapse path). The controller (ctrl/) is denied
    (hard, read-only). A mismatched control seat is WARNED (soft — the non-controller control seats
    are advisory) but allowed. A non-control identity (human/developer/dispatcher) is exempt."""
    guard_controller_readonly(actor)  # hard: the controller never writes
    prefix = _control_prefix(actor)
    if not prefix or prefix == _SUPERVISOR_PREFIX:
        return  # non-control identity (exempt) or supervisor (org-root, writes every partition)
    owner = _HQ_PARTITION_OWNER.get(partition, "")
    if prefix == owner:
        return
    from . import log  # lazy: keep guard free of the log import at load

    log.get_logger(__name__).warning(
        "hq_registry_partition_violation",
        actor=actor,
        partition=partition,
        owner=owner or "?",
        reason="control-plane HQ-registry write outside the seat's partition (§2.1)",
    )


# ---- multi-host exclusive primary (bh-ytbb.9) -----------------------------------------------
# The write gate for the multi-host model (docs/design/multi-host-model-adr.md, Decision 2 +
# Amendment 1): only the host holding a hive's **host lease** may run the write verbs.
#
# "Gate writes, never reads" is the ADR's rule and it is absolute here: `ready`, `list`, `show`,
# `brief` and `sync` are never routed through this function at all. Looking is always safe.
#
# The gated set is `bh work assign|claim|submit|merge` AND — the non-obvious, most important one
# — `bh plan file`. Creating children under a shared parent is *literally* the beads#4796
# trigger: two hosts each running `bd create --parent <epic>` before syncing allocate the SAME
# child id, and the next pull hits an add/add PK collision plus a both-changed `child_counters`
# conflict. Neither auto-resolves; sync blocks indefinitely. Planning from a follower is the
# known-broken path, not an edge case.
#
# This refusal is deliberately made STRUCTURALLY DISTINCT from every other failure a write verb
# can produce — in particular from bd's own post-merge close failure ("cannot close: assignee is
# dev/X, actor is <human>", bh-r8el), which shares the merge verb but nothing else. See
# `PRIMARY_REFUSAL_MARKER` and tests/test_guard_primary.py.
PRIMARY_REFUSAL_MARKER = "not the primary for"

# Verbs that MUST NOT be gated, kept as data so the "reads are never gated" rule is inspectable
# rather than implicit in which call sites happen to call guard_primary (asserted by test).
UNGATED_READ_VERBS = frozenset({"ready", "list", "show", "brief", "sync", "issue", "review"})


# Where the refused decision's lease VALUE came from. Load-bearing, not decoration (bh-sks7f):
# the cached read is the whole point of Amendment 1 §4, but a refusal that prints a cached
# holder as bare fact told an operator to "run the write on the host named above" when that host
# had been wiped hours earlier. The refusal now always says which it read.
SOURCE_HQ = "a fresh read of HQ just now"
SOURCE_CACHED = "the CACHED host lease in this host's HQ clone"
SOURCE_CACHED_OFFLINE = (
    "the CACHED host lease in this host's HQ clone — HQ could not be reached to refresh it, so "
    "it may be out of date"
)


def _refresh_expired(prefix: str, lease):
    """``(lease, source)`` a refusal should be decided from: an EXPIRED cached lease is re-read
    from HQ first and the local cache healed, a live one is returned untouched.

    Why only the expired leg. A live cached lease naming another host IS the split-brain window
    and must fail closed locally, offline, with no round trip — that is Amendment 1 §4 and the
    hot path. An EXPIRED one is the opposite case: the ADR's own model says "reassignment is
    lazy: the next host that wants the hive sees an expired lease", and until bh-sks7f nothing
    implemented that leg — the cache's only writer is this host's own won CAS, so a lease that
    moved on stayed invisible here forever. Re-reading costs one round trip on a path that was
    about to refuse anyway.

    ``lease is None`` in the result means HQ holds no lease at all — never adopted, nothing to
    gate."""
    if not lease.is_expired():
        return lease, SOURCE_CACHED

    from . import gitref, host_lease  # lazy: keep guard import-light + cycle-free

    try:
        return host_lease.refresh_cached("origin", prefix, cwd=config.hq_dir()), SOURCE_HQ
    except gitref.RemoteUnreachable:
        return lease, SOURCE_CACHED_OFFLINE


def _primary_refusal(hive_label: str, lease, source: str = SOURCE_CACHED) -> str:
    """The refusal text for a gated verb on a hive this host does not hold.

    Names the current holder and its expiry, because "you are not primary" without them leaves
    an operator with no next action — and names `source`, because those values can come from a
    cache this host has no other way to refresh. `lease` is a `host_lease.HostLease` or None.

    The remedy is split on whether anything actually holds the lease, so it is always
    actionable: a lapsed/absent lease is taken over HERE, and only a LIVE foreign lease can
    honestly say "run it on that host"."""
    free = lease is None or lease.is_tombstone or lease.is_expired()
    if lease is None or lease.is_tombstone:
        held = "nobody currently holds it (the host lease is released or was never taken)"
    elif free:
        held = (
            f"its last holder was {lease.describe()} — that lease has EXPIRED, so nobody holds it"
        )
    else:
        held = f"held by {lease.describe()}"
    remedy = (
        f"  Adopt this hive on THIS host to become primary:\n"
        f"      {config.BINARY_ALIAS} host adopt {hive_label}"
        if free
        else "  Adopt this hive on THIS host once that lease lapses, or run the write on the "
        "host named above."
    )
    return (
        f"✗ this host is {PRIMARY_REFUSAL_MARKER} {hive_label} — {held}.\n"
        f"  Writes (assign/claim/submit/merge, and `{config.BINARY_ALIAS} plan file`) are "
        f"restricted to the primary host; reads (ready/list/show/brief/sync) work from "
        f"anywhere.\n"
        f"  Decided from {source}.\n"
        f"{remedy}"
        f"{'' if free else _holder_status(hive_label, lease.host_id)}"
    )


#: Wall-clock bound on the refusal path's HQ status read (bh-uhfec review). The Git binding's
#: read is an `ls-remote` plus a `fetch` against the HQ remote, each with its own long timeout,
#: so on an offline host (or in the prepush hook) an unbounded read stalled a refusal 30-60s or
#: more per hive. A read that misses the bound reads as ``unknown``.
HOLDER_STATUS_DEADLINE_S = 5.0
#: After a read misses its deadline, later refusals in this process skip the read for this long:
#: a fan-out over N hives on an offline host pays one deadline, not N.
HOLDER_STATUS_BACKOFF_S = 60.0
_holder_status_skip_until = 0.0  # monotonic; module state, reset by tests


def _bounded_status(read, unknown, *, deadline_s=None, clock=time.monotonic):
    """``read()`` if it returns within `deadline_s` (default :data:`HOLDER_STATUS_DEADLINE_S`),
    else ``unknown()`` — and ``unknown()`` too when `read` raises, or while a previous miss's
    backoff is in force. The read runs on a daemon thread so the refusal never waits on it past
    the bound; a missed read is abandoned (its transport subprocess ends on its own timeout and
    dies with the process). Message-only: it never changes a decision already made."""
    global _holder_status_skip_until
    if clock() < _holder_status_skip_until:
        return unknown()
    box: list = []
    context = contextvars.copy_context()

    def run() -> None:
        try:
            box.append(context.run(read))
        except Exception:  # noqa: BLE001 - a status line for a refusal; never fails it
            pass

    worker = threading.Thread(target=run, name="bh-refusal-hq-status", daemon=True)
    worker.start()
    worker.join(HOLDER_STATUS_DEADLINE_S if deadline_s is None else deadline_s)
    if worker.is_alive():
        _holder_status_skip_until = clock() + HOLDER_STATUS_BACKOFF_S
        return unknown()
    return box[0] if box else unknown()


def _holder_status(prefix: str, holder: str) -> str:
    """The refusal's account of the holder named by the fence (bh-uhfec): its incarnation's
    state in the HQ authority (active, retired or unknown), when it was last seen, and the verb
    that recovers a hive held in that state — so an operator can tell a live writer from a
    retired incarnation whose home is gone, and is not sent to an adopt that cannot work.

    Read ONLY on the refusal path, after the decision was made from local data; it never
    changes the decision. Best-effort and BOUNDED (:func:`_bounded_status`): an unreadable or
    slow authority reads as ``unknown``."""
    from . import frame_eligibility, writer_placement  # lazy: keep guard import-light

    if not holder:
        return ""
    status = _bounded_status(
        lambda: writer_placement.incarnation_status(
            holder, plane=lambda: frame_eligibility.authority_plane(config.hq_dir())
        ),
        lambda: writer_placement.IncarnationStatus(host_id=holder),
    )
    return (
        f"\n  The writer: {status.describe()}.\n"
        f"  Recovery for {'an' if status.category[0] in 'aeiou' else 'a'} {status.category} "
        "writer: "
        f"{writer_placement.recovery(prefix, status, new_holder='this host')}."
    )


def _not_primary(prefix: str, this_host: str, lease, *, verb: str, reason: str) -> str:
    """The shared not-held branch of :func:`guard_primary` and :func:`bd_write_refusal`: refresh
    a stale cache, log the escalation, and return the refusal text — or ``""`` to ALLOW, when
    the refresh proves HQ holds no lease at all or that this host holds it after all."""
    lease, source = _refresh_expired(prefix, lease)
    if lease is None or lease.held_by(this_host):
        return ""  # the cache was stale in this host's favour; the refresh just healed it

    from . import log  # lazy: keep guard free of the log import at load

    log.get_logger(__name__).warning(
        "primary_guard_refused",
        hive_prefix=prefix,
        verb=verb or "?",
        holder=lease.host_id or "",
        expires_at=lease.expires_at,
        lease_source=source,
        reason=reason,
    )
    return _primary_refusal(prefix, lease, source)


def primary_state(hive: str = "", *, cfg=None, hive_dir=None, entry=None):
    """``(prefix, this_host_id, lease)`` for `hive`, or ``None`` when the multi-host model is
    simply not in force for this call.

    The ONE resolution of "which hive, which host, which generation", shared by
    :func:`guard_primary` (does this host hold it?) and :func:`live_epoch` (which generation is
    in force?) so the two can never disagree about what they are reading.

    ``None`` — meaning *nothing to gate, allow* — covers every case where the question is not
    answerable or not applicable, each of which was an early ``return`` in ``guard_primary``
    before this was extracted:

      * the hive doesn't resolve (not this guard's error to raise);
      * the resolved dir isn't a registered hive / has no prefix (nothing holds a lease);
      * this host has no HQ clone (no lease store ⇒ nothing was ever adopted);
      * no lease is cached for the prefix (never adopted: single-host default).

    Reads the **cached** lease only — the local ``refs/bh/lease/<prefix>`` in this host's HQ
    clone, never HQ over the network (Amendment 1 §4; see :func:`guard_primary`).

    Two optional escape hatches for callers that already know more than a bare `hive` id can
    express — both bh-ytbb.12, which needs this same resolution from callers that are NOT a
    `bh work` verb dispatch and so have no ambient cwd to resolve against:

      * `hive_dir` — an explicit hive directory, skipping `registry.hive_dir_for`'s cwd-based
        resolution. The pre-push git hook's use case: it runs from wherever git happens to
        invoke it (a hive's own checkout, or — for the embedded Dolt engine's default storage
        shape — a git-transport bare repo nested under `.beads/`, which is neither a
        registered hive nor under the caller's cwd), and the hive dir is baked into the hook
        script at install time instead.
      * `entry` — an already-resolved `managed_repos` entry, skipping BOTH `hive_dir_for` and
        `entry_for_dir`. `bh doctor`'s per-hive warnings loop already has the entry in hand;
        re-deriving it from a directory would be redundant work for a call site that iterates
        every registered hive."""
    from . import host, host_lease, registry  # lazy: keep guard import-light + cycle-free

    cfg = cfg if cfg is not None else config.load()
    if entry is None:
        try:
            resolved_dir = hive_dir if hive_dir is not None else registry.hive_dir_for(cfg, hive)
            entry = registry.entry_for_dir(cfg, resolved_dir) or {}
        except Exception:  # noqa: BLE001 — an unresolvable hive is not this guard's error to raise
            return None
    prefix = str(entry.get("prefix") or "")
    if not prefix:
        return None  # a hive nowhere / unregistered dir: nothing to hold a lease on

    hq_dir = config.hq_dir()
    if not (hq_dir / ".git").exists():
        return None  # no HQ clone on this host -> no lease store -> nothing has been adopted

    lease = host_lease.read_cached(prefix, cwd=hq_dir)
    if lease is None:
        return None  # never adopted: single-host default, unchanged behavior

    try:
        this_host = host.host_id()
    except FileNotFoundError:
        this_host = ""  # no minted identity: cannot be the holder of anything

    return prefix, this_host, lease


# ---- the clock-free writer gate on cut-over hives (bh-12hev, ADR §4) ------------------------
# On a hive whose data carries ``bh_writer`` (cut over to the in-data epoch fence) the question
# "may this frame write?" is answered by the LOCAL ``bh_writer`` row alone: no wall clock, no HQ
# read, no frame-authority lookup. "Time triggers reassignment; it never gates a write" — an
# established writer keeps writing indefinitely while HQ is unreachable, and a superseded one is
# stopped by the data (the adopt bump it syncs, and the fence triggers on every push), not by a
# cached expiry. The adapter that reads ``bh_writer`` is the M1 seam
# (:func:`beadhive.fence_data_port.fence_data_for`); until one is registered every hive answers
# "not cut over" and the legacy gate below runs unchanged — dormant until data switches it on.

WRITER_REFUSAL_SOURCE = "this host's LOCAL copy of the hive's bh_writer (the in-data fence)"


class WriterUnreadable(RuntimeError):
    """The hive's in-data fence adapter is registered but its local ``bh_writer`` could not be
    read. Fail closed: the hive may be cut over, and only the data can say who writes."""


def writer_state(hive: str = "", *, cfg=None, hive_dir=None, entry=None):
    """``(prefix, this_frame, WriterRow)`` when `hive` is cut over, else ``None``.

    ``None`` (legacy model, use :func:`primary_state`) covers: an unresolvable or unregistered
    hive, no registered in-data fence adapter for it, and an adapter whose local ``bh_writer``
    does not exist (the hive's data has not been cut over). Purely local — the adapter's
    :meth:`~beadhive_hq_storage.HiveFence.writer` reads local ``main``, never the remote.
    `hive_dir` / `entry` mirror :func:`primary_state`'s escape hatches.

    Raises :class:`WriterUnreadable` when an adapter exists but its read fails."""
    from . import fence_data_port, host, registry  # lazy: keep guard import-light + cycle-free

    cfg = cfg if cfg is not None else config.load()
    try:
        directory = hive_dir if hive_dir is not None else registry.hive_dir_for(cfg, hive)
        if entry is None:
            entry = registry.entry_for_dir(cfg, directory) or {}
    except Exception:  # noqa: BLE001 — an unresolvable hive is not this guard's error to raise
        return None
    prefix = str(entry.get("prefix") or "")
    if not prefix or directory is None:
        return None
    data = fence_data_port.fence_data_for(prefix, directory)
    if data is None:
        return None  # no in-data fence adapter: legacy model (dormant default)
    try:
        writer = data.writer()
    except Exception as exc:  # noqa: BLE001 — any adapter failure fails closed, named
        raise WriterUnreadable(f"{prefix}: cannot read the local bh_writer: {exc}") from exc
    if writer is None:
        return None  # the data carries no bh_writer: not cut over
    try:
        this_frame = host.host_id()
    except FileNotFoundError:
        this_frame = ""  # no minted identity: cannot be the writer
    return prefix, this_frame, writer


def _writer_refusal_text(prefix: str, this_frame: str, writer) -> str:
    """The refusal for a write on a cut-over hive whose local ``bh_writer`` names another frame.
    Same marker as the lease refusal (:data:`PRIMARY_REFUSAL_MARKER`) so callers and operators
    keep one predicate; the source line says it was decided from data, not from a lease."""
    return (
        f"✗ this host is {PRIMARY_REFUSAL_MARKER} {prefix} — the hive's writer is "
        f"{writer.frame or '?'} at epoch {writer.epoch} (this frame: {this_frame or '?'}).\n"
        f"  Writes (assign/claim/submit/merge, and `{config.BINARY_ALIAS} plan file`) are "
        f"restricted to the writer frame; reads (ready/list/show/brief/sync) work from "
        f"anywhere.\n"
        f"  Decided from {WRITER_REFUSAL_SOURCE} alone — no clock and no HQ read; the writer "
        f"status below is read from HQ after the decision, bounded, and never changes it.\n"
        f"  Run the write on the writer frame, or have placement moved to THIS frame and adopt "
        f"here:\n"
        f"      {config.BINARY_ALIAS} host adopt {prefix}"
        f"{_holder_status(prefix, writer.frame)}"
    )


def writer_refusal(state) -> str:
    """``""`` to allow, else the refusal text, for a cut-over `state` from :func:`writer_state`."""
    prefix, this_frame, writer = state
    if this_frame and writer.frame == this_frame:
        return ""
    from . import log  # lazy: keep guard free of the log import at load

    log.get_logger(__name__).warning(
        "writer_guard_refused",
        hive_prefix=prefix,
        writer=writer.frame,
        writer_epoch=writer.epoch,
        frame=this_frame,
    )
    return _writer_refusal_text(prefix, this_frame, writer)


# ---- forwarded checkouts (bh-7yuny, bh-hy2hp, bh-0tjiq) -----------------------------------
# A checkout this frame forwards (`bh hive forward point`, docs/FORWARD-WRITE-PATH.md) runs every
# bd that bh starts against the CURRENT PRIMARY's hive server: the write is granted, fenced and
# marked there, under the primary's guard trigger and at the primary's epoch. The local gates
# below ask a different question, "may THIS frame write its OWN copy?", and on a forwarder the
# answer is always no (its replica's bh_writer names the primary), so asking it refused every
# forwarded claim with a verdict about data the write never touches. A forwarded checkout is
# therefore decided by its marker instead of the local writer / lease gate: `forwarding` allows
# (the primary decides), `refused` fails closed, exactly as the engine refuses to run bd for it.
# Placement, the preflight and the per-frame account grants decide where the write may land.
# This frame's own eligibility for the capability still applies (bh-sfp9o.6,
# :func:`forwarder_eligibility_refusal`): forwarding never lets a frame skip a check it would
# face on its own copy.


def forward_marker(hive: str = "", *, cfg=None, hive_dir=None):
    """The forward marker of `hive`'s checkout (re-pointed first when the cached placement
    moved, as the engine does before any bd), or ``None`` when the checkout is not forwarded.

    `hive_dir` skips the registry resolution; with neither, the process cwd's checkout is used,
    which is where the passthrough's cwd-mode bd runs.

    ``None`` too when the hive's write policy is not ``forward`` (bh-sxhnq): ``open`` never
    forwards and ``fenced`` writes on the writer frame only, so the marker decides nothing and
    the writer gate below runs instead (:func:`beadhive.write_policy.ignores_forwarding`)."""
    from pathlib import Path

    from . import registry  # lazy: keep guard import-light + cycle-free

    # Resolved by name, as the engine resolves it: the forward module stays out of guard's
    # (legacy) import cycle with config.
    hive_forward = importlib.import_module("beadhive.hive_forward")

    directory = hive_dir
    if directory is None:
        try:
            directory = registry.hive_dir_for(cfg if cfg is not None else config.load(), hive)
        except Exception:  # noqa: BLE001 — an unresolvable hive is not this guard's error
            directory = None
        if directory is None:
            if hive:
                return None
            directory = Path.cwd()
    if hive_forward.read_marker(directory) is None:
        return None
    if importlib.import_module("beadhive.write_policy").ignores_forwarding(directory, cfg):
        return None
    try:
        return hive_forward.ensure_current(directory)
    except hive_forward.ForwardError:
        return hive_forward.read_marker(directory)


def forward_refusal(marker) -> str:
    """``""`` to allow a write in a forwarded checkout (the primary's guard decides it), else
    the fail-closed refusal for a checkout whose forwarding is refused."""
    if marker.state == "forwarding":
        return ""
    return (
        f"✗ {marker.prefix}: this checkout forwards its bead writes to the hive's primary, and "
        f"forwarding is refused ({marker.reason or 'no reason recorded'}).\n"
        f"  Re-point it once the primary is reachable and current:\n"
        f"      {config.BINARY_ALIAS} hive forward point {marker.prefix}\n"
        f"  or stop forwarding to write this frame's own copy (only the writer frame may):\n"
        f"      {config.BINARY_ALIAS} hive forward stop {marker.prefix}"
    )


def forwarder_eligibility_refusal(capability: str, hive: str = "", *, cfg=None, hive_dir=None):
    """``""`` when THIS frame may exercise `capability` through a forwarded checkout, else the
    refusal text (bh-sfp9o.6).

    The forward marker replaces only the LOCAL writer, lease and primary gate (the write runs on
    the primary, under its guard; bh-7yuny). The forwarder's own frame eligibility still applies,
    narrowed to `capability` exactly as on every other path: ``claim``, ``execute`` and
    ``publish`` keep main's full checks with no trust profile, ``author`` its narrowed row
    (identity, admission, cordon, ...). The lease-holder half of
    :func:`beadhive.frame_eligibility.require_intake` is deliberately not asked: a forwarder
    never holds the hive's lease.

    An unbound legacy host (no decision) takes main's local-only owner rule (bh-sj2bf R5) as
    :func:`_admit_primary` does, when called the way it calls (`hive_dir` ``None``); that rule
    echoes its refusal and raises ``typer.Exit(1)``. The passthrough (`hive_dir` set) skips it,
    as main's passthrough does."""
    from . import frame_eligibility

    try:
        decision = frame_eligibility.require_local(
            hive, cfg=cfg, hive_dir=hive_dir, capability=capability
        )
    except frame_eligibility.EligibilityError as exc:
        return str(exc)
    if decision is None and hive_dir is None:
        _refuse_local_only_legacy(hive, cfg)
    return ""


def _forwarded_store_refusal(marker, what: str) -> str:
    return (
        f"✗ {marker.prefix}: `{config.BINARY_ALIAS} bd {what}` is refused in a forwarded "
        f"checkout — the hive's primary ({marker.frame or '?'}) owns and publishes its store; "
        "forwarded writes ride its next managed push. Run it on the primary."
    )


def _renew_liveness_hint(prefix: str, this_host: str, cfg) -> None:
    """Best-effort liveness renewal of a legacy hive's lease from a write-verb boundary.

    Never raises: expiry never gates a write (bh-12hev), so a failed renewal is only logged."""
    from . import host_lease, log  # lazy: keep guard import-light + cycle-free

    try:
        host_lease.renew_if_due(
            "origin",
            prefix,
            host_id=this_host,
            cwd=config.hq_dir(),  # same resolution primary_state() used to reach this lease
            ttl=config.host_lease_ttl(cfg),
            renew_interval=config.host_lease_renew_interval(cfg),
        )
    except Exception as exc:  # noqa: BLE001 - a liveness hint never refuses a write
        log.get_logger(__name__).warning(
            "guard_lease_liveness_renewal_failed",
            hive_prefix=prefix,
            host_id=this_host,
            error_type=type(exc).__name__,
            error=str(exc),
        )


def guard_capability(capability: str, hive: str = "", *, cfg=None, verb: str = ""):
    """The one gate in front of every bh write verb: may this host exercise `capability` on
    `hive` now? (trust-profiles ADR section 1, bh-b3ebg)

    `capability` is one of :data:`beadhive.capabilities.WRITE_CAPABILITIES` — ``author``,
    ``claim``, ``execute`` or ``publish``. Each verb names exactly one. The layers run in the
    same order for every capability (forward marker, in-data writer fence, frame eligibility,
    hive lease; see :func:`guard_primary`), and only frame eligibility depends on the
    capability: it consults the predicates the capability lists and nothing else, so a host
    whose heartbeat is stale or whose dispatch is disabled can still ``author`` while
    ``execute`` and ``publish`` refuse. ``claim`` is narrowed the same way only under a trust
    profile that grants it (``open``, ``trusted``); with no profile it keeps main's full checks
    (:attr:`beadhive.frame_eligibility.EligibilityDecision.full_intake`, bh-sfp9o.6).
    Where the write may land is the hive's write policy
    (:mod:`beadhive.write_policy`, bh-sxhnq): ``fenced`` — the writer frame or lease holder
    only; ``forward`` — a forwarded checkout's marker decides on the primary; ``open`` — a
    non-writer may ``author`` and ``claim`` on its own replica (published to
    ``refs/dolt/frame/<id>``, one readiness warning per command), while ``publish`` and
    ``execute`` stay with the writer — unless the hive runs ``work.integration.mode: shared``
    (:mod:`beadhive.integration_mode`, bh-ktyvw6): then the non-writer also holds ``execute``,
    and ``publish`` for the git verbs (``work submit``, ``work merge``, ``work finish``) only,
    and for every capability it holds is asked its frame's eligibility but never a lease held by
    another frame (:func:`shared_integration`). `verb` names the command in the log line and
    the readiness warning, and decides nothing except that ``publish`` case — which only this
    explicit ask grants: :func:`guard_primary` (and :func:`primary_epoch`, the intake lock's
    check) never does, so the intake outbox and the merge milestone stay with the writer.

    ``place`` (``bh host lease adopt``) is not a bead write: a host asks for it precisely
    because it does not hold the hive, so it takes :func:`beadhive.self_placement.guard_place`
    — the trust profile's placement knob — instead, and returns its
    :class:`beadhive.self_placement.Decision`.

    Raises ``typer.Exit(1)`` on refusal, like every other guard here; raises
    :class:`beadhive.capabilities.UnknownCapability` for any other name that is not a write
    capability (``admin`` is decided by HQ's own write access)."""
    from . import capabilities

    if capability == capabilities.PLACE:
        if _PLACE_GUARD is None:
            raise capabilities.UnknownCapability(
                "the place check is not registered (import beadhive.self_placement)"
            )
        return _PLACE_GUARD(hive, cfg=cfg, verb=verb)
    _guard_write(_write_capability(capability), hive, cfg=cfg, verb=verb, explicit=True)
    return None


#: The ``place`` check (:func:`beadhive.self_placement.guard_place`), registered by that module
#: when it is imported: placement reads the trust profile, HQ placement and the holder's session,
#: and the guard must not import those (they import config, which imports the guard).
_PLACE_GUARD = None


def register_place_guard(check) -> None:
    """Register the ``place`` check :func:`guard_capability` delegates to (bh-vl0r3)."""
    global _PLACE_GUARD
    _PLACE_GUARD = check


def require_capability(capability: str, hive: str = "", *, cfg=None, hive_dir=None):
    """The in-process recheck adjacent to a write (a claim, a lease renewal), for one
    capability: frame eligibility narrowed to `capability`, then the hive lease.

    Raises :class:`beadhive.frame_eligibility.EligibilityError` on refusal rather than exiting,
    because its callers (a lease port, a loop's keeper) already map that error; returns the
    decision, or ``None`` for an unenrolled legacy host. Same policy as
    :func:`guard_capability`'s frame-eligibility layer.

    Under the ``open`` write policy with ``work.integration.mode: shared`` (bh-ktyvw6) a
    non-writer holds every capability this recheck asks (``author``, ``claim``, ``execute``), so
    the lease half is waived there: only the refusal that another frame holds the hive lease
    (:class:`beadhive.frame_eligibility.LeaseHeldElsewhere`) is re-decided, by asking the frame's
    eligibility alone. No lease at all (or a released one) still refuses. The mode is resolved
    only on that refusal, so an allowed recheck reads exactly what it did before, and every
    other policy and mode refuses as today."""
    from . import frame_eligibility

    capability = _write_capability(capability)
    try:
        return frame_eligibility.require_intake(
            hive=hive, cfg=cfg, hive_dir=hive_dir, capability=capability
        )
    except frame_eligibility.LeaseHeldElsewhere:
        if not shared_integration(capability, hive, cfg=cfg, hive_dir=hive_dir):
            raise
    return frame_eligibility.require_eligibility(
        hive=hive, cfg=cfg, hive_dir=hive_dir, capability=capability
    )


def shared_integration(capability: str, hive: str = "", *, cfg=None, hive_dir=None, verb=""):
    """Whether the ``open`` write policy grants a non-writer `capability` (for `verb`) on a hive
    that runs ``work.integration.mode: shared`` (bh-ktyvw6): ``author`` and ``claim`` as under
    plain ``open``, ``execute``, and ``publish`` for the git verbs
    (:data:`beadhive.integration_mode.SHARED_PUBLISH_VERBS`) — `verb` is passed only for an
    explicit :func:`guard_capability` ask, never :func:`guard_primary`'s. Then a non-writer is
    asked only its frame's eligibility, never a lease held by another frame — the writer holds
    it by design; a missing lease still refuses.

    ``False`` whenever the policy or the mode cannot be resolved: the lease half applies, as
    under every other policy and mode."""
    return _shared_grant(capability, hive, cfg=cfg, hive_dir=hive_dir, verb=verb) is not None


def _shared_grant(capability: str, hive: str = "", *, cfg=None, hive_dir=None, verb=""):
    """:func:`shared_integration`'s decision, returning WHAT it granted on — the resolved
    ``(policy, entry, mode)`` — or ``None`` when it does not grant (fail closed: an unresolvable
    policy or mode is ``None``). :func:`_admit_shared` hands the triple to :func:`_open_allows`
    so the policy and mode are resolved once on that path."""
    integration_mode = importlib.import_module("beadhive.integration_mode")
    if capability not in OPEN_CAPABILITIES | integration_mode.SHARED_CAPABILITIES:
        return None
    write_policy = importlib.import_module("beadhive.write_policy")
    try:
        if hive_dir is not None:
            from . import registry  # lazy: keep guard import-light + cycle-free

            cfg = cfg if cfg is not None else config.load()
            policy = write_policy.for_dir(hive_dir, cfg)
            entry = registry.entry_for_dir(cfg, Path(hive_dir))
        else:
            policy = write_policy.for_hive(hive, cfg=cfg)
            entry = _entry_or_none(hive, cfg)
    except Exception:  # noqa: BLE001 - an unresolvable policy is not open: the lease applies
        return None
    if policy is None or not policy.open:
        return None
    mode = _integration_mode(entry, cfg)
    if mode is None or not mode.shared:
        return None
    if capability in OPEN_CAPABILITIES or mode.allows(capability, verb):
        return policy, entry, mode
    return None


def _write_capability(capability: str) -> str:
    from . import capabilities

    capabilities.get(capability)
    if capability not in capabilities.WRITE_CAPABILITIES:
        raise capabilities.UnknownCapability(
            f"{capability!r} is not a bead-write capability "
            f"(known: {', '.join(capabilities.WRITE_CAPABILITIES)})"
        )
    return capability


def guard_primary(hive: str = "", *, cfg=None, verb: str = "") -> None:
    """The ``publish`` check: refuse a WRITE verb when this host is not `hive`'s primary
    (ADR Decision 2), evaluating every frame-eligibility predicate.

    Verbs call :func:`guard_capability` with the one capability they need; this is that guard
    for ``publish`` (trust-profiles ADR section 1) and the description of the layers below.

    The seam mirrors :func:`guard_hq_registry_write` / :func:`guard_hub`: one decision, called
    from each write verb, raising ``typer.Exit(1)`` on refusal and returning silently otherwise.

    Reads the **cached** host lease — the local ``refs/bh/lease/<prefix>`` in this host's HQ
    clone — not HQ over the network. Per Amendment 1 §4 an established primary must keep
    working while HQ is unreachable, so paying an HQ round trip on every ``bh work claim``
    would both slow the hot path and convert an HQ outage into a total write outage.

    **Allowed when no lease exists at all.** A factory that has never adopted anything is
    single-host by default and keeps working exactly as before; exclusive primary switches on
    when a host adopts, not when this code ships. An absent lease is "unconfigured", not
    "someone else's".

    Refused when: the lease names another host (whether or not it has expired), or when it is
    a tombstone. This host's own lease past its ``expires_at`` is NOT refused (bh-12hev, ADR
    §4): expiry is a failover hint, a takeover is a placement change that moves the holder,
    and a superseded writer is stopped by the epoch fence at publication, not by a clock.

    `verb` is cosmetic (it appears in the log line); the decision never depends on it. In
    particular this check never grants the ``open`` + ``work.integration.mode: shared`` publish
    allow for the git verbs (bh-ktyvw6): only an explicit
    ``guard_capability("publish", verb=<git verb>)`` does, so :func:`primary_epoch` — the intake
    lock's host check, and with it the merge milestone — stays with the writer.

    **Cut-over hives (bh-12hev).** When the hive's data carries ``bh_writer``
    (:func:`writer_state`), the decision is "does local ``bh_writer`` name this frame?" and
    nothing else — no clock, no HQ, no frame-authority read — so an established writer keeps
    writing while HQ is down, and the lease is not renewed. Every other hive takes the lease
    gate below, where ``expires_at`` is advisory (:meth:`HostLease.held_by`) and is still
    renewed best-effort as a liveness hint (never a reason to refuse).

    **Forwarded checkouts (bh-7yuny).** A checkout this frame forwards writes on the primary,
    under the primary's guard: its marker decides (:func:`forward_refusal`), never this frame's
    local copy or lease. This frame's eligibility for the capability still applies
    (:func:`forwarder_eligibility_refusal`, bh-sfp9o.6)."""
    from . import capabilities

    _guard_write(capabilities.PUBLISH, hive, cfg=cfg, verb=verb)


def why_pointer(hive: str = "") -> str:
    """The line every :func:`guard_capability` / :func:`guard_primary` refusal ends with: the
    read-only verb that names the refusing layer and its fix (bh-4pki5)."""
    return (
        f"  Which layer refused and the one command that fixes it: "
        f"{config.BINARY_ALIAS} hq why {hive or '<hive>'}"
    )


def _refuse(message: str, hive: str) -> typer.Exit:
    """Echo a write refusal ending with :func:`why_pointer`; return the exit to raise."""
    typer.echo(f"{message}\n{why_pointer(hive)}", err=True)
    return typer.Exit(1)


#: Capabilities the ``open`` write policy grants a host that is not the hive's writer
#: (trust-profiles ADR section 4: comments, labels, notes, status, dependencies, claims and
#: close are ``author`` / ``claim`` writes). ``publish`` (moving ``main``) and ``execute`` stay
#: with the writer unless the hive runs ``work.integration.mode: shared``
#: (:data:`beadhive.integration_mode.SHARED_CAPABILITIES`, bh-ktyvw6).
OPEN_CAPABILITIES = frozenset({"author", "claim"})


def _integration_mode(entry, cfg):
    """The hive's effective ``work.integration.mode``, or ``None`` when it cannot be resolved
    (then ``local``: refuse as before)."""
    try:
        return importlib.import_module("beadhive.integration_mode").for_entry(entry or {}, cfg=cfg)
    except Exception:  # noqa: BLE001 - an unresolvable mode is local: refuse as before
        return None


def _open_allows(
    capability: str,
    hive: str,
    *,
    cfg,
    prefix: str,
    writer: str,
    this: str,
    cut_over: bool,
    verb: str = "",
    eligible: bool = False,
    explicit: bool = False,
    granted=None,
    legacy: bool = False,
    lease=None,
) -> bool:
    """Whether the ``open`` write policy lets this non-writer host exercise `capability`
    (bh-sxhnq). The write lands on this replica's own data; the engine enforces the allowed
    operations, and the readiness warning is printed once per command. Frame eligibility for
    the capability still applies (`eligible`: already checked by the caller).

    ``execute`` and ``publish`` are allowed only when the hive also runs
    ``work.integration.mode: shared`` (bh-ktyvw6), and ``publish`` then only for the git verbs
    (`verb` in :data:`beadhive.integration_mode.SHARED_PUBLISH_VERBS`) asked `explicit`-ly
    through :func:`guard_capability`, never :func:`guard_primary`; the warning names the
    accepted merge risk. Under ``shared`` the eligibility asked is the frame's alone, for every
    capability allowed here, never a hive lease held by another frame
    (:func:`shared_integration`); under plain ``open`` it keeps the lease half, as before. No
    lease at all (or a released one) refuses under every mode, on a lease-gated hive (a legacy
    host with no cached lease at all keeps the single-host default: ``primary_state`` is
    ``None`` and it is admitted before this runs).
    ``push_state`` and the in-data fence on Dolt ``main`` are untouched.

    `granted`: the ``(policy, entry, mode)`` :func:`_shared_grant` already resolved for this
    very ask (:func:`_admit_shared`), so they are not resolved a second time.

    `legacy` (with the `lease` read): an unenrolled host, which no eligibility predicate vetted.
    Under ``shared`` it follows the bound frames' one rule for the ``execute`` and ``publish``
    capabilities: only a lease held by another frame is waived, a missing or released one
    declines (the caller's own refusal or cache heal then decides; an expired cache is first
    re-read from HQ) (bh-qkholf). Plain ``open`` and ``claim``-only admission are unchanged."""
    integration_mode = importlib.import_module("beadhive.integration_mode")
    if capability not in OPEN_CAPABILITIES | integration_mode.SHARED_CAPABILITIES:
        return False
    write_policy = importlib.import_module("beadhive.write_policy")
    if granted is not None:
        policy, entry, mode = granted
    else:
        try:
            policy = write_policy.for_hive(hive, cfg=cfg)
        except Exception:  # noqa: BLE001 - an unresolvable policy is not open: refuse as before
            return False
        if policy is None or not policy.open:
            return False
        entry = _entry_or_none(hive, cfg)
        mode = _integration_mode(entry, cfg)
    shared_mode = mode is not None and mode.shared
    shared = capability not in OPEN_CAPABILITIES
    if shared and not (shared_mode and mode.allows(capability, verb if explicit else "")):
        return False
    if shared and legacy:
        from . import frame_eligibility

        if not frame_eligibility.held_elsewhere(lease, this):
            # Not held elsewhere on the cached read. An expired (or tombstone) cache may have
            # moved on at HQ: re-decide on the refreshed lease, as `_not_primary` would. Still
            # not held elsewhere: decline, so `_not_primary` refuses (or heals) with its own text.
            if lease is None or not frame_eligibility.held_elsewhere(
                _refresh_expired(prefix, lease)[0], this
            ):
                return False
    if not eligible:
        from . import frame_eligibility

        # The writer path's order (:func:`_admit_primary`, :func:`require_capability`): the
        # frame's eligibility and the hive lease first. Under open + shared only the refusal
        # that another frame — the writer, by design — holds the lease is re-decided, by asking
        # the frame's eligibility alone; a missing or released lease refuses, as under plain
        # open, where every refusal stands.
        try:
            try:
                frame_eligibility.require_intake(hive, cfg=cfg, capability=capability)
            except frame_eligibility.LeaseHeldElsewhere:
                if not shared_mode:
                    raise
                frame_eligibility.require_eligibility(hive, cfg=cfg, capability=capability)
        except frame_eligibility.EligibilityError as exc:
            raise _refuse(str(exc), hive or prefix) from exc
    where = write_policy.OffPrimary(prefix, writer, this, cut_over)
    write_policy.readiness(
        write_policy.OpenWrite(policy, where, entry, shared=shared), cfg=cfg, verb=verb
    )
    return True


def _entry_or_none(hive: str, cfg):
    from . import registry  # lazy: keep guard import-light + cycle-free

    try:
        cfg = cfg if cfg is not None else config.load()
        return registry.entry_for_dir(cfg, registry.hive_dir_for(cfg, hive))
    except Exception:  # noqa: BLE001 - the per-hive readiness switch falls back to the fleet's
        return None


def _guard_write(
    capability: str, hive: str = "", *, cfg=None, verb: str = "", explicit: bool = False
) -> None:
    """:func:`guard_primary`'s layers, with frame eligibility narrowed to `capability`.
    `explicit`: asked through :func:`guard_capability` (see :func:`_admit_primary`)."""
    admitted = _admit_primary(hive, cfg=cfg, verb=verb, capability=capability, explicit=explicit)
    scope = _ADMITTED.get()
    if scope is not None:  # inside primary_epoch: live_epoch answers from this very decision
        scope[hive] = admitted


#: How :func:`_admit_primary` allowed a write: on a cut-over hive's local ``bh_writer``, on the
#: authoritative (frame) lease, or on the cached legacy lease (``state`` ``None``: no lease model).
#: Two more allows hand no epoch over (bh-sfp9o.6): a forwarded checkout (the primary's guard
#: decides it; ``state`` is the marker) and the ``open`` write policy's non-writer allow.
_WRITER, _FRAME, _LEGACY = "writer", "frame", "legacy"
_FORWARDED, _OPEN = "forwarded", "open"

#: The ``state`` of an allow that :func:`_not_primary` made after HEALING the cached lease (an
#: expired lease re-read from HQ): the state read before the heal is no longer the one in force,
#: so :func:`_admitted_epoch` hands nothing over and :func:`live_epoch` reads afresh.
_HEALED = object()


def _refuse_local_only_legacy(hive: str, cfg) -> None:
    """Refuse a legacy host's write on a local-only hive it does not own (bh-sj2bf R5).

    Fails CLOSED when the catalog or config cannot be read: an unreadable catalog could be hiding
    a local-only marker, so the write is refused. The only pass-through is a hive that does not
    resolve (unknown name, or a directory that belongs to no hive) — that is not this guard's
    error to raise (same as :func:`primary_state`) and carries no marker."""
    from . import host, registry  # lazy: keep guard import-light + cycle-free

    def _unreadable(exc: Exception):
        typer.echo(
            f"✗ cannot read the hive catalog to check whether this hive is local-only to "
            f"another host ({type(exc).__name__}: {exc}); refusing the write",
            err=True,
        )
        raise typer.Exit(1) from exc

    try:
        settings = cfg if cfg is not None else config.load()
    except Exception as exc:  # noqa: BLE001 — fail closed, see docstring
        _unreadable(exc)
    try:
        entry = registry.entry_for_dir(settings, registry.hive_dir_for(settings, hive)) or {}
    except (ValueError, KeyError, FileNotFoundError, typer.Exit):
        # unresolvable hive (``resolve_hive`` prints its own error and raises ``typer.Exit``):
        # nothing to check a marker on, and the verb reports it
        return
    except Exception as exc:  # noqa: BLE001 — fail closed, see docstring
        _unreadable(exc)
    refusal = registry.local_only_refusal(entry, host.host_id_or_none())
    if refusal:
        typer.echo(f"✗ {refusal}", err=True)
        raise typer.Exit(1)


def _admit_primary(
    hive: str = "",
    *,
    cfg=None,
    verb: str = "",
    capability: str | None = None,
    explicit: bool = False,
):
    """:func:`guard_primary`'s decision, returning WHAT it allowed on: ``(kind, state)`` (see
    :data:`_WRITER`), so :func:`primary_epoch` can answer the epoch from the same read instead
    of evaluating the whole host check a second time (bh-25fvb). Refuses exactly as
    :func:`guard_primary` documents, with frame eligibility narrowed to `capability`
    (:func:`guard_capability`).

    `explicit`: `capability` was asked through :func:`guard_capability`. Only then may the
    ``open`` + ``work.integration.mode: shared`` allow grant ``publish`` for a git verb
    (bh-ktyvw6); :func:`guard_primary`'s ``publish`` never takes it."""
    if capability is None:
        from . import capabilities

        capability = capabilities.PUBLISH
    forwarded = forward_marker(hive, cfg=cfg)
    if forwarded is not None:
        refusal = forward_refusal(forwarded) or forwarder_eligibility_refusal(
            capability, hive, cfg=cfg
        )
        if refusal:
            raise _refuse(refusal, forwarded.prefix or hive)
        return _FORWARDED, forwarded
    try:
        cut_over = writer_state(hive, cfg=cfg)
    except WriterUnreadable as exc:
        raise _refuse(f"✗ {exc}", hive) from exc
    if cut_over is not None:
        prefix, this_frame, writer = cut_over
        if not (this_frame and writer.frame == this_frame) and _open_allows(
            capability,
            hive,
            cfg=cfg,
            prefix=prefix,
            writer=writer.frame,
            this=this_frame,
            cut_over=True,
            verb=verb,
            explicit=explicit,
        ):
            return _OPEN, None
        refusal = writer_refusal(cut_over)
        if refusal:
            raise _refuse(refusal, cut_over[0])
        return _WRITER, cut_over

    from . import frame_eligibility

    calls = frame_eligibility.intake_calls()
    try:
        frame_decision = frame_eligibility.require_intake(hive, cfg=cfg, capability=capability)
    except frame_eligibility.LeaseHeldElsewhere as exc:
        # Open + work.integration.mode shared (bh-ktyvw6): the frame is eligible and another
        # frame — the writer, by design — holds the lease. Only this refusal is re-decided.
        granted = _shared_grant(capability, hive, cfg=cfg, verb=verb if explicit else "")
        if granted is None:
            raise _refuse(str(exc), hive) from exc
        return _admit_shared(
            capability, hive, cfg=cfg, verb=verb, explicit=explicit, granted=granted
        )
    except frame_eligibility.EligibilityError as exc:
        raise _refuse(str(exc), hive) from exc
    if frame_decision is None:
        # Legacy (unbound) host: no eligibility predicate ran, so the local-only owner rule
        # (bh-sj2bf R5) is applied here directly.
        _refuse_local_only_legacy(hive, cfg)
    # The lease that very ``require_intake`` call read and found held (bh-25fvb), else read it.
    state = (
        frame_eligibility.admitted_primary(hive, after=calls)
        or frame_eligibility.authoritative_primary(hive, cfg=cfg)
        if frame_decision is not None
        else primary_state(hive, cfg=cfg)
    )
    kind = _FRAME if frame_decision is not None else _LEGACY
    if state is None and frame_decision is not None:
        raise _refuse("frame ineligible: current_hive_lease_holder", hive)
    if state is None:
        return kind, None  # multi-host model not in force here (see `primary_state`)
    prefix, this_host, lease = state
    if lease.held_by(this_host):
        # Clock-free since bh-12hev: ``held_by`` names the holder and ``expires_at`` is only a
        # failover hint, so the ALLOW decision is already made. On this legacy (not cut-over)
        # hive the lease's expiry still serves as a liveness hint until M8 placement, so refresh
        # it opportunistically (bh-ytbb.11) — best-effort: ``renew_if_due`` swallows every
        # failure, and anything that escapes it is swallowed here too, so a failed or skipped
        # renewal can never turn this allow into a refusal. Renews at the un-scaled
        # `host.lease.ttl` baseline (no manifest read on the hot path).
        _renew_liveness_hint(prefix, this_host, cfg)
        return kind, state
    if _open_allows(
        capability,
        hive,
        cfg=cfg,
        prefix=prefix,
        writer=str(lease.host_id or ""),
        this=this_host,
        cut_over=False,
        verb=verb,
        eligible=True,
        explicit=explicit,
        legacy=frame_decision is None,
        lease=lease,
    ):
        return _OPEN, None

    refusal = _not_primary(
        prefix,
        this_host,
        lease,
        verb=verb,
        reason="write verb attempted on a hive this host does not hold the host lease for",
    )
    if not refusal:
        return kind, _HEALED  # allowed on a re-read lease, not on ``state``
    raise _refuse(refusal, prefix)


def _admit_shared(capability: str, hive: str, *, cfg, verb: str, explicit: bool, granted):
    """:func:`_admit_primary` on a lease-gated hive once :func:`require_intake
    <beadhive.frame_eligibility.require_intake>` refused only because another frame holds the
    lease, and the hive runs ``open`` + ``work.integration.mode: shared`` (bh-ktyvw6): ask this
    frame's eligibility alone, re-read the lease, and allow through the ``open`` allow while it
    is still held by another frame. No lease at all (or a released one) refuses: the shared
    allow waives a lease held elsewhere, never a missing one (a legacy host with no cached lease
    at all keeps the single-host default, as today). `granted` is the
    :func:`_shared_grant` resolution the caller already made, passed on to :func:`_open_allows`."""
    from . import frame_eligibility

    lease_refusal = "frame ineligible: current_hive_lease_holder"
    try:
        decision = frame_eligibility.require_eligibility(hive, cfg=cfg, capability=capability)
        if decision is None:
            raise frame_eligibility.EligibilityError(lease_refusal)
        state = frame_eligibility.authoritative_primary(hive, cfg=cfg)
    except frame_eligibility.EligibilityError as exc:
        raise _refuse(str(exc), hive) from exc
    if state is None or not frame_eligibility.held_elsewhere(state[2], state[1]):
        raise _refuse(lease_refusal, hive)
    prefix, this_host, lease = state
    if _open_allows(
        capability,
        hive,
        cfg=cfg,
        prefix=prefix,
        writer=str(lease.host_id or ""),
        this=this_host,
        cut_over=False,
        verb=verb,
        eligible=True,
        explicit=explicit,
        granted=granted,
    ):
        return _OPEN, None
    raise _refuse(lease_refusal, prefix)


#: The decisions :func:`guard_primary` made inside the current :func:`primary_epoch`, by hive
#: (``None`` outside one, so every other caller reads exactly as before).
_ADMITTED: ContextVar[dict | None] = ContextVar("bh_admitted_primary", default=None)


def primary_epoch(hive: str = "", *, cfg=None, verb: str = "") -> int:
    """:func:`guard_primary`, then :func:`live_epoch`, as ONE evaluation (bh-25fvb).

    The intake lock asks both on every hold, and each re-ran the frame-eligibility reads (about
    6.5 s apiece on the factory). Inside this call :func:`live_epoch` answers from the state the
    allow decision was just made on (the local ``bh_writer`` epoch on a cut-over hive, else the
    lease's, ``0`` with no lease) instead of reading it all again; where the two would read
    different sources (a legacy host on a SQL fleet, or a frame on a Git one) it reads as it
    always has, so the answer never changes. Refuses exactly as :func:`guard_primary`."""
    token = _ADMITTED.set({})
    try:
        guard_primary(hive, cfg=cfg, verb=verb)
        return live_epoch(hive, cfg=cfg)
    finally:
        _ADMITTED.reset(token)


def _admitted_epoch(hive: str) -> int | None:
    """The epoch of :func:`guard_primary`'s decision for ``hive`` inside :func:`primary_epoch`
    (consumed), or ``None`` when there is none, it read another source than this would, or it
    allowed only after healing the cached lease (:data:`_HEALED`)."""
    scope = _ADMITTED.get()
    if scope is None or hive not in scope:
        return None
    kind, state = scope.pop(hive)
    if state is _HEALED or kind == _OPEN:
        return None  # the allow healed the cache, or held no epoch: read afresh
    if kind == _FORWARDED:
        return state.epoch  # the primary's epoch the marker was preflighted at (bh-7yuny)
    if kind == _WRITER:
        return state[2].epoch
    if (kind == _FRAME) != config.fleet_sql_selected():
        return None
    return state[2].epoch if state is not None else 0


# ---- the claim fencing token (bh-ytbb.10) ---------------------------------------------------
# `guard_primary` above asks "may this host write *right now*?". This asks the orthogonal
# question a long-running worker needs answered: "is the claim I have been holding for the last
# six hours still backed by the generation in force?" — the ADR's fencing-token check
# (Amendment 1, Consequences: "`ClaimRecord` carries the `epoch` it was minted under, as a
# fencing token").
#
# The two compose, and neither subsumes the other:
#   * the lease lapses and nobody re-adopts  -> `guard_primary` refuses (expired / foreign);
#   * the lease is lost and THIS host re-adopts (or recovers a bh-ytbb.8 half-state) -> the new
#     generation is live and `guard_primary` is satisfied, but every claim minted under the old
#     one is superseded. Only this check sees that. `host_lease.adopt` makes it detectable on
#     purpose: "the epoch ALWAYS advances, including when this host re-adopts its own live
#     lease … a fresh epoch invalidates every token minted under the old one".
#
# Structurally distinct from the `guard_primary` refusal (its own marker + its own log event),
# for the same reason that one is distinct from bd's post-merge close failure: an operator has
# to be able to tell the three apart to know what to do next.
STALE_CLAIM_REFUSAL_MARKER = "claim's fencing token is stale"


def live_epoch(hive: str = "", *, cfg=None) -> int:
    """The ADOPT generation currently in force for `hive`, or ``0`` when nothing has been
    adopted (an un-fenced, single-host factory).

    **Cut-over hives (bh-12hev)** answer from the local ``bh_writer.epoch`` (:func:`writer_state`)
    — the writer epoch in data, read with no clock and no HQ. Cutover seeds it EQUAL to the
    lease epoch (ADR Amendment 2; ``bh-32379`` T1), so a ``ClaimRecord`` minted from the lease
    just before cutover carries the same number and stays valid after it. Raises
    :class:`WriterUnreadable` when a registered fence adapter cannot read it. Every other hive
    answers from the lease, as below.

    Git mode is **sourced from the cached host lease**, not from ``refs/bh/epoch`` on the
    hive's remote, and that is a deliberate choice with two reasons:

      1. *Cheap and local.* This is read on the claim hot path, and "workers must not poll" is
         the framing constraint. ``host_lease.read_cached`` is a local ref read in this host's
         HQ clone with no network at all — the same read ``guard_primary`` already does on
         every write verb, so this adds no round trip and no new failure mode. Reading the
         fence means ``ls-remote`` + a blob fetch against the hive's remote per call.
      2. *Same number.* The two-phase adopt (:mod:`beadhive.host_adopt`) installs the fence and
         records the lease at the **same** generation by construction — phase 2 passes phase
         1's `epoch` explicitly, precisely so they cannot drift — and ``renew`` holds the epoch
         fixed. So the cached lease's epoch IS the fence's epoch for any completed adopt.

    A selected SQL host reads the authenticated current lease after intake qualification;
    it never treats a missing HQ Git checkout as epoch zero. No local reading is remote
    authority. Managed publication re-reads and CAS-reserves the
    remote fence before invoking bd, then verifies it afterward (Amendment 1 §2). This cached
    check remains the early, legible refusal at the bead-write boundary; a stale remote fence
    is independently rejected by that managed preflight. Current bd prevents the reservation
    and data update from being atomic, a limitation doctor exposes.

    A forwarded checkout (bh-7yuny) answers the epoch its marker was preflighted at: the
    primary's ``bh_writer.epoch``, which is what its claims are granted under."""
    admitted = _admitted_epoch(hive)
    if admitted is not None:
        return admitted  # read by the guard_primary this primary_epoch just ran (bh-25fvb)
    forwarded = forward_marker(hive, cfg=cfg)
    if forwarded is not None:
        return forwarded.epoch
    cut_over = writer_state(hive, cfg=cfg)
    if cut_over is not None:
        return cut_over[2].epoch  # clock-free and HQ-free: the writer epoch in data (bh-12hev)
    if config.fleet_sql_selected():
        from . import capabilities, frame_eligibility

        # Minting a claim's token is part of the claim (bh-b3ebg), so it takes the claim's own
        # recheck: under open + work.integration.mode shared a non-writer mints under the
        # writer's lease epoch (bh-ktyvw6); everywhere else the lease half applies as before.
        if require_capability(capabilities.CLAIM, hive, cfg=cfg) is None:
            raise frame_eligibility.EligibilityError("frame ineligible: AUTHORITY_NOT_READY")
        state = frame_eligibility.authoritative_primary(hive, cfg=cfg)
        if state is None or state[2] is None:
            # The lease vanished after the recheck: no generation to mint under (never epoch 0).
            raise frame_eligibility.EligibilityError("frame ineligible: current_hive_lease_holder")
    else:
        state = primary_state(hive, cfg=cfg)
    return state[2].epoch if state is not None else 0


def _stale_claim_refusal(record, live: int, hive_label: str) -> str:
    """The refusal text for a claim whose fencing token has been superseded.

    Load-bearing content, not padding: the whole point of gating bead WRITES rather than code
    pushes (Amendment 1 §2) is that a refused submit leaves the work salvageable — so the
    refusal has to *say so*, and say how. An operator who reads "refused" and assumes the
    branch is stuck will do something destructive to recover it."""
    minted_on = f" on host {record.host_id}" if record.host_id else ""
    return (
        f"✗ {record.bead}: the {STALE_CLAIM_REFUSAL_MARKER} — it was claimed under epoch "
        f"{record.epoch}{minted_on}, but {hive_label} is now at epoch {live}. The host lease "
        f"was lost and re-adopted while this work was in flight, so the claim no longer "
        f"authorizes a bead write (ADR Amendment 1: a fresh epoch invalidates every token "
        f"minted under the old one).\n"
        f"  YOUR WORK IS NOT LOST. Only the BEAD write is gated, never the code — the branch "
        f"is still pushable exactly as it stands:\n"
        f"      git -C {record.worktree} push -u origin HEAD\n"
        f"  To recover, either:\n"
        f"    • re-adopt {hive_label} on THIS host, then re-ack and re-submit — the re-ack "
        f"re-stamps the token under the new epoch:\n"
        f"          {config.BINARY_ALIAS} work claim {record.bead} --as {record.seat}\n"
        f"          {config.BINARY_ALIAS} work submit {record.bead}\n"
        f"    • or push the branch and let the current primary land the bead updates under its "
        f"own epoch."
    )


def guard_claim_epoch(record, hive: str = "", *, cfg=None, verb: str = "") -> None:
    """Refuse a write verb when `record`'s fencing token predates the generation in force.

    `record` is the :class:`beadhive.claim_authority.ClaimRecord` `claim`/`resume` minted; a
    missing record (``None``) is not this guard's business — submit's existing seat check
    already owns "is this bead claimed at all", and duplicating that judgement here would be a
    second, differently-worded refusal for one condition.

    No-ops (allows) when nothing has been adopted, when the record predates bh-ytbb.10, and
    whenever the recorded epoch is still current — see :meth:`ClaimRecord.is_stale` for why
    unfenced records fail open.

    **Escalates** on refusal the same way :func:`guard_primary` does — a structured
    ``log.warning`` event on stderr naming the hive, the two epochs and the minting host,
    alongside the operator-facing message — so a fleet that is quietly churning its primary
    shows up in the log stream and not only in one worker's terminal."""
    if record is None or not record.is_fenced():
        return
    forwarded = forward_marker(hive, cfg=cfg)
    if forwarded is not None:
        # The primary's epoch, as preflighted (bh-7yuny): the generation the claim was granted
        # under on the primary, not this frame's lagging copy.
        if record.is_stale(forwarded.epoch):
            _refuse_stale_claim(record, forwarded.epoch, forwarded.prefix, verb)
        return
    try:
        cut_over = writer_state(hive, cfg=cfg)
    except WriterUnreadable as exc:
        typer.echo(f"✗ {exc}", err=True)
        raise typer.Exit(1) from exc
    if cut_over is not None:
        # The writer epoch in data, clock- and HQ-free (bh-12hev). Seeded equal to the lease
        # epoch at cutover, so a token minted from the lease before it is still current (T1).
        state = cut_over
    elif config.fleet_sql_selected():
        # A submit is finishing an existing claim. Draining or a stale beat may
        # bar NEW intake while the incumbent's recorded lease/epoch still
        # authorizes finishing. Read the unfiltered protected lease through the
        # bound SQL port, then compare the original claim token below.
        from . import frame_eligibility

        try:
            state = frame_eligibility.incumbent_primary(hive, cfg=cfg)
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            typer.echo("frame ineligible: authoritative_hive_lease_available", err=True)
            raise typer.Exit(1) from exc
    else:
        state = primary_state(hive, cfg=cfg)
    live = state[2].epoch if state is not None else 0
    if not record.is_stale(live):
        return
    # Staleness implies `live > record.epoch >= 1`, so a live epoch exists and `state` with it.
    _refuse_stale_claim(record, live, state[0], verb)


def _refuse_stale_claim(record, live: int, hive_label: str, verb: str) -> None:
    """Log and raise the stale-claim refusal (:func:`guard_claim_epoch`)."""
    from . import log  # lazy: keep guard free of the log import at load

    log.get_logger(__name__).warning(
        "claim_fence_refused",
        hive_prefix=hive_label,
        verb=verb or "?",
        bead=record.bead,
        seat=record.seat,
        claim_host=record.host_id or "",
        claim_epoch=record.epoch,
        live_epoch=live,
        reason=(
            "claim fencing token superseded — the host lease was re-adopted while this work "
            "was in flight, so the bead write is refused (the branch is still pushable)"
        ),
    )
    typer.echo(_stale_claim_refusal(record, live, hive_label), err=True)
    raise typer.Exit(1)


def _positionals(args) -> list[str]:
    """The positional (non-flag) tokens of a bd arg vector, order-stable. A bd GLOBAL flag's
    value is not a positional (`dolt --actor x push` is `dolt push`, bh-phghi); a subcommand's
    own value flag still leaves its value here, which the callers' shape checks tolerate. An
    empty token is not one either: cobra's stripFlags skips it when it finds the subcommand, so
    `dolt '' push` is `dolt push` and `github '' push` is `github push` (bh-j4u24p)."""
    return [a for a in strip_bd_global_flags(args) if a and not a.startswith("-")]


def is_contributor(actor: str) -> bool:
    """Whether `actor` names a contributor seat (contrib/<name>) — the only seat allowed to
    publish to an external tracker (mirrors the seat prefixes in work.py). Public so the
    `contributor` module can gate its outbound-editor path on the SAME seat predicate."""
    return actor.startswith(_CONTRIB_PREFIX)


# Back-compat internal alias — earlier call sites used the underscored spelling.
_is_contributor = is_contributor


def _owning_hive(args) -> tuple[str, str] | None:
    """``(bead_id, hive)`` for the first positional that looks like a bead id belonging to a
    REGISTERED hive, or ``None``. Powers the hub refusal's "write it here instead" line.

    Matched on the id's prefix against `managed_repos`, LONGEST prefix first — `bh-app-3` belongs
    to `bh-app`, not to `bh`, and a shortest-match would send the caller to the wrong hive with
    full confidence. A config that can't be read just costs the caller the specific hint."""
    try:
        cfg = config.load()
    except Exception:
        return None
    prefixes = sorted(
        (str(e["prefix"]) for e in cfg.get("managed_repos", []) or []), key=len, reverse=True
    )
    for positional in _positionals(args)[1:]:
        for prefix in prefixes:
            if positional.startswith(prefix + "-"):
                return positional, prefix
    return None


def _hub_refusal(args, verb: str, label: str) -> str:
    """The hub write refusal, naming the hive the caller should have written to when the args
    identify one. Pure — :func:`guard_hub` echoes it and exits."""
    head = (
        f"✗ `{config.BINARY_ALIAS} {label} bd {verb}` — the hub is a DERIVED cross-hive "
        "aggregate: it ISSUES NO IDS and takes no writes. A write here strands a bead "
        "(permanent orphan — hydration is one-way and additive, so it never self-heals) and is "
        "erased by the next rebuild either way."
    )
    owner = _owning_hive(args)
    if owner:
        bead_id, hive = owner
        return (
            f"{head}\n  {bead_id} belongs to the {hive!r} hive — write it there: "
            f"`{config.BINARY_ALIAS} --hive {hive} bd {verb} {bead_id} …`."
        )
    return (
        f"{head}\n  File a report with `{config.BINARY_ALIAS} report`, escalate a tool problem "
        f"with `{config.BINARY_ALIAS} escalate`, or create in the owning hive: "
        f"`{config.BINARY_ALIAS} --hive <hive> bd create`."
    )


def guard_hub(args, *, label: str = "hub") -> None:
    """Gate a bd invocation forwarded to THE HUB — this host's derived cross-hive aggregate.
    Allow reads, a bare help/no-verb invocation, and the hydration verb that builds the
    aggregate; refuse everything else, naming the hive the caller should have written to.

    Allowlist (in priority order):
      1. No verb / ``--help`` invocations — let bd render its own help.
      2. Read verbs (list, ready, show, stats, search).
      3. The hydration verb (``bd repo …``) — see :data:`HYDRATION_VERBS`.

    Everything else raises ``typer.Exit(1)``.

    IT USED TO CARVE OUT TWO MORE (bh-89wxf.2 deleted both). While the aggregate WAS the HQ
    store, hq-prefixed writes had to be let through (they were canonical control-plane writes
    with nowhere else to go) and so did ``bd dolt push``/``status``/``remote list`` (HQ has a
    real remote; the hub has none). Both exceptions existed only because two different things
    shared one store. They are two stores now — `bh hq bd …` goes to HQ directly (`hq.query`,
    no hub guard, because HQ is an ordinary authoritative store) — so the hub's rule is once
    again the simple one it always should have been: reads and hydration, nothing else. `bd
    dolt push` against the hub is now REFUSED rather than allowed-but-pointless, which is
    correct: the hub has no remote and is never published.

    ``label`` names the command surface the caller actually invoked, so the refusal quotes the
    real command instead of a hardcoded guess (bh-ohx2).

    THE SCOPE IS THE HUB, NOT `config.cache_dir()` GENERALLY (bh-89wxf.1). A per-hive fetch
    cache under `cache_dir()` is a legitimate place for that ONE hive's ids to be minted —
    `report._target` creates a bead in an uncloned hive's cache and pushes it back to that
    hive's own remote (bh-3dyo9), which is correct and must keep working. It is only the
    AGGREGATE, where a created bead belongs to no hive at all, that issues nothing."""
    verb = bd_verb(args)  # UNPARSED_VERB (an unknown leading flag) is refused: fail closed
    if not verb or verb in READ_VERBS or verb in HYDRATION_VERBS:
        return
    typer.echo(_hub_refusal(args, verb, label), err=True)
    raise typer.Exit(1)


def publisher_refusal(actor: str) -> str | None:
    """Why `actor` may not publish to an external tracker at all, or ``None``: the seat rule the
    passthrough and ``bh contrib publish`` share."""
    if _is_contributor(actor):
        return None
    return (
        f"publishing to an external tracker is denied for seat {actor!r} — it is the contributor "
        "seat's job (contrib/<name>), behind a human publication gate.\n"
        f"  Stage the signal with `{config.BINARY_ALIAS} report` or escalate a tool problem "
        f"with `{config.BINARY_ALIAS} escalate`; the contributor files it upstream with "
        f"`{config.BINARY_ALIAS} contrib publish`."
    )


def _pull_only_sync(tracker: str, flags: list[str]) -> bool:
    """Whether `<tracker> sync <flags>` can only pull: the bare pull flag, and nothing beside it
    but known switches (no value flag, no ``=``, no positional, no ``--``)."""
    pull = _GATED_TRACKERS[tracker]
    return pull in flags and set(flags) <= _PULL_SYNC_SWITCHES | {pull}


def _is_tracker_help(args) -> bool:
    """Exactly `<tracker> push|sync --help|-h`, which only prints. Nothing looser: a value flag
    takes `--help` as its value (`github sync --parent --help` syncs)."""
    tokens = [str(token) for token in args or []]
    return (
        len(tokens) == 3
        and tokens[0] in _GATED_TRACKERS
        and tokens[1] in ("push", "sync")
        and tokens[2] in ("--help", "-h")
    )


def publish_refusal(args, actor: str) -> str | None:
    """The refusal MESSAGE for a passthrough bd invocation that can send something to a gated
    tracker (:data:`_GATED_TRACKERS`), or ``None`` (also for everything else).

    No seat publishes through the passthrough: it asks for no approval, so the one door is
    ``bh contrib publish`` (the publication gate is checked there, bh-iumi37). Fails closed:
    after a gated tracker's name only the subcommands known to send no bead upstream, or a
    pull-only ``sync``, get through."""
    if _is_tracker_help(args):
        return None
    positionals = _positionals(args)
    if bd_verb(args) == UNPARSED_VERB:
        # every raw token: bd pairs flags with values its own way, so one this module reads as
        # a flag's value can be bd's subcommand (`--push-only --actor github sync`)
        if not any(str(token) in _GATED_TRACKERS for token in args):
            return None
        return (
            "a bd tracker command with a flag before the verb that is not one of bd's global "
            "flags is refused — the guard cannot tell which token is the verb (bh-phghi), and "
            f"only `{config.BINARY_ALIAS} contrib publish` sends a bead upstream. Put command "
            "flags after the subcommand."
        )
    if not positionals or positionals[0] not in _GATED_TRACKERS:
        return None
    tracker = positionals[0]
    tail = [token for token in strip_bd_global_flags(args) if token][1:]
    if not tail or tail[0] in _TRACKER_SAFE_SUBVERBS:
        return None
    if tail[0] == "sync" and _pull_only_sync(tracker, tail[1:]):
        return None
    if tracker != "github":
        way = f"bh has no approval gate for {tracker}."
    elif (refusal := publisher_refusal(actor)) is not None:
        way = refusal
    else:
        way = (
            f"File one approved bead with `{config.BINARY_ALIAS} contrib publish <hive> <id>`, "
            "which asks for the human's publication gate."
        )
    # the command is not echoed: it may spell a push this message must not hand back
    return (
        f"this `bd {tracker}` command is refused: it can send beads to {tracker} with no "
        f"approval. Only `{config.BINARY_ALIAS} contrib publish` publishes.\n  {way}\n"
        f"  To pull, use `{config.BINARY_ALIAS} bd {tracker} pull`."
    )


#: The only `bd github sync` flags a GitHub-authoritative public store admits (bh-lniwf.6).
_PUBLIC_PULL_FLAGS = frozenset({"--pull-only", "--prefer-github", "--dry-run", "--json"})
#: `--issues=<n>[,<n>...]`: GitHub issue NUMBERS for the opt-in overlap re-pull (bh-clqa5).
_REPULL_ISSUES = re.compile(r"--issues=[1-9][0-9]*(,[1-9][0-9]*)*")


def _repull_numbers_only(args) -> bool:
    """Exactly one ``--issues=`` token naming GitHub issue numbers only (never a bead id, never
    the space-separated form) — the overlap re-pull's shape; it stays pull-only."""
    issues = [a for a in args if a.split("=", 1)[0] == "--issues"]
    return len(issues) == 1 and _REPULL_ISSUES.fullmatch(issues[0]) is not None


def public_store_github_refusal(args) -> str | None:
    """The refusal MESSAGE for a `bd github …` invocation against a PUBLIC projection store, or
    ``None`` when allowed (also ``None`` for every non-github verb — nothing to gate).

    A public store is GitHub-authoritative and pull-only (docs/design/two-store-scope-adr.md
    section 3), so the one admitted shape is `github sync --pull-only` with at most
    `--prefer-github` / `--dry-run` / `--json`, plus one `--issues=<n>[,<n>...]` of GitHub issue
    numbers for the opt-in overlap re-pull (bh-clqa5). Bare (bidirectional) sync, `--push-only`,
    `github push`, `--issues` naming a bead id or in the space-separated form, `--parent` and
    every other github sub-verb are refused regardless of seat — unlike
    :func:`publish_refusal`, no seat may publish from a projection store."""
    positionals = _positionals(args)
    unparsed = bd_verb(args) == UNPARSED_VERB  # an unknown leading flag fails closed (bh-phghi)
    if not unparsed and (not positionals or positionals[0] != "github"):
        return None
    if unparsed and "github" not in positionals:
        return None
    sub = positionals[1] if len(positionals) > 1 and not unparsed else ""
    flags = [a.split("=", 1)[0] for a in args if a.startswith("-")]
    if sub == "sync" and len(positionals) == 2 and "--pull-only" in flags:
        if set(flags) <= _PUBLIC_PULL_FLAGS:
            return None
        if set(flags) <= _PUBLIC_PULL_FLAGS | {"--issues"} and _repull_numbers_only(args):
            return None
    if sub == "sync" and "--pull-only" not in flags:
        return (
            "bare or push `bd github sync` is refused on a public projection store — GitHub is "
            "authoritative for it, so only `bd github sync --pull-only` runs (bh-lniwf.6)."
        )
    shown = " ".join(str(a) for a in args)
    return (
        f"`bd {shown}` is refused on a public projection store — the only admitted shape is "
        "`bd github sync --pull-only [--prefer-github] [--dry-run]`; nothing is ever pushed to "
        "GitHub from it (bh-lniwf.6)."
    )


def guard_bd(args, actor: str) -> None:
    """Gate a raw bd invocation forwarded through `bh bd` or `bh hq bd`. Only the gated trackers'
    commands are guarded here (`create`/`import` are handled + allowed upstream; reads are
    harmless) — every other verb passes through untouched. Raises `typer.Exit(1)` on refusal
    (the decision is :func:`publish_refusal`). It guards these two commands only: bd run
    directly, ``bh toolchain exec`` and ``bh checkpoint run`` are not guarded.

    The OTHER passthrough gate — "may this host write this hive at all?" — is
    :func:`guard_bd_write`, applied per target rather than once, since `-a`/`-r` fan out across
    hives that hold different leases."""
    refusal = publish_refusal(args, actor)
    if refusal is not None:
        typer.echo(f"✗ {refusal}", err=True)
        raise typer.Exit(1)


# ---- the passthrough's host-lease gate (bh-edvs) ---------------------------------------------
# `bh work claim` refuses when this host is not the hive's leased primary; `bh bd update --claim`
# — the same write, through the passthrough — did not. Closing that needs no new lock: the lease
# (`refs/bh/lease/<prefix>` in HQ), the predicate (`primary_state`, local-only) and the seam
# (this module, called from `bd.passthrough`) all already exist.
#
# READ ALLOWLIST, and everything else is treated as a write. Fail-closed is the correct
# direction here and the asymmetry is not close: an unknown verb wrongly classed as a write
# costs a spurious refusal ONLY on a hive some other host holds a lease for — which is never,
# until a second host adopts — while an unknown verb wrongly classed as a read is precisely the
# hole this exists to close, silently, forever. When bd grows a verb, the cost of forgetting it
# here is a legible refusal that names itself, not a bypass.
BD_READ_VERBS = frozenset(
    {
        "blocked",
        "children",
        "comments",
        "context",
        "count",
        "dep",  # `dep add` writes, but it is gated below by its own subcommand check
        "diff",
        "duplicates",
        "export",
        "find-duplicates",
        "gate",  # only `gate list` / `gate show` read; every other subcommand is gated below
        "graph",
        "help",
        "history",
        "lint",
        "list",
        "merge-slot",  # only `merge-slot check` reads; see _BD_READ_SUBCOMMANDS
        "query",
        "ready",
        "search",
        "show",
        "stale",
        "state",
        "statuses",
        "status",
        "swarm",  # only `swarm list` reads; see _BD_READ_SUBCOMMANDS
        "types",
        "version",
    }
)

# Read verbs whose own subcommands are not all reads — `dep list` reads, `dep add` writes. Only
# the listed subcommands stay reads; anything else under that verb is a write.
_BD_READ_SUBCOMMANDS = {
    "dep": frozenset({"list", "show", "tree"}),
    # `gate list` / `gate show` read (bh-vx6qni.4): the lifecycle verbs' intake-hold and
    # review-gate lookups. `gate check` evaluates and resolves gates, so it stays a write.
    "gate": frozenset({"list", "show"}),
    "merge-slot": frozenset({"check"}),
    "swarm": frozenset({"list"}),
}

# Read verbs with a WRITING subcommand whose read form takes an issue id rather than a
# subcommand (`bd comments <id>` reads, `bd comments add <id> ...` writes; bh-phghi).
_BD_WRITE_SUBCOMMANDS = {"comments": frozenset({"add"})}

# Read verbs that a flag turns into a write (bh-phghi): `bd ready --claim` atomically claims the
# first ready issue, `bd duplicates --auto-merge` merges every duplicate group it finds.
_BD_WRITE_FLAGS = {"ready": frozenset({"--claim"}), "duplicates": frozenset({"--auto-merge"})}

# The boolean LOCAL flags of the verbs above whose subcommand slot is classified (`bd comments
# --help`, `bd dep --help` on bd 1.3.0, unchanged on 1.3.4): they may precede the subcommand
# without shifting it. Any other flag there fails closed (see :func:`is_bd_write`).
_BD_LOCAL_BOOL_FLAGS = {
    "comments": frozenset({"--local-time"}),
    "dep": frozenset({"--no-cycle-check"}),
}


# bd's Cobra PERSISTENT (global) flags, exactly as `bd --help` lists them under "Flags:" for the
# bd floor this repo requires (1.3.4, :mod:`beadhive.bd_floor`; read on 1.3.0, identical on
# 1.3.4). A persistent flag is valid before, between or after subcommands, and a value-taking
# one CONSUMES the next token — so a classifier
# that does not know one reads its value as the verb: `bd --mem-profile show update <id>` is an
# `update` (the profile goes to a file named `show`), not a `show` (bh-phghi). Keep these in step
# with `bd --help` when the floor moves; a flag bd adds later is unknown here, and an unknown
# flag before the verb fails CLOSED (see :func:`bd_verb`).
#
# pflag spellings handled: `--flag value`, `--flag=value`, a bool `--flag` or `--flag=<bool>`,
# the shorthand `-C value` / `-C=value` / `-Cvalue`, and a shorthand cluster (`-qv`, `-qC dir`,
# `-qCdir`) where only the LAST shorthand may take a value.
BD_GLOBAL_VALUE_FLAGS = frozenset(
    {"--actor", "--database", "--db", "--directory", "--dolt-auto-commit", "--mem-profile"}
)
BD_GLOBAL_BOOL_FLAGS = frozenset(
    {
        "--cpu-profile",
        "--global",
        "--help",
        "--ignore-schema-skew",
        "--json",
        "--no-color",
        "--quiet",
        "--readonly",
        "--sandbox",
        "--verbose",
        "--version",
    }
)
_BD_GLOBAL_VALUE_SHORTHANDS = frozenset({"C"})  # -C, --directory
_BD_GLOBAL_BOOL_SHORTHANDS = frozenset({"h", "q", "v", "V"})  # --help --quiet --verbose --version

#: What :func:`bd_verb` returns when a token before the verb is not one of bd's global flags,
#: or is empty or whitespace-only. Never a read verb, never ``""`` (which means "no verb: bd
#: prints help"), so every write predicate treats the invocation as a WRITE: an unrecognised
#: flag or a blank token cannot turn one into a read.
UNPARSED_VERB = "<unparsed-bd-flag>"


def _bd_global_flag_width(args: list[str], index: int) -> int:
    """How many tokens the bd global flag at ``args[index]`` spans (1 or 2), or 0 when the
    token is not one of bd's global flags (an unknown flag, ``--``, or a bare ``-``)."""
    token = args[index]
    if token.startswith("--"):
        name, equals, _value = token.partition("=")
        if name in BD_GLOBAL_BOOL_FLAGS:
            return 1
        if name in BD_GLOBAL_VALUE_FLAGS:
            return 1 if equals or index + 1 >= len(args) else 2
        return 0
    cluster = token[1:]
    if not cluster:
        return 0
    for position, letter in enumerate(cluster):
        if letter in _BD_GLOBAL_VALUE_SHORTHANDS:
            inline = position + 1 < len(cluster)  # -Cdir / -C=dir carry the value inline
            if not inline and len(cluster) > 1 and index + 1 < len(args):
                # `-qC dir`: pflag takes `dir` as the value, but cobra's stripFlags (which
                # finds the subcommand) takes a multi-letter cluster to consume nothing, so
                # the two disagree on the verb. Fail closed (UNPARSED) rather than guess.
                return 0
            return 1 if inline or index + 1 >= len(args) else 2
        if letter not in _BD_GLOBAL_BOOL_SHORTHANDS:
            return 0
        if cluster[position + 1 : position + 2] == "=":
            return 1  # -q=true: the rest of the token is the bool's value
    return 1


def _bd_command(args) -> tuple[int, str]:
    """``(index, verb)`` of bd's subcommand in `args`, skipping leading global flags.

    ``(len(args), "")`` when there is none (bare `bh bd`, or known global flags only);
    ``(index, UNPARSED_VERB)`` when the token at ``index`` is a flag that is not one of bd's
    global flags — fail closed: the classifier cannot know whether it takes a value — or an
    empty or whitespace-only token: cobra's stripFlags skips an empty token when it finds the
    subcommand (`bd '' update <id>` runs `update`), so it fails closed too (bh-j4u24p)."""
    tokens = [str(token) for token in args or []]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.strip():
            return index, UNPARSED_VERB
        if not token.startswith("-"):
            return index, token
        width = _bd_global_flag_width(tokens, index)
        if not width:
            return index, UNPARSED_VERB
        index += width
    return len(tokens), ""


def bd_verb(args) -> str:
    """The bd subcommand in `args`, skipping leading bd global flags and their values
    (`-C <dir>`, `--actor=x`, `--mem-profile f`). Empty when there is none (a bare `bh bd`, or
    known global flags only); :data:`UNPARSED_VERB` when a leading flag is not one of bd's
    global flags, or a leading token is empty or whitespace-only, so the caller treats it as a
    write."""
    return _bd_command(args)[1]


def strip_bd_global_flags(args) -> list[str]:
    """`args` with every bd global flag (and its value) removed, wherever it appears — a
    persistent flag is valid between subcommands too (`mol --actor ops/a squash`). Any other
    flag stays in the stream, so a shape the classifier does not know stays unrecognised."""
    tokens = [str(token) for token in args or []]
    out: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        width = _bd_global_flag_width(tokens, index) if token.startswith("-") else 0
        if width:
            index += width
            continue
        out.append(token)
        index += 1
    return out


def bd_command_words(args) -> list[str] | None:
    """bd's command and positionals in `args`, global flags removed, or ``None`` when the
    command cannot be parsed (an unknown leading flag, an empty token or a lone dash)."""
    tokens = [str(token) for token in args or []]
    if bd_verb(tokens) == UNPARSED_VERB or any(t.strip() in ("", "-") for t in tokens):
        return None
    return [t for t in strip_bd_global_flags(tokens) if not t.startswith("-")]


# ---- the intake tier (bh-lkbas) --------------------------------------------------------
# FILING is not EXECUTING, and only one of the two can collide.
#
# The lease exists to serialize writes to a shared bead store, and the ADR is specific about
# WHICH hazard it serializes — beads#4796: "two hosts each running `bd create --parent
# <epic>` before syncing allocate the SAME child id, and the next pull hits an add/add PK
# collision plus a both-changed `child_counters` conflict. Neither auto-resolves."
#
# That hazard is a property of the CHILD-ID COUNTER, not of bead creation as such. A
# parentless `bd create` mints a RANDOM top-level id (bd's own help spells one: `--parent
# bd-a3f8e9`), so two hosts filing concurrently allocate DIFFERENT ids and the merge is an
# additive union — no PK collision, and no counter to conflict over. Allowing this one
# operation shape from a non-primary host therefore does not reintroduce the condition the
# lease exists to prevent, which is the soundness question bh-lkbas insists be answered
# before any tier is built rather than after.
#
# SCOPE — the narrowest thing that answers the need (file a bug or feature request from a
# laptop while the executor owns execution for the hive):
#     allowed   `bd create` with NEITHER --parent NOR --id
#     gated     everything else, unchanged: assign/claim/submit/merge, `bh plan file`, any
#               update to an EXISTING bead, and a parented or explicitly-id'd create
#
# `--id` is disqualifying for exactly the same reason `--parent` is: an operator-chosen id is
# precisely the collision a random one cannot be. ROLE is deliberately not consulted — a
# `viewer` laptop filing a bug is the motivating case, and roles already govern the only thing
# they should (whether a host may hold the lease at all, via `host_lease.ttl_for_role`).
_INTAKE_VERB = "create"
_INTAKE_DISQUALIFYING_FLAGS = ("--parent", "--id")


def is_intake_create(args) -> bool:
    """True for a standalone ``bd create`` — a new TOP-LEVEL bead with a randomly-minted id,
    the one write shape that cannot collide across hosts and so needs no lease (bh-lkbas).

    False for a parented or explicitly-id'd create, both of which can collide and stay gated.
    Matches ``--flag value`` and ``--flag=value`` spellings alike."""
    if bd_verb(args) != _INTAKE_VERB:
        return False
    return not any(
        a == flag or a.startswith(flag + "=")
        for a in (args or [])
        for flag in _INTAKE_DISQUALIFYING_FLAGS
    )


# ---- store transfer: reads are free; unmanaged publication is not -----------------------
# Shipping the intake tier without this made it hollow: a laptop could FILE a bead without the
# lease and then had no way to publish it, so the bead never left the machine. Filing has two
# halves — mint it locally, then move the store — and gating the second undoes the first.
#
# EVERY host must be able to reach the current view, including a `viewer`. Pulling is a read of
# the remote by any reasonable definition, and a host that cannot refresh is a host reasoning
# from stale state — which is the failure bh-sks7f already cost a day to.
#
# Publication is different. Current bd deliberately disables Git hooks in its transport repo,
# so a direct passthrough push bypasses the managed remote-CAS reservation in
# ``Engine.push_state``. Under the multi-host model, ``bh bd dolt push`` and the upload-capable
# ``sync`` are therefore refused for EVERY host, including the primary. The supported publish
# path is ``bh hive sync remotes --push`` (and work/report flows that call Engine.push_state).
# A genuinely raw OS-level ``bd dolt push`` remains outside bh's control; doctor calls that out.
#
# `remote add`/`remove` stay gated: they repoint where a later push LANDS, which is
# configuration, not sync, and `bh hq init` already owns remote wiring.
_STORE_READ_SUBVERBS = frozenset({"pull", "fetch", "status"})


def is_store_sync(args) -> bool:
    """True for a read-only ``bd dolt`` transfer — pull/fetch/status or remote list."""
    positionals = _positionals(args)
    if not positionals or positionals[0] != "dolt":
        return False
    sub = positionals[1] if len(positionals) > 1 else ""
    if sub in _STORE_READ_SUBVERBS:
        return True
    return sub == "remote" and len(positionals) > 2 and positionals[2] == "list"


#: A SQL ``DOLT_PUSH(...)`` call, in any case and spacing (``call dolt_push ('origin')``).
_DOLT_PUSH_CALL = re.compile(r"dolt_push\s*\(", re.IGNORECASE)
#: The bd verbs that have a store-pushing shape, for the fail-closed unparsed case.
_PUBLISH_VERBS = ("dolt", "federation", "sql", "sync")


def store_publish_form(args) -> str:
    """The store-pushing form ``args`` spells (``dolt push``, ``federation sync``, ``sync``,
    ``sql DOLT_PUSH``), or ``""`` when it cannot push this store to a remote.

    The ONE matcher for "this bd invocation can publish the store": the passthrough's push lock
    (``bd._run_one``, bh-x1g80e.3) and the guard's publish refusals and ``publish`` capability
    (bh-s2vdum) both ask it. Four shapes push: ``dolt`` with ``push`` anywhere among its
    positionals (cobra accepts the push flags first: ``dolt --remote origin push``),
    ``federation sync`` (it pushes to each peer remote), top-level ``sync`` (pull, conflict
    check, then push to the configured Dolt remote; ``backup sync`` is not it), and ``sql`` with
    a ``DOLT_PUSH(`` call in the query. There is no ``dolt sync``. bd's global flags and their
    values are skipped (``dolt --actor x push`` is ``dolt push``), and an empty token is skipped
    as cobra skips it (``dolt '' push``). It fails closed: when an unknown flag leads, so the
    verb is unparsed and its value may lead the stream, it classifies from the first ``dolt`` /
    ``federation`` / ``sql`` / ``sync`` word (``--unknown v dolt push`` matches). A read does
    not match: ``dolt pull``, ``dolt status``, ``list``, and ``comments add`` whose text names a
    push."""
    command = strip_bd_global_flags(args)
    words = [t for t in command if t and not t.startswith("-")]
    if bd_verb(args) == UNPARSED_VERB:
        starts = [i for i, word in enumerate(words) if word in _PUBLISH_VERBS]
        words = words[starts[0] :] if starts else []
    verb, rest = (words[0], words[1:]) if words else ("", [])
    if verb == "dolt" and "push" in rest:
        return "dolt push"
    if verb == "federation" and "sync" in rest:
        return "federation sync"
    if verb == "sync":
        return "sync"
    # every token, flags included: a query may open with a `--` SQL comment
    if verb == "sql" and any(_DOLT_PUSH_CALL.search(token) for token in command):
        return "sql DOLT_PUSH"
    return ""


def is_store_publish(args) -> bool:
    """True for a direct bd operation that can push this store to a remote — see
    :func:`store_publish_form` for the shapes."""
    return bool(store_publish_form(args))


_BREAK_GLASS_AUDIT = (
    "The in-data fence cannot vouch for this form; if it was run raw (outside `bh bd`), "
    "`bh doctor` detects it after the fact via fence_audit (stale_marks, epoch_regressed, "
    "placement_ahead) against remote main and HQ."
)


def break_glass_form(args) -> str:
    """The name of the fence-defeating `bd` form `args` spells, or ``""``.

    These are the break-glass paths of ADR §2 (bd verb policy on cut-over hives): each can
    rewrite, discard, or auto-merge fenced data so a stale writer's rows land. Refused on a
    cut-over hive only (see :func:`bd_write_refusal`); legacy hives are unchanged."""
    args = list(args)
    if any(a == "--strategy" or a.startswith("--strategy=") for a in args):
        return "--strategy"
    pos = _positionals(args)
    flags = {a.split("=", 1)[0] for a in args if a.startswith("-")}
    if pos[:2] == ["dolt", "push"] and flags & {"--force", "-f"}:
        return "dolt push --force"
    if pos[:3] == ["dolt", "remote", "reset-data"]:
        return "dolt remote reset-data"
    if pos[:2] == ["backup", "restore"] and flags & {"--force", "-f"}:
        return "backup restore --force"
    if pos[:2] == ["vc", "merge"]:
        return "vc merge"
    if pos[:2] == ["conflicts", "resolve"]:
        tables = pos[2:]
        if not tables or any(t.startswith("bh_") for t in tables):
            return "conflicts resolve on bh_* tables"
    return ""


def _break_glass_refusal(prefix: str, form: str) -> str:
    return (
        f"✗ {prefix}: `bh bd {form}` is refused on a cut-over hive — it can rewrite or discard "
        "fenced data (bh_writer / bh_write_mark) and defeat the in-data epoch fence. "
        f"{_BREAK_GLASS_AUDIT}"
    )


def cut_over_break_glass_refusal(form: str, hive_dir, *, cfg=None, entry=None) -> str:
    """The refusal for a non-``bh bd`` entry point (e.g. ``bh hive sync --strategy``) that
    spells break-glass `form` against `hive_dir`, or ``""`` when the hive is not cut over.
    Shares :func:`writer_state` and :func:`_break_glass_refusal` with :func:`bd_write_refusal`."""
    try:
        cut_over = writer_state(cfg=cfg, hive_dir=hive_dir, entry=entry)
    except WriterUnreadable as exc:
        return f"✗ {exc}"
    return _break_glass_refusal(cut_over[0], form) if cut_over is not None else ""


def bd_capability(args) -> str:
    """The one capability a passthrough bd write asks for (trust-profiles ADR section 1).

    ``publish`` for moving the store outward (:func:`is_store_publish`); ``claim`` for a claim
    (``update --claim``, ``claim``); ``author`` for every other write — create, update,
    comments, dep, label, close and anything bd adds later."""
    from . import capabilities

    if is_store_publish(args):
        return capabilities.PUBLISH
    verb = bd_verb(args)
    if verb == "claim" or (verb == "update" and "--claim" in list(args)):
        return capabilities.CLAIM
    return capabilities.AUTHOR


def is_bd_write(args) -> bool:
    """Whether `args` names a bd verb that could MUTATE the hive in a way the host lease has
    to serialize — see :data:`BD_READ_VERBS` for why an unknown verb counts as a write,
    :func:`is_intake_create` for the one authoring write left ungated, and
    :func:`is_store_sync` for why moving the store is not authoring."""
    index, verb = _bd_command(args)
    if not verb:
        return False  # bare `bh bd` / known global flags only: bd prints help, writes nothing
    if verb == UNPARSED_VERB:
        return True  # an unrecognised flag before the verb fails closed (bh-phghi)
    if is_intake_create(args):
        return False  # filing a fresh top-level bead cannot collide: no lease required
    if is_store_sync(args):
        return False  # moving the store, not authoring in it (see is_store_sync)
    if verb not in BD_READ_VERBS:
        return True
    rest = [str(a) for a in args][index + 1 :]
    flags = {a.split("=", 1)[0] for a in rest if a.startswith("--")}
    if flags & _BD_WRITE_FLAGS.get(verb, frozenset()):
        return True
    if verb not in _BD_WRITE_SUBCOMMANDS and verb not in _BD_READ_SUBCOMMANDS:
        return False
    # The subcommand slot, past the verb's own boolean flags; any other flag there fails closed
    # (`dep -b X Y` is the `dep add` shorthand, and an unknown flag may take the slot's value).
    local = _BD_LOCAL_BOOL_FLAGS.get(verb, frozenset())
    sub = bd_verb([a for a in rest if a.split("=", 1)[0] not in local])
    if sub == UNPARSED_VERB or sub in _BD_WRITE_SUBCOMMANDS.get(verb, frozenset()):
        return True
    subs = _BD_READ_SUBCOMMANDS.get(verb)
    return subs is not None and sub not in subs


def is_replica_bootstrap(args, cwd, *, cfg=None) -> bool:
    """Whether `args` is a `bd bootstrap` that CREATES this frame's missing replica of a
    registered hive (bh-pjhwe) — the one write the frame-eligibility fence must let through.

    hives-ready requires a ready local replica of every registered hive, so a frame that lacks
    one is ineligible, and the eligibility refusal below used to refuse the very bootstrap that
    would make it eligible again. Creating a replica authors nothing in the shared corpus (it
    clones it), and `bd bootstrap` over an existing store is bd's own no-op, so the waiver is
    narrow on every axis: only `bootstrap`, only for a registered hive, only when no replica
    exists here (`store_locator.replica_missing`, a pure filesystem probe that fails toward
    "present"), and never for a hive whose HQ declares a `dolt_remote` — there `bd bootstrap`
    would clone the code origin's refs/dolt/data instead of the declared remote, and re-running
    `bh hive onboard` is the remediation (`hive_ready._internal_store_check`)."""
    from . import registry, store_locator

    if bd_verb(args) != "bootstrap":
        return False
    directory = Path(cwd) if cwd is not None else Path.cwd()
    try:
        entry = registry.entry_for_dir(cfg, directory)
    except Exception:  # noqa: BLE001 — unresolvable: no waiver, the normal guard decides
        return False
    if not entry or entry.get("dolt_remote"):
        return False
    key = registry.hive_key(entry)
    if not any(registry.hive_key(known) == key for known in registry.hives(cfg)):
        return False  # entry_for_dir synthesises an entry for an unregistered repo
    return store_locator.replica_missing(directory, str(entry.get("prefix") or ""))


def bd_write_refusal(args, cwd, *, cfg=None) -> str:
    """The refusal text for a passthrough WRITE verb this host may not run against `cwd`'s
    hive, or ``""`` to allow — the same decision, predicate and wording `bh work`'s own write
    verbs get (:func:`guard_primary` / :func:`_primary_refusal`), applied at the one seam where
    bh sees a bd-shaped invocation before it happens.

    Returns rather than raising, unlike :func:`guard_primary`, because it is called PER TARGET
    from `bd.passthrough`'s fan-out: under `-a`/`-r` each target is a different hive with its
    own lease, and a refusal must fail THAT hive while the rest still run. `route.fan_out`
    already turns a non-zero per-target result into exactly that, and into a plain exit 1 for a
    single-target run — so returning the text preserves both behaviours without a second
    convention.

    **Honest limit:** this gates `bh bd`, not a genuinely raw `bd` — nothing in bh can. Direct
    passthrough publication is refused for an adopted hive because it bypasses
    ``Engine.push_state``'s remote reservation. That managed reservation is sequenced rather
    than atomic with current bd; doctor exposes the residual window and raw bypass."""
    break_glass = break_glass_form(args)
    # A parentless create is the lease model's intake tier (bh-lkbas), not a read: on a
    # cut-over hive it is a write like any other, gated by the in-data writer fence (bh-phghi).
    intake = is_intake_create(args)
    if not is_bd_write(args) and not break_glass and not intake:
        return ""
    # `passthrough` deliberately passes an EMPTY cfg in cwd mode (the common case) to skip a
    # config load on a plain forward. An empty cfg has no `managed_repos`, so `primary_state`
    # resolves no hive, returns None, and the gate silently allows everything — which is the
    # bug this whole bead exists to close, reintroduced one layer down. Load it here instead:
    # only writes pay for it, and reads (the hot path) still skip it entirely.
    cfg = cfg if cfg else config.load()
    if not break_glass and is_replica_bootstrap(args, cwd, cfg=cfg):
        return ""  # creating the missing replica is what makes this frame eligible (bh-pjhwe)
    forwarded = forward_marker(cfg=cfg, hive_dir=cwd)
    if forwarded is not None:
        # The write runs on the primary under ITS guard (bh-7yuny); only forms that would act
        # on a store this frame does not own are refused here.
        if break_glass:
            return _forwarded_store_refusal(forwarded, break_glass)
        if is_store_publish(args):
            return _forwarded_store_refusal(forwarded, store_publish_form(args))
        # The primary decides the write, but THIS frame's eligibility for the capability still
        # applies, as it does on every other path (bh-sfp9o.6).
        return forward_refusal(forwarded) or forwarder_eligibility_refusal(
            bd_capability(args), cfg=cfg, hive_dir=cwd
        )
    try:
        cut_over = writer_state(cfg=cfg, hive_dir=cwd)
    except WriterUnreadable as exc:
        return f"✗ {exc}"
    if cut_over is not None:
        if break_glass:
            return _break_glass_refusal(cut_over[0], break_glass)
        prefix, this_frame, writer = cut_over
        if (
            not (this_frame and writer.frame == this_frame)
            and not is_store_publish(args)
            and _open_policy_at(cwd, cfg)
        ):
            # open: lands on this replica; the engine enforces the allowed operations. This
            # frame's eligibility for the capability applies first, as it does for `bh work`'s
            # own open allow (:func:`_open_allows`): ``claim`` keeps every predicate with no
            # profile, ``author`` its narrowed row (bh-sfp9o.6). Only the eligibility half is
            # asked, never the hive lease: under open a non-writer authors and claims on its own
            # replica (ADR §4), so the lease-holder check of `require_intake` would close it.
            from . import frame_eligibility

            try:
                frame_eligibility.require_local(
                    cfg=cfg, hive_dir=cwd, capability=bd_capability(args)
                )
            except frame_eligibility.EligibilityError as exc:
                return str(exc)
            return ""
        # Store publishes (`dolt push`, `sync`, ...) are LIFTED here (bh-9c9hh, ADR §2): the
        # in-data fence refuses a stale publish, so the passthrough is safe. They stay writes:
        # only the writer frame passes.
        # A parentless create is fenced here too (bh-phghi): the data's own guard trigger
        # refuses a non-writer replica's write, so the intake tier never applies to a cut-over
        # hive — this refusal is the legible one, before bd runs.
        return writer_refusal(cut_over)
    if not is_bd_write(args):
        return ""  # a legacy (lease-gated) hive keeps the intake tier (bh-lkbas)
    from . import frame_eligibility

    try:
        frame_decision = frame_eligibility.require_intake(
            cfg=cfg, hive_dir=cwd, capability=bd_capability(args)
        )
        state = (
            frame_eligibility.authoritative_primary(cfg=cfg, hive_dir=cwd)
            if frame_decision is not None
            else primary_state(cfg=cfg, hive_dir=cwd)
        )
    except frame_eligibility.EligibilityError as exc:
        return str(exc)
    if state is None and frame_decision is not None:
        return "frame ineligible: current_hive_lease_holder"
    if state is None:
        return ""  # multi-host model not in force here (see `primary_state`)
    prefix, this_host, lease = state
    if is_store_publish(args):
        return _publish_refusal(prefix, args)
    if lease.held_by(this_host):
        return ""
    if _open_policy_at(cwd, cfg):
        return ""  # open: lands on this replica; the engine enforces the allowed operations
    return _not_primary(
        prefix,
        this_host,
        lease,
        verb=f"bd {bd_verb(args)}",
        reason="bd write verb forwarded through the passthrough for a hive this host does not "
        "hold the host lease for",
    )


# Commands that only read but are not in BD_READ_VERBS: the HQ check lets them through, so a
# refused or cut-off host can still look at its HQ store.
_HQ_READS = (
    ("where",),
    ("info",),
    ("ping",),
    ("stats",),
    ("versions",),
    ("memories",),
    ("doctor",),
    ("dolt", "status"),
    ("dolt", "show"),
    ("dolt", "remote", "list"),
    ("config", "get"),
    ("config", "list"),
    ("config", "show"),
    ("config", "validate"),
    ("label", "list"),
    ("label", "list-all"),
    ("epic", "status"),
    ("mol", "show"),
    ("human", "list"),
    ("kv", "list"),
)


def _is_hq_read(args) -> bool:
    words = bd_command_words(args) or []
    if words[:1] == ["sql"]:
        statements = bd_store_selectors.sql_statements(words, [str(a) for a in args])
        return bool(statements) and all(map(bd_store_selectors.sql_reads, statements))
    if words[:1] == ["doctor"] and {"--fix", "--clean"} & {str(a).split("=")[0] for a in args}:
        return False
    return any(tuple(words[: len(read)]) == read for read in _HQ_READS)


def hq_write_refusal(args, *, cfg=None) -> str:
    """The refusal for a ``bh hq bd`` write this frame may not make, or ``""`` to allow
    (bh-mmmplz).

    The HQ store has no primary: no host lease or writer row exists for it, so the hive gate
    (:func:`bd_write_refusal`) would refuse every frame. What is asked is this frame's own
    eligibility for the write's capability (:func:`bd_capability`). A refusal HQ gives holds
    under every trust profile; a proven unreachable HQ follows the profile's lapse rule
    (:func:`beadhive.frame_eligibility.outage_refusal`). A host that is no frame is allowed,
    and so is what :func:`is_bd_write` does not count, such as filing a new top-level bead. Any
    other failure of the check refuses."""
    try:
        if not is_bd_write(args) or _is_hq_read(args):
            return ""
        from . import frame_eligibility, host, registry

        cfg = cfg if cfg is not None else config.load()
        try:
            identity = host.host_id()
        except FileNotFoundError:
            identity = ""
        provider, org, repo = registry.HQ_TRIPLET
        entry = next(
            (
                e
                for e in cfg.get("managed_repos") or []
                if str(e.get("kind", "")) == registry.HQ_KIND
            ),
            {"provider": provider, "org": org, "repo": repo, "kind": registry.HQ_KIND},
        )
        # Without its prefix, the entry makes the eligibility read ask HQ for no lease row.
        entry = {key: value for key, value in entry.items() if key != "prefix"}
        capability = bd_capability(args)
        with frame_eligibility.read_failures() as failed:
            try:
                frame_eligibility.require_eligible(identity, entry, cfg=cfg, capability=capability)
                return ""
            except Exception as exc:
                # Only an outage goes on: the decision refused because reads failed, or the
                # read raised out of it, and every failure proves HQ was not reached.
                answered = isinstance(exc, frame_eligibility.EligibilityError) and failed
                if not (answered or frame_eligibility.hq_unreachable(exc)):
                    raise
                if not all(map(frame_eligibility.hq_unreachable, failed)):
                    raise
        reason, warning = frame_eligibility.outage_refusal(capability, identity)
        if warning:
            typer.echo(warning, err=True)
    except Exception as exc:  # noqa: BLE001 - an unreadable check refuses, with its reason
        reason = str(exc) or type(exc).__name__
    if not reason:
        return ""
    return (
        f"✗ `{config.BINARY_ALIAS} hq bd {bd_verb(args)}` refused: {reason}\n"
        "  Reads and filing a new top-level bead still work."
    )


def _open_policy_at(cwd, cfg) -> bool:
    """Whether the hive checked out at `cwd` (``None``: the process cwd) runs the ``open``
    write policy here. ``False`` when it cannot be resolved: the gate refuses as before."""
    from pathlib import Path

    try:
        policy = importlib.import_module("beadhive.write_policy").for_dir(
            Path(cwd) if cwd is not None else Path.cwd(), cfg
        )
    except Exception:  # noqa: BLE001
        return False
    return policy is not None and policy.open


def _publish_refusal(prefix: str, args) -> str:
    """Direct ``bh bd`` store-publish refusal (:func:`store_publish_form`) while a multi-host
    fence is active."""
    return (
        f"✗ {prefix}: direct `bh bd {store_publish_form(args)}` is refused while the "
        "multi-host epoch fence is active, even on the primary. Current bd disables its "
        "transport Git hooks, so this passthrough would bypass the managed remote-CAS "
        "reservation. Publish through `bh hive sync remotes --push` instead. A raw `bd dolt "
        "push` cannot be intercepted by bh and is unsafe."
    )
