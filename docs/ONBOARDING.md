# Onboarding — fresh Mac to configured Beadflow workspace

This guide walks you from a freshly imaged Mac (with Claude Code already running) to a fully
configured Beadflow workspace: `bh` installed, MCP server wired, config initialised, repos registered
as hives, and a dispatcher ready to drive beads.

**You do not need an HQ** for any of this. Do not set one up, join one or register with one unless
you decided to. The last section, on a second machine, is the only part that uses one.

The [`setup` skill][setup-skill] is the agent-native driver for this
journey — it runs each step interactively, probes before acting, and is safe to re-run. This
document is the reference narrative; the skill is the guided experience.

---

## Find your entry point

Four labeled starting situations. Each has an entry point (where to begin) and a skip-point
(where the path rejoins the main story). If you are not sure, start at Phase 0.

| Situation | Starting state | Entry point | Skip-point |
|---|---|---|---|
| **(a) Fresh Mac** | Nothing installed beyond Claude Code | [Phase 0](#phase-0--get-the-setup-skill) | No skip — run all phases |
| **(b) Repos not under git-workspace** | Repos cloned locally; no git-workspace config | [Phase 0](#phase-0--get-the-setup-skill) to check bh state, then [Phase 5 Sub-branch B](#sub-branch-b-repos-cloned-but-not-using-git-workspace) | Once bh + config are set up, land at [Phase 5B](#sub-branch-b-repos-cloned-but-not-using-git-workspace) |
| **(c) git-workspace already good** | git-workspace configured, repos cloned under `$GIT_WORKSPACE` | [Phase 2](#phase-2--install-bh) if `bh` not installed; [Phase 3](#phase-3--validate-post-bh-dependencies) if already installed | [Phase 6a](#phase-6a--survey-candidate-hives) |
| **(d) GitLab-only / no gh** | GitLab, Gitea, or local repos only; no GitHub account | Enter at your brew/uv/bh state (Phase 0–2); skip `gh` in Phase 3 | [GitLab-only path](#gitlab-only--no-github-path) |

**If your question is "what's next" rather than "where do I start", this is the wrong file.**
This one is about the *phase* you are entering at. Once `bh` works, the next question is how
far to take it — that is the *depth* axis, and it lives in
[ADOPTION.md](ADOPTION.md): four rungs, each with what it buys and what staying put costs.

Finer-grained skip-points within each situation:

| Skip when... | Jump to |
|---|---|
| `brew` already installed | [Phase 1b](#phase-1b--install-uv) |
| `brew` and `uv` both installed | [Phase 2](#phase-2--install-bh) |
| `bh` installed, MCP not yet wired | [Phase 2b](#phase-2b--wire-the-mcp-server-at-user-scope) |
| `bh` installed and MCP wired | [Phase 3](#phase-3--validate-post-bh-dependencies) |
| All deps validated (`bh setup check` green) | [Phase 4](#phase-4--initialise-bh-config) |
| `~/.beadhive/config.yaml` already exists | [Phase 5](#phase-5--git-workspace-walkthrough) |
| git-workspace configured, repos cloned | [Phase 6a](#phase-6a--survey-candidate-hives) |
| Hives already registered | [Phase 6c](#phase-6c--verify-and-hand-off) |

---

## Phase 0 — Get the setup skill

**Before `bh` exists**, the only agent capability available is what the `agf` Claude Code
plugin provides. If you are reading this inside a Claude session that already knows the
`setup` skill, the plugin is installed — move to Phase 1a.

If you need to install the plugin from absolute zero, run these two commands once in any
Claude Code terminal, then restart Claude Code:

```sh
claude plugin marketplace add beadhive/claude-plugin
claude plugin install bh@beadhive
```

After restarting, invoke the setup skill:

```text
/setup
```

or ask Claude to load `agf:setup`. The skill walks you through Phases 1–6 interactively.
This document is the reference behind each step.

---

## Phase 1a — Install Homebrew

**Probe first:**

```sh
command -v brew
```

If `brew` is found, skip to [Phase 1b](#phase-1b--install-uv).

If missing, install Homebrew (macOS only — this guide targets macOS):

```sh
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
```

Follow any shell-profile instructions the installer prints. On Apple Silicon this is typically:

```sh
eval "$(/opt/homebrew/bin/brew shellenv)"
```

Intel Macs are not a supported platform.

Add the `eval` line to your shell profile (`~/.zshrc` or `~/.bash_profile`) so `brew` is on
`PATH` in every future session. Verify:

```sh
brew --version
```

### Phase 1 prerequisite table

The full tool set required for the Beadflow workspace — reconciled against the repo's `Brewfile`
and `.mise.toml`. The two paths are:

- **User path** — install `bh` from a package registry (no repo clone needed); install
  post-`bh` deps via `bh setup check` output.
- **Developer path** — clone this repo and run `just bootstrap` (installs everything below).

| Tool | Version | Source | User path | Developer path | Purpose |
|---|---|---|---|---|---|
| `brew` | system | installer | Phase 1a | Phase 1a | system package manager |
| `uv` | latest | `.mise.toml` | Phase 1b | `just bootstrap` | Python toolchain manager; fetches the native `bh`'s payload |
| `git-workspace` | system | `brew install git-workspace` | Phase 5 | Phase 5 | repo layout + fleet management |
| `gh` | 2.95.0 | `.mise.toml` / `brew install gh` | Phase 3 (conditional) | `just bootstrap` | GitHub CLI; required for GitHub provider only |
| `bd` (beads) | system | `Brewfile`: `brew "beads"` | Phase 3 | `just bootstrap` | beads issue tracker engine |
| `dolt` | system | `Brewfile`: `brew "dolt"` | Phase 3 | `just bootstrap` | Dolt backend for beads |
| container runtime | system | **PREREQUISITE — not installed by bootstrap** | Phase 3 | operator supplies | Docker Desktop / colima / OrbStack on macOS, distro daemon on Linux. `bh` drives whichever it finds; native mode needs none |
| `mise` | system | `Brewfile`: `brew "mise"` | not needed | `just bootstrap` | tool-version manager (provides developer tools) |
| `python` | 3.12 | `.mise.toml` | not needed | `just bootstrap` | bh runtime |
| `just` | 1.54.0 | `.mise.toml` | not needed | `mise exec -- just bootstrap` | task runner. NOT installable by `just bootstrap` — that needs `just` to already exist. `mise exec --` installs the pinned version on demand |
| `docker-cli` | 29.6.1 | `.mise.toml` | not needed | `just bootstrap` | Docker CLI (dev tooling) |
| `docker-compose` | 5.2.0 | `.mise.toml` | not needed | `just bootstrap` | Compose (dev tooling) |
| `node` | lts | `.mise.toml` | not needed | `just bootstrap` | markdown linter runtime |
| `markdownlint-cli2` | latest | `.mise.toml` (npm) | not needed | `just bootstrap` | docs linting (`just lint-md`) |

**Developer bootstrap shortcut** — if you are contributing to `bh` (not just using it), clone
this repo and run:

```sh
just bootstrap   # brew bundle + mise install + uv sync
just install     # build + install this checkout → ~/.local/bin/bh
```

`just bootstrap` installs every `Brewfile` brew formula and every `.mise.toml` tool in one
shot. The user path installs only what `bh` needs at runtime.

`just install` stamps the build with a PEP 440 local segment —
`0.11.5+local.g790ef0d`, plus `.dirty` when the checkout had uncommitted changes — so
`bh --version` says which checkout is on your PATH instead of echoing the release number
it was built from. [Phase 2](#phase-2--install-bh) spells out how to read it.

---

## Phase 1b — Install uv

**Probe first:**

```sh
command -v uv
```

If `uv` is found, skip to [Phase 2](#phase-2--install-bh).

If missing, install uv (the Python toolchain manager `bh` uses):

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Follow any shell-profile instructions the installer prints. Open a new shell or source your
profile, then verify:

```sh
uv --version
```

### Note: `gh` is optional

`gh` (the GitHub CLI) is required only when you use a **GitHub provider**. If you work
exclusively with GitLab, Gitea, or local repos, skip `gh` installation — you can add it
later if you register a GitHub provider. The dependency validation in Phase 3 notes which
deps are conditional.

---

## Phase 2 — Install bh

**Probe first:**

```sh
command -v bh
```

If `bh` is found, skip to [Phase 2b](#phase-2b--wire-the-mcp-server-at-user-scope).

If missing, install `bh`. The support statement, the same in the README, the setup Guide and
[UPGRADING](UPGRADING.md#install-support-statement):

- **Default, supported: the release Rust `bh`** by the installer script, Homebrew or cargo
  binstall. The install matrix ([bh-62jgil](spikes/bh-62jgil-install-matrix.md), run 50202738215
  on v0.51.0) proved all three routes on x86_64 Linux, aarch64 Linux and aarch64 macOS; those are
  the supported targets and nothing else is claimed. Intel macOS is not supported. The matrix's
  `workflow_dispatch` and `workflow_run` triggers have not yet been exercised by a real run.
- **Second supported path: the Nix flake**, with the `stable` and `latest` channels (below; the
  [release channels ADR](design/release-channels-adr.md)). The matrix does not cover it.
- **`uv tool install`, pipx and pip are no longer an install path.** STRONGLY recommended: if
  you used one, move off immediately ([below](#if-you-installed-with-uv-tool-pipx-or-pip)).

Three routes pour the same prebuilt Rust binary. Replace `<version>` with the release you want,
for example `0.51.0`.

**Installer script** (verify it, then run it):

```sh
gh release download v<version> --repo beadhive/beadhive -p beadhive-installer.sh
gh attestation verify beadhive-installer.sh --repo beadhive/beadhive --source-ref refs/tags/v<version>
sh beadhive-installer.sh
```

It puts `bh` in `~/.beadhive/bin` (set `BEADHIVE_INSTALL_DIR=<dir>` to install flat as
`<dir>/bh` instead) and writes a PATH snippet under `~/.config/beadhive/`; add it to your
shell profile or open a new shell.

**Homebrew** (pours the Rust bottle; nothing is compiled):

```sh
brew install beadhive/tap/beadhive
```

**cargo binstall** (downloads the prebuilt release archive; nothing is compiled):

```sh
cargo binstall --git https://github.com/beadhive/beadhive beadhive --no-confirm
```

The installer script and cargo binstall ship only `bh`. The Claude Code plugin and OpenCode run
`bh-mcp`, so add the link: `ln -sf bh ~/.beadhive/bin/bh-mcp` (cargo binstall:
`ln -sf bh ~/.cargo/bin/bh-mcp`). Homebrew ships it.

binstall does not check our GitHub build attestations, so the attested installer script above
is the verified path. `cargo-binstall` is GPL-3.0 and is used here only as a CLI. It installs
only the native `bh`; for a long-running host see
[Bootstrap a host](HOST-RUNTIME.md#bootstrap-a-host).

The native `bh` is a thin front door. On first run of each version it fetches that exact
version's Python payload (`beadhive==<version>`) with `uv` into `~/.beadhive/payload/<version>`,
so the first command is slower and needs network; later runs reuse it. The Homebrew formula
depends on `uv`; for the installer script, `uv` (0.12.1 or newer) must be on `PATH`
([Phase 1b](#phase-1b--install-uv)).

These routes install neither `bd` nor `dolt`. Choose one of three sources; **Nix is not
required**: **Homebrew** (`brew install beads`, which pulls in `dolt`), **your own `bd` and
`dolt` on `PATH`**, or **the Nix flake** below. `bd` must be 1.3.4 or newer and match your store
(1.4.x cannot read an unmigrated store, 1.3.x cannot open a migrated one, migration is one way);
Dolt 2.7.7 is the supported version, and Homebrew's current Dolt may not be it. See
[bd and dolt: three choices](../INSTALL.md#bd-and-dolt-three-choices).

**Nix flake** (second supported path; builds the same Rust `bh` from source and installs the
pinned toolchain with it; needs nix, see [INSTALL.md](../INSTALL.md#second-path-the-nix-flake-managed)):

```sh
nix profile add github:beadhive/beadhive/stable#stable   # the promoted channel (bd 1.3.4)
nix profile add github:beadhive/beadhive/latest#latest   # follows every release (bd 1.4.2)
bh --version --json                                      # "release_channel": "stable" or "latest"
```

**Upgrading an existing flake install is a different command.** Run `nix profile list` to find
the entry's name (`stable` or `latest` after the lines above), then
`nix profile upgrade <name>`. Running `nix profile add` again warns that the entry is already
added, exits 0 and keeps the old version. An entry added from a release tag or an exact commit
does not move: `nix profile remove <name>`, then add the new ref. Check `bh --version`.

The output name is the channel and the build stamps `bh` with it, so `bh --version --json` and
`bh doctor` say which channel you are on. Each channel ships its own bd (the cutover pin,
`bh-evydg6`): `stable` ships bd 1.3.4 and never takes 1.4.x, and `latest` ships bd 1.4.2.
See the
[release channels ADR](design/release-channels-adr.md). `#default` is the toolchain only, on bd
1.3.x (the ADR's OD6); the `bh-native` output runs `bh` in its own Python environment with no
`uv` and no first-run download. Both channels carry it from the first release after 0.50.0.

Long-running hosts (daemons, frames) should follow
[Bootstrap a host](HOST-RUNTIME.md#bootstrap-a-host) for the runtime layout and upgrades.

Verify:

```sh
bh --version
```

**Reading it.** These routes install a release, so the version is a plain number — `0.11.5`.
A `bh` built from a source checkout (`just install`, above) carries a PEP 440 **local
segment** instead:

```text
0.11.5                          the release
0.11.5+local.g790ef0d           built from a clean checkout at commit 790ef0d
0.11.5+local.g790ef0d.dirty     ...and that checkout had uncommitted changes
```

A local segment sorts *after* the same public version, so a local build never reads as older
than the release it came from — and PyPI forbids local segments outright, so one can never be
published by accident. That guarantee comes from the packaging ecosystem, not from our
discipline.

If `bh` is not found after install, open a new shell, or add the install directory
(`~/.beadhive/bin` for the installer script) to your shell profile:

```sh
export PATH="$HOME/.beadhive/bin:$PATH"
```

### If you installed with uv tool, pipx or pip

**Move off immediately; it is strongly recommended and no longer the path forward.** Install by
one of the routes above. **Never `uv tool uninstall` on a host that has adopted the release
pointer** (`ls -l ~/.local/bin/bh*` shows links into `.beadhive`): uv deletes those links. Also do
not uninstall on a daemon, frame or beadhive-unit host while a unit, drop-in or link still depends
on the old copy (`grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user`; macOS:
`~/Library/LaunchAgents`), or while you need the `github` or `xtdb` extra or a `--with` plugin
package. Otherwise remove it so it does not shadow the new one. Keep `uv` itself: the native `bh`
fetches its payload with it. Follow the steps in
[UPGRADING](UPGRADING.md#ad-hoc-pypi--the-managed-path-any-version).

---

## Phase 2b — Wire the MCP server at user scope

The `bh` MCP server exposes planning, work, hive, and config tools to every Claude Code session
across all hives once it is registered at **user scope** (one-time setup; no per-hive wiring).

**Probe first:**

```sh
claude mcp list | grep -q '^bh '
```

If the `bh` entry is found (exit 0), skip to [Phase 3](#phase-3--validate-post-bh-dependencies).

If missing, use the convenience verb:

```sh
bh mcp install
```

This shells out to `claude mcp add bh --scope user -- bh mcp serve`. You can also run the
underlying command directly if you prefer:

```sh
claude mcp add bh --scope user -- bh mcp serve
```

Verify:

```sh
claude mcp list
```

You should see `bh` in the output. The MCP server is now available to all future Claude Code
sessions. In a fresh Claude session, `bh doctor` shows the MCP section as connected.

---

## Phase 3 — Validate post-`bh` dependencies

Run from any directory:

```sh
bh setup check        # probe all post-bh deps; cache result in ~/.beadhive/setup-state.json
bh setup show         # report cached status (read-only; does not re-probe)
```

`bh setup check` probes each tool in the table below, exits 0 only when all required deps
pass, and writes a cache to `~/.beadhive/setup-state.json`. Every `bh` verb except `setup`,
`config init`, `doctor`, `--version`, and `--help` is gated on a passing cache — running
`bh <verb>` on a fresh install tells you to run `bh setup check` first. Re-running at any
time refreshes the cache.

`bh setup check` also exits 1 on an unsupported platform (Intel macOS): the human render prints
`✗ unsupported platform: …` on stderr, and `--json` carries `platform: {os, arch, supported,
reason, rosetta}` with `platform.supported` false and `satisfied` false. `rosetta` is true for
an Apple Silicon Mac running an x86_64 Python or shell under Rosetta; the reason then asks for a
native arm64 Python and terminal instead. The cache records setup
incomplete, so every gated verb refuses too.

If any tool is missing, `bh setup check` names it. Install the missing tools per the table
below and re-run until it exits green.

The env var `WS_SKIP_SETUP_CHECK=1` bypasses the gate for debugging.

### Post-`bh` prerequisite table

| Tool | Probe | Install | Purpose | Gate required? |
|---|---|---|---|---|
| git-workspace | `command -v git-workspace` | `brew install git-workspace` | clone/layout management | Yes |
| `gh` | `command -v gh` | `brew install gh` + `gh auth login` | GitHub CLI (fork classification, API) | Yes (all setups; see note) |
| `bd` (beads) | `command -v bd` | [Homebrew, your own on `PATH`, or Nix](../INSTALL.md#bd-and-dolt-three-choices); `bd` 1.3.4 or newer | issue tracker engine | Yes |
| dolt | `command -v dolt` | [Homebrew, your own on `PATH`, or Nix](../INSTALL.md#bd-and-dolt-three-choices); check the [supported version](DOLT.md#supported-dolt-version) | Dolt beads backend | Yes |
| container runtime | `command -v docker \|\| command -v colima \|\| command -v podman` | operator-supplied — **NOT in the Brewfile** | container runtime | Yes, for container mode |

**Notes:**

- `beads` and `dolt` are in the repo's `Brewfile` (`brew "beads"`,
  `brew "dolt"`). `gh` is pinned in `.mise.toml` at `gh = "2.95.0"`.
  `git-workspace` is an external tool not in the Brewfile.
- **`brew "dolt"` names no version**, so neither it nor `brew install dolt` pins Dolt.
  `bh setup check` warns when `dolt` is not a
  [supported Dolt version](DOLT.md#supported-dolt-version). `brew pin beads dolt` holds the
  installed versions.
- **Put mise's shims on `PATH`, or `bh` cannot see half its dependencies.** `bh setup check`
  resolves tools with `shutil.which()` on the inherited `PATH` (`setup.py :: PROBE_TABLE`),
  and `.mise.toml` tools reach `PATH` only once mise is activated. Measured on a bare Debian
  host after a *successful* `just bootstrap`: `gh` reported **not found** while installed and
  working. Brewfile tools were visible, mise tools were not.

  ```sh
  export PATH="$HOME/.local/share/mise/shims:$PATH"   # once, in the profile
  ```

  Shims — not `mise activate` — because activation only affects an interactive shell, whereas
  `bh` needs `PATH` lookup to work in any process that runs it. Pins are preserved: through
  the shim, `gh --version` is 2.95.0. Note this also makes `docker` resolve to the pinned
  `docker-cli` from `.mise.toml` rather than the distro's binary.
- **The container runtime is NOT in the Brewfile** (bh-q160.1). `brew "colima"` used to be,
  and it installed a macOS VM manager on Linux — measured at 4.6G of transitive
  dependencies on a bare Debian host. Supply your own: Docker Desktop, colima or OrbStack
  on macOS, the distro daemon on Linux. `bh` probes for docker/colima/podman and drives
  whichever it finds.
- **`brew "beads"` names no version either.** It installs Homebrew's current stable release,
  never a build from HEAD. bh needs a released `bd` 1.3.4 or newer that matches your store
  (1.4.x cannot read an unmigrated store, 1.3.x cannot open a migrated one, and migration is one
  way), so check `bd version` after you install or upgrade.
  The managed path in [INSTALL.md](../INSTALL.md#second-path-the-nix-flake-managed) pins `bd`.
  A host that has a HEAD build, or an older `bd`, should read
  [the upgrade note](UPGRADING.md#bh-no-longer-advises-installing-bd-from-head-bh-zl3br) first.
- `gh` is probed unconditionally — ALL five tools must be found for `setup==true`. Making
  `gh` conditional on the configured provider is a planned improvement. If you are on
  GitLab or Gitea only, install `gh` to pass the gate but skip GitHub-specific config.
- `dolt` and a container runtime are required by the `bd` + Dolt backend (the only backend today). When
  alternative backends land, they will become conditional — see [Future sections](#future-sections).

---

## Phase 4 — Initialise bh config

**Probe first:**

```sh
bh doctor
```

If `~/.beadhive/config.yaml` already exists and the doctor output looks correct, skip to
[Phase 5](#phase-5--git-workspace-walkthrough).

Move into `$GIT_WORKSPACE` (the workspace root where all repos live; defaults to
`~/workspace`). Create it if it does not exist:

```sh
mkdir -p "${GIT_WORKSPACE:-$HOME/workspace}"
cd "${GIT_WORKSPACE:-$HOME/workspace}"
```

`$GIT_WORKSPACE` is the directory to start your sessions from. The `setup` skill sets it to
`~/workspace` if unset. When you open a Claude session from this directory, the dispatcher
and related roles discover your hives automatically.

Then scaffold the starter config files:

```sh
bh config init
```

This writes `~/.beadhive/config.yaml`, `~/.beadhive/docker-compose.yml`, and `.env.example` from bundled
templates. **Existing files are never overwritten** (`bh config init` is idempotent; pass
`--force` to overwrite intentionally).

### Key fields to tune

Open `~/.beadhive/config.yaml` and review:

| Field | What to set |
|---|---|
| `providers:` | List of git hosts you use (`github`, `gitlab`, `gitea`). Can be omitted — bh always reads providers from `workspace.toml` too (git-workspace is a required dep, not an optional toggle). |
| `orgs:` | Add your GitHub/GitLab orgs with a short `code:` and `policy:`. Orgs not listed fall back to `sanitize(name)[:2]` + `personal`. |
| `work.identity.name` | Your seat identity for Beadflow sessions (e.g. `dev/dev1`). |
| `claude.source` | `plugin` (default) installs seat agents via the `agf` plugin; `copy` writes them directly into each hive (legacy / airgap). |

Use `bh config set` to edit values without opening the file:

```sh
bh config set work.identity.name "dev/yourname"
```

Copy `.env.example` to `.env` and fill in any tokens or secrets it references:

```sh
cp ~/.beadhive/.env.example ~/.beadhive/.env
```

See [CONFIGURATION](CONFIGURATION.md) for the full schema and all config commands.

---

## Phase 5 — git-workspace walkthrough

[git-workspace](https://github.com/orf/git-workspace) clones a fleet of repos into a
`<provider>/<org>/<repo>` layout under `$GIT_WORKSPACE` and tracks them in
`workspace.toml`. `bh` reads that layout to derive hive identity, and always reads providers
and org lists from it automatically too — git-workspace is a required dep, not an optional
toggle, so there's nothing to "enable".

**Probe first:**

```sh
command -v git-workspace
```

Pick the sub-branch that matches your situation.

### Sub-branch A: git-workspace already configured with repos

> **Situation (c) skip-point** — land here if git-workspace is already good.

You have git-workspace installed, `workspace.toml` is present, and repos are cloned under
`$GIT_WORKSPACE`. Confirm the layout is clean:

```sh
bh git workspace list
```

If the list looks correct, you're done — bh already reads it (no `enabled` flag to set).

Skip to [Phase 6](#phase-6--hive-onboarding).

### Sub-branch B: repos cloned but not using git-workspace

> **Situation (b) skip-point** — land here after bh + config are set up.

You have repos cloned under `$GIT_WORKSPACE` (or elsewhere) but no `workspace.toml`. The
`agf:setup-git-workspace` sub-skill guides this path; load it from Claude:

> Load the `agf:setup-git-workspace` skill to continue.

The import process:

1. **Scan** — classifies each repo as `READY`, `PUSH_NEEDED`, `WIP_DIRTY`, or `NO_ORIGIN`.
2. **Snapshot** — dirty repos get a dated WIP branch so no work is lost.
3. **Publish** — repos with no origin are published before the import gate.
4. **Pre-flight check** — gate verifies the repo state before any `git workspace update`.
5. **Optional layout migration** — moves repos into the `<provider>/<org>/<repo>` structure
   that `bh` uses for identity derivation. You choose whether to migrate.

Backups happen before any mutation. After import, bh already reads the result (no `enabled`
flag to set).

Then proceed to [Phase 6](#phase-6--hive-onboarding).

### Sub-branch C: nothing yet — first-time git-workspace setup

Install git-workspace:

```sh
brew install git-workspace
```

Set `GIT_WORKSPACE` in your shell profile if it differs from `~/workspace`:

```sh
export GIT_WORKSPACE="$HOME/workspace"
```

Then declare your providers and orgs in `workspace.toml`. The `agf:setup-git-workspace`
sub-skill walks through this step:

> Load the `agf:setup-git-workspace` skill to continue.

That sub-skill explains what `$GIT_WORKSPACE` is, how the `<provider>/<org>/<repo>` layout
maps to bh hive identity, what a provider token needs, and drives the `git workspace update`
that clones your repos.

After setup, bh already reads it (no `enabled` flag to set).

Proceed to [Phase 6](#phase-6--hive-onboarding).

### What gets tracked vs what stays local

`bh hive init` (run in Phase 6) is **zero-footprint by default** — nothing is tracked and
nothing is committed; `.beads/` stays behind `.git/info/exclude`. Tracked furniture is a
declared, ownership-gated opt-in (`--furnish`, implied by `--claude`/`--agents`/`--skills`):

- **Tracked (furnished hives only)** — `.beads/config.yaml`, `.beads/metadata.json`,
  `.beads/issues.jsonl`, `.beads/.gitignore`, `.claude/settings.json`, `CLAUDE.md` /
  `AGENTS.md` hints.
- **Host-local only** (`.git/info/exclude`, never the tracked `.gitignore`) — `.bh/`,
  `.claude/settings.local.json`, and on zero-footprint hives all of `.beads/`.

`bd init` writes its own `.beads/.gitignore` that keeps the Dolt db, locks, backups, and
sockets out of commits. On a furnished hive `bh hive init` repairs any stealth exclusion and
commits the scaffold as `chore(agf): hive scaffolding (beads + agent config)` (re-runs amend
if unpushed, or commit as `chore(agf): hive scaffolding repair`). External hives (forks /
distinct-upstream repos) can never be furnished.

Re-onboarding an already-registered furnished hive (for example `bh hive onboard <hive>
--no-hub-sync` just to mint a second store) is **report-only** for tracked scaffolding: it does
not run `bd config set export.auto`, untrack files, or commit, and prints a `footprint:` warning
(exit stays 0) naming any drift. Set `BH_ONBOARD_REPAIR_FOOTPRINT=1` (default off) for that run to
apply the repair and commit it as above. A fresh onboard, or a run that declares `--furnish` / an
installer flag, is unchanged.

Recurring Dolt backups are opt-in for shared-server hives; onboarding does not enable them based
on a Git remote. If you explicitly enable bd's filesystem backup, keep its destination at the
gitignored `.beads/backup/` path (or outside the checkout). Onboarding also ignores rotated
`.beads/backup.<timestamp>/` stores. Worktree status and prune treat these generated backup
stores as artifacts, so they do not make an otherwise clean seat dirty or held.

---

## Phase 6 — Hive onboarding

A **hive** is a repo's beads database. Onboarding a hive materializes beads locally
(zero-footprint by default), registers the repo in `~/.beadhive/config.yaml`, and optionally
furnishes it with hive furniture (Claude settings, skills, agents — owner-only). This is a
**per-repo** step; run it once per repo you want to track.

### Phase 6a — Survey candidate hives

> **Situation (c) skip-point** — land here if git-workspace is configured and repos are cloned.

Before committing to any onboarding, generate a fleet triage table to see which repos are
ready candidates and which need attention first:

```sh
bh hive survey --available --sort difficulty
```

This shows every unregistered on-disk repo with columns `REG`, `CLASS`, `COMMITS`, `DIRTY`,
`DISK`, and `DIFFICULTY` (`EASY` / `MEDIUM` / `HARD` / `NOT-A-CANDIDATE`). Start with `EASY`
rows — they have no hard signals and `bh hive ready` will pass immediately after init.

See [HIVES — bh hive survey](HIVES.md#bh-hive-survey) for the full column and difficulty
semantics.

The custodian seat can run this fleet-wide via the `bh role custodian` path:

```sh
bh role custodian
```

or launch a Claude session from `$GIT_WORKSPACE` and ask it to triage hives.

### Phase 6b — Onboard a hive

For each candidate, onboard it end-to-end:

```sh
# Dry-run first — see the preflight plan without mutating anything:
bh hive onboard github/myorg/myrepo --dry-run

# Onboard in place, zero-footprint (repo already cloned):
bh hive onboard github/myorg/myrepo

# Onboard + furnish with agent furniture (owner-only; each flag implies --furnish):
bh hive onboard github/myorg/myrepo --claude --skills --agents

# Onboard and clone from remote (if not yet cloned):
bh hive onboard github/myorg/myrepo \
  --clone-url https://github.com/myorg/myrepo.git \
  --claude --skills --agents
```

Flag summary:

| Flag | Installs |
|---|---|
| `--furnish` | Declares tracked in-repo furniture (ownership-gated; default is zero-footprint) |
| `--claude` | `.claude/settings.json` + statusLine + plugin or copy of seat agents |
| `--skills` | Role skills (dev, dispatcher, merger, …) |
| `--agents` | `AGENTS.md` / `CLAUDE.md` Beadflow hint stanza |
| `--observaloop` | OTel telemetry profile for this hive (optional) |

**Where the new hive's beads land.** Onboarding creates the hive's Dolt database on `bd`'s
shared `dolt sql-server` — one per host, started by `bd` itself on `127.0.0.1:3308`, with the
database under `~/.beads/shared-server/dolt/<database>`. There is nothing to start and nothing
to configure; it is the default for every newly onboarded hive since 0.8.0. Hives you onboarded
*before* 0.8.0 keep their in-repo `.beads/embeddeddolt/` engine until you move them with
`bh hive migrate-storage` — re-running onboarding never moves one. Both modes publish issue
history the same way, as `refs/dolt/data` on the repo's own git remote. See [DOLT](DOLT.md).

The preflight DAG (`bh hive onboard --dry-run`) shows every check id before any mutation.
Overridable checks (e.g. `dirty-tree`, `on-default-branch`) can be downgraded to warnings
with `--skip-check <id>` when you have a reason:

```sh
bh hive onboard github/myorg/myrepo --claude \
  --skip-check dirty-tree
```

See [HIVES](HIVES.md) for onboarding details, kind classification, prefix derivation, and the
tracked-scaffold convention.

### Phase 6c — Verify and hand off

After onboarding each hive, confirm hive readiness:

```sh
bh hive ready          # pass/fail check for this repo
bh hive ready -v       # line-item breakdown (required + optional checks)
```

Check the whole fleet:

```sh
bh doctor             # fleet-level health: providers, orgs, hive counts, warnings
```

Build the hub so cross-hive views work:

```sh
bh sync               # aggregate every registered hive into ~/.beadhive/hub
bh hub bd ready       # actionable work across all hives
```

When the fleet is green, launch a dispatcher to drive beads:

```sh
bh role dispatcher
```

This opens a Claude session with the **dispatcher** seat loaded — the normal entry point
for assigning and dispatching bead work.

The **custodian seat** (discover → onboard → configure → verify → hand off) is the
agent-native way to run Phase 6 at fleet scale. Ask Claude to act as the custodian for
a batch onboarding session.

---

## GitLab-only / no-GitHub path

> **Situation (d) skip-point** — enter at your brew/uv/bh state; follow these notes through Phases 1–3.

If you use GitLab, Gitea, or local bare repos and have no GitHub account:

- **Install `gh` anyway** — `bh setup check` probes all five tools unconditionally, including
  `gh`, and exits 1 if any are absent. Install `gh` to pass the gate even if you never
  configure a GitHub provider. Making `gh` conditional on the configured provider is a
  planned improvement — for now it is a required dep for the gate to pass.

  ```sh
  brew install gh
  gh auth login   # skip or choose "no" for GitHub integration if prompted
  ```

- In `~/.beadhive/config.yaml`, set `providers: [gitlab]` (or `gitea`, etc.) and omit the
  `github` entry. Provider entries are not required at all if the git-workspace integration
  is enabled (it reads providers from `workspace.toml`).
- In `workspace.toml`, declare a `[[provider]]` with `path = "gitlab"` (or the appropriate
  host path) and your org name.
- `bh hive survey` and `bh hive onboard` work identically for GitLab hives as long as the
  repo is under `$GIT_WORKSPACE/<provider>/<org>/<repo>`.

---

## Adding a second machine — the daily driver stays HQ

**Optional and advanced.** Read on only if you are setting up an HQ of your own to add your own
second machine. To join an HQ someone else runs, see [JOIN-HQ.md](JOIN-HQ.md). Provisioning a
host also installs the Claude Code plugin when a `claude` CLI is on that host's `PATH`, so there
the plugin is not optional.

Everything above stands up **one** machine. This section is for the next question: *I have one
working machine and I want to add another.* It is not "provision a fleet host from nothing" —
that is [`bh host provision`](CLI.md)'s own path, documented in
[UPGRADING.md's 0.6→0.7 section](UPGRADING.md), and this section is the shape around it rather
than a second description of the verb.

This section is the **walkthrough**. Whether to do it at all — what it buys, what it costs, and
what is not finished yet — is [ADOPTION.md's rung 4](ADOPTION.md#rung-4--a-linux-executor-adopted-into-hq).

### Read this first: choose the fleet config mode

A second machine uses the explicitly selected `hq.mode`; an HQ Git remote is required only for
the Git compatibility path. `hq.mode: git` uses the signed Git HQ and requires its remote to be
wired and current. `hq.mode: dolt-server` reads the committed central config snapshot using
HOST-local trust metadata and broker references; it needs no HQ checkout or HQ GitHub
credential. Both paths still need ordinary provider access to clone source repositories.

For Git mode, create or wire the private HQ remote on the existing machine, then verify it:

```sh
bh hq push        # publishes the Git HQ and HQ-origin Beads halves
bh hq status      # read-only ahead/behind report for both halves
```

For a central config cutover, do not treat `bh hq push` as a seed or selector command. The
current source must be reviewed, seeded and read back before the guarded HOST switch. Follow
the [config migration runbook](design/dolt-hq-config-migration-runbook.md); it is an operator
procedure and this onboarding guide does not report that production deployment occurred.
See [frame fleet membership](FRAME-FLEET-MEMBERSHIP.md) for the modes and readiness states.

### Who does what

The division of labour is the part that makes the role flags make sense.

**One axis decides everything:** a role says how readily and how long a host holds a hive's
**host lease**. Holding the lease is what unlocks the write verbs — `assign`, `claim`,
`submit`, `merge` and `bh plan file`. **Reads are never gated**, so every role can look at
everything, from anywhere.

| | daily driver | added machine |
|---|---|---|
| **Is** | the HQ machine, and your supervisor interface | the machine that owns repos and executes |
| **Does** | reads, navigates, indexes locally — and files beads for hives it holds | holds leases, claims, submits and merges |
| **Role** | `viewer`, or `executor` for hives it must write to | `executor` (or `transient`) |
| **Is not** | where work executes | where you sit and read |

The role vocabulary, at the point you have to choose one:

- **`executor`** — an always-on machine that **owns** repos. Long, stable tenure (4× the
  configured lease TTL, so 2h on the 30-minute default). What you want for an added machine, and
  the mature shape is one per repo.
- **`transient`** — comes and goes for a task and releases on exit, at the baseline TTL. Think
  CI runner: many of these, spun up on demand, instead of a standing `executor` per repo.
- **`viewer`** — **never primary, by definition.** It reads, navigates and keeps a local
  checkout for indexing and understanding state. It **cannot** claim, submit or merge, and
  `bh host lease adopt` refuses on it before touching either remote. This is where human
  laptops land in a mature setup.

> **Read the third one literally.** A `viewer` cannot do work — that is the definition, not a
> limitation to work around. Until v0.8.1 this role was called `worker`, and this very section
> shipped in v0.8.0 describing it as the role that "holds their leases, executing work" —
> exactly inverted. The old names (`primary-default`, `adopt-on-demand`, `worker`) still
> resolve as deprecated aliases and warn; they will be removed in a later release.

**Filing is not executing, and you do not need the lease to file.** A `viewer` laptop can
`bh bd create` a bug or a feature request against any hive, at any time, while an `executor`
elsewhere holds the lease and does the work. That is the intended shape: one long-lived owner
of *execution* per hive, everyone else still able to report into it.

The line is drawn where collisions actually are. A **top-level** bead gets a randomly minted
id, so two hosts filing at once cannot clash — the merge is an additive union. A **child**
(`--parent`) is allocated from a per-parent counter, and two hosts doing that concurrently
allocate the *same* id, which is an unresolvable sync conflict and the whole reason the lease
exists. So:

| any host, no lease needed | requires the hive's lease |
|---|---|
| `bh bd create` — a new top-level bead | `claim`, `assign`, `submit`, `merge` |
| every read: `ready`, `list`, `show`, `brief`, `sync` | `bh plan file`, and any `--parent` create |
| **moving the store**: `bd dolt push` / `pull` / `status` | changing a bead that already exists |
| | `bd dolt remote add` / `remove` |

That third row is what makes the first one useful — filing a bead you cannot publish just
leaves it on your laptop. Every host, a `viewer` included, can both refresh its view and push
what it filed. Pushing is safe here *because* the right-hand column stays gated: the only
thing a host without the lease can have to push is a new top-level bead with a random id, and
`refs/dolt/data` is a git ref, so a push that is not a fast-forward is rejected outright
rather than silently interleaved.

**The fence applies to every create path alike** (`bh-phghi`): `bh bd create`, `bh bd create
--json <file>` and the MCP `bd_create` tool all decide on the arguments each bead is actually
created with, so a `parent` inside a `--json` payload or an MCP item needs the lease exactly
like `--parent` on the command line. The read verbs a subcommand or flag turns into a write are
writes too: `bh bd comments add`, `bh bd ready --claim` (and `bh work ready --claim`) and
`bh bd duplicates --auto-merge`.

**A cut-over hive has no intake tier.** On a hive whose data carries `bh_writer` (the in-data
writer fence) every bd write, a top-level `create` included, is the writer frame's alone: the
data's own guard refuses a non-writer replica's write, and `bh bd` refuses it first with the
writer-fence refusal. File into such a hive from its writer frame. The table above describes a
legacy, lease-gated hive.

**Still convention, not mechanism:** "the executor owns execution" is enforced only by who
holds the lease. It is mutual exclusion, not a permission grade — a host either holds the
lease or it does not, and any non-`viewer` host may take it when it is free.

### On the new machine

Install `bh` ([INSTALL.md](../INSTALL.md), managed path), then:

```sh
bh config init
bh config set hq.remote <owner>/<repo>   # the HQ's address; see JOIN-HQ.md. Never guessed
bh host provision --role executor        # provisions against the selected HQ config mode
```

For an `executor`/`transient` role this also installs the `bh@beadhive` Claude Code plugin
(INSTALL.md's step 3) when a `claude` CLI is on this host's PATH — without it, a seat launched
here has no role skill to read at all. A headless host with no `claude` CLI is a legitimate
arrival state too: the step reports that plainly (`bh host provision`'s own output) instead of
failing, and `bh doctor` re-checks the same gap on every later run.

### Verify it landed

From **both** machines, not just the new one:

```sh
bh host list                      # both hosts appear, neither stale
bh host list --lease-hive <hive>  # the lease is visibly held by the executor
```

Check the role you got is the role you meant — `bh host list` prints it, and an added machine
showing `viewer` is one that will refuse the first `bh work claim` you give it.

Two hosts listed on one machine and one on the other means HQ is not syncing — re-check
`bh hq status` on each.

### Known gap, deferred deliberately

The daily driver may still **create** beads, but ideally should not **update** ones that are in
flight or claimed on another host. **This is not enforced.** It is a deferred operator decision
recorded on `bh-vmdq.6`, not an oversight — nothing today will stop you, so treat it as a
working convention until it is.

---

## Future sections

The following are documented as design intent but not yet built.

### Other operating systems

This guide targets **macOS + Claude Code**. Linux (apt/nix prereqs) and other harnesses
(Codex, etc.) are planned future extensions. The `bh setup check` probe table will grow
OS-specific install paths when those land; the gate contract (`setup==true` in
`~/.beadhive/setup-state.json`) records an OS tag for this purpose.

### PyPI wheel

The public PyPI wheel is published because the native `bh` downloads its Python payload from it.
It is **no longer an install path**: see
[If you installed with uv tool, pipx or pip](#if-you-installed-with-uv-tool-pipx-or-pip). A
long-running host (daemon, frame) upgrades through the release pointer, not by reinstalling: see
[HOST-RUNTIME.md](HOST-RUNTIME.md#bootstrap-a-host). `bh` itself is not a reservable package name
(see [limn-naming-strategy-adr.md](design/limn-naming-strategy-adr.md)).

### Multi-backend beads selection

Today beads = `bd` + Dolt. When `beads-rust` or `beadwork` land, a `beads.backend` config
key will select the backend and the `bh setup check` dependency table will make `dolt` and
`colima` conditional on the configured backend rather than always required. The cache tag
already records a backend slot for this purpose.

---

## Reference

- [OVERVIEW](OVERVIEW.md) — command map and one-page mental model
- [ADOPTION](ADOPTION.md) — the four rungs: what to do once this guide is finished
- [HIVES](HIVES.md) — onboarding, kinds, prefix derivation, the scaffold convention
- [CONFIGURATION](CONFIGURATION.md) — `~/.beadhive/config.yaml` schema, all `bh config` commands
- [HUB](HUB.md) — `bh sync` and the cross-hive aggregate (`~/.beadhive/hub`)
- [INTEGRATIONS](INTEGRATIONS.md) — the git-workspace integration
- [WORK](WORK.md) — `bh work` and the bead lifecycle
- [DIAGNOSTICS](DIAGNOSTICS.md) — `bh doctor`
- [setup skill][setup-skill] — the interactive onboarding driver

[setup-skill]: https://github.com/beadhive/claude-plugin/blob/main/bh/skills/setup/SKILL.md
