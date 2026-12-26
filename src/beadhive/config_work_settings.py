"""Typed work, routing, validation, dispatch, and identity policy accessors."""

from __future__ import annotations

import datetime
import os

from pydantic import TypeAdapter

from .config_binding import FacadeBinding
from .modules.config.contracts import (
    DEFAULT_JUNK_GLOBS,
    DEFAULT_PRECIOUS_GLOBS,
    DEFAULT_PRECIOUS_MIN_BYTES,
    DEFAULT_PRECIOUS_NAMES,
    GATE_PROFILE_ALL,
    GATE_PROFILE_DEFAULT,
)

_config = FacadeBinding(f"{__package__}.config")


def bind(api) -> None:
    _config.bind(api)


def load():
    return _config.load()


def layered(cfg, entry, section, key, default=None):
    return _config.layered(cfg, entry, section, key, default)


def asset(name):
    return _config.asset(name)


def work_cfg(cfg=None):
    """The global `work` section (or {})."""
    cfg = cfg if cfg is not None else load()
    return cfg.get("work", {}) or {}


def work_value(cfg, entry, key, default=None):
    """A work setting: per-hive `entry['work'][key]` > global `work[key]` > default."""
    return layered(cfg, entry, "work", key, default)


def routing_policy(cfg, entry) -> str:
    """Routing resolution policy, per-hive > global > ``loose``.

    Config validation admits only ``loose`` and ``strict``. This read-side fallback keeps an
    unrelated command usable after a hand-edited typo; the resolver that consumes this value
    owns the actual strict/loose behavior.
    """
    value = str(layered(cfg, entry, "work.routing", "policy", "loose"))
    return value if value in ("loose", "strict") else "loose"


def routing_tiers(cfg, entry):
    """Normalized model routes, per-hive > global > an empty list.

    Each returned :class:`config_schema.RoutingTierConfig` has explicit inclusive bounds, so an
    omitted floor is ``SIMPLE`` and an omitted ceiling is ``REASONING``. Invalid hand-edited
    data degrades to no routes here; ``bh config validate`` remains the loud diagnostic gate.
    """
    from .modules.config.contracts import RoutingTierConfig

    raw = layered(cfg, entry, "work.routing", "tiers", []) or []
    try:
        return TypeAdapter(list[RoutingTierConfig]).validate_python(raw)
    except ValueError:
        return []


#: ``work.validate`` entries that are settings, not phase command overrides (``fail_fast`` is a
#: string flag; ``precheck`` is consumed by selective validation).  A phase of this name, or its
#: ``-main`` twin, never resolves to the entry's value.
NON_PHASE_VALIDATE_KEYS = frozenset({"fail_fast", "fail_fast-main"})


def validate_cmd(cfg, entry, phase=None, main_gate=False):
    """How `ws work check/submit/merge` validates a worktree (default `just check`).

    With a ``phase`` (submit | merge | molecule | postland | union), a per-point override at
    ``work.validate.<phase>`` (per-hive > global) wins, else falls back to ``work.validate_cmd``.
    ``phase=None`` keeps the legacy single-command behavior. When ``main_gate`` (the operation
    targets the shared integration branch), a ``<phase>-main`` override is preferred over
    ``<phase>`` — so an ad-hoc bead landing on main can run the full suite while a molecule member's
    merge into ``mol/<epic>`` stays fast. Lets a hive run a fast subset at the frequent intermediate
    points and the full suite only at the main-merge boundary.

    A declared toolchain (bh-d0kb) is knowledge-only and is NEVER consulted here — its
    ``suggested_validate_cmd`` is something an agent proposes to the operator, who sets
    ``work.validate_cmd`` explicitly."""
    per = work_value(cfg, entry, "validate", {}) or {}
    keys = [f"{phase}-main", phase] if (phase and main_gate) else [phase]
    for key in keys:
        if key and key in per and key not in NON_PHASE_VALIDATE_KEYS:
            return str(per[key])
    return str(work_value(cfg, entry, "validate_cmd", "just check"))


def validate_cmd_is_configured(cfg, entry) -> bool:
    """Whether the operator has explicitly set ``work.validate_cmd`` (per-hive or global),
    as opposed to silently riding the built-in ``just check`` default. Feeds the
    ``bh doctor`` / ``bh hive ready`` nudge (bh-l44i): a *named* weak gate (the operator
    chose it, even if it's compile-only) is fine; an *unnamed* one — nobody ever looked —
    is what quietly lets test regressions merge clean.

    Whether an unconfigured default actually looks test-free is a separate question — see
    ``validate_probe.probe_validate_cmd``, which resolves (rather than pattern-matches) the
    command against the hive's own justfile."""
    unset = _config._UNSET
    return layered(cfg, entry, "work", "validate_cmd", unset) is not unset


def validation_bypass_enabled(cfg, entry) -> bool:
    """Whether this hive is in explicit emergency validation-bypass mode.

    This emergency control is intentionally hive-only: unlike ordinary work settings, it never
    inherits from the global ``work`` section. Strict boolean comparison also keeps a hand-edited
    string such as ``"false"`` from enabling the mode accidentally.
    """
    del cfg
    work = (entry or {}).get("work") or {}
    return isinstance(work, dict) and work.get("validation_bypass") is True


def validation_mode(cfg, entry):
    """Which merge boundaries re-validate the integration tip:
    relaxed (default — today: submit + assembled-mol pre-land only) |
    conservative (also re-test the tip after every per-bead merge AND post-land) |
    loose (trust per-bead submits — skip even the assembled-mol pre-land check).
    Unknown values fall back to relaxed."""
    mode = str(work_value(cfg, entry, "validation", "relaxed"))
    return mode if mode in ("relaxed", "conservative", "loose") else "relaxed"


def demo_cmd(cfg, entry):
    """How `ws work review --demo` exercises the feature with the real app (default none)."""
    return str(work_value(cfg, entry, "demo_cmd", ""))


def review_gate(cfg, entry):
    """bd gate type opened at submit: human | timer | gh:run | gh:pr (default human)."""
    return str(work_value(cfg, entry, "review_gate", "human"))


def work_runtime(cfg, entry):
    """Which scheduler wakes a role binary for a ready bead: claude (Task-tool sub-agent
    fanout, documented not developed) | local (poll loop, harness-agnostic default) |
    temporal (Temporal workers) | any name a plugin registered through
    `beadhive.runtime.register_runtime`. Config key `work.runtime`, default `local`. The name is
    returned as configured (blank falls back to `local`); config load checks only its syntax;
    the registry check happens where the value is used (`get_runtime`, `bh config set` /
    `validate`, hive-ready, doctor) — this getter stays registry-free so reading config never
    imports the runtime seam."""
    return str(work_value(cfg, entry, "runtime", "local")).strip() or "local"


def work_landing(cfg, entry):
    """How merge/finish land onto the SHARED integration branch: local (default — a --no-ff
    merge in the clone) | pr (PR-only-main repos: push the branch + open a GitHub PR; CI and
    the PR merge take over the postland role, `work land` completes the close). Unknown values
    fall back to local. Only the shared-branch boundary is PR-governed — a bead landing into
    its molecule container (`wt/bead/epic/<epic>`) always merges locally."""
    mode = str(work_value(cfg, entry, "landing", "local"))
    return mode if mode in ("local", "pr") else "local"


def push_remote(cfg, entry):
    """The git remote branch pushes target: submit's out-of-process (`gh:*`) publish and the
    `landing: pr` push. Config key `work.push_remote`, default origin.

    A `kind=external` (contribution) hive always resolves to `origin` — that's the fork
    onboarding forked+cloned us write access to (bh-uxam.1); `work.push_remote` is a
    same-repo-family knob (e.g. `landing: pr`) and must never redirect a contribution push
    at `upstream`, which is pull-only."""
    if str((entry or {}).get("kind", "")) == "external":
        return "origin"
    return str(work_value(cfg, entry, "push_remote", "origin"))


def integration_branch(cfg, entry):
    """The branch a bead branch merges back to / is measured against (default main)."""
    return str(work_value(cfg, entry, "integration_branch", "main"))


def pr_base(cfg, entry):
    """The PR base branch NAME for a `kind=external` (contribution) hive — the branch on
    `upstream` a contribution ultimately lands on. Reuses `integration_branch` (default
    "main"): for a contribution hive that config key stops meaning "the local branch we
    merge onto" and instead names the upstream branch a worktree bases off of / a PR
    targets (`worktree.pr_base_ref` resolves the actual `upstream/<name>` git ref)."""
    return integration_branch(cfg, entry)


def max_commits(cfg, entry):
    """submit rejects a branch with more than this many commits over the base (default 10)."""
    return int(work_value(cfg, entry, "max_commits", 10))


#: How long a recorded validation verdict stays reusable, as an ISO-8601 duration. P1D is
#: exactly the 24h `validation_ledger` has shipped since bh-dfx0 — a re-expression of the
#: existing default as a duration, not a behavior change.
DEFAULT_LEDGER_TTL = "P1D"
_DURATION = TypeAdapter(datetime.timedelta)


def duration_seconds(value: str, default: str = DEFAULT_LEDGER_TTL) -> int:
    """An ISO-8601 duration (`PT30M` / `PT4H` / `P1D` / `P1DT2H`) as whole seconds, falling back
    to `default` when the string doesn't parse. Parsing is pydantic's — already a core dep, so
    no hand-rolled grammar and no new dependency. A bad value is *also* rejected up front by
    `config_schema.WorkConfig.ledger_ttl`, so this fallback only catches a hand-edited config
    that never went through validation: a typo must not fail an unrelated `bh` command."""
    for candidate in (value, default):
        try:
            return int(_DURATION.validate_python(candidate).total_seconds())
        except (ValueError, TypeError):
            continue
    return 24 * 60 * 60


def ledger_ttl(cfg, entry) -> int:
    """Seconds a green validation verdict stays reusable — `work.ledger_ttl`, per-hive over
    global, default `P1D` (attested-green ADR, Decision 3; `validation_ledger`). The realistic
    reuse window is minutes-to-hours: operators are expected to tune this **DOWN**, not up. A
    pass from this morning is stronger evidence about an identical tree than a pass from last
    week, and a short TTL is cheap insurance against environmental rot — a green recorded before
    a toolchain upgrade says nothing about after it."""
    return duration_seconds(str(work_value(cfg, entry, "ledger_ttl", DEFAULT_LEDGER_TTL)))


DEFAULT_CARRY_MAX_ROOTS = 3


def carry_high_water(cfg, entry) -> bool:
    """Whether carries discover roots beyond the receipt base (attest-keys ADR, section 3.5).

    `work.gate.carry.high_water`, per-hive over global. Unset follows `work.gate.model`: on only
    under `keys`, so a hive on the default `legacy` model keeps single-hop sourcing. Anything
    but a real bool degrades to single-hop: discovery only ever adds carry candidates, so the
    doubtful direction is to add none."""
    value = layered(cfg, entry, "work.gate.carry", "high_water", None)
    if value is None:
        return layered(cfg, entry, "work.gate", "model", "legacy") == "keys"
    return value is True


def carry_max_roots(cfg, entry) -> int:
    """`work.gate.carry.max_roots` (default 3): newest same-command green roots tried per key.
    A malformed or negative value degrades to 0, which tries fewer roots, never more."""
    value = layered(cfg, entry, "work.gate.carry", "max_roots", DEFAULT_CARRY_MAX_ROOTS)
    if type(value) is not int or value < 0:
        return 0
    return value


def gate_model(cfg, entry) -> str:
    """`work.gate.model`, per-hive over global: `keys` only when set exactly; anything else,
    including unset or a typo, is `legacy` (today's behaviour, the rollback)."""
    return "keys" if layered(cfg, entry, "work.gate", "model", "legacy") == "keys" else "legacy"


def gate_profile(cfg, entry, phase, main_gate=False):
    """The key names `phase`'s profile names under `work.gate.model: keys`, or `None` for every
    active key (attest-keys ADR 3.2/3.8).

    Lookup order mirrors :func:`validate_cmd`: `<phase>-main` then `<phase>` when the op
    targets the integration branch, then `default`. Profiles and subsets layer per name,
    per-hive over global. Every phase may use a project-defined subset or key list and inherits
    `default` when unset. Every doubt -- no phase, `all`, an unknown subset,
    a malformed value, an empty list -- also answers `None`, which runs more, never less.
    Whether the names exist in the catalog is the evaluator's check."""
    if not phase:
        return None
    lookups = [f"{phase}-main", phase] if main_gate else [phase]
    value = None
    for name in [*lookups, GATE_PROFILE_DEFAULT]:
        value = layered(cfg, entry, "work.gate.profiles", name, None)
        if value is not None:
            break
    if value is None or value == GATE_PROFILE_ALL:
        return None
    if isinstance(value, str):
        value = layered(cfg, entry, "work.gate.subsets", value, None)
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(name, str) and name for name in value):
        return None
    return tuple(dict.fromkeys(value))


#: `work.gate.stateful_probe` defaults (bh-k4g7z0): on, at the two pre-review phases, reading the
#: hive's own in-tree manifest.
STATEFUL_PROBE_PHASES = ("check", "submit")
STATEFUL_PROBE_MANIFEST = "tests/stateful_probe.toml"


def gate_stateful_probe(cfg, entry) -> tuple[bool, tuple[str, ...], str]:
    """`work.gate.stateful_probe` as ``(enabled, phases, manifest)``, per-hive over global.

    Default on at `check` and `submit`, reading `tests/stateful_probe.toml` from the validated
    tree. Doubt runs more, never less: a non-bool `enabled` stays on, and a malformed `phases`
    or `manifest` keeps its default. Only an explicit `enabled: false` turns the probe off."""
    enabled = layered(cfg, entry, "work.gate.stateful_probe", "enabled", True) is not False
    phases = layered(cfg, entry, "work.gate.stateful_probe", "phases", None)
    if not isinstance(phases, list) or not all(isinstance(p, str) and p for p in phases):
        phases = list(STATEFUL_PROBE_PHASES)
    manifest = layered(cfg, entry, "work.gate.stateful_probe", "manifest", None)
    if not isinstance(manifest, str) or not manifest.strip():
        manifest = STATEFUL_PROBE_MANIFEST
    return enabled, tuple(dict.fromkeys(phases)), manifest.strip()


def enforce_signing(cfg, entry) -> bool:
    """Whether the merge path refuses a branch carrying any commit git cannot verify as TRUSTED
    (default False). See `config_schema.WorkConfig.enforce_signing` for what it gates, why it is
    off by default, and why it has no grandfathering clause."""
    return bool(work_value(cfg, entry, "enforce_signing", False))


def beads_route(cfg, entry):
    """The RAW `work.beads.route` (per-hive > global > `api`), deliberately NOT normalized or
    defaulted on an unknown value: `beadhive.beads_routing.configured_route` refuses one loudly,
    because silently degrading this key would silently select (or refuse) the bd CLI route. See
    `config_schema.BeadsConfig.route`."""
    return layered(cfg, entry, "work.beads", "route", "api")


def beads_explicit_routing(cfg, entry) -> bool:
    """`work.beads.explicit_routing` (per-hive > global > False): whether onboard declares
    bd's `routing.mode: explicit` / `routing.default: .` and doctor reports drift from them
    (bh-5lpl9.1, docs/design/beads-multi-repo-adoption-adr.md section 3)."""
    return bool(layered(cfg, entry, "work.beads", "explicit_routing", False))


def batch_max_size(cfg, entry):
    """Max issues a planner-declared `batch:<group>` may hold (handled+validated+merged as one
    unit). Default 5 — keeps a batch bubble small enough to stay reviewable / bisectable."""
    return int(work_value(cfg, entry, "batch_max_size", 5))


def dispatch_value(cfg, entry, key, default=None):
    """A work.dispatch setting: per-hive `entry['work']['dispatch'][key]` >
    global `work.dispatch[key]` > default (work_value, one level deeper)."""
    return layered(cfg, entry, "work.dispatch", key, default)


def dispatch_mode(cfg, entry):
    """How the coordinator dispatches ready beads: fanout (one bead per developer
    sub-agent) | collapsed (batch beads into a shared session) | auto (choose by budget).
    Config key `work.dispatch.mode`, default fanout. Unknown values fall back to fanout."""
    mode = str(dispatch_value(cfg, entry, "mode", "fanout"))
    return mode if mode in ("fanout", "collapsed", "auto") else "fanout"


def dispatch_max_depth(cfg, entry):
    """How deep the coordinator may nest sub-agent dispatch: 0 (no sub-agents) |
    1 | 2. Config key `work.dispatch.max_depth`, default 2. Out-of-range values clamp to 2."""
    depth = int(dispatch_value(cfg, entry, "max_depth", 2))
    return depth if depth in (0, 1, 2) else 2


def dispatch_max_beads_per_session(cfg, entry):
    """Max beads a single collapsed dispatch session may hold before the coordinator
    fans out instead. Config key `work.dispatch.max_beads_per_session`, default 8."""
    return int(dispatch_value(cfg, entry, "max_beads_per_session", 8))


def dispatch_auto_budget(cfg, entry):
    """Budget (in m-sized-beads worth of work) an `auto`-mode session may absorb before
    the coordinator splits it. Config key `work.dispatch.auto_budget`, default 8."""
    return int(dispatch_value(cfg, entry, "auto_budget", 8))


def dispatch_max_action_retries(cfg, entry):
    """The `bh work next` loop-breaker threshold: escalate once a bead's own event record already
    shows N identical failed attempts of the same action. Config key
    `work.dispatch.max_action_retries`, default 2 (so the third attempt escalates).

    The count is DERIVED by counting event beads (`work_next.attempt_count`) — this knob sets a
    threshold, never a stored counter. Values below 1 clamp to 1: a threshold of 0 would escalate
    before anything had been tried."""
    return max(int(dispatch_value(cfg, entry, "max_action_retries", 2)), 1)


def dispatch_review_mode(cfg, entry):
    """Who reviews a dispatched bead: self (the developer self-reviews) | fresh (a
    separate reviewer seat). Config key `work.dispatch.review_mode`, default self.
    Unknown values fall back to self.

    `paired` (two seats sign off) depends on the resumable-agent spike and is not yet
    wired; selecting it does NOT silently no-op — it falls back to `fresh` with a
    warning so the bead still gets an independent reviewer rather than an unreviewed
    gate."""
    mode = str(dispatch_value(cfg, entry, "review_mode", "self"))
    if mode == "paired":
        _config._warning(
            "review_mode_paired_fallback",
            logger_name=__name__,
            requested="paired",
            effective="fresh",
            reason="paired review depends on the resumable-agent spike; not yet wired",
        )
        return "fresh"
    return mode if mode in ("self", "fresh") else "self"


def dispatch_reviewer_cross_seat(cfg, entry):
    """The reviewer cross-seat policy (roles/RBAC matrix §3): what happens when the seat approving
    a review gate is the same person who authored the bead (a rubber-stamp risk — including an
    agent self-approving its own dispatched work). `hard` (default, bh-e5kv) BLOCKS the
    self-approval so a `type:human` review gate always gets an independent sign-off; `advise` WARNS
    but lets the approval through — an explicit opt-out for a hive that knowingly runs a live-human-
    watching collapsed session (`review_mode: self`) and wants the shortcut back. Config key
    `work.dispatch.reviewer_cross_seat`; unknown values fall back to `hard` (fail closed — the
    review gate is a security boundary, not a UX nicety; was `advise` before bh-e5kv, which let the
    same self-approval action land sometimes blocked, sometimes merely warned, depending on
    whether the calling agent chose to heed an advisory message)."""
    mode = str(dispatch_value(cfg, entry, "reviewer_cross_seat", "hard"))
    return mode if mode in ("advise", "hard") else "hard"


def _dispatch_positive_float(cfg, entry, key, default, *, allow_zero=False):
    """A `work.dispatch.<key>` float that must not be negative (and, unless *allow_zero*, must
    not be zero either). A hand-edited `poll_interval: -1` would busy-spin the local runtime and
    a `terminate_grace: 0` would SIGKILL before SIGTERM could ever be honored, so both fall back
    to the default rather than being obeyed — the same tolerant-getter shape the other dispatch
    accessors use for an unknown enum value."""
    try:
        value = float(dispatch_value(cfg, entry, key, default))
    except (TypeError, ValueError):
        return float(default)
    if value < 0 or (value == 0 and not allow_zero):
        return float(default)
    return value


def dispatch_loop(cfg, entry):
    """Who owns the dispatcher loop for a hive: `bh` (default) | `gc`. Config key
    `work.dispatch.loop`. Under `gc` bh stands down from dispatch passes, the dispatcher lease,
    service install/start and reclaim (gas-city-runtime-seam-adr.md Decision 7). Unknown values
    fall back to `bh`, so a typo can never silently hand the loop away."""
    value = str(dispatch_value(cfg, entry, "loop", "bh")).strip().lower()
    return value if value in ("bh", "gc") else "bh"


def dispatch_poll_interval(cfg, entry):
    """Seconds the `local` runtime sleeps between poll passes. Config key
    `work.dispatch.poll_interval`, default 5.0. Gate latency is bounded by this
    (work-runtime-tiers-adr.md Limitation 1) — a push doorbell is explicitly out of scope."""
    return _dispatch_positive_float(cfg, entry, "poll_interval", 5.0)


def dispatch_max_concurrency(cfg, entry):
    """How many seat processes the `local` runtime may hold in flight at once. Config key
    `work.dispatch.max_concurrency`, default 2; values below 1 clamp to 1 (a cap of 0 would be a
    loop that can never dispatch, which is a silent stall rather than a bound).

    IN-PROCESS ONLY, and it resets on restart by design: it describes this loop process's own
    children, and a restarted process has none (loop-ownership-and-execution-memory-adr.md
    Decision 2)."""
    try:
        return max(int(dispatch_value(cfg, entry, "max_concurrency", 2)), 1)
    except (TypeError, ValueError):
        return 2


def dispatch_max_run_seconds(cfg, entry):
    """Per-run wall-time cap for one seat process. Config key `work.dispatch.max_run_seconds`,
    default 1800.0; `0` disables the cap. In-process, reset on restart — the sibling of
    `dispatch_max_concurrency` and the second half of v1's caps (token-budget enforcement is
    explicitly out and defers to bh-3yoh)."""
    return _dispatch_positive_float(cfg, entry, "max_run_seconds", 1800.0, allow_zero=True)


def dispatch_terminate_grace(cfg, entry):
    """Seconds between the reaper's group SIGTERM and its group SIGKILL. Config key
    `work.dispatch.terminate_grace`, default 5.0. The loop polls until the group is actually
    gone rather than assuming either signal worked (bh-a7so.2 §3)."""
    return _dispatch_positive_float(cfg, entry, "terminate_grace", 5.0)


def dispatch_envelope_grace(cfg, entry):
    """Seconds the loop holds the child's stdout pipe after signalling it, waiting for the priced
    envelope BEFORE reaping the group. Config key `work.dispatch.envelope_grace`, default 3.0
    (the envelope was measured at ~0.63s, bh-a7so.7 §4). That patience is the whole difference
    between a priced, attributed cancel and a silent one."""
    return _dispatch_positive_float(cfg, entry, "envelope_grace", 3.0)


def dispatch_seat_command(cfg, entry):
    """The command template the `local` runtime spawns for a seat. Config key
    `work.dispatch.seat_command`, default `bh-{role}` — the argv head of the settled role-binary
    contract (`bh-<seat> --workspace … --bead … --instructions … --session_id …`). Shell-split,
    with `{role}` substituted; a hive that installs its seat binaries elsewhere (or a demo that
    points at the reference stub) overrides this rather than patching the runtime."""
    return str(dispatch_value(cfg, entry, "seat_command", "") or "bh-{role}")


def dispatch_seat_bundle(cfg, entry) -> str:
    """The seat bundle `bh work loop` hands every seat it spawns, as `--bundle <path>`.

    Config key `work.dispatch.seat_bundle`. Default: the bundle shipped in this package
    (`assets/seat-bundle.json`) — NOT empty (bh-xrg1f).

    WHY THERE IS A DEFAULT AT ALL. A seat spawned with no bundle resolves baml-harness's
    `bare_seat`: `permission_mode: "plan"` plus a closed roster whose `ask: ["Bash(*)"]` is a
    refusal under headless `-p`. That is the right default for an unknown caller and the wrong
    one for this caller — a dispatched write seat that can reason but never act costs a full
    model turn per bead to produce `run_blocked`, then re-dispatches into the same denial until
    the loop-breaker fires on attempt count. It presents as an epic that spends money and never
    progresses rather than as an error.

    Set it to a path to use your own bundle. Set it to `"-"` to pass NO bundle and get the
    default-closed seat back — spelled explicitly, because "" cannot mean both "unset, give me
    the default" and "deliberately none".
    """
    declared = str(dispatch_value(cfg, entry, "seat_bundle", "") or "")
    if declared == "-":
        return ""
    return declared or str(asset("seat-bundle.json"))


def union_globs(cfg, entry) -> list:
    """Globs naming append-only files eligible for union conflict resolution.

    Resolved: per-hive ``entry['work']['conflict']['union_globs']`` > global
    ``work.conflict.union_globs`` > default ``[]`` (union disabled).
    """
    hive_conflict = ((entry or {}).get("work") or {}).get("conflict") or {}
    if "union_globs" in hive_conflict:
        return list(hive_conflict["union_globs"])
    glob_conflict = work_cfg(cfg).get("conflict") or {}
    if "union_globs" in glob_conflict:
        return list(glob_conflict["union_globs"])
    return []


def regenerate_entries(cfg, entry) -> list:
    """The hive's regenerate-tier entries (``RegenerateEntry``; generated-artifacts ADR A1.3).

    Per hive only: reads ``entry['work']['conflict']['regenerate']`` and never the global
    ``work.conflict.regenerate``, which is ignored (``bh config validate`` warns). Generator
    commands are specific to one tree, so a global entry would run one hive's scripts in every
    hive. The precedent is ``work.validation_bypass``; contrast :func:`union_globs`, where a
    global value is inherited.

    Absent is ``[]``, today's refresh. A hand-edited invalid list degrades to ``[]`` too, so the
    refresh falls back to today's plain merge and never runs a half-validated command;
    ``bh config validate`` is the loud diagnostic.
    """
    del cfg
    from .modules.config.contracts import ConflictConfig

    work = (entry or {}).get("work") or {}
    conflict = work.get("conflict") if isinstance(work, dict) else None
    raw = conflict.get("regenerate") if isinstance(conflict, dict) else None
    if not raw:
        return []
    try:
        return list(ConflictConfig.model_validate({"regenerate": raw}).regenerate)
    except ValueError:
        return []


def precious_globs(cfg, entry) -> list[str]:
    """Local-only content protected regardless of size, per-hive > global > defaults."""
    return list(work_value(cfg, entry, "precious_globs", DEFAULT_PRECIOUS_GLOBS))


def junk_globs(cfg, entry) -> list[str]:
    """Disposable trees excluded before filesystem inspection, per-hive > global > defaults."""
    return list(work_value(cfg, entry, "junk_globs", DEFAULT_JUNK_GLOBS))


def precious_min_bytes(cfg, entry) -> int:
    """Review threshold for unknown local-only content, per-hive > global > 1 MiB."""
    return int(work_value(cfg, entry, "precious_min_bytes", DEFAULT_PRECIOUS_MIN_BYTES))


def precious_names(cfg, entry) -> list[str]:
    """High-value file names looked for inside ignored folders, per-hive > global > defaults."""
    return list(work_value(cfg, entry, "precious_names", DEFAULT_PRECIOUS_NAMES))


def work_identity(cfg, entry, actor=""):
    """Merged agent identity profile (per-hive work.identity over global), normalized to
    {mode, name, email, signing_key, sign}. mode defaults to 'agent' when any field is set,
    else 'supervised' (inherit the human's git/signing config — stamp nothing).

    Per-developer attribution: when `actor` (a dev/<name>) names an entry in the `devs` mapping
    (`work.identity.devs[dev/<name>]` → {email, signing_key, sign, optional name}), that
    developer's overrides layer over the base identity so each developer's commits are authored +
    SSH-signed as its own seat — real ledger attribution, distinct from the human and from
    sibling developers. Default behavior is unchanged when no devs are configured or `actor` is
    empty.

    Key decision (bead .28): the mapping key is `devs` (matching the `dev/` seat prefix per the
    roles/RBAC matrix). The legacy key `crews` is still honored as a DEPRECATED alias — `devs`
    entries win on collision — so existing configs keep resolving through the migration window
    (removed later per limn/kkke sequencing)."""
    glob = dict(work_cfg(cfg).get("identity", {}) or {})
    hive = dict(((entry or {}).get("work", {}) or {}).get("identity", {}) or {})
    merged = {**glob, **hive}
    # `devs` is the canonical key; `crews` is the deprecated legacy alias (devs wins on collision).
    devs = {
        **(glob.get("crews") or {}),
        **(hive.get("crews") or {}),
        **(glob.get("devs") or {}),
        **(hive.get("devs") or {}),
    }
    merged.pop("crews", None)
    merged.pop("devs", None)
    if actor and actor in devs:
        merged = {**merged, **(dict(devs[actor] or {}))}
    mode = merged.get("mode") or ("agent" if merged else "supervised")
    return {
        "mode": mode,
        "name": merged.get("name"),
        "email": merged.get("email"),
        "signing_key": merged.get("signing_key"),
        "sign": bool(merged.get("sign", False)),
    }


def claim_authority(cfg, entry) -> str:
    """Named `ClaimAuthority` (claim_authority.py) `bh work claim`/`submit` use to mint + resolve
    the acting seat: default `local` (Tier 0, `LocalTrustAuthority` — LOCAL-TRUST ONLY, see that
    module's docstring). Config key `work.identity.authority`, layered per-hive over global."""
    glob = dict(work_cfg(cfg).get("identity", {}) or {})
    hive = dict(((entry or {}).get("work", {}) or {}).get("identity", {}) or {})
    merged = {**glob, **hive}
    return str(merged.get("authority") or "local")


def attest_config(cfg, entry):
    """The typed `work.attest` section (Attested Green ADR, Amendment 1), layered per-hive over
    global field by field: `keys` (a per-hive list replaces the global one), `impact.backend`,
    `impact.timeout_seconds`, `impact.on_unresolved`, and the `trivial` and `semantic` policy
    sections.

    Absent is today's behavior — no keys, `native-full`. A hand-edited invalid catalog degrades
    to NO keys and an invalid impact section to `native-full`: both only ever invalidate more,
    never less. `on_unresolved=strict` deliberately inverts that invariant as an opt-in
    development diagnostic: it refuses to run any key when selection cannot answer. The
    normative production mode is `fallback`; an invalid impact section degrades to that mode,
    while `bh config validate` remains the loud diagnostic gate."""
    from .modules.config.contracts import (
        AttestConfig,
        AttestImpactConfig,
        AttestKeyConfig,
        AttestSemanticConfig,
        AttestTrivialConfig,
        AttestVersionBumpConfig,
    )

    raw_keys = layered(cfg, entry, "work.attest", "keys", []) or []
    try:
        keys = AttestConfig(keys=TypeAdapter(list[AttestKeyConfig]).validate_python(raw_keys)).keys
    except ValueError:
        keys = []
    impact = {}
    for field in ("backend", "timeout_seconds", "on_unresolved"):
        value = layered(cfg, entry, "work.attest.impact", field, None)
        if value is not None:
            impact[field] = value
    try:
        impact_cfg = AttestImpactConfig(**impact)
    except ValueError:
        impact_cfg = AttestImpactConfig()
    trivial = {}
    for field in ("enabled", "paths", "keys"):
        value = layered(cfg, entry, "work.attest.trivial", field, None)
        if value is not None:
            trivial[field] = value
    try:
        trivial_cfg = AttestTrivialConfig(**trivial)
    except ValueError:
        # An invalid trivial section degrades to OFF, which invalidates more, never less --
        # the same direction every other degradation in this function takes.
        trivial_cfg = AttestTrivialConfig()
    bump = {}
    for field in ("enabled", "paths", "keys"):
        value = layered(cfg, entry, "work.attest.version_bump", field, None)
        if value is not None:
            bump[field] = value
    try:
        bump_cfg = AttestVersionBumpConfig(**bump)
    except ValueError:
        bump_cfg = AttestVersionBumpConfig()  # invalid degrades to OFF: invalidates more
    semantic = {}
    for field in ("enabled", "command", "timeout_seconds"):
        value = layered(cfg, entry, "work.attest.semantic", field, None)
        if value is not None:
            semantic[field] = value
    try:
        semantic_cfg = AttestSemanticConfig(**semantic)
    except ValueError:
        semantic_cfg = AttestSemanticConfig()
    drift = {}
    for field in ("drift_check", "drift_check_timeout_seconds"):
        value = layered(cfg, entry, "work.attest", field, None)
        if value is not None:
            drift[field] = value
    try:
        AttestConfig(**drift)
    except ValueError:
        # An invalid drift section degrades to UNSET; under `model: keys` an unset drift check
        # is itself drift, so this only ever invalidates more.
        drift = {}
    return AttestConfig(
        keys=keys,
        impact=impact_cfg,
        trivial=trivial_cfg,
        version_bump=bump_cfg,
        semantic=semantic_cfg,
        **drift,
    )


# ---- release (release-order planning, bh-k2j8) -------------------------------
RUN_STORE_ADAPTERS = ("filesystem", "sqlite")


def validation_run_store(host=None) -> str:
    """``work.validation_run_store`` (bh-p65vt6; default ``filesystem``): which run-record store
    adapter THIS host reads validation runs through -- ``filesystem`` (the manifest scan) or
    ``sqlite`` (the verified SQLite index over the same manifests).

    HOST layer only: read from ``host`` (default: the validated host document,
    ``config.load_host()``), never from ``config.load()``'s merged view, so no fleet document can
    switch a frame's store. Only the exact string ``sqlite`` selects the index; anything else,
    and an unreadable host layer, reads ``filesystem``.

    Every run-store lookup asks, and a host document load costs ~20 ms, so the answer for the
    default document is remembered against that file's identity (path, inode, size, mtime,
    ctime) and re-read as soon as the file changes."""
    global _run_store_choice
    signature = None
    if host is None:
        signature = _host_file_signature()
        remembered = _run_store_choice
        if signature is not None and remembered is not None and remembered[0] == signature:
            return remembered[1]
    try:
        host = host if host is not None else _config.load_host()
    except Exception:  # noqa: BLE001 -- an unreadable host layer never opts a frame in
        return "filesystem"
    work = host.get("work") if isinstance(host, dict) else None
    chosen = work.get("validation_run_store") if isinstance(work, dict) else None
    answer = "sqlite" if chosen == "sqlite" else "filesystem"
    if signature is not None:
        _run_store_choice = (signature, answer)
    return answer


_run_store_choice: tuple[tuple, str] | None = None


def _host_file_signature() -> tuple | None:
    try:
        path = _config.config_path()
    except Exception:  # noqa: BLE001 -- no resolvable host file: read it, do not remember
        return None
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return (str(path), None)
    except OSError:
        return None
    return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


# Advisory release-order policy consulted by the dispatcher's start-verdict and the
# merger's merge-order (release_order.py, sibling beads) — never obeyed blindly, and a
# no-op when unset (falls back to today's FCFS behavior).
# Precedence: per-hive entry['release'][key] > global release[key] > built-in default.


__all__ = [
    "work_cfg",
    "work_value",
    "routing_policy",
    "routing_tiers",
    "validate_cmd",
    "validate_cmd_is_configured",
    "gate_model",
    "gate_profile",
    "gate_stateful_probe",
    "validation_bypass_enabled",
    "validation_mode",
    "demo_cmd",
    "review_gate",
    "work_runtime",
    "work_landing",
    "push_remote",
    "integration_branch",
    "pr_base",
    "max_commits",
    "DEFAULT_LEDGER_TTL",
    "_DURATION",
    "duration_seconds",
    "ledger_ttl",
    "DEFAULT_CARRY_MAX_ROOTS",
    "carry_high_water",
    "carry_max_roots",
    "enforce_signing",
    "beads_explicit_routing",
    "beads_route",
    "batch_max_size",
    "dispatch_value",
    "dispatch_mode",
    "dispatch_max_depth",
    "dispatch_max_beads_per_session",
    "dispatch_auto_budget",
    "dispatch_max_action_retries",
    "dispatch_review_mode",
    "dispatch_reviewer_cross_seat",
    "_dispatch_positive_float",
    "dispatch_loop",
    "dispatch_poll_interval",
    "dispatch_max_concurrency",
    "dispatch_max_run_seconds",
    "dispatch_terminate_grace",
    "dispatch_envelope_grace",
    "dispatch_seat_command",
    "dispatch_seat_bundle",
    "union_globs",
    "regenerate_entries",
    "precious_globs",
    "junk_globs",
    "precious_min_bytes",
    "precious_names",
    "work_identity",
    "claim_authority",
    "attest_config",
    "RUN_STORE_ADAPTERS",
    "validation_run_store",
]
