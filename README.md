# Beadhive (`bh`)

<!-- mcp-name: io.github.beadhive/beadhive -->

![Ship software, not slop.](docs/assets/brand/banner-readme.png)

<!-- markdownlint-disable-next-line MD013 -->
[![PyPI version](https://img.shields.io/pypi/v/beadhive)](https://pypi.org/project/beadhive/) [![Python versions](https://img.shields.io/pypi/pyversions/beadhive)](https://pypi.org/project/beadhive/) [![GitHub tag](https://img.shields.io/github/v/tag/beadhive/beadhive?sort=semver)](https://github.com/beadhive/beadhive/tags) [![License: MIT](https://img.shields.io/github/license/beadhive/beadhive)](LICENSE) [![GitHits index status](https://index.githits.dev/badge/repositories/github.com/beadhive/beadhive/index-status.svg)](https://index.githits.dev/repositories/github.com/beadhive/beadhive/) [![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/beadhive/beadhive)

`bh` is a single CLI for managing **beads** issue tracking across many repositories. Each
repo is its own beads database (a **hive**) with a short, stable prefix; `bh` onboards them,
keeps their labels consistent, runs `bd`/`git` across one or all of them, and aggregates
every hive into one cross-repo view — even hives whose code isn't checked out.

It's a thin orchestrator over `bd`, `git`, `git-workspace`, `dolt`, and `docker`: `bh`
encodes the conventions, the registry, validation, and routing. Config and runtime state live
under `~/.beadhive/`; **no issue data lives there** — each hive's issues live in its own Dolt
DB under `refs/dolt/data` on that repo's own git remote.

`bh` is the CLI of **Beadhive**, a bead-machine — a software factory that uses beads.
The process it drives is documented in [docs/AGF.md](docs/AGF.md).

This repo is the CLI's source (Python package `beadhive` on PyPI, command `bh`). For what
Beadhive is conceptually, rather than how to drive it, see [beadhive.ai](https://beadhive.ai).

## Install

**Support statement.** Two install paths, in this order:

1. **Default, supported: the release Rust `bh`**, installed by the attested installer script,
   Homebrew or cargo binstall. The install matrix
   ([`docs/spikes/bh-62jgil-install-matrix.md`](docs/spikes/bh-62jgil-install-matrix.md)) proved
   all three routes on these targets, against release v0.51.0 (run 50202738215): x86_64 Linux
   (`x86_64-unknown-linux-gnu`), aarch64 Linux (`aarch64-unknown-linux-gnu`) and aarch64 macOS
   (`aarch64-apple-darwin`). Those are the supported targets; nothing else is claimed. Intel
   (x86_64) macOS is not supported. The matrix ran by its `push` rehearsal only; its
   `workflow_dispatch` and `workflow_run` triggers have not yet been exercised by a real run.
2. **Second supported path: the Nix flake**, which installs `bh` together with the pinned
   toolchain (`bd`, `dolt`, `gh`, `git-workspace`) and has the two release channels `stable` and
   `latest`. See the [release channels ADR](docs/design/release-channels-adr.md). The install
   matrix does not cover the flake.

`uv tool install`, pipx and pip are no longer an install path (open the notice below).

<details>
<summary><strong>Installed with uv tool install, pipx or pip? Move off now.</strong></summary>

**STRONGLY recommended: move off immediately.** `uv tool install`, pipx and pip are
**no longer the path forward** for installing `bh`. Upgrading that copy is not the fix; switch.

1. **Install natively first**, by Homebrew (`brew install beadhive/tap/beadhive`), the attested
   installer script or cargo binstall. The second choice is the Nix flake
   (`nix profile add github:beadhive/beadhive/latest#latest`, or `stable#stable`).
2. **Keep MCP working.** The Claude Code plugin and OpenCode run `bh-mcp`. Homebrew and the flake
   ship it; the installer script and cargo binstall ship only `bh`, so add the link (the one
   binary answers to both names): `ln -sf bh ~/.beadhive/bin/bh-mcp` (cargo binstall:
   `ln -sf bh ~/.cargo/bin/bh-mcp`).
3. **Never `uv tool uninstall` on a host that has adopted the release pointer.** This holds even
   when nothing uses the old copy and the grep below is empty: uv deletes whatever now sits at its
   recorded entry points, so it removes the release-pointer links `~/.local/bin/bh`, `bh-mcp` and
   `bh-host-daemon`. The host has adopted if `ls -l ~/.local/bin/bh*` shows links into
   `.beadhive` (or your `BH_HOME`), or `bh host runtime status` names a `current` release.
4. **Do NOT uninstall the old copy yet** either if any of these applies:
   - this host runs a daemon or a frame, or has any beadhive unit, and a unit, drop-in or link
     still depends on the old copy (Frame Bridge and dolt `ExecStartPre` can still run the uv
     environment's python). Check with
     `grep -rn 'uv/tools/beadhive' /etc/systemd/system ~/.config/systemd/user`
     (macOS: `~/Library/LaunchAgents`);
   - you use the `github` or `xtdb` extra, or plugin packages added with `--with`. There is no
     native or flake replacement for those yet.
5. **Otherwise remove the old copy** so it does not shadow the new one on `PATH`: whichever of
   `uv tool uninstall beadhive`, `pipx uninstall beadhive` or `pip uninstall beadhive` matches.
   Then open a new shell and check `bh --version` and `bh doctor`.

**Hosts** (daemon or frame) move to the release pointer. On a non-frame host run
`bh host runtime adopt` once (it may require `--allow-unverified-launcher`), then upgrade with
`bh host runtime stage`, `switch` and `confirm`. A frame refuses that flag and switches only in a
declared rollout; follow the [adopt runbook](docs/runbooks/adopt-release-pointer.md). See
[Bootstrap a host](docs/HOST-RUNTIME.md#bootstrap-a-host).

**Keep `uv` itself.** The native `bh` uses `uv` to fetch its Python payload; only the
`uv tool` copy of `beadhive` goes. The `beadhive` package also stays on PyPI, because that is
where the payload comes from. The Nix flake carries the `otel` and `release-verify` extras, and a
release-pointer host adds one with `bh host runtime stage <version> --extra <name>`.

</details>

**Agents:** point your agent at [`INSTALL.md`](INSTALL.md) — the preferred install path. It
carries a structured `install:` frontmatter block (the agent reads it, discloses the plan,
and asks before each command) plus a prose fallback any agent or human can follow.

Doing it by hand? Lead with the native front door, then the Nix flake.

### Default: the release Rust `bh` (installer script, Homebrew or cargo binstall)

All three install the same prebuilt Rust `bh`, on the three targets the install matrix proved
(x86_64 Linux, aarch64 Linux, aarch64 macOS). Verify the installer's build provenance, then run it:

```sh
gh release download v<version> --repo beadhive/beadhive -p beadhive-installer.sh
gh attestation verify beadhive-installer.sh --repo beadhive/beadhive --source-ref refs/tags/v<version>
sh beadhive-installer.sh          # installs ~/.beadhive/bin/bh; BEADHIVE_INSTALL_DIR=<dir> installs <dir>/bh
bh --version
```

or, with Homebrew (pours the Rust bottle; nothing is compiled):

```sh
brew install beadhive/tap/beadhive
```

or, with [cargo-binstall](https://github.com/cargo-bins/cargo-binstall) (the same release archive):

```sh
cargo binstall --git https://github.com/beadhive/beadhive beadhive --no-confirm
```

The installer script and cargo binstall ship only `bh`. The Claude Code plugin and OpenCode run
`bh-mcp`, so add the link: `ln -sf bh ~/.beadhive/bin/bh-mcp` (cargo binstall:
`ln -sf bh ~/.cargo/bin/bh-mcp`). Homebrew ships it.

binstall does not check our GitHub build attestations, so the attested installer script above
is the verified path. `cargo-binstall` is GPL-3.0 and is used here only as a CLI. It installs
only the native `bh` (the standalone payload and host daemons need bh-8l975m and bh-lo4cy0.2).

The native `bh` fetches its exact-version Python payload (`beadhive==<version>`) with `uv` on
first run, into `~/.beadhive/payload/<version>`, so the first command of each version needs
network and is slower. `uv` must be on `PATH` (0.12.1 or newer; brew installs it for you).
These routes install neither `bd` nor `dolt`. Choose one of three sources; **Nix is not
required**:

1. **Homebrew**: `brew install beads` (pulls in `dolt`). It pins nothing, and its current Dolt may
   not be a supported one (2.9.0 on 2026-12-23 was not).
2. **Your own `bd` and `dolt` on `PATH`**.
3. **The Nix flake** below, which pins both.

Needs `bd` 1.3.4 or newer that matches your store (1.4.0 cannot read an unmigrated store, 1.3.x
cannot open a migrated one, and migration is one way) and Dolt 2.7.7. Details, `brew pin` and
checks: [bd and dolt: three choices](INSTALL.md#bd-and-dolt-three-choices). Long-running hosts:
see [docs/HOST-RUNTIME.md](docs/HOST-RUNTIME.md).

### Second path: the Nix flake, with release channels

The flake builds the same Rust `bh` from source and installs it with its Python payload and the
pinned toolchain, in one command per channel:

```sh
nix profile add github:beadhive/beadhive/stable#stable   # the promoted channel (bd 1.3.4)
nix profile add github:beadhive/beadhive/latest#latest   # follows every release (bd 1.4.0)
bh --version --json                                      # "release_channel" is "stable" or "latest"
```

**Upgrading an existing flake install is a different command.** Run `nix profile list` to find
the entry's name (`stable` or `latest` after the lines above), then
`nix profile upgrade <name>`. Running `nix profile add` again warns that the entry is already
added, exits 0 and keeps the old version. An entry added from a release tag or an exact commit
does not move: `nix profile remove <name>`, then add the new ref. Check `bh --version`.

The branch picks the release and the output picks the channel (`stable#stable`, `latest#latest`);
the build stamps `bh` with its channel, which `bh --version --json` and `bh doctor` report. Each
channel ships its own bd (the cutover pin, `bh-evydg6`): `stable` ships bd 1.3.4 and never takes
bd 1.4.0, and `latest` ships bd 1.4.0 (since v0.53.0). The channel rules, floors and
promotion are in the [release channels ADR](docs/design/release-channels-adr.md). `#default` is
the toolchain only, on bd 1.3.x (the ADR's OD6); `#bh-native` is the Python environment holding
the platform wheel, so `bh` runs its own Python with no `uv` and no first-run download. Both
channels carry `#bh-native` from the first release after 0.50.0; on an older tag use the toolchain
below.

The one precondition of the flake is nix, which needs root (a system daemon, and an APFS volume on
macOS). [`INSTALL.md`](INSTALL.md#second-path-the-nix-flake-managed) carries the one-time
installer, the ~130s / 2–3 GB cold cost, the platform limits (macOS: Apple Silicon only) and the
nix ≥ 2.30 that `nix profile add` needs.

### First run — rung 1

One laptop, local-only. From a fresh install to a ready list:

```sh
bh config init                              # scaffold ~/.beadhive
bh mcp install                              # Claude Code: claude mcp add bh --scope user
bh hq init                                  # local-only HQ; no remote wired, deliberately
bh hive onboard <provider>/<org>/<repo>     # zero-footprint by default
bh work ready
```

Run `bh setup guide` to finish setup — a guided, probe-first walk from a bare install to a
configured workspace. It covers the sequence above plus the parts that aren't one command
(orgs, providers, git-workspace), checking each step's state before it acts, so it is also
safe on a machine that is already half-configured. Reach for it if you installed via
`brew` or a copy-pasted command and never saw [`INSTALL.md`](INSTALL.md).

**What that costs:** HQ is local — no backup, and no second machine yet. That's the posture,
not an omission; wiring a remote is rung 2. See [`docs/ADOPTION.md`](docs/ADOPTION.md) for the
four rungs, what each buys, and what staying on this one costs.

### Agent harnesses

`bh` furnishes seats for **Claude Code** (`--claude`) and **OpenCode** (`--opencode`) —
pass either to `bh hive onboard <provider>/<org>/<repo>`. `docs/AGF.md` carries the
[per-harness support matrix](docs/AGF.md#per-harness-support-matrix), including what does and
doesn't apply for **codex**. On Claude Code, the `bh` claude-plugin vends the seat agent defs
and role skills:

```sh
claude plugin marketplace add beadhive/claude-plugin
claude plugin install bh@beadhive
```

## Going further

One line each, and who it's for:

- [`docs/MCP-PUBLISHING.md`](docs/MCP-PUBLISHING.md) — **MCP registry and directory upkeep.**
- [Context7](https://context7.com/) — **library documentation for agents.**

- [`docs/ADOPTION.md`](docs/ADOPTION.md) — **it works; what's the next rung?** The four rungs,
  what each buys, and what staying on yours costs.
- [`INSTALL.md`](INSTALL.md) — **picking a route.** Native, the Nix flake and Docker, and the
  tradeoffs between them.
- [`docs/ONBOARDING.md`](docs/ONBOARDING.md) — **fresh machine, step by step.** Zero to a
  configured AGF workspace with registered hives.
- [`docs/UPGRADING.md`](docs/UPGRADING.md) — **moving between versions, or between routes.**
- [`docs/HQ.md`](docs/HQ.md) — **Factory HQ.** What it is and what it stores.
- [`docs/OPERATOR-UI.md`](docs/OPERATOR-UI.md) — **first local operator UI.** Start and
  troubleshoot the loopback-only, unauthenticated, read-only profile.
- [`docs/COMPLEXITY-ROUTING.md`](docs/COMPLEXITY-ROUTING.md) — **capability-first dispatch.**
  Complexity labels, late-bound model selection, availability, and migration recovery.
- [`docs/BACKFILL.md`](docs/BACKFILL.md) — **backfill.** `bh backfill` passes, BeadLog
  export/inspect/verify, plan apply, the safety envelope and recovery.
- [`docs/HIVES.md`](docs/HIVES.md) and the
  [multi-host ADR](docs/design/multi-host-model-adr.md) — **more than one host.** Hive kinds,
  leases, and host roles.
- [beadhive.ai](https://beadhive.ai) — **what Beadhive is, conceptually**, if you want the
  shape before the commands.
- [`docs/OVERVIEW.md`](docs/OVERVIEW.md) — **everything else.** Design and reasoning,
  configuration, the full command surface, component by component.

## Questions / feedback

General questions, feedback, and bug reports go through
[GitHub Issues](https://github.com/beadhive/beadhive/issues). For security vulnerabilities,
see [`SECURITY.md`](SECURITY.md) instead of filing a public issue.

## Develop

<details>
<summary><strong>Developing <code>bh</code> itself</strong></summary>

You don't need any of this to *use* `bh` — it's for working on the CLI's own source.

```sh
# On a NEW machine you do not have `just` yet — it is pinned in .mise.toml, not the Brewfile:
brew bundle --file=Brewfile     # provides mise
mise exec -- just bootstrap     # mise installs the pinned just, then runs bootstrap

just bootstrap   # brew bundle + mise install + uv sync   (once per machine; needs just)
just install     # build + install this checkout → ~/.local/bin/bh
just lint        # ruff check
just fmt         # ruff format
just test        # pytest
just build       # wheel + sdist into dist/  (stamped local)
```

`just install` and `just build` stamp the artifact with a PEP 440 **local
segment** — `0.11.5+local.g790ef0d`, plus `.dirty` when the checkout had
uncommitted changes — so `bh --version` distinguishes your build from the
release it was built from, and the wheel filename says what is under test. PyPI
forbids local segments, so a local build can never be published by accident;
`just build-release` is the deliberate opt-out that produces a publishable
artifact (and is what CI runs on a `v*` tag).

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the plain-git contributor path — setup, tests,
and how to submit a change.

*Collapsed on purpose, not by oversight.* It pairs with "Manual install" on beadhive.ai:
both are real content that simply isn't what most readers came for, so it is disclosed
rather than deleted. Please leave it closed.

</details>
