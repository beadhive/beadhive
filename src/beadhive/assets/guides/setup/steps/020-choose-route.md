---
# yaml-language-server: $schema=https://agentguides.io/schemas/0.1/step.schema.json
step:
  id: choose-route
  title: Choose the install route — the one real fork in this Guide
  requires: [preflight]
  performer: either
  action:
    type: prompt
    prompt: |
      Resolve the install route to exactly one of `native`, `managed` or `pypi`, and
      record it — steps 030 and 040 both read it and neither re-derives it.

      Resolve it in this order, stopping at the first rule that fires:

      0. preflight `platform.supported == false` (Intel macOS, or an
         x86_64 shell under Rosetta: `platform.rosetta` true) — STOP.
         Intel macOS is an unsupported platform: there is NO route, not
         even PyPI. Read `platform.unsupported_reason` verbatim, say that
         Beadhive supports Linux (x86_64, arm64) and macOS on Apple Silicon
         only, record no route, and end the walk. Do NOT present the
         choice, do NOT offer nix, do NOT fall back to PyPI.
      1. preflight `managed_route.supported == false` for any other reason
         (neither macOS nor Linux) — the route is FORCED to `pypi`. Do NOT
         present the choice. Tell the user which route they are on AND read
         them `managed_route.blocked_reason` verbatim, because a forced
         choice with an unstated reason reads as a bug.
      2. preflight `managed_route.nix_present == false` and the user wants
         the managed route — offer the nix installer command below, explain
         what it does to the machine, and WAIT. Do not run it. If they run
         it, re-probe and continue on `managed`. If they decline, fall
         through to `native` and say plainly that declining costs rung 3 (the
         pinned toolchain), not rung 1 (a working loop).
      3. Otherwise present the `route` choice and take the user's answer.
         `native` (the supported default, the release Rust bh) is listed
         first and is the answer when the user has no preference; it needs
         neither nix nor root. `pypi` is NOT offered here: `uv tool
         install`, pipx and pip are no longer the path forward.

      If `bh` is already on this machine from `uv tool`, pipx or pip, say
      that moving off immediately is STRONGLY recommended, resolve one of
      the routes above, and remove the old copy at step 030.

      The nix installer command to OFFER, never to run:

        curl --proto '=https' --tlsv1.2 -sSf -L \
          https://install.determinate.systems/nix | sh -s -- install

      What to say about it: it needs `sudo`, installs a system daemon, and
      on macOS creates an encrypted APFS volume for /nix. It leaves
      uninstall receipts, so `/nix/nix-installer uninstall` backs the whole
      thing out if they are only evaluating.
  verify:
    type: agent_judgment
  interactions:
    - id: route
      when: before
      kind: choice
      prompt: |
        Two ways to install. They differ in what happens to the four other
        tools `bh` drives (`bd`, `dolt`, `gh`, `git-workspace`) and in what is
        supported. Which do you want?
      choices:
        - "Native (the supported default) — the release Rust bh, from Homebrew, the attested installer script or cargo binstall. No nix, no root. Installs bh only: bd, dolt, gh and git-workspace stay whatever this machine already has, so `bh setup check` may report gaps, and that is expected rather than broken."
        - "Managed (second supported path, the Nix flake) — bd, dolt, gh and git-workspace installed and pinned together with bh, so `bh setup check` reports all four present. Costs: nix, which needs root, and about 130 seconds and 2-3 GB the first time."
    - id: nix-install-handoff
      when: before
      kind: confirm
      prompt: |
        The managed route needs nix and this Guide will not install it for
        you — that needs root, and on macOS creates an encrypted APFS volume
        for /nix. Run the installer command above yourself in another
        terminal, then confirm here. Answering no is fine: this Guide falls
        through to the native route, which needs no nix.
      required: false
  on_failure:
    strategy: ask
  effect: none
  estimated_duration_minutes: 3
  tags: [decide, fork]
---

This is the only real fork in the Guide. Everything after it is the same sequence, so this is
the one decision worth spending the user's attention on — and the one that is awkward to
reverse once tools are on disk.

## The support statement this fork sits inside

Two install paths are supported, in this order (README, ONBOARDING Phase 2 and UPGRADING say the
same; the evidence is [`docs/spikes/bh-62jgil-install-matrix.md`](https://github.com/beadhive/beadhive/blob/main/docs/spikes/bh-62jgil-install-matrix.md)):

1. **Default: the release Rust `bh`** by the installer script, Homebrew or cargo binstall. The
   install matrix proved all three on x86_64 Linux, aarch64 Linux and aarch64 macOS (run
   50202738215 on v0.51.0); no other target is claimed. Its `workflow_dispatch` and
   `workflow_run` triggers have not yet been exercised by a real run.
2. **Second: the Nix flake** (`nix profile add github:beadhive/beadhive/stable#stable` or
   `.../latest#latest`; `bh --version --json` prints the channel; `stable` ships bd 1.3.4 and
   `latest` bd 1.4.2 (1.4.0 from v0.53.0 until `bh-jwmdl7`); see the
   [release channels ADR](https://github.com/beadhive/beadhive/blob/main/docs/design/release-channels-adr.md)).
   This is the Guide's **managed** route.

`uv tool install beadhive`, pipx and pip (the Guide's **pypi** route) are **no longer the path
forward**. Do not offer that route to a new user; it is recorded only when rule 1 below forces
it. A user who already has such a copy is STRONGLY recommended to move off immediately.

A long-running host (daemon, frame) takes route 1 once and then upgrades through the release
pointer (`bh host runtime stage <version>`, `switch`, `confirm`; see
`docs/HOST-RUNTIME.md`, "Bootstrap a host"), not by running an installer again.

The fork below offers the two supported routes. The default is read like the PyPI route at step
040: it installs `bh` alone, so the four tools are not installed by it and gaps are the expected
reading. Offer it first when the user has no preference.

## Present it by consequence, not by mechanism

"nix profile install" and "brew install" are mechanisms. A user choosing between them is
being asked to have an opinion about package managers. The consequence is the thing they can
actually judge:

- **Native** — the release Rust `bh` alone, with no nix and no root. The four tools it drives
  stay whatever this machine already has; `bh setup check` will report gaps, and on this route
  that is the expected reading, not a fault.
- **Managed** — `bh` *and* the four tools it drives, installed and version-pinned together by
  `flake.lock`. `bh setup check` reports all four present. Costs root (once, for nix) and about
  130 seconds and 2–3 GB cold, measured on Apple Silicon, almost all of it download.

That difference is the whole of the choice. Say it that way.

## `bd` and `dolt`: three choices, and Nix is not required

On the native route the user still chooses where `bd` and `dolt` come from:

1. **Homebrew**: `brew install beads`, which pulls in `dolt`. Homebrew pins nothing
   (`brew pin beads dolt` only holds what is installed), and its current Dolt may not be a
   supported version (2.9.0 on 2026-12-23 was not).
2. **Their own `bd` and `dolt` on `PATH`**.
3. **The Nix flake**, which is the managed route.

`bd` must be 1.3.4 or newer and match the store: 1.4.x cannot read an unmigrated store, a 1.3.x
`bd` cannot open a migrated one, and migration is one way. Dolt 2.7.7 is supported and 2.3.5 is
best effort. Details are in
[INSTALL.md](https://github.com/beadhive/beadhive/blob/main/INSTALL.md#bd-and-dolt-three-choices).

## The order is read from `INSTALL.md`, not re-argued here

Release Rust `bh` first, the Nix flake second; `INSTALL.md` lists no PyPI method.
`INSTALL.md`'s `methods:` block is ordered by preference and its comment block carries the
entire reasoning. Do not re-rank the routes here, and do not restate the argument:
a second copy is correct on the day it is written and wrong the day `INSTALL.md` changes. See
the decision record, Decision 2.

## When the choice is not the user's to make

If preflight reported `platform.supported == false`, **stop.** That is Intel macOS, which is an
unsupported platform (operator decision 2026-12-01): `cryptography` 49+ publishes no Intel-macOS
wheels, so the PyPI install builds from source and fails, and nixpkgs dropped `darwin-x86_64`, so
there is no managed path either. There is no route to choose. Read `platform.unsupported_reason`
out, name the supported platforms (Linux x86_64/arm64, macOS Apple Silicon) and end the walk. This
mirrors `bh setup check`, which exits 1 with `platform.supported: false` on the same machine.
If `platform.rosetta` is true the Mac is Apple Silicon but the shell (or Python) is an x86_64
process under Rosetta: the reason says so, and the remedy is a native arm64 terminal and Python,
after which preflight is re-run.

Otherwise, if preflight reported `managed_route.supported == false`, **do not present the
fork.** The route is PyPI, and the user is told so together with the reason:

- Anything that is neither macOS nor Linux — the managed path targets those two.

A forced choice presented as a choice wastes the user's time; a forced choice with the reason
withheld reads as a bug. Say which route, and say why.

## This Guide does not install nix

Decision 3 of the decision record, and it is a decision rather than an omission. Installing nix
needs root: it installs a system daemon, and on macOS creates an encrypted APFS volume for
`/nix`. That is a human step, not something an install agent performs unattended on a machine
it was invited onto to install a CLI.

So: **offer the command, explain what it does, and wait.** If the user runs it, re-run
`scripts/preflight.sh` and continue on the managed route. If they decline — or cannot, on a
corporate-managed machine that forbids a root daemon — fall through to the native route and say
what that costs. It costs rung 3, the pinned toolchain, which `docs/ADOPTION.md` records as **orthogonal**:
takeable later, or never. It does not cost rung 1, which is where this Guide is going.

## What can go wrong

`on_failure` is `ask`, because every failure mode here is a question for the human rather than
something an agent can resolve: the user wants managed but cannot get root, or is unsure and
wants the trade-off restated. Abandoning at this point has installed nothing and written
nothing, which is the `aborted-clean` end state — a clean exit, not a broken machine.
