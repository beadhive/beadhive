"""`bh hive ready` — read-only AGF readiness check for the current hive.

Verifies core AGF setup (required) plus optional integrations, prints a yes/no verdict
(exit 0 ready / 1 not), and with ``-v`` a per-line-item breakdown. Read-only: no writes,
no bd/git lifecycle. Live observaloop/grafana probes run ONLY when the integration is
enabled (otherwise the line is N/A, never probed).
"""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import NamedTuple

import typer

from . import (
    config,
    config_leak_guard,
    daemon_supervisor,
    dolt_health,
    gitworkspace_plugin,
    hive,
    hive_schema,
    jsonout,
    observaloop,
    otel,
    plugins,
    registry,
    store_locator,
    validate_probe,
)
from .bootstrap.build_verify import BUILD_VERIFY_NONE_BOUND, collect_build_verify_diagnostics
from .bootstrap.removed_impact_backends import removed_backend_warnings
from .config_work_settings import attest_config
from .hive import _is_plugin_installed  # shared with the installer (defined in hive.py)
from .identity import workspace_identity
from .kernel.plugins import DiagnosticSeverity
from .modules.hives import HiveDiagnostic, ReadinessCheck, ReadinessResult
from .run import run

# Same marker hive._ensure_agf_hint writes into AGENTS.md / CLAUDE.md.
AGF_MARKER = "<!-- bh:agf:start"

# state → glyph: ok=present/up, missing=required gap (fails), off=optional not set up,
# na=integration disabled so not probed, warn=optional degradation (never fails the gate).
_GLYPH = {"ok": "✓", "missing": "✗", "off": "•", "na": "-", "warn": "!"}


class Check(NamedTuple):
    label: str
    required: bool
    state: str  # ok | missing | off | na | warn
    detail: str = ""


def _repo_root(cwd=None) -> Path:
    res = run(["git", "rev-parse", "--show-toplevel"], check=False, capture=True, cwd=cwd)
    return Path(res.stdout.strip()) if res.returncode == 0 else Path.cwd()


def _has_bundled_skill(cfg=None, entry=None, root: Path = Path()) -> bool:
    """True when role skills are available: plugin installed (plugin mode) OR local skills/ dir.

    In plugin mode: accepts the agf plugin install as equivalent to a local skills copy.
    In copy mode (or when plugin is not installed): falls back to the local skills/ check."""
    if config.claude_source(cfg, entry) == "plugin":
        plugin = config.claude_plugin_name(cfg, entry)
        if _is_plugin_installed(plugin):
            return True
        # Local override (.claude/agents/<seat>.md) also OK even in plugin mode.
    dst = root / "skills"
    if not dst.is_dir():
        return False
    names = {p.name for p in config.skills_src().iterdir() if p.is_dir()}
    return any((dst / n).is_dir() for n in names)


def _has_bundled_agent(cfg=None, entry=None, root: Path = Path()) -> bool:
    """True when seat agents are available: plugin installed (plugin mode) OR local .claude/agents/.

    In plugin mode: accepts the agf plugin install as equivalent to local agent files.
    A local .claude/agents/<seat>.md override also satisfies the check (it outranks the plugin
    and will load instead).  In copy mode: only local files count."""
    if config.claude_source(cfg, entry) == "plugin":
        plugin = config.claude_plugin_name(cfg, entry)
        if _is_plugin_installed(plugin):
            return True
    dst = root / ".claude" / "agents"
    if not dst.is_dir():
        return False
    names = {p.name for p in config.agents_src().iterdir() if p.suffix == ".md"}
    return any((dst / n).is_file() for n in names)


def _required(label: str, ok: bool, ok_detail: str, miss_detail: str) -> Check:
    return Check(label, True, "ok" if ok else "missing", ok_detail if ok else miss_detail)


def _runtime_check(cfg, entry) -> Check:
    """Required: the hive's `work.runtime` must resolve. Config load checks the name's syntax
    only, so an unregistered name (no installed `beadhive.runtimes` entry point) surfaces here,
    with the registered names and what to install."""
    from .modules.config.domain.runtime_names import validate_runtime_name

    name = config.work_runtime(cfg, entry)
    try:
        validate_runtime_name(name)
    except ValueError as exc:
        return Check("work.runtime", True, "missing", str(exc))
    return Check("work.runtime", True, "ok", name)


def _escalation_parent_check(cfg) -> Check:
    """Where `bh escalate` files. With no HQ configured, none is needed and the line is green
    information (bh-73dtoo). A configured HQ that is not on this machine fails the gate."""
    label = "escalation parent"
    if registry.hive_of_kind(cfg, registry.HQ_KIND) is not None:
        return Check(label, False, "ok", f"HQ registered (kind={registry.HQ_KIND})")
    if not config.hq_configured(cfg):
        return Check(label, False, "ok", "no HQ — none is needed on one machine")
    what, run = config.hq_recovery(cfg)
    return Check(label, True, "missing", f"{what} — {run}")


def _seat_program_check(cfg, entry) -> Check | None:
    """Optional: under `work.runtime: local`, does the program each loop-spawned role execs
    resolve on this shell's PATH (bh-hywm7)? `bh work loop` refuses before any claim when one
    does not; this line says so ahead of time. A warning, never a failure: a hive that never runs
    the loop needs no seat program.

    Quiet (no line) for every other runtime and for a hive whose loop is delegated
    (`work.dispatch.loop: gc`): those start seats on their own host and environment, which this
    check cannot see, so it does not guess. A program relative to the bead worktree is `na`:
    it can only be judged at launch. Never runs the program."""
    from . import dispatch_loop_owner, localloop, seat_program

    if config.work_runtime(cfg, entry) != "local" or dispatch_loop_owner.hive_delegated(cfg, entry):
        return None
    command = config.dispatch_seat_command(cfg, entry)
    roles = sorted(set(localloop.ROLE_FOR_ACTION.values()))
    results = {role: seat_program.check(command, role) for role in roles}
    refused = [role for role, res in results.items() if res.refuses]
    if refused:
        # Never the template itself: its arguments may carry credentials (bh-hywm7).
        first = refused[0]
        text = seat_program.refusal_text(results[first], role=first)
        others = ", ".join(f"{r} ({results[r].shown or 'no program'})" for r in refused[1:])
        also = f" Also refused: {others}." if others else ""
        return Check("seat programs", False, "warn", f"{text}{also}")
    unknown = [role for role, res in results.items() if res.state == seat_program.UNKNOWN]
    if unknown:
        res = results[unknown[0]]
        return Check("seat programs", False, "na", f"{res.shown!r} not checked: {res.detail}")
    found = sorted({results[role].path for role in roles})
    return Check("seat programs", False, "ok", f"every role resolves: {', '.join(found)}")


def _otel_sdk_check(cfg) -> Check:
    """Required (fails readiness) once ``otel.enabled`` is true: the config asserts a capability
    the binary must actually have. Config default is false (bh-vy4t9), so this is N/A — never
    probed, never failing — for every default install; it only engages for a hive that opted in.
    Mirrors the ``otel_install_hint`` warning's own gap detection (``beadhive.otel.init``) so
    readiness and the per-invocation hint agree on what "installed" means."""
    if not config.otel_enabled(cfg):
        return Check("otel SDK", False, "na", "disabled (otel.enabled=false)")
    return _required(
        "otel SDK",
        otel.sdk_importable(),
        "opentelemetry SDK installed",
        "otel.enabled=true but the SDK is not installed — "
        f"pip install '{config.BINARY_NAME}[otel]'",
    )


def _observaloop_checks(cfg, entry) -> list[Check]:
    """observaloop profile + grafana dashboard — live-probed only when enabled."""
    if not config.observaloop_enabled(cfg, entry):
        na = "disabled (otel/observaloop off)"
        return [
            Check("observaloop profile", False, "na", na),
            Check("grafana dashboard", False, "na", na),
        ]
    profile = config.observaloop_profile_name(cfg, entry or {})
    if not observaloop.is_available(cfg):
        gap = "observaloop unavailable — install plugin or set observaloop.command"
        return [
            Check("observaloop profile", False, "off", gap),
            Check("grafana dashboard", False, "off", gap),
        ]
    proto = config.otel_protocol(cfg)
    endpoint = observaloop.endpoint_for(profile, proto, cfg) if profile else None
    prof = Check(
        "observaloop profile",
        False,
        "ok" if endpoint else "off",
        f"profile '{profile}' "
        f"{'up' if endpoint else f'down — `{config.BINARY_ALIAS} hive init --observaloop`'}",
    )
    vis = observaloop.visualizer_status(cfg)
    reachable = isinstance(vis, dict) and vis.get("reachable")
    graf = Check(
        "grafana dashboard",
        False,
        "ok" if reachable else "off",
        "visualizer reachable" if reachable else "visualizer not reachable",
    )
    return [prof, graf]


def _plugin_checks(cfg, entry) -> list[Check]:
    """Generic readiness line per registered plugin — loops plugins.registry() so no integration
    is hardcoded here. Disabled plugins are N/A (never live-probed, mirroring the observaloop
    convention); enabled plugins run their live ``readiness`` probe for an ok/missing state."""
    checks: list[Check] = []
    for port in plugins.readiness_ports(cfg, entry):
        if not port.enabled():
            checks.append(Check(port.plugin_id, False, "na", "disabled"))
            continue
        state, detail = port.probe(cfg, entry) or ("off", "unknown")
        checks.append(Check(port.plugin_id, False, state, detail))
    return checks


def _tracker_adapter_checks(cfg, entry) -> list[Check]:
    """One INFORMATIONAL line per store of this hive that binds a tracker adapter (T2 of the
    tracker.adapter ADR, rules R6/R9/R12). Never required: a new required check would drop
    frames out of conformance, so the line can only be ok / na / off / warn. A hive that binds
    nothing gets no line at all, and the composition is not even built for it. Offline: no
    network, no package import, no credential read."""
    if entry is None:
        return []
    from .bootstrap.tracker_readiness import READY_LABEL, has_binding, tracker_store_rows

    if not has_binding([entry]):
        return []
    rows = tracker_store_rows(
        [entry], plugins=cfg.get("plugins"), plugin_kernel=cfg.get("plugin_kernel")
    )
    return [
        Check(READY_LABEL, False, row.check_state(), f"{row.scope}: {row.detail}") for row in rows
    ]


def _link_coverage_check(cfg, entry, root: Path | None = None) -> list[Check]:
    """One INFORMATIONAL line with the cached link-coverage ratios (``docs/BACKFILL.md``
    "Coverage"). Opt-in: nothing, and the cache is not even opened, unless
    ``backfill.coverage.enabled``. Never required, so a low or missing figure is a ``warn`` /
    ``off`` line and can never fail readiness. One small file read: no bd export, no git log."""
    from . import backfill_coverage  # lazy: only an enabled check pays for the import

    try:
        advisory = backfill_coverage.advisory_for(cfg, entry, root or Path.cwd(), config.home())
    except Exception as exc:  # noqa: BLE001 - advisory: an unreadable config never fails readiness
        return [Check("link coverage", False, "warn", f"unavailable: {exc}")]
    if advisory is None:
        return []
    state = {"ok": "ok", "warn": "warn", "never": "off", "stale": "warn"}[advisory.state.value]
    return [Check("link coverage", False, state, advisory.summary())]


def _build_verify_checks(cfg, entry, root: Path) -> list[Check]:
    """Project plugin diagnostics; errors fail readiness because impact would be unsound."""
    attest = attest_config(cfg, entry)
    diagnostics = collect_build_verify_diagnostics(
        str(root), attest, plugin_kernel=cfg.get("plugin_kernel")
    )
    if not diagnostics:  # explicit, never a silent return
        return [Check("build verify", False, "off", f"skipped: {BUILD_VERIFY_NONE_BOUND}")]
    return [
        Check(
            f"{diagnostic.plugin_id} {diagnostic.code.value}",
            True,
            "missing" if diagnostic.severity is DiagnosticSeverity.ERROR else "ok",
            diagnostic.detail,
        )
        for diagnostic in diagnostics
    ]


def _removed_backend_checks(cfg, entry) -> list[Check]:
    """One warning line per setting naming a removed backend; nothing for a clean config."""
    return [
        Check("removed backend", False, "warn", message)
        for message in removed_backend_warnings(attest_config(cfg, entry), cfg)
    ]


def _git_workspace_check(cfg, entry) -> Check:
    """git-workspace's readiness line, called directly rather than through `_plugin_checks`
    (bh-hsus.4): it is a required dep (`deps.py`, `required=ALWAYS`), not a `plugins.Plugin`, so
    it has no `enabled` flag to gate the generic loop on — it is always live-probed, same as
    `_dolt_server_check` / `_schema_version_check` below."""
    state, detail = gitworkspace_plugin.readiness(cfg, entry) or ("off", "unknown")
    return Check("git-workspace", False, state, detail)


def _grant_check(cfg, root: Path, provider: str, org: str, repo: str) -> Check:
    """Claude-specific: is `.claude/settings.local.json`'s allowWrite grant current for this
    hive's worktree root (`hive._install_sandbox_grant`)? Codex has no equivalent grant file
    bh can write — its own reachability is reported separately by `_codex_sandbox_check`, so
    a green line here says nothing about a Codex session (bh-rpzaj).

    bh-n0m7n: a SECOND ok path — a GLOBAL grant (`bh hive init --claude --global`,
    `hive.global_grant_is_current`) covering the whole worktrees_root() flips this green too,
    even with no per-hive entry of its own. Checked only as a fallback: a current per-hive grant
    always wins first, and a stale per-hive grant still reports off (with its own refresh
    command) rather than silently falling through — Claude's settings layers are believed
    additive (unlike Codex's TOML tables, which shadow — see hive.py), so this ordering is
    purely "prefer the more specific message," not a correctness requirement."""
    cur = hive.grant_is_current(cfg, root, provider, org, repo)
    if cur:
        return Check("sandbox grant", False, "ok", "current")
    if hive.global_grant_is_current(cfg):
        return Check("sandbox grant", False, "ok", "current (global grant)")
    if cur is None:
        return Check(
            "sandbox grant", False, "off", f"no grant — `{config.BINARY_ALIAS} hive init --claude`"
        )
    return Check(
        "sandbox grant",
        False,
        "off",
        f"stale (hive moved) — `{config.BINARY_ALIAS} hive init --claude -f`",
    )


def _codex_sandbox_check(cfg, root: Path, provider: str, org: str, repo: str) -> Check:
    """bh-rpzaj: unlike Claude (`_grant_check`), Codex's writable roots normally come from
    however `codex` itself was launched, invisible to bh ahead of time — so this first reports
    whether the hive's *persistent* worktree root falls inside Codex's DEFAULT sandbox (cwd +
    $TMPDIR, `config.codex_default_sandbox_covers`), surfacing the gap here instead of showing
    up later as a Codex sub-agent unable to edit a worktree `bh work assign`/`claim` already
    provisioned. Ephemeral worktrees (the default) already live in the OS temp dir, always
    reachable, so this is N/A for them.

    bh-odulu: a SECOND ok path — `hive._install_codex_sandbox_grant` (`bh hive init --codex`)
    now CAN write Codex a project-local grant (`.codex/config.toml`), so a current one for this
    hive flips this green even when the root sits outside cwd/$TMPDIR; a stale one (root moved)
    still reports off with the exact refresh command. Does NOT touch
    `worktree._refuse_if_codex_unreachable` applies the same managed-grant precedence when it
    provisions a worktree, while the readiness line remains the operator-facing signal that a
    grant is present and current.

    bh-n0m7n: a THIRD ok path — a GLOBAL grant (`bh hive init --codex --global`,
    `hive.global_codex_grant_is_current`) covering the whole worktrees_root() flips this green
    too, when no per-hive grant is present. Checked ONLY as a fallback after a stale per-hive
    grant, never instead of it: empirically, a project-local `.codex/config.toml`'s
    `[sandbox_workspace_write]` table fully SHADOWS the ambient global one rather than merging
    (see hive.py's comment above `_CODEX_MARK_START`) — a hive with a stale per-hive grant is
    NOT rescued by an otherwise-valid global one, so `cur is False` still reports off rather than
    falling through to the global check."""
    # Keyed off the EFFECTIVE root, not worktrees.ephemeral: the macOS ephemeral default is the
    # disk root, outside $TMPDIR (bh-uwlsw). A legacy in-use $TMPDIR root is covered by the OS
    # temp dir, so checking the primary root is sufficient.
    if not config.worktrees_root_needs_grant(cfg):
        return Check("codex sandbox", False, "na", "worktree root under OS temp — always reachable")
    wt_root = config.worktrees_root(cfg)
    if config.codex_default_sandbox_covers(wt_root):
        return Check("codex sandbox", False, "ok", f"{wt_root} is under cwd/$TMPDIR")
    cur = hive.codex_grant_is_current(cfg, root, provider, org, repo)
    if cur:
        return Check(
            "codex sandbox", False, "ok", f"{wt_root} — current grant (.codex/config.toml)"
        )
    if cur is False:
        return Check(
            "codex sandbox",
            False,
            "off",
            f"{wt_root} is outside Codex's default sandbox (cwd + $TMPDIR) — grant is stale "
            f"(hive moved root) — re-run `{config.BINARY_ALIAS} hive init --codex -f`",
        )
    if hive.global_codex_grant_is_current(cfg):
        return Check(
            "codex sandbox",
            False,
            "ok",
            f"{wt_root} — current global grant (~/.codex/config.toml)",
        )
    return Check(
        "codex sandbox",
        False,
        "off",
        f"{wt_root} is outside Codex's default sandbox (cwd + $TMPDIR) — "
        "move worktrees.path under $TMPDIR (not advisable on macOS, which purges it), "
        f"launch codex with --add-dir {wt_root}, or "
        f"`{config.BINARY_ALIAS} hive init --codex`",
    )


def _deprecation_checks(root: Path) -> list[Check]:
    """Warn-level drift signals (never fail the gate): legacy .beads/PRIME.md (deprecated —
    steering is bh-owned) and bd-authored CLAUDE.md 'BEADS INTEGRATION' blocks (their embedded
    template drifts with the installed bd binary; the bh AGF stanza is canonical)."""
    checks: list[Check] = []
    if (root / ".beads/PRIME.md").exists():
        checks.append(
            Check(
                "PRIME.md",
                False,
                "warn",
                ".beads/PRIME.md is deprecated — remove it (steering is bh-owned)",
            )
        )
    claude_md = root / "CLAUDE.md"
    if claude_md.exists() and "BEGIN BEADS INTEGRATION" in claude_md.read_text(errors="ignore"):
        checks.append(
            Check(
                "bd CLAUDE.md block",
                False,
                "warn",
                "bd-authored BEADS INTEGRATION block present — bh's AGF stanza is "
                "canonical; remove the block (its embedded template drifts with bd)",
            )
        )
    return checks


def _validate_cmd_check(cfg, entry, root: Path) -> Check:
    """Nudge for bh-l44i: an operator who never set `work.validate_cmd` is riding the
    `just check` default. A named override — even a compile-only one — is a deliberate choice
    and stays green; only an unconfigured default that RESOLVES (via validate_probe, following
    the hive's own justfile — not a string guess) to provably test-free gets the warn. Anything
    the probe can't resolve (no justfile, a non-`just` command, an unresolvable recipe) stays
    green too — an unconfirmed guess is not grounds for a warning (bh-l44i's rework: the naive
    substring heuristic fired on the fleet-wide dominant `just check` -> ... -> pytest chain)."""
    cmd = config.validate_cmd(cfg, entry)
    if config.validate_cmd_is_configured(cfg, entry):
        return Check("validate_cmd", False, "ok", f"configured: {cmd!r}")
    probe = validate_probe.probe_validate_cmd(cmd, root)
    if probe is True:
        return Check(
            "validate_cmd",
            False,
            "warn",
            f"default {cmd!r} does not look like it runs tests — set work.validate_cmd "
            "explicitly if that's intentional (a compile-only default silently lets test "
            "regressions merge clean)",
        )
    detail = f"default: {cmd!r} (runs tests)" if probe is False else f"default: {cmd!r}"
    return Check("validate_cmd", False, "ok", detail)


def _internal_store_check(entry, root: Path) -> Check | None:
    """Required: a server-mode hive's internal database must EXIST (bh-ky918).

    A furnished hive tracks `.beads/` scaffolding, so `.beads/` present proves nothing: on a new
    host the database may never have been cloned, and every bd verb then fails with
    `database not found`. Pure filesystem probe of the shared server's data directory (never
    starts a server); None (not applicable) for embedded/unknown mode, a missing `.beads/`
    (already reported by `beads initialized`) or a remote bd server whose data dir is not local.
    The remediation is re-running onboarding, never `bd bootstrap`: with no local store bd's
    tip plans a clone of the code origin's refs/dolt/data, a stale or public corpus.

    Also None unless the hive entry declares an HQ `dolt_remote` descriptor (bh-8stik): the same
    gate as onboard's `_internal_store_missing`. Without one there is nothing to clone from, so a
    personal/zero-footprint hive whose database lives elsewhere must not fail `hives-ready`."""
    if not (entry or {}).get("dolt_remote"):
        return None
    if not (root / ".beads").is_dir() or store_locator.dolt_mode(root) != "server":
        return None
    if os.environ.get("BEADS_DOLT_SERVER_HOST", "") not in {"", "127.0.0.1", "localhost", "::1"}:
        return None
    prefix = str((entry or {}).get("prefix") or "")
    database = store_locator.server_database(root, prefix)
    if not database or store_locator.has_direct_server_database(database):
        return None
    return Check(
        "internal store",
        True,
        "missing",
        f"database {database!r} not found on the shared Dolt server — re-run "
        f"`{config.BINARY_ALIAS} hive onboard` to clone it from the HQ remote "
        "(do NOT run `bd bootstrap`: it targets the code origin's refs/dolt/data)",
    )


def _dolt_server_check(root: Path) -> Check:
    """Store-engine liveness (bh-areg.3): embedded mode has no liveness question at all (the
    engine is in-process) — ``na`` there, matching observaloop's disabled-integration
    convention, so an unmigrated hive (the common case today) is unaffected.

    Advisory only (``warn``, never ``missing``/required) when a mode-(a) hive's shared server
    is unreachable — copying `setup.dolt_fix_advisory`'s shape (informs without blocking,
    per this bead's own DESIGN note): a down server is an OPERATIONAL fact that changes hour
    to hour, not a structural AGF-setup gap, so it must never flip `bh hive ready`'s exit code.
    """
    mode = store_locator.dolt_mode(root)
    mismatch = dolt_health.mismatch_reason(root)
    if mismatch:
        return Check("dolt server", False, "warn", mismatch)
    if mode != "server":
        return Check("dolt server", False, "na", "embedded (no server)")
    probe = dolt_health.probe_shared_server()
    if probe.reachable:
        return Check("dolt server", False, "ok", probe.detail)
    return Check(
        "dolt server",
        False,
        "warn",
        f"{probe.detail} — bd verbs will hard-fail until it's back; start it with "
        "`bd dolt start` (bh does not auto-start it or fall back to embedded)",
    )


def _tracked_sync_remote_check(entry, root: Path) -> Check:
    """Required: a tracked ``.beads/config.yaml`` ``sync.remote`` on a hive with a non-Git
    internal remote publishes a private store address into code history (bh-j75nl). Silent
    (``na``) for every hive that cannot leak: untracked config, no ``sync.remote``, or a Git
    remote."""
    finding = config_leak_guard.leak_finding(entry, root)
    if finding is None:
        return Check("tracked sync.remote", False, "na", "none exposed")
    return Check("tracked sync.remote", True, "missing", finding)


def _off_writer(cfg, root: Path):
    """The :class:`~beadhive.write_policy.OffPrimary` naming the hive's writer when this host is
    not it, else ``None`` (this host is the writer, a single-host factory, or the fence cannot be
    read). ``None`` keeps the writer's migration wording: a reset hint is only safe where the
    hive's writer is known to be another frame."""
    from . import write_policy

    try:
        return write_policy.off_primary(cfg=cfg, hive_dir=root)
    except Exception:  # noqa: BLE001 - unreadable fence: fall back to the writer's wording
        return None


def _repoint_hint(name: str, desired: str, writer: str) -> str:
    """Steps for a replica whose HQ-declared remote already holds the corpus: repoint the
    registration, fetch, then hard-reset to the remote head. Printed only, never run."""
    return (
        f"this host is not the hive's writer ({writer or 'another frame'}), so HQ's remote "
        "already holds the corpus — repoint, fetch and reset: "
        f"(1) `bd dolt remote remove {name}` then `bd dolt remote add {name} {desired}`; "
        f"(2) `bd sql \"CALL DOLT_FETCH('{name}')\"`; "
        f"(3) `bd sql \"CALL DOLT_RESET('--hard', '{name}/main')\"` "
        "(discards local commits that are not on HQ's remote)"
    )


def _dolt_remote_check(cfg, entry, root: Path) -> Check:
    """Required: bd's Dolt remote registration matches the hive's HQ descriptor (bh-l0mdoq).

    Reuses :func:`beadhive.dolt_remote_reconcile.reconcile_hive` read-only (``dry_run``, no
    credential resolution): one local ``bd dolt remote list``, no network round trip, and
    nothing is ever repointed. ``no-descriptor`` / ``no-local-store`` are not applicable; a
    missing registration is an advisory ``hive remote --reconcile`` nudge, and an unreadable
    listing is advisory too (an operational fact, like a down server). A registration that
    points elsewhere fails, and its remediation depends on this host's role: the writer must move
    the corpus (a migration), a replica only repoints, fetches and resets."""
    from . import dolt_remote_reconcile as reconcile

    label = "dolt remote"
    if not (entry or {}).get("dolt_remote"):
        detail = "no HQ remote descriptor" if config.hq_configured(cfg) else "no remote declared"
        return Check(label, False, "na", detail)
    try:
        report = reconcile.reconcile_hive(
            entry, cfg, dry_run=True, check_credentials=False, hive_dir=root
        )
    except Exception as exc:  # noqa: BLE001 - a readiness line, never a crash
        return Check(label, False, "warn", f"{type(exc).__name__} while comparing")
    outcome = reconcile.Outcome
    if report.outcome in {outcome.NO_DESCRIPTOR, outcome.NO_LOCAL_STORE}:
        return Check(label, False, "na", report.detail)
    if report.outcome == outcome.IN_SYNC:
        return Check(label, True, "ok", f"{report.remote} → {report.desired}")
    if report.outcome == outcome.WOULD_ADD:
        return Check(
            label,
            False,
            "warn",
            f"{report.remote!r} not registered — `{config.BINARY_ALIAS} hive remote "
            f"{report.hive} --reconcile`",
        )
    if report.outcome == outcome.ERROR:
        return Check(label, False, "warn", report.detail)
    if report.outcome != outcome.MIGRATION_REQUIRED:
        return Check(label, True, "missing", f"{report.outcome.value}: {report.detail}")
    where = f"{report.remote} → {report.actual}, HQ declares {report.desired}"
    off = _off_writer(cfg, root)
    if off is not None:
        hint = _repoint_hint(report.remote, report.desired, off.writer)
        return Check(label, True, "missing", f"{where}; {hint}")
    return Check(label, True, "missing", f"{where}; {report.detail}")


def _state_published_check(root: Path) -> Check:
    """Optional: this hive's bead state is unpublished when its newest push failed (or a flush
    is pending) with no success since, read from the push log alone (bh-aagebe). Never fails
    the gate; ``na`` when nothing is unpublished or the store cannot be named."""
    from . import state_push, state_unpublished

    try:
        found = state_unpublished.current(store=state_push.store_key(root))
    except Exception:  # advisory: a probe that cannot answer reports nothing
        found = []
    if not found:
        return Check("state published", False, "na", "no unpublished bead state on record")
    return Check("state published", False, "warn", found[0].line())


def _remote_behind_check(cfg, root: Path) -> Check:
    """Optional: this hive's remote lags its local head past ``hive.sync.behind_after`` or
    ``behind_commits`` (bh-ilm1ey). Never fails the gate; ``na`` when in sync or unprovable."""
    import datetime

    from . import remote_behind, state_push

    try:
        found = remote_behind.evaluate(
            cfg,
            label=root.name,
            store=state_push.store_key(root),
            path=root,
            now=datetime.datetime.now(datetime.UTC),
        )
    except Exception:  # advisory: a probe that cannot answer reports nothing
        found = None
    if found is None:
        return Check("remote behind", False, "na", "remote is not behind local")
    return Check("remote behind", False, "warn", found.line())


def _push_lock_check(root: Path) -> Check:
    """Optional: this hive's store push lock is wedged when its holder has held it past the push
    timeout with no bd/dolt child (bh-hm1jnw), so every later push of the store queues behind
    it. Names the holder's pid; never fails the gate and never kills or breaks anything."""
    from . import state_push

    try:
        key = state_push.store_key(root)
        wedged = [w for w in state_push.wedged_locks() if w.store == key]
    except Exception:  # advisory: a probe that cannot answer reports nothing
        wedged = []
    if not wedged:
        return Check("push lock", False, "na", "no wedged push lock")
    return Check("push lock", False, "warn", wedged[0].line())


def _host_daemon_check(cfg) -> Check:
    """Optional daemon availability; direct CLI/stdio readiness never depends on it."""
    if not daemon_supervisor.configured(cfg):
        return Check("host daemon", False, "na", "disabled (host.daemon.enabled=false)")
    try:
        status = daemon_supervisor.daemon_service_status()
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return Check("host daemon", False, "warn", f"diagnostics unavailable: {exc}")
    readiness_detail = status.payload()["readiness"]["detail"]
    if status.healthy:
        return Check("host daemon", False, "ok", readiness_detail)
    lifecycle = (
        status.supervisor.start_command
        if status.supervisor.supported
        else status.supervisor.handoff
    )
    return Check(
        "host daemon",
        False,
        "warn",
        f"{status.state}: {readiness_detail} — {lifecycle} "
        "(bh does not auto-start the daemon or fall back)",
    )


def _schema_version_check(entry, root: Path) -> Check:
    """Read-only: this hive's recorded bd schema version vs. THIS host's bd (`bh-wnly`) — read
    from HQ's `hive_schema` record, WITHOUT opening this hive's own store (AC1 + AC5; `root` is
    accepted for signature symmetry with the other checks but deliberately unused — the whole
    point is not touching it). `bh doctor` is the refresh trigger (see `hive_schema`'s module
    docstring); this check only READS what doctor last recorded, so a hive `bh doctor` has never
    reached shows up honestly as "never recorded" (`warn`), never a silent green tick (AC4)."""
    del root  # unused — see docstring: this check must not touch the hive's own checkout/store
    if entry is None:
        return Check("bd schema version", False, "na", "hive not registered")
    try:
        provider, org, repo = registry.entry_triplet(entry)
    except registry.FleetEntryError as exc:
        return Check("bd schema version", False, "warn", f"malformed fleet entry — {exc}")
    hq_dir = config.hq_dir()
    if not (hq_dir / ".beads").is_dir():
        why = "HQ not on this machine" if config.hq_configured() else "no HQ"
        return Check("bd schema version", False, "na", f"{why} — not recorded")
    local = dolt_health.local_bd_schema_version()
    if local.version is None:
        if local.reason_code in dolt_health.PROBE_FAILURE_REASONS:
            # bd exists but the isolated scratch probe failed or timed out (bh-nzprm1): say so
            # with the reason. Bounded by the probe's own timeout; the other checks still run.
            return Check("bd schema version", False, "warn", local.detail)
        return Check("bd schema version", False, "na", "bd unavailable — can't judge")
    fallback = (
        " [fallback: known-version table, not measured]"
        if local.reason_code == dolt_health.REASON_FALLBACK
        else ""
    )

    record = hive_schema.try_load(hq_dir, provider, org, repo)
    if record is None:
        return Check(
            "bd schema version",
            False,
            "warn",
            f"never recorded — run `{config.BINARY_ALIAS} doctor` to populate",
        )
    age_days = hive_schema.age_seconds(record) / 86400.0
    advisory = dolt_health.schema_skew_advisory(str(entry["prefix"]), local, record.schema_version)
    if advisory:
        return Check(
            "bd schema version",
            False,
            "warn",
            f"v{record.schema_version} ahead of this bd's v{local.version} "
            f"(recorded {age_days:.1f}d ago){fallback}",
        )
    if hive_schema.is_stale(record):
        return Check(
            "bd schema version",
            False,
            "warn",
            f"last confirmed {age_days:.1f}d ago (v{record.schema_version}) — unverified "
            f"since; run `{config.BINARY_ALIAS} doctor` to refresh",
        )
    return Check(
        "bd schema version",
        False,
        "ok",
        f"v{record.schema_version} <= this bd's v{local.version} "
        f"(confirmed {age_days:.1f}d ago){fallback}",
    )


_STORE_UPGRADE_LABEL = "bd store upgrade"


def _store_upgrade_check(root: Path) -> Check | None:
    """A warning, in place of the recorded schema line, when this bd cannot use this hive's store
    until it is upgraded (bh-63drij). Unlike `_schema_version_check` it reads the store itself, so
    it speaks with no HQ too; ``None`` in every other case, including an unreadable store."""
    advice = dolt_health.store_upgrade_advice(root)
    return Check(_STORE_UPGRADE_LABEL, False, "warn", advice) if advice else None


def _hint_check(label: str, path: Path) -> Check:
    ok = path.exists() and AGF_MARKER in path.read_text(errors="ignore")
    return Check(
        label,
        False,
        "ok" if ok else "off",
        path.name
        if ok
        else f"no AGF stanza — `{config.BINARY_ALIAS} hive init --agents` / `--claude`",
    )


def scan(cfg, ident, entry, root: Path, *, store_upgrade: bool = False) -> list[Check]:
    provider, org, repo = ident
    checks: list[Check] = []

    # ---- Required: core AGF ----
    if entry is not None:
        checks.append(
            Check("hive registered", True, "ok", f"prefix={entry['prefix']} kind={entry['kind']}")
        )
    else:
        checks.append(
            Check(
                "hive registered",
                True,
                "missing",
                f"not in managed_repos — `{config.BINARY_ALIAS} hive init`",
            )
        )
    checks.append(
        _required(
            "beads initialized",
            (root / ".beads").is_dir(),
            ".beads/",
            f"missing — `{config.BINARY_ALIAS} hive init`",
        )
    )
    store_check = _internal_store_check(entry, root)
    if store_check is not None:
        checks.append(store_check)
        # No database to list remotes from: the store line above already names the fix.
        checks.append(Check("dolt remote", False, "na", "no internal store to compare"))
    else:
        checks.append(_dolt_remote_check(cfg, entry, root))
    checks.append(_escalation_parent_check(cfg))
    checks.append(_runtime_check(cfg, entry))
    # Declared footprint: tracked furniture is required only on furnished hives;
    # zero-footprint hives (the default) are green without any repo files.
    furnished = registry.furnish_of(entry) == "full" if entry is not None else False
    settings_ok = (root / ".claude/settings.json").exists()
    if furnished:
        checks.append(
            _required(
                "claude settings",
                settings_ok,
                ".claude/settings.json",
                f"missing — `{config.BINARY_ALIAS} hive init --claude`",
            )
        )
    else:
        checks.append(
            Check(
                "claude settings",
                False,
                "ok" if settings_ok else "na",
                ".claude/settings.json"
                if settings_ok
                else f"zero-footprint hive — `{config.BINARY_ALIAS} hive init --furnish` to add",
            )
        )
    plugin_mode = config.claude_source(cfg, entry) == "plugin"
    plugin_name = config.claude_plugin_name(cfg, entry)
    skills_ok = _has_bundled_skill(cfg, entry, root)
    agents_ok = _has_bundled_agent(cfg, entry, root)
    skills_ok_detail = (
        f"agf plugin '{plugin_name}' installed" if (plugin_mode and skills_ok) else "skills/"
    )
    agents_ok_detail = (
        f"agf plugin '{plugin_name}' installed"
        if (plugin_mode and agents_ok)
        else ".claude/agents/"
    )
    skills_miss = (
        f"plugin '{plugin_name}' not installed — `{config.BINARY_ALIAS} hive init --claude`"
        if plugin_mode
        else f"missing — `{config.BINARY_ALIAS} hive init --skills`"
    )
    agents_miss = f"missing — `{config.BINARY_ALIAS} hive init --claude`"
    # In plugin mode skills/agents come from the user-level plugin (no repo files) and stay
    # required; local-copy mode only makes sense on a furnished hive.
    skills_agents_required = plugin_mode or furnished
    checks.append(
        Check(
            "skills",
            skills_agents_required,
            "ok" if skills_ok else ("missing" if skills_agents_required else "off"),
            skills_ok_detail if skills_ok else skills_miss,
        )
    )
    checks.append(
        Check(
            "agents",
            skills_agents_required,
            "ok" if agents_ok else ("missing" if skills_agents_required else "off"),
            agents_ok_detail if agents_ok else agents_miss,
        )
    )
    checks.extend(_deprecation_checks(root))

    # ---- Optional: integrations that could be set up ----
    checks.append(_validate_cmd_check(cfg, entry, root))
    checks.append(_dolt_server_check(root))
    checks.append(_tracked_sync_remote_check(entry, root))
    checks.append(_host_daemon_check(cfg))
    checks.append(_state_published_check(root))
    checks.append(_remote_behind_check(cfg, root))
    checks.append(_push_lock_check(root))
    upgrade = _store_upgrade_check(root) if store_upgrade else None
    checks.append(upgrade or _schema_version_check(entry, root))
    seat_programs = _seat_program_check(cfg, entry)
    if seat_programs is not None:
        checks.append(seat_programs)
    checks.append(_otel_sdk_check(cfg))
    checks.extend(_observaloop_checks(cfg, entry))
    checks.append(_git_workspace_check(cfg, entry))
    checks.extend(_plugin_checks(cfg, entry))
    checks.extend(_tracker_adapter_checks(cfg, entry))
    checks.extend(_link_coverage_check(cfg, entry, root))
    checks.extend(_build_verify_checks(cfg, entry, root))
    checks.extend(_removed_backend_checks(cfg, entry))
    checks.append(_grant_check(cfg, root, provider, org, repo))
    checks.append(_codex_sandbox_check(cfg, root, provider, org, repo))
    checks.append(_hint_check("AGENTS.md hint", root / "AGENTS.md"))
    checks.append(_hint_check("CLAUDE.md hint", root / "CLAUDE.md"))
    return checks


def _line_text(c: Check) -> str:
    detail = f"  {c.detail}" if c.detail else ""
    return f"  {_GLYPH[c.state]} {c.label:<18}{detail}"


def _verbose_text(checks: list[Check]) -> str:
    required = ["# Required", *(_line_text(c) for c in checks if c.required)]
    optional = ["# Optional", *(_line_text(c) for c in checks if not c.required)]
    return "\n".join(required) + "\n\n" + "\n".join(optional) + "\n\n"


def probe_readiness(
    verbose: bool = False, cwd=None, *, store_upgrade: bool = False
) -> ReadinessResult:
    """Return transport-neutral readiness facts for the hives application service.

    ``store_upgrade`` also reads the store for the not-upgraded case. Only the person running
    ``bh hive ready`` asks for it: the heartbeat wants ``.ready`` alone, which that warning never
    changes, and the read can take many seconds on a slow server."""

    cfg = config.load()
    ident = workspace_identity(cwd)
    if ident is None:
        return ReadinessResult(
            False,
            None,
            diagnostics=(
                HiveDiagnostic(
                    "outside_workspace",
                    "not in a git repo under $GIT_WORKSPACE — not an AGF hive",
                    error=True,
                ),
            ),
        )
    provider, org, repo = ident
    entry = registry.find_entry(cfg, provider, org, repo)
    root = _repo_root(cwd)
    label = str(entry["prefix"]) if entry else repo

    checks = scan(cfg, ident, entry, root, store_upgrade=store_upgrade)
    failed = sum(1 for c in checks if c.required and c.state != "ok")
    return ReadinessResult(
        failed == 0,
        label,
        tuple(ReadinessCheck(c.label, c.required, c.state, c.detail) for c in checks),
    )


def _readiness_payload(result: ReadinessResult, *, verbose: bool) -> dict:
    """CLI-owned wire projection of a semantic readiness result."""

    if result.hive is None:
        text = "✗ not in a git repo under $GIT_WORKSPACE — not an AGF hive.\n"
        stream = "stderr"
    else:
        failed = sum(1 for check in result.checks if check.required and check.state != "ok")
        text = _verbose_text(list(result.checks)) if verbose else ""
        if not verbose:  # named without -v too: the store cannot be used at all
            text += "".join(
                f"! {check.detail}\n"
                for check in result.checks
                if check.label == _STORE_UPGRADE_LABEL
            )
        if failed:
            tail = "" if verbose else " (run -v for the breakdown)"
            text += (
                f"✗ hive '{result.hive}' not ready for AGF — "
                f"{failed} required check(s) failed{tail}\n"
            )
        else:
            text += f"✓ hive '{result.hive}' ready for AGF.\n"
        stream = "stdout"
    return jsonout.envelope(
        "hive ready",
        jsonout.HIVE_READY_SCHEMA,
        {
            "ready": result.ready,
            "exit_code": 0 if result.ready else 1,
            "hive": result.hive,
            "checks": [
                {
                    "label": check.label,
                    "required": check.required,
                    "state": check.state,
                    "detail": check.detail,
                    "text": _line_text(check),
                }
                for check in result.checks
            ],
            "text": text,
            "stream": stream,
        },
    )


def ready_payload(verbose: bool = False, cwd=None) -> dict:
    """Compatibility wire projection retained for direct callers."""

    return _readiness_payload(probe_readiness(verbose, cwd), verbose=verbose)


def run_check(verbose: bool = False, cwd=None, *, as_json: bool = False) -> None:
    """Compatibility facade over the typed hives readiness use case."""
    from . import hive_services
    from .modules.hives import ReadinessRequest

    result = hive_services.readiness_result(
        ReadinessRequest(verbose=verbose, cwd=str(cwd) if cwd is not None else None),
        probe=functools.partial(probe_readiness, store_upgrade=True),
    )
    payload = _readiness_payload(result, verbose=verbose)
    if as_json:
        jsonout.emit(dict(payload))
    else:
        typer.echo(payload["text"], nl=False, err=payload["stream"] == "stderr")
    raise typer.Exit(payload["exit_code"])
