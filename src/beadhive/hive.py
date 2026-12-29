"""Onboard the current repo as a beads hive. Ports scripts/hive-init.sh.

classify → resolve kind → fork gate → derive/override prefix → enforce required-org
policy → bd init/materialize → register → declared installers → footprint.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import tempfile
import tomllib
from contextvars import ContextVar
from pathlib import Path

import typer

from . import config, registry
from .adapters import userfile
from .identity import workspace_identity, workspace_root
from .run import (  # noqa: F401 — re-exported as hive.run; onboard actions + tests patch this seam
    retry_on_index_lock,
    run,
)


def _base(base) -> Path:
    """Normalize an optional target dir to a Path (current dir when None) — the single seam
    that lets `init` (and its helpers) operate on a directory other than the process cwd."""
    return Path(base) if base else Path(".")


def _deep_merge(a, b):
    """Merge b into a: dicts merge recursively; lists union (dedup, order-preserving) so
    installing our deny rule / SessionStart hook never clobbers the repo's existing ones
    and re-running is idempotent; scalars take b."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _deep_merge(a[k], v) if k in a else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        merged = list(a)
        for item in b:
            if item not in merged:
                merged.append(item)
        return merged
    return b


# ---- AGF hint stanza (AGENTS.md / CLAUDE.md) --------------------------------
# A small managed block pointing agent harnesses at `bh hive ready`, so a harness that reads
# AGENTS.md (Codex/others) or CLAUDE.md can still answer "is this repo set up for AGF?".
# Non-destructive: we only ever write our own marked block, never rewrite the user's
# surrounding content.

_AGF_MARK_START = "<!-- bh:agf:start"
_AGF_MARK_END = "<!-- bh:agf:end -->"


def _replace_agf_block(text: str, block: str) -> str:
    start = text.index(_AGF_MARK_START)
    end = text.index(_AGF_MARK_END, start) + len(_AGF_MARK_END)
    return text[:start] + block + text[end:]


def agf_context(cwd=None) -> dict | None:
    """Registry-driven AGF steering for session hooks (`bh hive context`).

    Inside a REGISTERED hive, returns ``{"text", "prefix", "kind", "furnish"}`` — the AGF hint
    body plus this hive's registry facts — so a user-level SessionStart hook can steer agents
    in zero-footprint hives with zero repo files. Returns None outside a git repo under
    $GIT_WORKSPACE or in an unregistered repo. Local reads only — no network."""
    ident = workspace_identity(cwd=cwd)
    if ident is None:
        return None
    entry = registry.find_entry(config.load(), *ident)
    if entry is None:
        return None
    block = config.asset("AGF-hint.md").read_text()
    # The managed markers are for in-file stanzas; the hook payload carries only the body.
    text = "\n".join(ln for ln in block.splitlines() if not ln.startswith("<!--")).strip()
    furnish = registry.furnish_of(entry)
    facts = (
        f"\n\nThis hive: prefix `{entry['prefix']}`, kind `{entry['kind']}`, footprint `{furnish}`."
    )
    return {
        "text": text + facts,
        "prefix": str(entry["prefix"]),
        "kind": str(entry["kind"]),
        "furnish": furnish,
    }


def _ensure_agf_hint(path: Path, force: bool, flag: str) -> None:
    """Ensure the managed AGF stanza is present in `path`.

    file absent → create; markers present → idempotent skip (`force` refreshes the block in
    place); markers absent but file exists → append (preserves existing content)."""
    block = config.asset("AGF-hint.md").read_text().strip()
    if not path.exists():
        userfile.write_text(path, block + "\n")
        typer.echo(f"✓ {flag}: {path.name} (AGF hint)")
        return
    text = path.read_text()
    if _AGF_MARK_START in text:
        if not force:
            typer.echo(f"• {flag}: {path.name} AGF hint present — skipped (use -f to refresh)")
            return
        userfile.write_text(path, _replace_agf_block(text, block))
        typer.echo(f"✓ {flag}: {path.name} AGF hint refreshed")
        return
    sep = "" if text.endswith("\n") else "\n"
    userfile.write_text(path, text + sep + "\n" + block + "\n")
    typer.echo(f"✓ {flag}: {path.name} AGF hint appended")


def _same_tree(one: Path, other: Path) -> bool:
    """Whether two folders hold the same names, bytes and links."""

    def entries(root: Path) -> dict:
        return {
            p.relative_to(root): os.readlink(p)
            if p.is_symlink()
            else p.read_bytes()
            if p.is_file()
            else None
            for p in root.rglob("*")
        }

    return other.is_dir() and entries(one) == entries(other)


def _holder(folder: Path) -> Path:
    """The folder beside ``folder`` that holds what is moved out of it: ``<folder>.bak``, or a
    numbered one where that name is taken by something else. Its own ``.gitignore`` of ``*``
    keeps it out of git whatever rules are above it."""
    if folder.is_symlink():  # beside where it really is: a rename stays on one disk
        folder = folder.resolve()
    count = 1
    while True:
        holder = folder.with_name(f"{folder.name}.bak" + (f"-{count}" if count > 1 else ""))
        rules = holder / ".gitignore"
        if not os.path.lexists(holder):
            holder.mkdir(parents=True, exist_ok=True)
        elif not holder.is_dir() or not (
            rules.read_bytes() == b"*\n" if rules.is_file() else not any(holder.iterdir())
        ):
            count += 1
            continue
        if not rules.is_file():
            userfile.write_text(rules, "*\n")
        return holder


def _put_aside_back(aside: Path, target: Path) -> None:
    """Undo a move aside, unless something (another run's copy) has taken the name since."""
    if not os.path.lexists(target):
        os.rename(aside, target)


def _replace_skill(skill: Path, target: Path) -> Path | None:
    """Put the bundled ``skill`` at ``target``. A copy there that differs from it is moved into
    :func:`_holder` (outside the folder agents load skills from), and returned.

    The new copy is made in the holder first and renamed in, and ``target`` is never removed:
    with two runs at once it may be the person's copy again."""
    if not os.path.lexists(target):
        shutil.copytree(skill, target)
        return None
    if _same_tree(skill, target):
        return None
    holder = _holder(target.parent)
    staging = Path(tempfile.mkdtemp(prefix=".new-", dir=holder))
    try:
        new = shutil.copytree(skill, staging / target.name)
        aside = userfile.move_aside(target, into=holder)
        try:
            os.rename(new, target)
        except BaseException:
            _put_aside_back(aside, target)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)  # only ever our own new copy
    return aside


def _replace_file(content: bytes, target: Path) -> Path | None:
    """:func:`_replace_skill` for one bundled file."""
    if target.is_file() and target.read_bytes() == content:
        return None
    if not os.path.lexists(target):
        userfile.write_bytes(target, content)
        return None
    aside = userfile.move_aside(target, into=_holder(target.parent))
    try:
        userfile.write_bytes(target, content)
    except BaseException:
        _put_aside_back(aside, target)
        raise
    return aside


def _report_moved(flag: str, moved: list[Path]) -> None:
    for aside in moved:
        typer.echo(
            f"• {flag}: a copy that differs from the bundled one moved to {aside} (nothing deleted)"
        )


def _install_skills(force=False, base=None):
    """Copy bundled skills into ./skills, per-skill. Skip those already present unless force;
    force moves aside one that differs."""
    src = config.skills_src()
    dst = _base(base) / "skills"
    dst.mkdir(exist_ok=True)
    added, skipped, moved = [], [], []
    for skill in sorted(p for p in src.iterdir() if p.is_dir()):
        target = dst / skill.name
        if target.exists() and not force:
            skipped.append(skill.name)
            continue
        aside = _replace_skill(skill, target)
        if aside:
            moved.append(aside)
        added.append(skill.name)
    detail = ", ".join(added) if added else "none"
    kept = f"; {len(skipped)} kept" if skipped else ""
    _report_moved("--skills", moved)
    typer.echo(f"✓ --skills: skills/ (+{len(added)}: {detail}{kept})")


def _link_skills_claude(force=False, base=None):
    """Symlink .claude/skills -> ../skills so Claude Code discovers them on launch."""
    base = _base(base)
    (base / ".claude").mkdir(exist_ok=True)
    link = base / ".claude/skills"
    want = Path("../skills")
    if link.is_symlink() and link.readlink() == want:
        return
    if link.is_symlink() or link.exists():
        if not force:
            typer.echo("• --skills+--claude: .claude/skills exists — skipped (use -f)")
            return
        if link.is_symlink():
            link.unlink()
        else:
            _replace_skills_with_link(base, link, want)
            return
    link.symlink_to(want)
    typer.echo("✓ --skills+--claude: .claude/skills -> ../skills")


def _replace_skills_with_link(base: Path, link: Path, want: Path) -> None:
    """Put the link where the user's own ``.claude/skills`` is, keeping theirs beside it."""
    aside = userfile.move_aside(link, into=_holder(link))
    try:
        link.symlink_to(want)
    except OSError:
        _put_aside_back(aside, link)
        raise
    typer.echo(f"• --skills+--claude: your .claude/skills moved to {aside} (nothing deleted)")
    typer.echo("✓ --skills+--claude: .claude/skills -> ../skills")


def _install_agents_claude(force=False, base=None):
    """Copy bundled agent defs into .claude/agents/, per-file. Skip existing unless force."""
    src = config.agents_src()
    dst = _base(base) / ".claude" / "agents"
    dst.mkdir(parents=True, exist_ok=True)
    added, skipped, moved = [], [], []
    for agent in sorted(p for p in src.iterdir() if p.suffix == ".md"):
        target = dst / agent.name
        if target.exists() and not force:
            skipped.append(agent.name)
            continue
        aside = _replace_file(agent.read_bytes(), target)
        if aside:
            moved.append(aside)
        added.append(agent.name)
    detail = ", ".join(added) if added else "none"
    kept = f"; {len(skipped)} kept" if skipped else ""
    _report_moved("--claude", moved)
    typer.echo(f"✓ --claude: .claude/agents/ (+{len(added)}: {detail}{kept})")


def _known_marketplace_path(name: str) -> str:
    """Local directory an already-registered Claude Code marketplace ``name`` points at.

    Reads ``<claude_home>/plugins/known_marketplaces.json`` (Claude Code's registry of added
    marketplaces). Returns '' when the name is unknown, the file is absent/unreadable,
    or the marketplace is remote (github form) — the guard only compares local paths."""
    registry_file = config.claude_home() / "plugins" / "known_marketplaces.json"
    if not registry_file.is_file():
        return ""
    try:
        entry = json.loads(registry_file.read_text()).get(name) or {}
    except (OSError, json.JSONDecodeError):
        return ""
    source = entry.get("source") or {}
    if source.get("source") != "directory":
        return ""
    return str(source.get("path") or "")


def _is_plugin_installed(plugin: str) -> bool:
    """True when a Claude Code plugin named ``plugin`` is installed (any scope/marketplace).

    Reads ``<claude_home>/plugins/installed_plugins.json`` and checks whether any key starts
    with ``<plugin>@`` — the installed-plugin-key format Claude Code uses internally.

    Resolved through :func:`config.claude_home` rather than ``Path.home()`` so the verdict can be
    exercised against a synthetic plugin root (bh-nvv66) — see that function for why."""
    installed_file = config.claude_home() / "plugins" / "installed_plugins.json"
    if not installed_file.exists():
        return False
    try:
        data = json.loads(installed_file.read_text())
        return any(k.startswith(f"{plugin}@") for k in (data.get("plugins") or {}))
    except Exception:
        return False


def _install_plugin_claude(cfg, entry=None) -> None:
    """Install the agf plugin via the Claude Code marketplace (plugin mode).

    Skips entirely (early return) when the plugin is already installed — re-onboards
    are no-ops and never shell out to the marketplace. Otherwise runs
    ``claude plugin marketplace add <marketplace>`` to register the marketplace
    (idempotent — Claude Code ignores a duplicate add), then
    ``claude plugin install <plugin>@<mp> --scope <scope>`` to install the plugin.
    Both commands are passed to ``run()`` so tests can patch the seam.

    Writing NO .claude/agents/* files, NO ./skills copy, and NO .claude/skills symlink
    is a hard invariant: the plugin vends everything; only settings.json and the sandbox
    grant are written (those happen via the remaining _install_claude_settings /
    _install_sandbox_grant callers in _do_claude / onboard._do_claude)."""
    plugin = config.claude_plugin_name(cfg, entry)
    if _is_plugin_installed(plugin):
        typer.echo(
            f"✓ --claude: plugin '{plugin}' already installed — skipping marketplace registration"
        )
        return
    marketplace = config.claude_marketplace(cfg, entry)
    scope = config.claude_scope(cfg, entry)
    # Resolve the marketplace *name* first: `plugin install` addresses a marketplace
    # by its manifest name, not its path — for a local marketplace read the name from
    # disk; remote forms pass through.
    manifest = Path(marketplace) / ".claude-plugin" / "marketplace.json"
    mp_name = (
        json.loads(manifest.read_text()).get("name", marketplace)
        if manifest.is_file()
        else marketplace
    )
    # Guard: `claude plugin marketplace add` is last-writer-wins by
    # name — adding the same name from a different directory silently re-points the
    # user-level marketplace (hijack). Refuse to re-point; keep the existing registration.
    existing = _known_marketplace_path(mp_name) if manifest.is_file() else ""
    if existing and Path(existing).resolve() != Path(marketplace).resolve():
        typer.echo(
            f"⚠ --claude: marketplace '{mp_name}' already registered at {existing!r} — "
            f"refusing to re-point it at {marketplace!r}; keeping the existing registration. "
            f"If intended: claude plugin marketplace remove {mp_name}, then re-run.",
            err=True,
        )
    else:
        # Add marketplace to Claude Code's known list (idempotent at the same path).
        typer.echo(f"  claude plugin marketplace add {marketplace!r}")
        run(["claude", "plugin", "marketplace", "add", marketplace], check=True, capture=False)
    mp_ref = f"{plugin}@{mp_name}"
    typer.echo(f"  claude plugin install {mp_ref!r} --scope {scope!r}")
    run(
        ["claude", "plugin", "install", mp_ref, "--scope", scope],
        check=True,
        capture=False,
    )
    typer.echo(f"✓ --claude: agf plugin '{plugin}' installed (scope={scope}, mp={marketplace!r})")


def _install_claude_settings(base=None):
    base = _base(base)
    (base / ".claude").mkdir(exist_ok=True)
    addon = json.loads(config.asset("claude-settings.json").read_text())
    settings = base / ".claude/settings.json"
    merged = _deep_merge(json.loads(settings.read_text()), addon) if settings.exists() else addon
    userfile.write_text(settings, json.dumps(merged, indent=2) + "\n")
    typer.echo("✓ --claude: .claude/settings.json (SessionStart hook + bd-remember deny)")


# ---- OpenCode furnishing -----------------------------------------------------
# `--opencode`: MCP parity (opencode.json, incl. approve-readonly permission rules) +
# translated seat agent defs (.opencode/agents/) + a global skills install
# (~/.config/opencode/skills/, zero repo footprint).


def _install_opencode_config(base=None):
    """Deep-merge the bundled opencode.json asset (bh MCP server, snapshot:false) into the
    hive's opencode.json. Mirrors ``_install_claude_settings``."""
    base = _base(base)
    addon = json.loads(config.asset("opencode.json").read_text())
    settings = base / "opencode.json"
    merged = _deep_merge(json.loads(settings.read_text()), addon) if settings.exists() else addon
    userfile.write_text(settings, json.dumps(merged, indent=2) + "\n")
    typer.echo("✓ --opencode: opencode.json (bh MCP server)")


_AGENT_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)


def _translate_agent_md(text: str) -> str:
    """Translate a Claude Code agent def (YAML frontmatter + Markdown body) into an OpenCode
    agent def.

    Keeps ``description`` (and any other untouched frontmatter field); adds ``mode: all``
    (launchable primary AND spawnable subagent); drops ``tools:``/``model:`` (no OpenCode
    equivalent — model inherits the operator default, tier->provider/model mapping deferred);
    converts a ``skills:`` frontmatter field into a body preamble line naming the skills to
    load via the skill tool. Body otherwise passes through unchanged. Text with no frontmatter
    passes through untouched."""
    import io

    from ruamel.yaml import YAML

    match = _AGENT_FRONTMATTER_RE.match(text)
    if not match:
        return text
    fm_text, body = match.groups()
    fm = YAML(typ="safe").load(fm_text) or {}

    skills = fm.pop("skills", None)
    fm.pop("tools", None)
    fm.pop("model", None)
    fm["mode"] = "all"

    dumper = YAML(typ="safe")
    dumper.default_flow_style = False
    dumper.sort_base_mapping_type_on_output = False
    buf = io.StringIO()
    dumper.dump(fm, buf)

    preamble = ""
    if skills:
        names = skills if isinstance(skills, list) else [s.strip() for s in str(skills).split(",")]
        preamble = f"At session start, load skills via the skill tool: {', '.join(names)}.\n\n"

    return f"---\n{buf.getvalue()}---\n\n{preamble}{body.lstrip(chr(10))}"


def _install_agents_opencode(force=False, base=None):
    """Copy bundled agent defs into .opencode/agents/, translated via ``_translate_agent_md``.
    Skip existing unless force (mirrors ``_install_agents_claude``)."""
    src = config.agents_src()
    dst = _base(base) / ".opencode" / "agents"
    dst.mkdir(parents=True, exist_ok=True)
    added, skipped, moved = [], [], []
    for agent in sorted(p for p in src.iterdir() if p.suffix == ".md"):
        target = dst / agent.name
        if target.exists() and not force:
            skipped.append(agent.name)
            continue
        aside = _replace_file(_translate_agent_md(agent.read_text()).encode(), target)
        if aside:
            moved.append(aside)
        added.append(agent.name)
    detail = ", ".join(added) if added else "none"
    kept = f"; {len(skipped)} kept" if skipped else ""
    _report_moved("--opencode", moved)
    typer.echo(f"✓ --opencode: .opencode/agents/ (+{len(added)}: {detail}{kept})")


def _install_skills_opencode(force=False):
    """Copy bundled skills into ~/.config/opencode/skills/, per-skill — global install (zero
    repo footprint, mirrors plugin-mode philosophy; refreshed on re-onboard). Skip those
    already present unless force (mirrors ``_install_skills``)."""
    src = config.skills_src()
    dst = config.opencode_skills_home()
    dst.mkdir(parents=True, exist_ok=True)
    added, skipped, moved = [], [], []
    for skill in sorted(p for p in src.iterdir() if p.is_dir()):
        target = dst / skill.name
        if target.exists() and not force:
            skipped.append(skill.name)
            continue
        aside = _replace_skill(skill, target)
        if aside:
            moved.append(aside)
        added.append(skill.name)
    detail = ", ".join(added) if added else "none"
    kept = f"; {len(skipped)} kept" if skipped else ""
    _report_moved("--opencode", moved)
    typer.echo(f"✓ --opencode: {dst} (+{len(added)}: {detail}{kept})")


_BD_STEER_ASSET = "bh-steer.js"


def _install_bd_steer_opencode(force=False, base=None):
    """Copy the bundled bd-steer plugin (assets/opencode-plugins/bh-steer.js) into
    .opencode/plugins/ — OpenCode's `tool.execute.before` port of the Claude plugin's
    scripts/bd-steer.sh. Skip an existing copy unless force (mirrors the other opencode
    installers)."""
    src = config.asset("opencode-plugins") / _BD_STEER_ASSET
    dst = _base(base) / ".opencode" / "plugins" / _BD_STEER_ASSET
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and not force:
        typer.echo(f"✓ --opencode: .opencode/plugins/{_BD_STEER_ASSET} (kept)")
        return
    aside = _replace_file(src.read_bytes(), dst)
    _report_moved("--opencode", [aside] if aside else [])
    typer.echo(f"✓ --opencode: .opencode/plugins/{_BD_STEER_ASSET} (bd-steer)")


# ---- observaloop profile + dashboard ----------------------------------------
# `--observaloop`: stand up this hive's per-hive observaloop profile and install the ws telemetry
# Grafana dashboard, following the `if claude:` installer pattern. Every step is
# best-effort — the ws.observaloop wrappers no-op (warn + None) when observaloop / docker is
# absent, so absence degrades to a warning + continue, never an abort.


def _load_observaloop_dashboard() -> dict:
    """Parse the ws-shipped Grafana dashboard model (assets/observaloop/ws-dashboard.json)."""
    return json.loads(config.observaloop_dashboard_asset().read_text())


def _load_observaloop_metrics_preset() -> dict:
    """Parse the bh-shipped CLI-metrics collector preset (cli-metrics-preset.yaml).

    YAML, parsed with the repo's ruamel parser (pyyaml is not a dependency); a plain dict of
    ``processors`` + ``metrics_pipeline_processors`` the observaloop adapter merges into the
    profile collector's metrics pipeline."""
    from ruamel.yaml import YAML

    return YAML(typ="safe").load(config.observaloop_metrics_preset_asset().read_text())


def _install_observaloop(cfg, entry: dict) -> None:
    """Ensure+up this hive's observaloop profile, apply the CLI-metrics collector preset, then the
    bh Grafana telemetry dashboard.

    Gating, in order, each a warn-and-continue (hive init still succeeds):
      * ``otel.enabled`` false — observaloop needs otel to receive anything; warn but still
        ensure the profile so a later `otel.enabled: true` flip just works.
      * no derivable profile name (unregistered prefix) — nothing to create; return.
      * ``observaloop.is_available()`` false (observaloop/docker absent or unreachable) — skip
        the profile + preset + dashboard.
      * preset apply (collector reshape) runs right after up — it reshapes the profile collector's
        metrics pipeline (strip_instance + promote_bh_attrs + deltatocumulative) so short-lived bh
        CLI metrics accumulate with bh.* labels. It needs only the collector (not Grafana), so it
        sits *before* the visualizer gate; a falsy apply (collector tool unavailable) warns and
        continues, and re-applying on re-init is idempotent (the adapter merges deterministically).
      * visualizer not reachable — ensure+up the profile but skip the Grafana dashboard (the
        ``grafana_*`` tools only exist when Grafana is the reachable visualizer).
    """
    from . import observaloop

    if not config.otel_enabled(cfg):
        typer.echo(
            "• --observaloop: otel.enabled is false — observaloop needs otel to receive "
            "telemetry; set `otel.enabled: true` to export.",
            err=True,
        )

    profile = config.observaloop_profile_name(cfg, entry)
    if not profile:
        typer.echo("• --observaloop: could not derive a profile name — skipped.", err=True)
        return

    if not observaloop.is_available(cfg):
        typer.echo(
            f"• --observaloop: observaloop unavailable — skipped (profile '{profile}' not "
            "created, dashboard not applied).",
            err=True,
        )
        return

    observaloop.ensure_profile(profile, cfg)
    observaloop.up(profile, cfg)
    typer.echo(f"✓ --observaloop: profile '{profile}' ensured + up.")

    # Collector reshape (independent of the visualizer): merge the CLI-metrics preset into the
    # profile collector's metrics pipeline so short-lived ws metrics promote ws.* attrs + delta-
    # accumulate. Best-effort + idempotent — a falsy apply warns and continues.
    preset = observaloop.apply_collector_preset(profile, _load_observaloop_metrics_preset(), cfg)
    if preset is None:
        typer.echo(
            "• --observaloop: CLI-metrics collector preset apply failed — continuing.", err=True
        )
    else:
        typer.echo("✓ --observaloop: CLI-metrics collector preset applied.")

    status = observaloop.visualizer_status(cfg)
    if not (isinstance(status, dict) and status.get("reachable")):
        typer.echo(
            "• --observaloop: visualizer not reachable — skipped the ws Grafana dashboard.",
            err=True,
        )
        return

    result = observaloop.apply_dashboards(_load_observaloop_dashboard(), cfg)
    if result is None:
        typer.echo("• --observaloop: dashboard apply failed — continuing.", err=True)
    else:
        typer.echo("✓ --observaloop: ws telemetry Grafana dashboard applied.")


# ---- sandbox worktree grant -------------------------------------------------
# Claude Code's sandbox makes cwd + the session tmpdir writable but NOT $HOME outside the
# project — so ws-managed worktrees under worktrees_root() (default ~/.ws/worktrees) are
# unwritable from a sandboxed session. We grant the hive's own worktree subtree
# (<root>/<provider>/<org>/<repo>) in .claude/settings.local.json (machine-local: the path
# is host-specific, so it must NOT go in the shared settings.json). Provisions FUTURE
# sandboxed sessions — settings are read at session start, not mid-run.


def _sandbox_subtree(cfg, provider: str, org: str, repo: str) -> str:
    """The hive's worktree subtree as a grant path — '~/'-relative when under $HOME (portable;
    Claude Code accepts '~/' in allowWrite), else absolute. Mirrors worktree.wt_dir's parent."""
    sub = (config.worktrees_root(cfg) / provider / org / repo).expanduser()
    if not sub.is_absolute():
        sub = Path(os.path.abspath(sub))
    try:
        return "~/" + str(sub.relative_to(Path.home()))
    except ValueError:
        return str(sub)


def _global_sandbox_root(cfg) -> str:
    """The WHOLE worktrees_root() as a grant path (bh-n0m7n) — global twin of `_sandbox_subtree`
    with no provider/org/repo suffix, so it covers every hive's worktrees at once. Same
    '~/'-relative-when-under-$HOME convention."""
    root = config.worktrees_root(cfg).expanduser()
    if not root.is_absolute():
        root = Path(os.path.abspath(root))
    try:
        return "~/" + str(root.relative_to(Path.home()))
    except ValueError:
        return str(root)


def _matches_hive(entry: str, triplet_suffix: str) -> bool:
    """True if a grant entry is THIS hive's subtree (under any root) — the relocation key."""
    p = os.path.expanduser(str(entry)).rstrip("/")
    return p.endswith("/" + triplet_suffix) or p == triplet_suffix


def _replace_for_hive(items, subtree: str, triplet_suffix: str) -> list:
    """Drop any prior entry for this hive (stale root after a move), then append the current
    subtree. Self-healing AND idempotent — re-running rewrites instead of accumulating."""
    kept = [x for x in (items or []) if not _matches_hive(x, triplet_suffix)]
    kept.append(subtree)
    return kept


def _replace_exact(items, value: str) -> list:
    """Global twin of `_replace_for_hive`: drop any prior entry equal to `value` (idempotent
    re-run), then append it. A global grant has no per-hive triplet to key staleness off —
    it's just the whole worktrees_root() — so this dedups by exact value rather than by suffix.
    ponytail: a worktrees_root() move therefore leaves the old (now-dangling, harmless — the
    path no longer exists) entry rather than replacing it in place; upgrade path is a
    managed-marker scheme like the Codex writer's, if that ever proves to matter in practice."""
    norm = os.path.expanduser(value).rstrip("/")
    kept = [x for x in (items or []) if os.path.expanduser(str(x)).rstrip("/") != norm]
    kept.append(value)
    return kept


def _apply_sandbox_grant(existing: dict, replace_fn) -> dict:
    """Immutable: return a new settings dict with `replace_fn` applied to both the bash sandbox
    (sandbox.filesystem.allowWrite) and the tool layer (permissions.additionalDirectories) —
    the shape shared by the per-hive and global Claude grants; only how each replaces a prior
    entry differs (`_replace_for_hive` vs `_replace_exact`)."""
    out = json.loads(json.dumps(existing or {}))  # deep copy — never mutate the caller's dict
    fs = out.setdefault("sandbox", {}).setdefault("filesystem", {})
    fs["allowWrite"] = replace_fn(fs.get("allowWrite"))
    perms = out.setdefault("permissions", {})
    perms["additionalDirectories"] = replace_fn(perms.get("additionalDirectories"))
    return out


def _merge_sandbox_grant(existing: dict, subtree: str, triplet_suffix: str) -> dict:
    """Grant `subtree` write for THIS hive — keyed-replace so a later run for the same hive
    (after a worktrees_root() move) rewrites its own entry instead of piling on."""
    return _apply_sandbox_grant(
        existing, lambda items: _replace_for_hive(items, subtree, triplet_suffix)
    )


def _merge_global_sandbox_grant(existing: dict, root: str) -> dict:
    """Global twin of `_merge_sandbox_grant` (bh-n0m7n): same allowWrite/additionalDirectories
    shape, but grants the WHOLE `root` (worktrees_root()) with no per-hive key — see
    `_replace_exact`."""
    return _apply_sandbox_grant(existing, lambda items: _replace_exact(items, root))


def _git_exclude(rel: str, base=None) -> None:
    # ponytail: best-effort — keep the host-local settings file out of `git status` for hives
    # that don't already ignore .claude/. Local .git/info/exclude, never the tracked .gitignore.
    from . import observaloop_env

    base = _base(base)
    if (base / ".git").is_dir():
        observaloop_env.append_exclude(base / ".git/info/exclude", rel)
    elif (base / ".git").is_file():  # a linked worktree: git says where its exclude file is
        observaloop_env._git_exclude(base, rel)


# ---- declared-footprint convention (furnish axis) ---------------------------
# Onboarding makes in-repo changes ONLY when declared. The default is ZERO-footprint:
# .beads/ stays local-only behind a .git/info/exclude block, nothing is tracked, nothing is
# committed (bead state rides refs/dolt/data, not the working tree). FURNISHED hives
# (furnish: full — an ownership-gated, conscious opt-in) TRACK their scaffolding in git
# (.beads config/metadata, .claude/settings.json, CLAUDE.md/AGENTS.md hints);
# bd's own .beads/.gitignore keeps the local-only pieces (dolt db, locks, backups) out, and
# host-local files live in .git/info/exclude (.ws/, .claude/settings.local.json). These
# helpers flip a repo between the two footprints after bd-init + the installers have run.

# bh-2w8d — bd fork auto-detection keys off git REMOTE TOPOLOGY (a distinct `upstream` remote),
# NOT GitHub's `isFork` flag: a repo GitHub reports as isFork:false still gets the exclude when
# it carries a local `upstream` remote (repro: origin alone → no exclude; origin + distinct
# upstream → exclude — expected bd behaviour, not a misfire, nothing to file upstream). The block
# ALSO changed shape across bd versions: bd ≤1.0.5 wrote `# Beads stealth mode …` + `.beads/`;
# bd ≥1.1.0 renamed the marker to `# Beads fork protection (bd init)` and added `**/RECOVERY*.md`
# + `**/SESSION*.md`. The remover must strip the WHOLE block regardless of wording/version, or a
# non-fork un-stealth leaves stray marker + pattern lines behind (the survey-row bug).

# Every exclude PATTERN bd's stealth / fork-protection block writes (both bd-version shapes).
_STEALTH_MARKERS = frozenset({".beads/", ".beads", "**/RECOVERY*.md", "**/SESSION*.md"})
# Its marker COMMENT line — `# Beads stealth mode …` (bd ≤1.0.5) / `# Beads fork protection …`
# (bd ≥1.1.0). Matched by prefix so either wording is stripped.
_STEALTH_COMMENT_PREFIXES = ("# Beads stealth mode", "# Beads fork protection")
_SCAFFOLD_PATHS = (
    ".beads",
    ".claude",
    ".opencode",
    "CLAUDE.md",
    "AGENTS.md",
    "opencode.json",
    "skills",
)
_SCAFFOLD_COMMIT_MSG = "chore(agf): hive scaffolding (beads + agent config)"
_SCAFFOLD_REPAIR_MSG = "chore(agf): hive scaffolding repair"
# The marker line bd init writes above the Beads/Dolt patterns it appends to the tracked root
# .gitignore (even under --setup-exclude) — the one tracked mutation zero-footprint must undo.
_BD_GITIGNORE_MARKER = "# Beads / Dolt files (added by bd init)"
_LOCK_RETRIES = 5
_LOCK_RETRY_SLEEP = 0.2  # seconds


def _git_locked_run(args: list[str], base: Path):
    """Run a git mutation, retrying briefly on transient index.lock contention.

    A `git commit` moments earlier (bd init's scaffolding commit, or a test harness commit)
    spawns a detached `git maintenance run --auto` in the same repo, which can transiently
    hold the index — retry instead of failing an otherwise-green onboard on that race. Shares the
    generalized retry seam with worktree mutations (bh-i6o7); `run` is passed so this module's
    patched subprocess seam is honored."""
    return retry_on_index_lock(
        run,
        args,
        cwd=str(base),
        check=False,
        capture=True,
        retries=_LOCK_RETRIES,
        sleep=_LOCK_RETRY_SLEEP,
    )


def _remove_stealth_exclude(base=None) -> bool:
    """Drop bd init's stealth / fork-protection block (marker comment + every pattern it wrote)
    from .git/info/exclude, keeping every other entry. Handles both bd-version shapes (bh-2w8d):
    bd ≤1.0.5's `# Beads stealth mode` + `.beads/` and bd ≥1.1.0's `# Beads fork protection
    (bd init)` + `.beads/` + `**/RECOVERY*.md` + `**/SESSION*.md`. Returns True when something was
    removed."""
    base = _base(base)
    exclude = base / ".git/info/exclude"
    if not exclude.exists():
        return False
    lines = exclude.read_text().splitlines()
    kept = [
        ln
        for ln in lines
        if ln.strip() not in _STEALTH_MARKERS and not ln.startswith(_STEALTH_COMMENT_PREFIXES)
    ]
    if kept == lines:
        return False
    userfile.write_text(exclude, "\n".join(kept) + ("\n" if kept else ""))
    return True


def _ensure_stealth_exclude(base=None) -> bool:
    """Inverse of `_remove_stealth_exclude`: make sure `.beads/` is stealth-excluded via
    .git/info/exclude (the zero-footprint convention). Writes bd's own ≥1.1.0 block shape so
    `_remove_stealth_exclude` strips it cleanly on a later furnish. Returns True when the
    block was written (False = already excluded)."""
    base = _base(base)
    probe = run(["git", "check-ignore", "-q", ".beads"], cwd=str(base), check=False)
    if getattr(probe, "returncode", 1) == 0:
        return False
    exclude = base / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    userfile.write_text(exclude, existing + sep + "\n# Beads fork protection (bd init)\n.beads/\n")
    return True


def _jsonl_is_authoritative(base=None) -> bool:
    """Fail closed for a hive whose config declares JSONL as its primary store."""
    from ruamel.yaml import YAML
    from ruamel.yaml.error import YAMLError

    base = _base(base)
    config_file = base / ".beads/config.yaml"
    if not config_file.exists():
        return False
    try:
        config_data = YAML(typ="safe").load(config_file.read_text()) or {}
    except (OSError, YAMLError):
        return True
    return not isinstance(config_data, dict) or config_data.get("no-db") is True


def _ensure_export_exclude(base=None) -> bool:
    """Keep derived `.beads/*.jsonl` exports out of git in a furnished hive.

    Zero-footprint hives already exclude all of `.beads/`, so this is only for the furnished
    convention, which deliberately tracks `.beads/` (onboard's `_act_footprint`). With
    auto-export on, that snapshot is rewritten after every write command — tracking a file that
    churns on a timer means conflicts on every merge, and it is regenerable from the store, so
    it is state, not source.

    `.git/info/exclude` rather than the tracked `.gitignore`: excluding it is a local-clone
    concern and bh must not mutate a hive's tracked files to satisfy its own runtime. Returns
    True when the entry was written (False = already ignored).

    Tracked copies are removed from the index by `_untrack_export_jsonl` during furnishing."""
    base = _base(base)
    if _jsonl_is_authoritative(base):
        return False
    # --no-index matters for a legacy tracked export: ordinary check-ignore returns false
    # for tracked paths even when the exclusion is already in place.
    probes = (
        run(
            ["git", "check-ignore", "--no-index", "-q", ".beads/issues.jsonl"],
            cwd=str(base),
            check=False,
        ),
        run(
            ["git", "check-ignore", "--no-index", "-q", ".beads/interactions.jsonl"],
            cwd=str(base),
            check=False,
        ),
    )
    if all(getattr(probe, "returncode", 1) == 0 for probe in probes):
        return False
    exclude = base / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    block = "\n# Beads JSONL exports (Dolt is authoritative)\n/.beads/*.jsonl\n"
    userfile.write_text(exclude, existing + sep + block)
    return True


#: bd's own ignore pattern for its root gate lock (`.beads.gate.lock`), from the block `bd init`
#: appends to the root .gitignore; `bd bootstrap` writes no ignore rules at all.
_GATE_LOCK_PATTERN = "*.gate.lock*"


def _ensure_gate_lock_exclude(base=None) -> bool:
    """Exclude bd's root gate lock through `.git/info/exclude` (zero-footprint), for a store
    that `bd bootstrap` cloned rather than `bd init` minted. Returns True when written."""
    base = _base(base)
    probe = run(["git", "check-ignore", "-q", ".beads.gate.lock"], cwd=str(base), check=False)
    if getattr(probe, "returncode", 1) == 0:
        return False
    exclude = base / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    userfile.write_text(exclude, existing + sep + f"# Beads gate lock (bd)\n{_GATE_LOCK_PATTERN}\n")
    return True


def _untrack_export_jsonl(base=None) -> bool:
    """Stage removal of tracked JSONL exports in a Dolt-backed furnished hive.

    Keep the on-disk exports for readers. The caller commits this index change together with
    scaffolding; the ignore rule must be installed first so `git add .beads` cannot re-add them.
    Refuse to infer that JSONL is derived unless metadata identifies the Dolt backend: JSONL
    can be authoritative in a no-db hive.
    """
    base = _base(base)
    if _jsonl_is_authoritative(base):
        return False
    metadata = base / ".beads/metadata.json"
    try:
        if json.loads(metadata.read_text()).get("backend") != "dolt":
            return False
    except (OSError, ValueError, AttributeError):
        return False
    tracked = run(
        ["git", "ls-files", "-z", "--", ".beads/*.jsonl"],
        cwd=str(base),
        check=False,
        capture=True,
    )
    if tracked.returncode != 0:
        raise RuntimeError("cannot list tracked .beads JSONL exports")
    paths = [path for path in (tracked.stdout or "").split("\0") if path]
    if not paths:
        return False
    removed = _git_locked_run(["git", "rm", "--cached", "-f", "--", *paths], base)
    if removed.returncode != 0:
        raise RuntimeError("cannot untrack .beads JSONL exports")
    return True


def _relocate_bd_gitignore(base=None) -> bool:
    """Move bd init's Beads/Dolt block from the tracked root .gitignore into .git/info/exclude.

    `bd init --setup-exclude` keeps `.beads/` out of the index but still appends its
    dolt-artifact patterns to .gitignore — a tracked mutation zero-footprint must not leave
    behind. The block (marker line through the next blank line / EOF) moves verbatim to the
    host-local exclude; a .gitignore bd created outright is deleted. True when relocated."""
    base = _base(base)
    gi = base / ".gitignore"
    if not gi.exists():
        return False
    lines = gi.read_text().splitlines()
    if _BD_GITIGNORE_MARKER not in lines:
        return False
    start = lines.index(_BD_GITIGNORE_MARKER)
    end = start + 1
    while end < len(lines) and lines[end].strip():
        end += 1
    block, kept = lines[start:end], lines[:start] + lines[end:]
    while kept and not kept[-1].strip():
        kept.pop()
    if kept:
        userfile.write_text(gi, "\n".join(kept) + "\n")
    else:
        gi.unlink()
    exclude = base / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    sep = "" if not existing or existing.endswith("\n") else "\n"
    userfile.write_text(exclude, existing + sep + "\n" + "\n".join(block) + "\n")
    return True


def _ensure_bd_backup_gitignored(base=None) -> bool:
    """Ignore bd's live and rotated Dolt backup stores in every newly initialized hive.

    bd's generated `.beads/.gitignore` covers `backup/`, but bh's retention command also creates
    sibling `backup.<timestamp>/` generations. Those stores are regenerable artifacts and must
    not make an otherwise clean worktree dirty. Furnished hives keep the rules in their tracked
    `.beads/.gitignore`; zero-footprint hives keep them in the common Git exclude file.
    """
    base = _base(base)
    patterns = ("backup/", "backup.*/")
    gitignore = base / ".beads/.gitignore"
    if gitignore.is_file():
        existing = gitignore.read_text()
        lines = existing.splitlines()
        additions = [pattern for pattern in patterns if pattern not in lines]
        if not additions:
            return False
        separator = "" if not existing or existing.endswith("\n") else "\n"
        userfile.write_text(gitignore, existing + separator + "\n".join(additions) + "\n")
        return True

    exclude = base / ".git/info/exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text() if exclude.exists() else ""
    # Keep these narrower rules even when `.beads/` is currently stealth-excluded: furnishing
    # later removes that broad rule, while the backup stores must remain ignored.
    entries = ("/.beads/backup/", "/.beads/backup.*/")
    additions = [pattern for pattern in entries if pattern not in existing.splitlines()]
    if not additions:
        return False
    separator = "" if not existing or existing.endswith("\n") else "\n"
    block = "# bd Dolt backup stores (bh-eu0oi)\n" + "\n".join(additions) + "\n"
    if existing:
        block = "\n" + block
    userfile.write_text(exclude, existing + separator + block)
    return True


def _tracked_beads_files(base: Path) -> bool:
    res = run(["git", "ls-files", "--", ".beads"], cwd=str(base), check=False, capture=True)
    return res.returncode == 0 and bool((res.stdout or "").strip())


def restore_tracked_beads(base=None) -> None:
    """Put back what a store setup rewrote in a furnished hive's checked-out ``.beads/``.

    For the one caller that cloned a store under that scaffolding (bh-ky918): bd re-serialises
    ``metadata.json``, appends to ``.gitignore``, and the clone hint touches ``config.yaml``.
    Each gets back the bytes it had when :func:`keeping_beads` opened, and a tracked file that was
    missing then comes from git. No other file there is touched: it may hold the only copy of
    the user's work."""
    base = _base(base)
    if not _tracked_beads_files(base):
        return
    before = _BEADS_BEFORE.get()
    if before is None:  # there was no `.beads` folder, so nothing to lose
        run(["git", "checkout", "--", ".beads"], cwd=str(base), check=False, capture=True)
        return
    from . import safety

    listed = safety.git_paths(base, "ls-files", "-z", "--", ".beads")
    gone = [p for p in listed if base / p not in before[0]]
    if gone:
        run(["git", "checkout", "--", *gone], cwd=str(base), check=False, capture=True)
    _put_back(before[1])


def _put_back(contents: dict[Path, bytes]) -> None:
    for path, data in contents.items():
        if not path.is_file() or path.read_bytes() != data:
            userfile.write_bytes(path, data)


#: What ``.beads`` held before the running store setup (:func:`keeping_beads`): every path, and
#: the bytes of the files a setup rewrites in place (``safety.SETUP_REWRITES``).
_BEADS_BEFORE: ContextVar[tuple[frozenset[Path], dict[Path, bytes]] | None] = ContextVar(
    "beads_before", default=None
)


@contextlib.contextmanager
def keeping_beads(base=None):
    """While open, :func:`cleanup_failed_bd_init` keeps what ``.beads`` already holds. A run
    cut short (an error or Ctrl-C) gets the rewritten files put back."""
    from . import safety

    root = _base(base)
    beads = root / ".beads"
    before = None
    if beads.is_dir():
        rewritten = (root / name for name in safety.SETUP_REWRITES)
        before = (
            frozenset(beads.rglob("*")),
            {p: p.read_bytes() for p in rewritten if p.is_file()},
        )
    token = _BEADS_BEFORE.set(before)
    try:
        yield
    except BaseException:
        restore_tracked_beads(base)
        if before is not None:
            _put_back(before[1])
        raise
    finally:
        _BEADS_BEFORE.reset(token)


def _remove_added(beads: Path, before: frozenset[Path]) -> None:
    for root, dirs, files in os.walk(beads, topdown=False):
        for name in (*files, *dirs):
            path = Path(root) / name
            if path in before:
                continue
            with contextlib.suppress(OSError):
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()
                else:
                    path.unlink()


def cleanup_failed_bd_init(base=None) -> None:
    """Undo whatever a FAILED, fresh `bd init`/`bd bootstrap` left behind, so a retry starts
    genuinely clean instead of tripping over wreckage (bh-areg.7's own review finding: a
    first-time user hit a busy dolt-server port, `bd init` died partway through leaving a
    `.beads/` with no `metadata.json` plus a stray tracked `.gitignore`, and the idempotent
    `.beads`-exists skip every caller of this uses read that wreckage as "already
    initialized" — reporting a hive ready whose store never existed).

    PRECONDITION callers MUST hold, and this function trusts without re-checking: `.beads`
    did NOT exist before THEIR OWN init/bootstrap call started, so anything found in
    `.beads/` now was created by that same failed call — never pre-existing state to
    preserve. Both current call sites (`onboard._run_bd_mint`, `hub.ensure_store`) hold it.

    A runtime self-check here was tried and reverted (bh-areg.7's review, rounds 3-4): a
    guard keyed on "no persisted `dolt_mode`" cannot distinguish a failed init from a REAL
    store whose `metadata.json` alone didn't survive a crash (a genuine, populated
    `embeddeddolt/` with real issues, hit mid-write) — that guard `rmtree`'d a real store
    through the ordinary CLI path. Do NOT re-add a "is this safe to delete" check keyed on
    `.beads/`'s on-disk shape; the precondition above is the only thing that makes this safe,
    and it belongs to the CALLER, not to a check inside this function. A future caller that
    can't hold this precondition needs a fundamentally different mechanism (see bh-c1bu),
    not a guard bolted onto this one.

    The one exception to the precondition is a caller inside :func:`keeping_beads` (checked-out
    scaffolding without its store): only what was added since is removed.

    Removes `.beads/` outright and relocates/deletes bd's stray tracked `.gitignore` block
    via `_relocate_bd_gitignore` (handles both shapes: a `.gitignore` bd created outright,
    and a block appended to one that already existed)."""
    base = _base(base)
    beads_dir = base / ".beads"
    before = _BEADS_BEFORE.get()
    if _tracked_beads_files(base):
        # A furnished hive's checkout TRACKS `.beads/` scaffolding (bh-ky918): the precondition
        # above does not hold for those files, so restore them and drop only untracked debris.
        if before is None:
            restore_tracked_beads(base)
            run(["git", "clean", "-fdq", "--", ".beads"], cwd=str(base), check=False, capture=True)
        else:  # not `git clean`: what was there before may be untracked, and stays
            _remove_added(beads_dir, before[0])
            restore_tracked_beads(base)
    elif before is not None:
        _remove_added(beads_dir, before[0])
    elif beads_dir.exists():
        shutil.rmtree(beads_dir, ignore_errors=True)
    if before is not None:
        _put_back(before[1])
    if _tracked_beads_files(base):
        return
    _relocate_bd_gitignore(base)


def _history_has_scaffold(base: Path) -> bool:
    """True when a scaffold commit already exists anywhere in history — the repair signal:
    a later pass adds furniture the original scaffolding missed."""
    res = run(
        ["git", "log", "-n", "1", "--format=%H", "-F", "--grep", _SCAFFOLD_COMMIT_MSG],
        cwd=str(base),
        check=False,
        capture=True,
    )
    return res.returncode == 0 and bool((res.stdout or "").strip())


def _head_is_unpushed_scaffold(base: Path) -> bool:
    """True when HEAD is a scaffold commit that exists on no remote ref — safe to amend."""
    subject = run(["git", "log", "-1", "--format=%s"], cwd=str(base), check=False, capture=True)
    if subject.returncode != 0 or (subject.stdout or "").strip() not in (
        _SCAFFOLD_COMMIT_MSG,
        _SCAFFOLD_REPAIR_MSG,
    ):
        return False
    on_remote = run(
        ["git", "branch", "-r", "--contains", "HEAD"], cwd=str(base), check=False, capture=True
    )
    return on_remote.returncode == 0 and not (on_remote.stdout or "").strip()


def _live_scaffold_paths(base: Path) -> list[str]:
    """Scaffold paths that exist and are not gitignored (a deliberately ignored path is never
    force-added or reported)."""
    return [
        p
        for p in _SCAFFOLD_PATHS
        if (base / p).exists()
        and run(["git", "check-ignore", "-q", p], cwd=str(base), check=False).returncode != 0
    ]


def _scaffold_drift(base=None) -> str:
    """Read-only: comma-joined scaffold paths with uncommitted changes (empty = clean).

    Same path filter as `_commit_scaffolding` (existing, not gitignored) but never stages."""
    base = _base(base)
    paths = _live_scaffold_paths(base)
    if not paths:
        return ""
    st = run(
        ["git", "status", "--porcelain", "--", *paths], cwd=str(base), check=False, capture=True
    )
    changed = sorted(
        {ln[3:].split("/")[0].strip('"') for ln in (st.stdout or "").splitlines() if ln[3:]}
    )
    return ", ".join(changed)


# The dated name ``userfile.move_aside`` gives, as a part of a path.
_MOVED_ASIDE = re.compile(r"\.bak-\d{8}-\d{6}(-\d+)?(/|$)")


def _unstage_leftovers(base: Path) -> None:
    """Take out of the index what bh moved aside, or left behind when killed: the user's own
    content, or half a file, is never committed by us, whatever the ignore rules say."""
    from . import safety

    staged = safety.git_paths(
        base, "diff", "--cached", "--name-only", "-z", "--no-renames", "--diff-filter=A"
    )
    held = [
        p for p in staged if _MOVED_ASIDE.search(p) or userfile.is_temporary(os.path.basename(p))
    ]
    if not held:
        return
    _git_locked_run(["git", "rm", "--cached", "-q", "-f", "--", *held], base)
    typer.echo(
        f"⚠ scaffold: git does not ignore {', '.join(held)} — left out of the commit", err=True
    )


def _commit_scaffolding(base=None) -> bool:
    """Stage + commit the onboarding artifacts (furnished-hive convention).

    Only known artifact paths are staged; git's ignore rules still apply (a path a repo
    deliberately gitignores is skipped via check-ignore rather than force-added), so
    settings.local.json and bd's local-only .beads files never land in the commit.
    Re-runs never litter duplicate identically-titled commits: an unpushed scaffold commit at
    HEAD is amended in place, and a genuine repair pass (a scaffold commit already exists in
    history) commits under a distinct subject.
    Returns True when a commit was created/amended (False = tree already clean)."""
    base = _base(base)
    paths = _live_scaffold_paths(base)
    if not paths:
        return False
    _git_locked_run(["git", "add", "--", *paths], base)
    _unstage_leftovers(base)
    if run(["git", "diff", "--cached", "--quiet"], cwd=str(base), check=False).returncode == 0:
        return False
    if _head_is_unpushed_scaffold(base):
        commit_args = ["git", "commit", "-q", "--amend", "--no-edit"]
    else:
        msg = _SCAFFOLD_REPAIR_MSG if _history_has_scaffold(base) else _SCAFFOLD_COMMIT_MSG
        commit_args = ["git", "commit", "-q", "-m", msg]
    committed = _git_locked_run(commit_args, base)
    if committed.returncode != 0:
        # Best-effort: a late commit failure (missing identity, hook) must not fail an
        # otherwise-green onboard — the staged scaffolding stays for the operator.
        typer.echo(
            "⚠ scaffold: could not commit hive scaffolding — left staged "
            "(commit it to match the furnished-hive convention).",
            err=True,
        )
        return False
    return True


def _install_sandbox_grant(cfg, provider: str, org: str, repo: str, base=None) -> None:
    # A root under the (already sandbox-writable) OS temp dir needs no grant. Keyed off where the
    # EFFECTIVE root resolves, not worktrees.ephemeral: the macOS ephemeral default is the disk
    # root (bh-uwlsw). A legacy in-use $TMPDIR root is covered by the OS temp dir itself.
    if not config.worktrees_root_needs_grant(cfg):
        typer.echo("✓ --claude: worktree root under OS temp — no sandbox grant needed")
        return
    base = _base(base)
    (base / ".claude").mkdir(exist_ok=True)
    f = base / ".claude/settings.local.json"
    existing = json.loads(f.read_text()) if f.exists() else {}
    subtree = _sandbox_subtree(cfg, provider, org, repo)
    merged = _merge_sandbox_grant(existing, subtree, f"{provider}/{org}/{repo}")
    userfile.write_text(f, json.dumps(merged, indent=2) + "\n")
    _git_exclude(".claude/settings.local.json", base)
    typer.echo(f"✓ --claude: sandbox grant → .claude/settings.local.json ({subtree})")


def granted_subtree(clone: Path, provider: str, org: str, repo: str) -> str | None:
    """The grant entry for this hive in `clone`'s settings.local.json, or None if absent.
    Used by `ws doctor` to detect a stale grant after worktrees_root() moves."""
    f = clone / ".claude" / "settings.local.json"
    if not f.exists():
        return None
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    items = (((data.get("sandbox") or {}).get("filesystem") or {}).get("allowWrite")) or []
    suffix = f"{provider}/{org}/{repo}"
    return next((x for x in items if _matches_hive(x, suffix)), None)


def grant_is_current(cfg, clone: Path, provider: str, org: str, repo: str):
    """None = no grant; True = matches current root; False = stale (hive moved root)."""
    granted = granted_subtree(clone, provider, org, repo)
    if granted is None:
        return None
    want = _sandbox_subtree(cfg, provider, org, repo)
    return os.path.realpath(os.path.expanduser(granted)) == os.path.realpath(
        os.path.expanduser(want)
    )


# ---- global sandbox grant (bh-n0m7n) -----------------------------------------
# A SECOND, coarser, opt-in alternative to the per-hive grant above: one entry covering the
# WHOLE shared worktrees_root() (every hive's worktrees, not just this one), written into the
# GLOBAL ~/.claude/settings.json instead of this hive's own .claude/settings.local.json. Same
# merge shape (_apply_sandbox_grant) — only the target file and the granted path (whole root
# vs. one hive's subtree) differ. Broader blast radius traded for zero per-hive setup; default
# stays per-hive, this is `bh hive init --claude --global`, an explicit opt-in.


def _install_global_sandbox_grant(cfg) -> None:
    # Root under the OS temp dir needs no grant (see _install_sandbox_grant).
    if not config.worktrees_root_needs_grant(cfg):
        typer.echo("✓ --claude --global: worktree root under OS temp — no sandbox grant needed")
        return
    home = config.claude_home()
    home.mkdir(parents=True, exist_ok=True)
    f = home / "settings.json"
    existing = json.loads(f.read_text()) if f.exists() else {}
    root = _global_sandbox_root(cfg)
    merged = _merge_global_sandbox_grant(existing, root)
    userfile.write_text(f, json.dumps(merged, indent=2) + "\n")
    typer.echo(f"✓ --claude --global: sandbox grant → {f} ({root})")


def global_grant_is_current(cfg) -> bool:
    """True iff the GLOBAL settings.json's allowWrite currently grants the whole
    worktrees_root() — regardless of who wrote it or what else is in the list (there's no
    per-hive key to look up; membership is the whole question)."""
    f = config.claude_home() / "settings.json"
    if not f.exists():
        return False
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return False
    items = (((data.get("sandbox") or {}).get("filesystem") or {}).get("allowWrite")) or []
    want = os.path.realpath(os.path.expanduser(_global_sandbox_root(cfg)))
    return any(os.path.realpath(os.path.expanduser(str(x))) == want for x in items)


# ---- codex sandbox grant (bh-odulu) -----------------------------------------
# Codex-native twin of the Claude grant above: SAME logic (_sandbox_subtree, _replace_for_hive,
# _git_exclude), different file/key because Codex's config model differs from Claude's.
#
# Empirically verified against the installed `codex` binary (codex-cli 0.147.0; bh-odulu — do
# not re-assume from docs alone, this was tested live, not read off config-reference.md). Two
# rounds: the first round tested against a scratch dir that turned out to already be an
# implicitly-trusted Codex project from earlier commands in the same session, which produced a
# false "no trust gate at all" reading — corrected below with a clean A/B (fresh, never-touched
# dirs) before landing this design:
#   - Codex DOES have a real per-project trust gate, but it is NOT file-presence-based and NOT
#     project-local: a brand-new project's `codex exec` defaults to `sandbox: read-only` — even
#     when its OWN `.codex/config.toml` explicitly sets `sandbox_mode = "workspace-write"` (an
#     untrusted project's own config cannot self-elevate its own sandbox — confirmed live, this
#     is clearly deliberate: otherwise any checked-out repo could escape its sandbox by shipping
#     a `.codex/config.toml`). Trust instead lives in the AMBIENT `~/.codex/config.toml`, under a
#     `[projects."<absolute-checkout-path>"]` table with `trust_level = "trusted"` — auto-written
#     (no prompt) the first time that project is run with an explicit `-s workspace-write` (or
#     `-c sandbox_mode=...`) override. That's the "non-interactive/scriptable trust step" the
#     bead asked about — but it lives OUTSIDE this hive's checkout, in a shared per-machine file
#     covering every project the operator has ever run codex in, so bh does NOT drive it here:
#     writing to a shared $CODEX_HOME file is a different, bigger blast radius than a
#     project-local git-excluded grant, and out of this bead's scope. Documented as a manual
#     prerequisite in docs/WORKTREES.md instead.
#   - In practice this is rarely a real prerequisite: a session that can't already write into
#     its own checkout (untrusted → read-only) can't be driving `bh work claim`/editing files in
#     it in the first place, so by the time an operator's Codex session is doing real AGF work in
#     a hive, that hive's checkout is already a trusted project — the same "already-in-a-live-
#     session" precondition Claude's own grant carries (see docstring below).
#   - ONCE the checkout is a trusted project, `<repo>/.codex/config.toml` DOES load automatically
#     for a plain `codex exec` (no `-s` override needed) — confirmed via `sandbox_workspace_write
#     .writable_roots` set there showing up appended to the run's `sandbox: workspace-write
#     [...]` banner. Codex climbs from cwd to find `.codex/` the same way git finds `.git`
#     (confirmed running from a subdirectory).
#   - The correct key is `[sandbox_workspace_write] writable_roots = [...]` (NOT the beta
#     `[permissions.<name>]` form) — confirmed via that same banner literally listing the granted
#     path once written, with `~/`-relative paths expanding fine.
#   - Only `writable_roots` is written here, never `sandbox_mode`: once trusted, `codex exec`'s
#     own default is already `workspace-write`, and leaving `sandbox_mode` unset means this grant
#     never overrides an operator's own `-s`/`sandbox_mode` choice (read-only, danger-full-
#     access) — and, per the point above, setting it wouldn't help an untrusted project anyway.
#   - ponytail: known no-op, not an error, if the operator's ambient config already opted into
#     the newer `default_permissions`/`[permissions.<name>]` scheme — confirmed mutually
#     exclusive with `sandbox_workspace_write` per Codex's own docs (also reconfirmed live: the
#     grant is silently dropped from the resolved sandbox banner, no crash). Nothing bh can fix
#     from a project-local file; documented in docs/WORKTREES.md rather than defended against.
#
# bh-n0m7n's GLOBAL grant (below) re-empirically verified the open question this raises: does a
# global writable_roots entry, now living in that SAME ambient ~/.codex/config.toml as the
# `[projects."<path>"]` trust records, interact with them? Re-tested live (codex-cli 0.147.0,
# `codex exec --skip-git-repo-check`, reading the pre-auth config banner — same technique as
# bh-odulu, no credentials touched):
#   - NO self-elevation either: a global `[sandbox_workspace_write] writable_roots=[...]` in the
#     ambient file, with NO matching `[projects."<path>"]` trust record for the cwd, still
#     resolves `sandbox: read-only` — identical trust gate to the project-local grant, unaffected
#     by living in the same file as the record that would satisfy it.
#   - Once trusted, it DOES apply: banner shows `sandbox: workspace-write [workdir, /tmp,
#     $TMPDIR, <the global root>]` — additive with Codex's own default roots, coexisting fine
#     with the `[projects."<path>"]` table in the same file (different top-level keys).
#   - Load-bearing gotcha: a project-local `.codex/config.toml`'s `[sandbox_workspace_write]`
#     table, when ANY is present (managed or not), SHADOWS the ambient global one entirely — it
#     does NOT merge. Confirmed live: with both a per-hive grant (this hive's own subtree) and a
#     global grant (the whole root) present, the resolved banner carried ONLY the per-hive root.
#     Consequence: a hive's own per-hive grant, once written, is what actually takes effect for
#     that hive — a global grant only matters for a hive that has none of its own. A *stale*
#     per-hive grant (wrong path after a worktrees_root() move) still shadows a global one that
#     would otherwise have worked, so `_codex_sandbox_check` must not treat a valid global grant
#     as rescuing a stale per-hive one (see hive_ready.py).

_CODEX_MARK_START = "# bh:codex-sandbox-grant:start (managed by `bh hive init --codex`)"
_CODEX_MARK_END = "# bh:codex-sandbox-grant:end"


def _codex_grant_block(items: list[str]) -> str:
    roots = ", ".join(json.dumps(x) for x in items)  # JSON string syntax is valid TOML too
    return (
        f"{_CODEX_MARK_START}\n"
        "[sandbox_workspace_write]\n"
        f"writable_roots = [{roots}]\n"
        f"{_CODEX_MARK_END}\n"
    )


def _codex_grant_roots(text: str) -> list[str]:
    """writable_roots currently inside bh's own marked block, or [] if absent/unparsable. Only
    ever reads INSIDE the marked span — never a `[sandbox_workspace_write]` table the operator
    wrote themselves outside it (see `_install_codex_sandbox_grant`'s unmanaged-table guard)."""
    if _CODEX_MARK_START not in text:
        return []
    start = text.index(_CODEX_MARK_START)
    end = text.index(_CODEX_MARK_END, start) + len(_CODEX_MARK_END)
    try:
        parsed = tomllib.loads(text[start:end])
    except tomllib.TOMLDecodeError:
        return []
    return list((parsed.get("sandbox_workspace_write") or {}).get("writable_roots") or [])


def _write_codex_grant_block(f: Path, value: str, replace_fn, label: str) -> bool:
    """Shared managed-marker splice for BOTH the per-hive and global Codex writers: reads/
    writes the same `[sandbox_workspace_write]` block (`_codex_grant_block`/`_codex_grant_roots`)
    in `f`, refusing to touch a pre-existing UNMANAGED table (writing our own would be a
    duplicate-key TOML parse error). Only the target file, the granted `value`, and how a re-run
    replaces a stale entry (`replace_fn` — `_replace_for_hive` vs `_replace_exact`) differ
    between the two callers. Returns True when the grant was written, False when an unmanaged
    table blocked it (nothing written; caller should not report success or git-exclude)."""
    f.parent.mkdir(parents=True, exist_ok=True)
    text = f.read_text() if f.exists() else ""
    updated = replace_fn(_codex_grant_roots(text))
    block = _codex_grant_block(updated)
    if _CODEX_MARK_START in text:
        start = text.index(_CODEX_MARK_START)
        end = text.index(_CODEX_MARK_END, start) + len(_CODEX_MARK_END)
        # `text[end:]` already carries the newline that followed the old end marker — splice in
        # `block` WITHOUT its own trailing newline so re-running never accumulates blank lines.
        new_text = text[:start] + block.rstrip("\n") + text[end:]
    elif "[sandbox_workspace_write]" in text:
        # An unmanaged table already exists (hand-written, or from another tool) — writing our
        # own [sandbox_workspace_write] table here would be a duplicate-key TOML parse error.
        # Leave the file untouched rather than corrupt it; tell the operator the exact value.
        typer.echo(
            f"⚠ {label}: {f} already has an unmanaged [sandbox_workspace_write] table — not "
            f"touching it; add to its writable_roots manually: {value!r}",
            err=True,
        )
        return False
    else:
        sep = "" if not text or text.endswith("\n") else "\n"
        new_text = text + sep + ("\n" if text else "") + block
    userfile.write_text(f, new_text if new_text.endswith("\n") else new_text + "\n")
    return True


def _install_codex_sandbox_grant(cfg, provider: str, org: str, repo: str, base=None) -> None:
    # Root under the OS temp dir needs no grant (see _install_sandbox_grant).
    if not config.worktrees_root_needs_grant(cfg):
        typer.echo("✓ --codex: worktree root under OS temp — no sandbox grant needed")
        return
    base = _base(base)
    subtree = _sandbox_subtree(cfg, provider, org, repo)
    triplet_suffix = f"{provider}/{org}/{repo}"
    f = base / ".codex" / "config.toml"
    if not _write_codex_grant_block(
        f, subtree, lambda items: _replace_for_hive(items, subtree, triplet_suffix), "--codex"
    ):
        return
    _git_exclude(".codex/config.toml", base)
    typer.echo(f"✓ --codex: sandbox grant → .codex/config.toml ({subtree})")


def codex_granted_subtree(clone: Path, provider: str, org: str, repo: str) -> str | None:
    """The grant entry for this hive in `clone`'s .codex/config.toml, or None if absent.
    Codex twin of `granted_subtree`."""
    f = clone / ".codex" / "config.toml"
    if not f.exists():
        return None
    items = _codex_grant_roots(f.read_text())
    suffix = f"{provider}/{org}/{repo}"
    return next((x for x in items if _matches_hive(x, suffix)), None)


def codex_grant_is_current(cfg, clone: Path, provider: str, org: str, repo: str):
    """None = no grant; True = matches current root; False = stale (hive moved root). Codex
    twin of `grant_is_current`."""
    granted = codex_granted_subtree(clone, provider, org, repo)
    if granted is None:
        return None
    want = _sandbox_subtree(cfg, provider, org, repo)
    return os.path.realpath(os.path.expanduser(granted)) == os.path.realpath(
        os.path.expanduser(want)
    )


# ---- global Codex sandbox grant (bh-n0m7n) -----------------------------------
# Codex twin of the Claude global grant above, and global twin of the per-hive Codex grant:
# one entry covering the WHOLE worktrees_root() in the GLOBAL ~/.codex/config.toml
# (config.codex_home()) instead of one hive's own subtree in the project-local
# .codex/config.toml. Reuses the exact same managed-marker splice (_write_codex_grant_block) as
# the per-hive writer — only the target file, the granted value, and the replace key
# (_replace_exact, no per-hive triplet) differ. See the empirical addendum above
# _CODEX_MARK_START for what this means when a hive has BOTH shapes at once (the per-hive one
# wins — a project-local `[sandbox_workspace_write]` table shadows the ambient global one).


def _install_global_codex_sandbox_grant(cfg) -> None:
    if not config.worktrees_root_needs_grant(cfg):
        typer.echo("✓ --codex --global: worktree root under OS temp — no sandbox grant needed")
        return
    root = _global_sandbox_root(cfg)
    f = config.codex_home() / "config.toml"
    label = "--codex --global"
    if not _write_codex_grant_block(f, root, lambda items: _replace_exact(items, root), label):
        return
    typer.echo(f"✓ --codex --global: sandbox grant → {f} ({root})")


def global_codex_grant_is_current(cfg) -> bool:
    """True iff the GLOBAL ~/.codex/config.toml's managed block currently grants the whole
    worktrees_root() — membership check, same shape as `global_grant_is_current`."""
    f = config.codex_home() / "config.toml"
    if not f.exists():
        return False
    items = _codex_grant_roots(f.read_text())
    want = os.path.realpath(os.path.expanduser(_global_sandbox_root(cfg)))
    return any(os.path.realpath(os.path.expanduser(r)) == want for r in items)


def _parse_triplet(hive_id: str):
    """Split a `provider/org/repo` triplet, or abort with a clear error. Registry-only:
    the repo need not be cloned, so we never touch the filesystem here."""
    parts = hive_id.split("/")
    if len(parts) != 3 or not all(parts):
        typer.echo(f"✗ expected a provider/org/repo triplet, got '{hive_id}'", err=True)
        raise typer.Exit(1)
    return parts[0], parts[1], parts[2]


def add(hive_id, prefix="", kind="", upstream=""):
    """Register a hive from a provider/org/repo triplet — registry-only, no cwd required and
    no `bd init` (the repo may be uncloned). Mirrors `registry.register` scope.

    With `hive.adopt_existing` (bh-m2irb) an explicit-prefix-less add first asks the hive's own
    store — a checkout already on this host, then the remote's `refs/dolt/data` — and
    registers the prefix and project id it declares; only a hive with no store anywhere gets a
    derived prefix. `--prefix` always wins."""
    provider, org, repo = _parse_triplet(hive_id)
    cfg = config.load_reconciling()  # bh-17eb: self-heal a stale host config before validating
    project_id = ""
    if not prefix:
        found = _adopt_store_identity(cfg, provider, org, repo)
        if found is not None:
            prefix, project_id = found.prefix, found.project_id
    if not prefix:
        prefix, warns = registry.derive_prefix(provider, org, repo, kind, cfg)
        for w in warns:
            typer.echo(w, err=True)
    from . import fleet_reader_guard

    fleet_reader_guard.guard_new_project_id(cfg, provider, org, repo, prefix, project_id)
    registry.register(provider, org, repo, prefix, kind, upstream, project_id=project_id)


def _adopt_store_identity(cfg, provider: str, org: str, repo: str):
    """The identity the hive's own store declares when `hive.adopt_existing` is on, else None.

    Registry-only like `add` itself: a local checkout is read where `GIT_WORKSPACE` puts it,
    and the remote is the URL the fleet would clone (`onboard.hive_clone_url`: the
    git-workspace lock, else the github/gitlab form). Read-only either way — nothing is
    cloned into the workspace."""
    from . import onboard as _ob
    from . import store_identity

    if not store_identity.adopt_existing_enabled(cfg):
        return None
    target = Path(workspace_root()) / provider / org / repo
    url = _ob.hive_clone_url(cfg, provider, org, repo)
    found = store_identity.resolve(
        target if target.exists() else None,
        url,
        scratch=store_identity.scratch_dir(config.cache_dir()),
        timeout=store_identity.probe_timeout(cfg),
    )
    if found is None:
        typer.echo(
            f"note: no existing bead store found for {provider}/{org}/{repo} "
            "(hive.adopt_existing) — deriving its prefix",
            err=True,
        )
        return None
    pid = f", project id {found.project_id}" if found.project_id else ""
    typer.echo(
        f"note: adopting prefix '{found.prefix}'{pid} from {found.source} (hive.adopt_existing)",
        err=True,
    )
    if registry.prefix_taken(cfg, found.prefix, f"{provider}/{org}/{repo}"):
        typer.echo(
            f"warn: adopted prefix '{found.prefix}' is already registered to another hive — "
            "two hives cannot share one store (use --prefix to override)",
            err=True,
        )
    return found


def _tripletful(entries) -> list:
    """`entries` minus provider/org/repo-less ones, each dropped with a stderr warning (bh-n2gj1).
    For READ-ONLY reports only (`available`, `status`); a destructive verb must refuse instead."""
    kept = []
    for e in entries or []:
        try:
            registry.entry_triplet(e)
        except registry.FleetEntryError as exc:
            typer.echo(f"warning: skipping malformed fleet entry: {exc}", err=True)
            continue
        kept.append(e)
    return kept


def _restore_cmd(entry) -> str:
    """The `bh hive add` invocation that re-registers `entry`.

    Printed by both the refusal and the dry-run (bh-qqs6). `rm` is recoverable — the triplet
    can simply be re-added — but ONLY if you still know provider/org/repo/prefix/kind, which
    is exactly what the unregister takes away. Emitting the command while the entry still
    exists turns the gate into something useful rather than merely obstructive."""
    parts = [
        f"{config.BINARY_ALIAS} hive add",
        registry.hive_key(entry),
    ]
    if entry.get("prefix"):
        parts.append(f"--prefix {entry['prefix']}")
    if entry.get("kind"):
        parts.append(f"--kind {entry['kind']}")
    return " ".join(parts)


def rm(hive_id, *, dry_run: bool = False, confirm: bool = False) -> None:
    """Unregister a hive by id (per `hive_match`) — registry-scoped only: resolve → drop the
    managed_repos entry → save. Does NOT touch .beads/labels/the repo.

    FLEET-WIDE: `managed_repos` is shared fleet truth (config_partition.py), so this drops
    the hive from every host's registry, not just this one — a host that wants to drop only
    its OWN local clone/worktrees while leaving the hive registered for the fleet wants
    `bh hive reclaim` (retire.reclaim_hive), not this.

    GATED (bh-qqs6) with the same `--dry-run`/`--confirm` vocabulary every sibling destructive
    verb uses. This performs the IDENTICAL ``registry.unregister`` that ``hive retire`` runs as
    its last step and gates behind ``--confirm``; leaving it ungated here meant the same
    fleet-wide drop was protected in one verb and unprotected in another — and the warning
    below used to print on the line before the mutation, announcing the consequence at the
    moment the operator could no longer prevent it."""
    entry = registry.resolve_hive(config.load(), hive_id)
    provider, org, repo = registry.entry_triplet(entry)  # FleetEntryError: refuse (bh-n2gj1)
    typer.echo(f"  FLEET-WIDE: unregistering {org}/{repo} — EVERY host loses this hive")
    typer.echo(f"  restore with: {_restore_cmd(entry)}")
    if dry_run:
        typer.echo("  DRY-RUN — nothing changed")
        return
    if not confirm:
        typer.echo(
            f"✗ refusing to unregister {org}/{repo} without --confirm (this is fleet-wide; "
            f"for a host-local drop see `{config.BINARY_ALIAS} hive reclaim`)",
            err=True,
        )
        raise typer.Exit(1)
    registry.unregister(provider, org, repo)


def _run_onboard(ctx, dry_run: bool, skip_check: str):
    """Build the onboarding DAG for ``ctx`` and run the two-phase executor.

    Shared tail of ``onboard``/``init``: assemble the steps, parse ``--skip-check`` into ids,
    run the preflight gate + topological execution, then print the ready line (non-dry-run)."""
    from . import onboard as _ob

    ctx.steps = _ob.build_steps(ctx)
    skips = [s.strip() for s in skip_check.split(",") if s.strip()] if skip_check else []
    plan = _ob.run_onboard(ctx, dry_run=dry_run, skip_checks=skips)
    if not dry_run:
        typer.echo(f"✓ hive '{ctx.prefix}' ready ({ctx.kind}).")
    return plan


@contextlib.contextmanager
def _capture_onboard_transcript(output: list[str]):
    """Capture Python and inherited-fd output as one ordered JSON transcript.

    Onboarding deliberately lets subprocesses such as ``bd init`` inherit stdout/stderr so their
    exact diagnostics stream to a human.  Redirecting only ``sys.stdout`` would miss those bytes
    and corrupt the JSON document.  In machine mode both process descriptors temporarily point at
    the same line-buffered temporary stream; they are restored before :func:`jsonout.emit` runs.
    """
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8", buffering=1) as transcript:
        saved_stdout = os.dup(1)
        saved_stderr = os.dup(2)
        try:
            os.dup2(transcript.fileno(), 1)
            os.dup2(transcript.fileno(), 2)
            with contextlib.redirect_stdout(transcript), contextlib.redirect_stderr(transcript):
                yield
        finally:
            transcript.flush()
            os.dup2(saved_stdout, 1)
            os.dup2(saved_stderr, 2)
            os.close(saved_stdout)
            os.close(saved_stderr)
            transcript.seek(0)
            output.append(transcript.read())


def execute_onboard(
    hive_id,
    clone_url="",
    furnish=None,
    claude=False,
    skills=False,
    observaloop=False,
    agents=False,
    opencode=False,
    codex=False,
    global_grant=False,
    plugins=None,
    force=False,
    kind="",
    prefix="",
    yes=False,
    dry_run=False,
    skip_check="",
    hub_sync=None,
    local_only=False,
    allow_unknown_readers=False,
):
    """Execute end-to-end onboarding and return its structured semantic plan.

    This application-facing seam performs no final rendering and never raises ``typer.Exit`` for
    a preflight refusal.  The retained :func:`onboard` facade owns those compatibility effects.
    """
    from . import onboard as _ob

    provider, org, repo = _parse_triplet(hive_id)
    target = Path(workspace_root()) / provider / org / repo
    ctx = _ob.Ctx(
        hive=f"{provider}/{org}/{repo}",
        target=str(target),
        provider=provider,
        org=org,
        repo=repo,
        clone_url=clone_url,
        cwd=str(target),
        cfg=config.load(),
        furnish=furnish,
        claude=claude,
        skills=skills,
        observaloop=observaloop,
        agents=agents,
        opencode=opencode,
        codex=codex,
        global_grant=global_grant,
        plugins=plugins or [],
        force=force,
        yes=yes,
        kind=kind,
        prefix=prefix,
        hub_sync=hub_sync,
        local_only=local_only,
        allow_unknown_readers=allow_unknown_readers,
    )
    ctx.steps = _ob.build_steps(ctx)
    skips = [item.strip() for item in skip_check.split(",") if item.strip()]
    return _ob.execute_onboard(ctx, dry_run=dry_run, skip_checks=skips)


def onboard(
    hive_id,
    clone_url="",
    furnish=None,
    claude=False,
    skills=False,
    observaloop=False,
    agents=False,
    opencode=False,
    codex=False,
    global_grant=False,
    plugins=None,
    force=False,
    kind="",
    prefix="",
    yes=False,
    dry_run=False,
    skip_check="",
    hub_sync=None,
    as_json=False,
    local_only=False,
    allow_unknown_readers=False,
):
    """Compatibility presentation facade around :func:`execute_onboard`."""
    from . import jsonout
    from . import onboard as _ob

    transcript: list[str] = []
    ctx = None
    plan = None
    target = None
    exit_code = 0
    capture = _capture_onboard_transcript(transcript) if as_json else contextlib.nullcontext()
    with capture:
        try:
            plan = execute_onboard(
                hive_id,
                clone_url=clone_url,
                furnish=furnish,
                claude=claude,
                skills=skills,
                observaloop=observaloop,
                agents=agents,
                opencode=opencode,
                codex=codex,
                global_grant=global_grant,
                plugins=plugins,
                force=force,
                kind=kind,
                prefix=prefix,
                yes=yes,
                dry_run=dry_run,
                skip_check=skip_check,
                hub_sync=hub_sync,
                local_only=local_only,
                allow_unknown_readers=allow_unknown_readers,
            )
            target = Path(plan.target)
            ctx = type("OnboardIdentity", (), {"hive": plan.hive})()
            if not plan.successful:
                _ob._print_failures(plan.failures)
                raise typer.Exit(1)
            _ob._render(plan)
            if not dry_run:
                typer.echo(f"✓ hive '{plan.prefix}' ready ({plan.kind}).")
        except typer.Exit as exc:
            if not as_json:
                raise
            exit_code = int(exc.exit_code or 0)

    if not as_json:
        return None
    plan = plan or (ctx.plan if ctx is not None else None)
    jsonout.emit(
        _ob.onboard_payload(
            plan,
            text=transcript[0],
            exit_code=exit_code,
            hive=ctx.hive if ctx is not None else str(hive_id),
            target=str(target) if target is not None else "",
            dry_run=dry_run,
        )
    )
    if exit_code:
        raise typer.Exit(exit_code)
    return None


# ---- discover: registerable repos (hive list --available) --------------------
# Phase 1 of: surface candidate repos to register without making the
# operator type provider/org/repo triplets blind. Pure reuse — no new deps/auth/live API.
# ponytail: Phase 2 (live `gh repo list <org>` / `git workspace fetch`-backed listing of
# repos not yet in the lock file) is a tracked follow-up, to be gated behind a flag.


def available(cfg=None) -> dict:
    """Structured core for `hive list --available` + the `hive_list` MCP tool.

    Diffs git-workspace's tracked repos (read from `workspace-lock.toml` — already fetched,
    ZERO API calls; see `gitworkspace.tracked_repos`) against the registered `managed_repos`.
    Returns ``{"candidates": [...], "registered": [...]}`` — each a sorted list of
    `<group>/org/repo` triplets (the first segment is the repo-group path, not necessarily the
    provider TYPE; see gitworkspace.RepoGroup). `candidates` are tracked repos NOT yet registered
    as hives (the ones you could `ws hive add`); `registered` are the hives already in the registry.
    """
    from . import gitworkspace

    cfg = cfg if cfg is not None else config.load()
    registered = {registry.hive_key(e) for e in _tripletful(cfg.get("managed_repos", []))}
    tracked = {f"{group}/{org}/{repo}" for (group, org, repo) in gitworkspace.tracked_repos(cfg)}
    return {
        "candidates": sorted(tracked - registered),
        "registered": sorted(registered),
    }


def ls(
    show_available: bool = False,
    *,
    as_json: bool = False,
    limit: int = 50,
    cursor: str | None = None,
) -> None:
    """CLI: list hives. Default lists registered hives; `--available` lists discoverable-but-
    unregistered candidate repos (from the lock file). `--json` emits the generic versioned,
    bounded identity/affiliation contract while the default human rendering remains unchanged."""
    if as_json:
        from . import hive_identity, jsonout

        try:
            payload = hive_identity.list_payload(config.load(), limit=limit, cursor=cursor)
        except hive_identity.HiveIdentityContractError as exc:
            jsonout.emit(
                jsonout.envelope(
                    "hive list",
                    hive_identity.SCHEMA_VERSION,
                    {"error": {"code": exc.code, "detail": exc.detail}},
                )
            )
            raise typer.Exit(1) from exc
        except (OSError, ValueError, TypeError):
            payload = hive_identity.unavailable_payload(limit=limit)
        jsonout.emit(payload)
        return
    result = available()
    if show_available:
        rows = result["candidates"]
        if not rows:
            typer.echo("# No unregistered repos — every tracked repo is already a hive.")
            return
        typer.echo(
            f"# Available to register ({len(rows)}) — "
            f"run '{config.BINARY_ALIAS} hive add <provider/org/repo>'"
        )
    else:
        rows = result["registered"]
        if not rows:
            typer.echo("# No registered hives.")
            return
        typer.echo(f"# Registered hives ({len(rows)})")
    notes = {} if show_available else _local_only_notes(config.load())
    for row in rows:
        note = notes.get(row)
        typer.echo(f"  {row}  {note}" if note else f"  {row}")


def _local_only_notes(cfg) -> dict[str, str]:
    """``provider/org/repo`` -> ``local-only (owner <label>)`` for every local-only hive
    (bh-sj2bf): text only — the JSON contracts carry no local_only property in this version."""
    notes = {}
    for e in _tripletful(cfg.get("managed_repos", []) or []):
        marker = registry.local_only_of(e)
        if marker is not None:
            owner = registry.host_label(marker["owner_host"])
            notes[registry.hive_key(e)] = f"local-only (owner {owner})"
    return notes


def status_payload(cfg=None) -> dict:
    """Structured core for `hive status` + the `hive_status` MCP tool/resource.

    Returns ``{candidates[], collisions[], violations[], hives[]}``: `candidates` are tracked-
    but-unregistered repos (zero-API lock-file diff, via `available`); `collisions` are prefixes
    claimed by more than one hive; `violations` are required-org hives whose prefix breaks the
    `<code>-` convention; `hives` are the registered hives. The structured superset of
    `available` — call that for just the add candidates."""
    cfg = cfg if cfg is not None else config.load()
    hives = [
        {
            "provider": registry.entry_triplet(e)[0],
            "org": str(e["org"]),
            "repo": str(e["repo"]),
            "prefix": str(e["prefix"]),
            "kind": str(e.get("kind", "")),
            **({"upstream": str(e["upstream"])} if e.get("upstream") else {}),
        }
        for e in _tripletful(cfg.get("managed_repos", []))
    ]
    return {
        "candidates": available(cfg)["candidates"],
        "collisions": registry.prefix_collisions(cfg),
        "violations": registry.required_violations(cfg),
        "hives": hives,
    }


def status(hive_id: str = "", as_json: bool = False) -> None:
    """CLI: fleet health — prefix collisions, required-org violations, unregistered candidates,
    and the registered-hive table. `--hive` narrows the hive table to one hive; `--json` emits
    the raw `status_payload`. Shares its core with the `hive_status` MCP tool/resource."""
    cfg = config.load()
    payload = status_payload(cfg)
    if hive_id:
        entry = registry.resolve_hive(cfg, hive_id)
        key = registry.hive_key(entry)
        payload = {
            **payload,
            "hives": [
                h for h in payload["hives"] if f"{h['provider']}/{h['org']}/{h['repo']}" == key
            ],
        }
    if as_json:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    hives = payload["hives"]
    notes = _local_only_notes(cfg)
    typer.echo(f"# Registered hives ({len(hives)})")
    for h in hives:
        extra = h["kind"]
        if h.get("upstream"):
            extra += f", fork of {h['upstream']}"
        if note := notes.get(f"{h['provider']}/{h['org']}/{h['repo']}"):
            extra += f", {note}"
        typer.echo(f"  {h['prefix']:<12} {h['provider']}/{h['org']}/{h['repo']} ({extra})")
    typer.echo(f"\n# Prefix collisions ({len(payload['collisions'])})")
    for col in payload["collisions"]:
        typer.echo(f"  {col['prefix']}: {', '.join(col['hives'])}")
    typer.echo(f"\n# Required-org prefix violations ({len(payload['violations'])})")
    for v in payload["violations"]:
        typer.echo(f"  {v}")
    typer.echo(f"\n# Unregistered candidates ({len(payload['candidates'])})")
    for c in payload["candidates"]:
        typer.echo(f"  {c}")


def init(
    furnish=None,
    claude=False,
    skills=False,
    observaloop=False,
    agents=False,
    opencode=False,
    codex=False,
    global_grant=False,
    plugins=None,
    force=False,
    kind="",
    prefix="",
    yes=False,
    dry_run=False,
    skip_check="",
    cwd=None,
    local_only=False,
    allow_unknown_readers=False,
):
    """Onboard the current (already-local) repo as a hive — a thin wrapper that builds the
    onboarding ``Ctx`` and calls ``onboard.run_onboard`` (no clone, no hub sync).

    ``cwd`` is the target hive dir (None = process cwd). Threaded — not os.chdir — so ``onboard``
    can run against a freshly cloned/local repo elsewhere on disk: identity is derived with cwd=,
    bd init runs there, and every file installer writes under that base. All preserve/reconfigure
    behavior, the fork/prefix-policy gates, and the installer dispatch now live in the onboard
    step table (``onboard.build_steps``); ``--dry-run`` lists every check id and mutates nothing;
    ``--skip-check`` downgrades an overridable failure to a warning."""
    from . import onboard as _ob

    ident = workspace_identity(cwd=cwd)
    if ident is None:
        typer.echo("not in a git repo under $GIT_WORKSPACE", err=True)
        raise typer.Exit(1)
    provider, org, repo = ident
    target = str(_base(cwd).resolve())
    ctx = _ob.Ctx(
        hive=f"{provider}/{org}/{repo}",
        target=target,
        provider=provider,
        org=org,
        repo=repo,
        cwd=cwd,
        cfg=config.load_reconciling(),  # bh-17eb: self-heal a stale host config before validating
        furnish=furnish,
        claude=claude,
        skills=skills,
        observaloop=observaloop,
        agents=agents,
        opencode=opencode,
        codex=codex,
        global_grant=global_grant,
        plugins=plugins or [],
        force=force,
        yes=yes,
        kind=kind,
        prefix=prefix,
        hub_sync=False,
        local_only=local_only,
        allow_unknown_readers=allow_unknown_readers,
    )
    _run_onboard(ctx, dry_run, skip_check)
