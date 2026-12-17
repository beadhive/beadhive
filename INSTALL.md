---
# yaml-language-server: $schema=https://agentguides.io/schemas/0.1/install.schema.json
install:
  id: beadhive
  summary: 'Beadhive — the `bh` CLI of the bead-machine: a software factory that uses beads, with cross-repo beads issue tracking.'
  methods:
    # Alternatives — pick ONE. Order is preference, and the FIRST is the recommended
    # one (bh-vmdq.1, 2026-08-06): the managed path is the only route that also installs
    # and PINS the four tools `bh` drives (bd, dolt, gh, git-workspace) via flake.lock.
    # Everything below it installs `bh` alone and leaves those four to the machine.
    #
    # The managed path is listed as `kind: script` rather than excluded like Docker,
    # because neither Docker objection applies: it ends with `bh` natively on the HOST
    # PATH, so `verify` and every `configure` step below work unchanged.
    #
    # ITS ONE PRECONDITION IS NIX, which this entry deliberately does NOT install: that
    # needs root (and on macOS creates an APFS volume), so it is a human step, not
    # something an install agent should perform unattended. If nix is absent the command
    # fails immediately with `nix: command not found` and an agent falls through to the
    # PyPI methods below — which is the correct outcome, since "cannot install nix" is
    # exactly who the PyPI route is for. The prose below covers installing nix.
    #
    # `nix profile add` (not the deprecated `install` alias) needs NIX >= 2.30.0, the release
    # that renamed it — `add` is absent from 2.29.0's `src/nix/profile.cc` and present in
    # 2.30.0's, tag dated 2025-07-08. The installer below pins a current nix, so this only
    # binds a host with a pre-existing older one, where it fails loudly with `unknown command`
    # rather than doing the wrong thing quietly. The remaining `nix profile install` call sites
    # are code, not docs, and are bh-2igmr.
    #
    # `latest` IS A RELEASE CHANNEL BRANCH — not a version, and NOT the default branch. CI
    # moves it onto each release's commit only after that release has actually published, so
    # this line carries no version and needs no release-day edit (bh-7daa6; the reasoning is
    # docs/design/release-channel-branches-adr.md).
    #
    # DO NOT "SIMPLIFY" THIS TO `github:beadhive/beadhive#default`. That resolves the DEFAULT
    # BRANCH, which is not the latest release and is gated on nothing: `main` measured 4 commits
    # ahead of v0.8.4 on 2026-08-07, and 31 commits ahead of the release on 2026-08-06. Paired
    # with the `uv tool install` below — which pulls the RELEASED wheel — that hands a new user
    # toolchain-from-`main` plus bh-from-release, and the skew is invisible because both halves
    # exit 0. That argument is why a `v0.8.0` tag was pinned here originally, and it is still
    # correct; it argues against `#default`, not FOR a pin, and the channel answers it without
    # one. Immutability now lives one layer down, on the commit and its tag, the way npm's
    # `latest` dist-tag and a Docker tag's `sha256:` digest do.
    #
    # SCOPE — THE CHANNEL IS FOR THIS BOOTSTRAP CASE ONLY: no `bh` is installed yet, so there is
    # no version to derive from. `bh setup toolchain` must KEEP deriving `v{version}` from the
    # installed package (`src/beadhive/setup.py`, `toolchain_flake_ref()`); that is strictly
    # better there, because it names the immutable tag matching the `bh` that is running, so the
    # tool and its toolchain cannot disagree. `tests/test_flake_toolchain.py` asserts that ref is
    # a `v*` tag — switching it to a channel "for consistency" fails that test on purpose.
    - kind: script
      os: [macos, linux]
      command: nix profile add github:beadhive/beadhive/latest#default && uv tool install --force 'beadhive[otel]'
    # PyPI installers (uv > pipx > pip) pour prebuilt wheels — seconds, no toolchain —
    # but install `bh` ONLY. Run `bh setup check` afterwards to see what is missing.
    # Homebrew is last because it compiles the native deps (pydantic-core, cryptography,
    # rpds-py) from source unless a bottle is already published — minutes, and a full
    # rust+llvm build.
    - kind: package
      manager: uv
      os: [macos, linux]
      command: uv tool install --force 'beadhive[otel]'
    - kind: package
      manager: pipx
      command: pipx install --force 'beadhive[otel]'
    - kind: package
      manager: pip
      command: pip install --upgrade 'beadhive[otel]'
    - kind: package
      manager: homebrew
      os: [macos, linux]
      command: brew install beadhive/tap/beadhive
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

## Supported platforms

Linux (x86_64, arm64) and macOS on Apple Silicon. **Intel (x86_64) macOS is not supported**:
`cryptography` 49+ publishes no Intel-macOS wheels, so the PyPI install would build from source
and fail, and nixpkgs dropped `darwin-x86_64`, so there is no managed path either. On an Intel
Mac `bh setup check` exits 1 and reports `platform.supported: false` (with `--json`); the setup
Guide stops rather than choosing a route.

## 1. Install `bh` (pick ONE)

`bh` doesn't work alone — it drives four other tools: `bd` (beads), `dolt`, `gh`
and `git-workspace`. **That is the whole difference between these two routes.**
The managed path installs and version-pins all five together. The PyPI route
installs `bh` and leaves the other four to whatever your machine happens to have.

### Supported Dolt version

Beadhive supports Dolt 2.7.7, the version its toolchain pins, and recommends it. It was
qualified on x86_64 Linux only: on arm64 Linux and on macOS on Apple silicon the toolchain
installs 2.7.7, but nothing was run there. Dolt 2.3.5, the previous pin, is best effort: bh
still accepts it, but it is no longer the version Beadhive is qualified on. Other versions are
not supported. Do not use Dolt 2.4.0 through 2.4.2.

Keep an HQ server on Dolt 2.3.5 for now: hq-service does not accept 2.7.7 yet. What was tested
on 2.7.7, and what best effort means, is in
[docs/DOLT.md](docs/DOLT.md#supported-dolt-version).

### Managed path (recommended)

Two commands, after a one-time nix install.

**a. Install nix**, if you don't have it. This needs `sudo` — it installs a
system daemon, and on macOS creates an encrypted APFS volume for `/nix`:

```sh
curl --proto '=https' --tlsv1.2 -sSf -L https://install.determinate.systems/nix | sh -s -- install
```

It leaves uninstall receipts, so `/nix/nix-installer uninstall` backs the whole
thing out cleanly if you're only evaluating.

**b. Install the toolchain and `bh`:**

```sh
# Until the first published release includes Fleet membership APIs, pin the
# approved source commit and managed-check closure from its handoff:
nix profile add github:beadhive/beadhive/<fleet-commit>#default
uv tool install --force 'beadhive[otel] @ git+https://github.com/beadhive/beadhive.git@<fleet-commit>'
bh --version
```

Do not substitute the floating `latest` channel or infer API availability from
version `0.20.2`. Use the exact source revision and matching validation closure
recorded in the approved Fleet handoff. After a release passes the channel
build/version checks, use that published release's documented install pins.

On NixOS, install the `bh` package from the same exact revision when you want
the CLI, host daemon, and Frame Bridge from Nix rather than a UV-managed CLI:

```sh
nix profile add github:beadhive/beadhive/<fleet-commit>#default
nix profile add github:beadhive/beadhive/<fleet-commit>#bh
bh --version
```

`packages.bh` uses the committed `uv.lock`, includes the `otel` extra, and
provides `bh`, `bh-host-daemon`, and `beadhive-frame-bridge`. It runs on NixOS
without `programs.nix-ld`. Keep the UV command above for non-Nix installations
and existing UV-managed setups. The `latest` channel and PyPI wheel install the
published release; Fleet membership APIs require the exact approved source
revision and matching managed-check closure until their first channel-qualified
release is published. The later runtime catalog bead `bh-h441d.1`
consumes this one package; it owns the broader catalog and deployment work.

`--force` is load-bearing if you **already have `bh`**. Without it `uv tool
install` prints "already installed", exits 0, and leaves the old `bh` in place —
a fresh nix toolchain wrapped around a stale binary, with nothing in the output
saying so. Measured on macOS with 0.7.1 installed: the unforced command reported
"Installed 2 executables: bh, bh-mcp" and `bh --version` still said 0.7.1. That
is why the third line is a step and not a suggestion — this path is done when
`bh --version` says the released version, not when the install exits 0.

`latest` is a **release channel branch**, not a version: CI moves it onto each
release's commit once that release has published, so this line stays current
without anyone editing it here. Do not shorten it to
`github:beadhive/beadhive#default` — that resolves the repository's *default
branch*, which is not the latest release and would install a toolchain the
released `bh` does not ship. (`bh setup toolchain`, which runs on a machine that
already **has** `bh`, deliberately uses the immutable `v{version}` tag matching
the running `bh` instead; the channel exists for this bootstrap case, where there
is no installed version to derive from. See
[the ADR](docs/design/release-channel-branches-adr.md).)

Measured cold on an Apple Silicon Mac: **~130 seconds** and ~2–3 GB of disk for
step b, almost all of it download rather than compilation.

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
  all — that is what the PyPI route is for, and it is a legitimate reason to
  use it.

**Optional add-ons for plugins** (Orca and friends) are **plain nixpkgs installs**, not flake
outputs — `flake.nix` exposes `bh` and the toolchain outputs `beads`, `default`, `image` and `metadata`, and there is
deliberately no per-plugin output. Add what a plugin needs to the same profile:

```sh
nix profile install nixpkgs#<package>
```

Those are **not** pinned by `flake.lock` — only the four toolchain deps are. That is the
tradeoff for not inventing a flake output per plugin.

### PyPI route (not recommended)

Use this if you can't install nix, or won't. It works, and it is genuinely one
command — but it installs **`bh` only**:

```sh
uv tool install --force 'beadhive[otel]'   # puts `bh` on PATH (~/.local/bin)
pipx install --force 'beadhive[otel]'      # or: pip install --upgrade 'beadhive[otel]'
brew install beadhive/tap/beadhive         # slower — see note
bh --version                               # must print the released version
```

Same reason for `--force` as the managed path above: unforced, every one of
these no-ops on a machine that already has `bh` and exits 0 anyway. Trust
`bh --version`, not the exit code.

**What it does not cover:** `bd`, `dolt`, `gh` and `git-workspace` are not
installed, not version-matched, and not pinned. Run this straight afterwards to
see exactly where you stand on your machine:

```sh
bh setup check
```

Also compare `dolt version` with the [supported Dolt version](#supported-dolt-version).

On this route you also need to install `bd` yourself: a **released** `bd` 1.3.x
(1.3.4 or newer), never a build from HEAD. bh refuses to claim beads on an older
release. The [beads releases page](https://github.com/gastownhall/beads/releases)
lists them. `brew install beads` installs whatever Homebrew's current stable
release is; the command pins nothing, so check `bd version` after you install or
upgrade. Homebrew's `beads` formula also depends on its `dolt` formula, which pins
nothing either, so compare `dolt version` too. **The managed path above needs none
of this**: its `bd` and Dolt are pinned together. If you are moving from an older
`bd` or from a HEAD build, read
[the upgrade note](docs/UPGRADING.md#bh-no-longer-advises-installing-bd-from-head-bh-zl3br)
first.

Homebrew is last because it builds `bh`'s native deps (pydantic-core,
cryptography, rpds-py) from source unless a bottle is published for your
platform — a full rust + llvm build, minutes. Prefer `uv` unless you specifically
want the `brew` workflow.

The `[otel]` extra enables OpenTelemetry signals out of the box; drop it if you
don't want them. The MCP server ships in the core install.

Since 0.8.0 a new hive's Dolt database is created on **`bd`'s own shared
`dolt sql-server`** — started by `bd` itself on `127.0.0.1:3308`, nothing for you
to run, on either route.

### The binary channel, and keeping only one `bh`

Since ADR A12 the PyPI wheel is the primary binary channel. `uv tool install --force beadhive`
puts the Rust `bh` in the uv tool env on the three platform-wheel targets (x86_64 and aarch64 Linux,
aarch64 macOS), and a pure wheel puts the Python `bh` there everywhere else. Standalone archives
(GitHub Release assets: the shell installer, `cargo binstall`) and the Homebrew bottle install the
same shim elsewhere. Those install the Python payload with uv on the first run of each version, and
need no preinstalled uv (see the next section).

Keep **one** `bh` on PATH, preferably the wheel's. If you have several, PATH order decides which
runs, and `bh setup check` and `bh doctor` both report it: they name every copy, say which one
wins, warn when the winner is not the wheel's or the copies report different versions (a stale
install), and print the removal command for the copy to drop:

| Copy to remove | Command |
|---|---|
| the wheel's, in a uv tool env | `uv tool uninstall beadhive` |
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
installed by the wheel (`uv tool install --force`) never uses uv at run time at all, and a plain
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
`uv tool` and `pipx` install to `~/.local/bin`; add it to your shell profile:

```sh
export PATH="$HOME/.local/bin:$PATH"
```

**Reading the version.** Every route on this page installs a *release*, so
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

`bh setup check` is the one that tells the two routes apart. On the managed path
it reports **4 of 4** — that is the whole point of it. On the PyPI route it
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
   someone who ran `brew install` or `pip install`. Don't delete either copy to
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
