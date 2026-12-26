---
# yaml-language-server: $schema=https://agentguides.io/schemas/0.1/install.schema.json
install:
  id: beadhive
  summary: 'Beadhive — the `bh` CLI of the bead-machine: a software factory that uses beads, with cross-repo beads issue tracking.'
  methods:
    # Alternatives — pick ONE. Order is preference, and the FIRST is the default. The support
    # statement (README, ONBOARDING Phase 2, UPGRADING; bh-8tsz7p, bh-bwn2ka.3):
    #   1. DEFAULT, supported: the release Rust `bh` — Homebrew, the attested installer script, or
    #      cargo binstall. The install matrix (docs/spikes/bh-62jgil-install-matrix.md) proved all
    #      three on x86_64 Linux, aarch64 Linux and aarch64 macOS. Nothing else is claimed.
    #   2. SECOND supported path: the Nix flake, `stable#stable` or `latest#latest`, which also
    #      installs and PINS the four tools `bh` drives (bd, dolt, gh, git-workspace) via
    #      flake.lock. The install matrix does not cover it.
    # `uv tool install`, pipx and pip are deliberately NOT listed: they are no longer the path
    # forward (see "Move off now" below). Do not add them back.
    #
    # Homebrew leads the machine-readable list because it is the one default route an agent can
    # run verbatim: the attested installer needs a release version substituted (see the second
    # entry), and binstall does not check build attestations. The README leads its prose with the
    # installer for the same reason it is the verified path.
    - kind: package
      manager: homebrew
      os: [macos, linux]
      command: brew install beadhive/tap/beadhive
    # The attested installer script. `<version>` is the release to install (for example 0.51.0);
    # an agent substitutes it from `gh release list --repo beadhive/beadhive`. Installs
    # ~/.beadhive/bin/bh.
    - kind: script
      os: [macos, linux]
      command: gh release download v<version> --repo beadhive/beadhive -p beadhive-installer.sh && gh attestation verify beadhive-installer.sh --repo beadhive/beadhive --source-ref refs/tags/v<version> && sh beadhive-installer.sh
    - kind: script
      os: [macos, linux]
      command: cargo binstall --git https://github.com/beadhive/beadhive beadhive --no-confirm
    # Second supported path: the Nix flake. The precondition is NIX, which this entry
    # deliberately does NOT install: that needs root (and on macOS creates an APFS volume), so
    # it is a human step, not something an install agent performs unattended. If nix is absent
    # the command fails with `nix: command not found` and the agent falls through to the next
    # method. `nix profile add` needs NIX >= 2.30.0 (the release that renamed it).
    #
    # `stable` and `latest` are RELEASE CHANNEL BRANCHES, not versions and not the default
    # branch: CI moves them only after a release has published, so these lines carry no version
    # and need no release-day edit (docs/design/release-channels-adr.md). The OUTPUT names the
    # channel (`stable#stable`, `latest#latest`) and the build stamps `bh` with it. Do NOT
    # shorten either to `github:beadhive/beadhive#default`: that resolves the default branch
    # (not a release) and `#default` is the toolchain only, with no `bh` in it.
    - kind: script
      os: [macos, linux]
      command: nix profile add github:beadhive/beadhive/stable#stable
    - kind: script
      os: [macos, linux]
      command: nix profile add github:beadhive/beadhive/latest#latest
    # The Docker path is documented in prose below but DELIBERATELY absent here.
    # Two reasons, both checked rather than assumed:
    #   1. The schema has no container/docker/image kind — it allows only package,
    #      plugin, skill, guide, script and manual. Forcing it into `script` or
    #      `manual` would misdescribe it.
    #   2. More important: `verify` and every `configure` step below assume `bh` on
    #      the HOST PATH. A Docker user has no host `bh` — `bh --version` fails and
    #      `bh config init` has to run inside the container. Listing Docker as a
    #      peer method would hand an automated installer instructions that cannot work.
    # Revisit if the schema gains a container kind AND per-method verify/configure.
  verify: bh --version
  # Already installed? Report installed-vs-available and offer the upgrade (with consent).
  upgrade: ask
  configure:
    # Sequential — run in order, asking permission at each step.
    # 1. Scaffold ~/.beadhive (config.yaml + templates). Required, one-time per machine.
    - kind: script
      command: bh config init
    # 2. Claude Code only — register the bh MCP server at user scope
    #    (shells out to: claude mcp add bh --scope user -- bh mcp serve).
    - kind: script
      command: bh mcp install
    # 3. Optional, Claude Code only — the bh claude-plugin (AGF seat defs, role skills).
    - kind: plugin
      harness: claude-code
      ref: bh@beadhive
    # 4. Finish setup — the guided walk from a scaffolded config to a working AGF
    #    workspace (orgs/providers, git-workspace, HQ, the first hive). LAST on purpose:
    #    it is the one step that assumes everything before it may already be done.
    #
    #    IT OVERLAPS STEPS 1-3 ON PURPOSE — DO NOT "DEDUPLICATE" IT (bh-0olv9.9). The
    #    bundled guide's steps 050 (config init), 060 (MCP wiring) and 065 (plugin) cover
    #    these same three commands, and every one of them is PROBE-FIRST: each reads the
    #    machine's state, reports ALREADY SATISFIED, and moves on rather than re-running
    #    (src/beadhive/assets/guides/setup/steps/050-config-init.md names THIS configure[]
    #    block as the reason its normal path is a no-op). Deleting either side to remove
    #    the duplication breaks the other side's audience: drop the guide steps and a
    #    reader who installed by `brew`/`pip` — never seeing this file — loses them
    #    entirely; drop these three and a conforming installer stops short of a
    #    configured machine.
    - kind: script
      command: bh setup guide
---

# Install Beadhive

> This is the repo's real `INSTALL.md`, following the
> [INSTALL.md convention](https://github.com/agentguides/agentguides). Paste its
> link into any agent to install Beadhive. A convention-aware agent reads the
> `install:` frontmatter above; every other agent — and you — can follow the
> prose below and reach the same result with the same permission prompts.

Beadhive is the `bh` CLI (Python package `beadhive`). Installing it is two
things — a **package install** (puts `bh` on your PATH) and a one-time
**configure** step (`bh config init`), plus optional Claude Code wiring.
Whoever is installing (agent or human) should **ask before running each
command**.

## Installed with uv tool install, pipx or pip? Move off now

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

## Supported platforms

Linux (x86_64, arm64) and macOS on Apple Silicon. **Intel (x86_64) macOS is not supported**:
`cryptography` 49+ publishes no Intel-macOS wheels, so the Python payload would build from source
and fail, and nixpkgs dropped `darwin-x86_64`, so there is no managed path either. On an Intel
Mac `bh setup check` exits 1 and reports `platform.supported: false` (with `--json`); the setup
Guide stops rather than choosing a route.

## 1. Install `bh` (pick ONE)

Two paths, in this order (the same support statement as the README, ONBOARDING Phase 2 and
[UPGRADING](docs/UPGRADING.md#install-support-statement)):

1. **Default, supported: the release Rust `bh`**, by Homebrew, the attested installer script or
   `cargo binstall`. The [install matrix](docs/spikes/bh-62jgil-install-matrix.md) proved all
   three on x86_64 Linux, aarch64 Linux and aarch64 macOS; nothing else is claimed.
2. **Second supported path: the Nix flake**, `stable#stable` or `latest#latest`. It installs `bh`
   together with the pinned toolchain. The install matrix does not cover it.

`uv tool install`, pipx and pip are no longer an install path
([move off](#installed-with-uv-tool-install-pipx-or-pip-move-off-now)).

`bh` doesn't work alone — it drives four other tools: `bd` (beads), `dolt`, `gh` and
`git-workspace`. **That is the whole difference between the Nix flake and the other routes.**
The flake installs and version-pins all five together. The default route installs `bh`
and leaves the other four to whatever your machine happens to have. For `bd` and `dolt`,
[pick one of three sources](#bd-and-dolt-three-choices); `bh setup check` reports what is missing.

### Default: the release Rust `bh`

Homebrew pours the Rust bottle; nothing is compiled:

```sh
brew install beadhive/tap/beadhive
bh --version                               # must print the released version
```

Or the attested installer script. Replace `<version>` with the release you want, for example
`0.51.0`; verify the build provenance, then run it. It installs `~/.beadhive/bin/bh`
(`BEADHIVE_INSTALL_DIR=<dir>` installs `<dir>/bh`):

```sh
gh release download v<version> --repo beadhive/beadhive -p beadhive-installer.sh
gh attestation verify beadhive-installer.sh --repo beadhive/beadhive --source-ref refs/tags/v<version>
sh beadhive-installer.sh
bh --version
```

Or `cargo binstall`, which fetches the same release archive. It does not check our build
attestations, so the installer script above is the verified path:

```sh
cargo binstall --git https://github.com/beadhive/beadhive beadhive --no-confirm
bh --version
```

The installer script and cargo binstall ship only `bh`. The Claude Code plugin and OpenCode run
`bh-mcp`, so add the link: `ln -sf bh ~/.beadhive/bin/bh-mcp` (cargo binstall:
`ln -sf bh ~/.cargo/bin/bh-mcp`). Homebrew ships it.

On first run of each version the native `bh` fetches its exact-version Python payload with `uv`
([below](#the-first-run-and-uv-standalone-archives)). Intel (x86_64) macOS is not a supported
target. Then [choose where `bd` and `dolt` come from](#bd-and-dolt-three-choices) and run
`bh setup check`.

### bd and dolt: three choices

`bh` runs the `bd` and `dolt` it finds first on `PATH`. The default route adds neither. Choose
one source. **Nix is not required.**

1. **Homebrew.** `brew install beads` installs `bd` and, as its dependency, `dolt`. Homebrew
   installs its current releases and pins nothing. On 2026-12-23 those were `bd` 1.4.2 (the version
   the `latest` channel pins; checked on x86_64 Linux only) and Dolt 2.9.0, and **Dolt 2.9.0 is not a supported
   version**: put a supported `dolt` earlier on `PATH` (choice 2) or use choice 3.
   **If your store is not migrated (schema v66), pin before you upgrade or use another source.**
   `brew upgrade` moves `bd` to 1.4.2, which refuses an unmigrated store until you run an explicit
   migration, and that migration is one way. `brew pin beads dolt` stops `brew upgrade` from moving
   the versions you have installed; it does not select a version.
2. **Your own `bd` and `dolt` on `PATH`**, for example the
   [beads](https://github.com/gastownhall/beads/releases) and
   [Dolt](https://github.com/dolthub/dolt/releases/tag/v2.7.7) release binaries. `command -v bd dolt`
   shows which copies win.
3. **The Nix flake** ([second path](#second-path-the-nix-flake-managed)). It pins both together
   with `bh`: `stable` ships bd 1.3.4 and `latest` ships bd 1.4.2, each with Dolt 2.7.7.

Whichever you choose:

- **`bd` 1.3.4 or newer**, a released version, never a build from HEAD.
- **`bd` must match the store.** a 1.4.x `bd` cannot read a store that has not been migrated
  (schema v66), and a 1.3.x `bd` cannot open a migrated one (v74). Migration is one way: read
  [the upgrade note](docs/UPGRADING.md) and back up before you move a store to 1.4.
- **Dolt 2.7.7** ([supported Dolt version](#supported-dolt-version)). 2.3.5 is best effort.
  `bd` 1.4.x needs Dolt 2.6 or newer.

`bh setup check` warns, without failing, when `bd` is below the floor, when `dolt` is not a
supported version, or when it cannot read a version.

### Supported Dolt version

Beadhive supports Dolt 2.7.7, the version its toolchain pins, and recommends it. It was
qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple silicon the toolchain
installs 2.7.7, but nothing was run there. Dolt 2.3.5, the previous pin, is best effort: bh
still accepts it, but it is no longer the version Beadhive is qualified on. Other versions are
not supported. Do not use Dolt 2.4.0 through 2.4.2.

Keep an HQ server on Dolt 2.3.5 for now: hq-service does not accept 2.7.7 yet. What was tested
on 2.7.7, and what best effort means, is in
[docs/DOLT.md](docs/DOLT.md#supported-dolt-version).

### Second path: the Nix flake (managed)

Two commands, after a one-time nix install.

**a. Install nix**, if you don't have it. This needs `sudo` — it installs a
system daemon, and on macOS creates an encrypted APFS volume for `/nix`:

```sh
curl --proto '=https' --tlsv1.2 -sSf -L https://install.determinate.systems/nix | sh -s -- install
```

It leaves uninstall receipts, so `/nix/nix-installer uninstall` backs the whole
thing out cleanly if you're only evaluating.

**b. Install `bh` and the toolchain, one command per channel:**

```sh
nix profile add github:beadhive/beadhive/stable#stable   # the promoted channel
nix profile add github:beadhive/beadhive/latest#latest   # follows every release
bh --version --json                                      # "release_channel" is "stable" or "latest"
```

**Upgrading an existing flake install is a different command.** Run `nix profile list` to find
the entry's name (`stable` or `latest` after the lines above), then
`nix profile upgrade <name>`. Running `nix profile add` again warns that the entry is already
added, exits 0 and keeps the old version. An entry added from a release tag or an exact commit
does not move: `nix profile remove <name>`, then add the new ref. Check `bh --version`.

An upgrade on `latest` from bd 1.4.0 to 1.4.2 changes two things to know first: a bead only
assigned by name can now be closed by anyone, and the restart that clears 1.4.2's
`secure_file_priv` warning waits until every client of the server is on 1.4.1 or later. See
[bd 1.4.0 to 1.4.2](docs/UPGRADING.md#bd-140--142--a-binary-swap).

The branch picks the release and the output picks the channel; the build stamps `bh` with its
channel, which `bh --version --json` and `bh doctor` report. `stable` ships bd 1.3.4 and
`latest` ships bd 1.4.2; see the
[release channels ADR](docs/design/release-channels-adr.md). `#default` is the toolchain only
(no `bh`), so it is not an install command for `bh`.

`stable` and `latest` are **release channel branches**, not versions: CI moves them onto a
release's commit once that release has published, so these lines stay current without anyone
editing them here. Do not shorten either to `github:beadhive/beadhive#default` — that resolves the
repository's *default branch*, which is not a release. (`bh setup toolchain`, which runs on a
machine that already **has** `bh`, deliberately uses the immutable `v{version}` tag matching the
running `bh` instead; see [the ADR](docs/design/release-channel-branches-adr.md).)

Pinning an exact source revision (for example a Fleet handoff's `<fleet-commit>`) is a source
build, not a channel install: use `nix profile add github:beadhive/beadhive/<fleet-commit>#bh`,
which provides `bh`, `bh-host-daemon` and `beadhive-frame-bridge` from the committed `uv.lock`
with the `otel` extra, and runs on NixOS without `programs.nix-ld`. The later runtime catalog
bead `bh-h441d.1` consumes this one package; it owns the broader catalog and deployment work.

Measured cold on an Apple Silicon Mac, the toolchain download is **~130 seconds** and ~2–3 GB of
disk, almost all of it download rather than compilation.

**Requirements and limits, stated up front:**

- **macOS: Apple Silicon only.** Intel Macs are not a supported platform (see
  [Supported platforms](#supported-platforms)).
- **Linux: x86_64 is proven**; arm64 evaluates but hasn't been run in anger.
- **nix ≥ 2.30** for `nix profile add`, which 2.30.0 renamed from `nix profile
  install` (tag dated 2025-07-08; `add` is absent in 2.29.0). Step a's installer
  pins a current nix, so this only binds a host with an older pre-existing one —
  there the command fails loudly with `unknown command`, and the deprecated
  `nix profile install` spelling still works.
- **You need root for step a.** On a corporate-managed machine that forbids a
  root daemon install or an APFS volume, this path is not available to you at
  all — use the default route above.

**Optional add-ons for plugins** (Orca and friends) are **plain nixpkgs installs**, not flake
outputs — `flake.nix` exposes `bh` and the toolchain outputs `beads`, `default`, `image` and
`metadata`, and there is
deliberately no per-plugin output. Add what a plugin needs to the same profile:

```sh
nix profile install nixpkgs#<package>
```

Those are **not** pinned by `flake.lock` — only the four toolchain deps are. That is the
tradeoff for not inventing a flake output per plugin.

### The tools the default route leaves to you

The default route installs **`bh` only**: `bd`, `dolt`, `gh` and `git-workspace` are not
installed, not version-matched, and not pinned. Run this straight afterwards to
see exactly where you stand on your machine:

```sh
bh setup check
```

It also warns about an unsupported `bd` or `dolt` version.

Choose where `bd` and `dolt` come from: [Homebrew, your own copies on `PATH`, or the Nix
flake](#bd-and-dolt-three-choices). Nix is not required. bh refuses to claim beads on a `bd`
older than 1.3.4, and on a store already migrated to schema v74 it needs a released `bd` 1.4.0
or newer (a 1.3.x `bd` cannot open that store, and bh says so by name). If you are moving from
an older `bd` or from a HEAD build, read
[the upgrade note](docs/UPGRADING.md#bh-no-longer-advises-installing-bd-from-head-bh-zl3br)
first.

Since 0.8.0 a new hive's Dolt database is created on **`bd`'s own shared
`dolt sql-server`** — started by `bd` itself on `127.0.0.1:3308`, nothing for you
to run, on either route.

### The binary channel, and keeping only one `bh`

The native routes are primary: the shell installer and `cargo binstall` (GitHub Release assets) and
the Homebrew bottle install the Rust shim, which installs the Python payload with uv on the first
run of each version and needs no preinstalled uv (see the next section). A copy left by
`uv tool install`, pipx or pip should be removed. A long-running host (daemon, frame) does not
upgrade by reinstalling: once adopted, it upgrades with the release pointer (`bh host runtime
stage`, `switch`, `confirm`; see [docs/HOST-RUNTIME.md](docs/HOST-RUNTIME.md#bootstrap-a-host)).

Keep **one** `bh` on PATH, a native one. If you have several, PATH order decides which
runs, and `bh setup check` and `bh doctor` both report it: they name every copy, say which one
wins, warn when the winner is not a native one or the copies report different versions (a stale
install), and print the removal command for the copy to drop:

| Copy to remove | Command |
|---|---|
| a uv tool env | `uv tool uninstall beadhive`, **never** on a host that has adopted the release pointer ([rule 3](#installed-with-uv-tool-install-pipx-or-pip-move-off-now)) |
| Homebrew | `brew uninstall beadhive` |
| a standalone archive | delete that file |
| pipx | `pipx uninstall beadhive` |

### The first run and uv (standalone archives)

A standalone `bh` (the shell installer, `cargo binstall`, a hand-copied archive, the Homebrew
bottle) installs its exact-version Python payload into `$BH_HOME/payload/<version>/` on the first
run of each version, with uv. It picks the uv in this order:

1. `BH_UV`, a path, used as given (no version check);
2. the first `uv` on `PATH` that reports a version at or above the floor, **0.12.1**;
3. otherwise a **one-time download** of the pinned uv **0.12.1** for its own target, which it
   verifies against the sha256 built into the binary BEFORE anything is extracted or run, and keeps
   in `$BH_HOME/tools/uv/0.12.1/<target>/uv` (the directory is created 0700, and a group- or
   world-writable one is refused). A different hash is refused with **exit 74**: the download is
   deleted and nothing from it runs.

That download is the one outbound request the shim itself makes, and only when neither `BH_UV`
nor a `PATH` uv is usable. It fetches `https://github.com/astral-sh/uv/releases/download/0.12.1/<archive>`
(HTTPS proxies from `HTTPS_PROXY` and friends; the uv it gets then fetches Python and the
`beadhive` wheel, as any uv install does). The pins (`crates/beadhive/uv-pin.json`, from uv's
published `sha256.sum`):

| Target | Archive | sha256 |
|---|---|---|
| x86_64 Linux | `uv-x86_64-unknown-linux-gnu.tar.gz` | `90b2f223fb69d19db49e117da601f64978593417988530aa733d456141b4bcbb` |
| aarch64 Linux | `uv-aarch64-unknown-linux-gnu.tar.gz` | `769d373e146692c639b5fbaae33b331c297a32e03d30448772051902df52bbf4` |
| aarch64 macOS | `uv-aarch64-apple-darwin.tar.gz` | `77d2906988e8074fd43f2f329ec452ebbf9b0c257ba1c66451c71de70a6baf42` |

| To | Set |
|---|---|
| use your own uv (no download) | `BH_UV=/path/to/uv`, or put uv >= 0.12.1 on `PATH` |
| fetch from a mirror (still sha256-checked) | `BH_UV_BASE_URL=https://mirror.example/uv` (`<base>/0.12.1/<archive>`) |
| pre-seed an offline host | copy the verified `uv` to `$BH_HOME/tools/uv/0.12.1/<target>/uv` (dir mode 0700) |
| turn the download off (exit 69 with an install hint instead) | `BH_UV_DOWNLOAD=0` |
| allow a slow link more than 300 s | `BH_UV_DOWNLOAD_TIMEOUT_SECS=<seconds>` |

The Homebrew formula keeps its `uv` dependency, so a brew install never downloads uv. A `bh`
from a PyPI wheel never uses uv at run time at all, and a plain
`cargo install`/`cargo build` of the crate is built without the download: it needs `BH_UV` or a
`PATH` uv.

### Docker (nothing installed but Docker)

The container image bundles `bh` with the tools it drives — `bd`, `dolt`, `git`,
`gh`, `git-workspace`, `jq`, `yq`, `just` — at versions validated together, so
there is nothing to install and nothing to match up.

**Build it locally.** There is no published image yet, so this is a *bake*, not a
`docker compose pull`:

```sh
git clone https://github.com/beadhive/beadhive && cd beadhive
just image core      # or `just image` for core + the agent image
docker compose up -d
```

Then inside the container:

```sh
docker compose exec bh sh
bh setup check       # passes unattended — reads the image's component manifest
bh config init       # scaffolds config.yaml + host.yaml into the mounted volume
bh config show
```

`bh setup check` needs no interactive fix in-container: the image ships
`/etc/beadhive/image-manifest.json` recording every bundled component, and `bh`
reads it instead of probing each binary. If you find advice elsewhere to set
`BH_SKIP_SETUP_CHECK=1`, it predates that and is no longer needed.

`bh config init` is required before `bh config show`, `bh wt` or `bh hq` will
run — each errors with the exact command to fix it, but running the two above in
order avoids meeting the errors at all.

> **Not yet covered here:** authorizing GitHub from inside the container (device
> flow), logging in to an agent harness, and cloning your first repo. Those are
> tracked separately and are not part of this path yet.

State lives in four named Docker volumes (`bh-hq`, `bh-workspace`,
`bh-worktrees`, `bh-harness`) so `docker system df -v` sizes each area and your
credentials survive a rebuild. See `.env.example` for the knobs, including
running a headless host with `CLAUDE_CODE_OAUTH_TOKEN`.

## 2. Verify

```sh
bh --version     # bh itself
bh setup check   # the four tools bh drives
```

`bh --version` should print a version. If it does not, `bh` is not on your PATH —
the installer script writes a PATH snippet under `~/.config/beadhive/`; open a new shell, or
add the install directory to your shell profile:

```sh
export PATH="$HOME/.beadhive/bin:$PATH"
```

**Reading the version.** Every install route on this page installs a *release*, so
`bh --version` prints a plain number — `0.11.5`. A `bh` built from a source
checkout instead (`just install`, the contributor path) carries a PEP 440
**local segment** naming the build:

```text
0.11.5                          the release
0.11.5+local.g790ef0d           built from a clean checkout at commit 790ef0d
0.11.5+local.g790ef0d.dirty     ...and that checkout had uncommitted changes
```

So the version tells you release-or-working-tree on sight. A local segment sorts
*after* the same public version, so a local build never reads as older than the
release it came from — and **PyPI forbids local segments outright**, so a
locally-built artifact can never be published by accident. That guarantee comes
from the packaging ecosystem, not from our discipline.

`bh setup check` is the one that tells the two routes apart. On the Nix flake
it reports **4 of 4** — that is the whole point of it. On the default route it
reports whatever your machine already had, and anything it lists as missing or
unpinned is yours to install and keep matched by hand.

## 3. Configure

Run these in order.

1. **Scaffold the config home** (required, one-time per machine). Writes
   `config.yaml` and templates into `~/.beadhive/`:

   ```sh
   bh config init
   ```

   This only scaffolds a static template — no orgs/providers are configured and
   git-workspace is not set up yet. Step 4 below is what walks you through those;
   don't stop here.

2. **Claude Code only — wire the MCP server** at user scope, so planning, work,
   hive, and config tools are available in every session:

   ```sh
   bh mcp install     # runs: claude mcp add bh --scope user -- bh mcp serve
   ```

3. **Optional, Claude Code only — the `bh` claude-plugin.** Vends the AGF seat
   agent defs and role skills (dispatcher / developer / merger / …):

   ```sh
   claude plugin marketplace add beadhive/claude-plugin
   claude plugin install bh@beadhive
   ```

   **Optional here, not on a fleet host.** This step is the whole reason a role
   skill exists for a seat to read at all — for a single machine you're
   configuring by hand it's a real convenience you can decline, but
   [`bh host provision`](docs/ONBOARDING.md#adding-a-second-machine--the-daily-driver-stays-hq)
   (the verb that onboards an `executor`/`transient` fleet host) treats it as
   part of what "provisioned" means and performs it itself whenever a `claude`
   CLI is on that host's PATH — see its own module docs (`host_provision.py`)
   for the full reconciliation against these three steps, including the
   headless-host case where no `claude` CLI exists to install into.

4. **Finish setup** — the steps above leave you with a configured *binary*, not a
   working workspace. This is the walk from here to orgs/providers, a
   git-workspace, HQ, and your first registered hive:

   ```sh
   bh setup guide
   ```

   It ships **inside `bh`**, so it needs no plugin, no marketplace, and no
   particular harness — it exports the guide to `~/.beadhive/guides/setup/`, hands
   it to a Guide-aware agent, and falls back to an interactive walk in the
   terminal when there isn't one.

   **Its first three steps deliberately repeat steps 1–3 above, and that is not a
   bug.** Guide steps 050 / 060 / 065 cover `bh config init`, `bh mcp install` and
   the plugin, and each one **probes before it acts**: on a machine that already
   ran the commands above it reports *already satisfied* and moves on. That
   overlap is what lets the same guide serve a reader who never saw this file —
   someone who only ran `brew install`. Don't delete either copy to
   "fix" the duplication.

That's it. `bh` is installed, verified, and configured. Where to go next:

- **Guided path (recommended):** `bh setup guide`, step 4 above. It is the
  primary next step because it ships with `bh` itself, works with no plugin
  installed, and doesn't care which agent harness (if any) you're reading this
  in — it probes before it acts and is safe to re-run.
- **Claude Code alternative:** run `/setup`, or ask Claude to load the `agf:setup`
  skill — the same walk driven by the claude-plugin, if you installed it in
  step 3.
- **Reference narrative:** [`docs/ONBOARDING.md`](docs/ONBOARDING.md) is the
  full fresh-machine-to-working-hive walkthrough behind both of those — read it
  standalone if you'd rather follow the steps by hand.
- [`README.md`](README.md) has the overview and docs map.
