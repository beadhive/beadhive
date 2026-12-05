# Spike `bh-jq2kyn` — can cargo-dist release the shim, attested, in lockstep with the wheel?

**Bead:** `bh-jq2kyn` · **Seat:** `dev/rust-release` · **Type:** research-only (prototype files only
under `docs/spikes/scripts/bh-jq2kyn/`; no product code)
**Feeds decision on:** `bh-4ac0he` (GO/NO-GO on the Rust front end, M0 criteria G3, G6, and the
packaging half of G4); the ADR `docs/design/rust-front-end-python-payload-adr.md`, Decisions 2, 6
and 7.

## Question

Can the Rust shim ship as prebuilt binaries for linux x86_64 and aarch64 and macOS arm64 and
x86_64, with a shell installer, a Homebrew formula with bottles, a cargo-binstall path and a
crates.io package, all attested with `actions/attest` next to the wheel's existing flow (G3)? And
how do the shim and the wheel stay in lockstep, what must M1 change in `release.yml` and
`bh release`, and can the same toolchain emit a Windows artifact later (G6)?

Not asked: which bootstrapper the shim uses (`bh-1avl8r`), what the workspace costs the gate
(`bh-k0z8wb`), or whether to move the PyPI name (an M3 decision; only how a `bindings = "bin"`
wheel would slot in is probed here). cargo-dist, cargo-binstall and maturin `bindings = "bin"`
were planner suggestions, unverified until this spike (ADR tooling provenance table).

## Method

1. **Prototype tree.** The bootstrapper spike's shim crate (`docs/spikes/scripts/bh-1avl8r/shim/`)
   became `crates/bhshim`, with a root workspace `Cargo.toml` and a `dist-workspace.toml`
   (cargo-dist 0.34.0, installers `shell` and `homebrew`, four targets, `github-attestations`).
   `docs/spikes/scripts/bh-jq2kyn/materialize_dryrun.py` rebuilds it at real paths.
2. **A throwaway remote branch**, `spike/bh-jq2kyn-release-dry-run`, cut from the M0 container tip.
   It carries the crate, the root `Cargo.toml` and one workflow,
   `.github/workflows/spike-shim-dry-run.yml`. It is not this bead's branch: this branch must not
   carry a root `Cargo.toml` or `.github/`, which would later merge into main. The workflow
   triggers only on a push to that branch or `workflow_dispatch`, pins every third-party action to
   a commit SHA as `release.yml` does, and installs cargo-dist from its release asset with a
   pinned SHA-256. It runs only `dist build` (never `dist host`, which creates a release), then
   `actions/attest`, `actions/upload-artifact`, `cargo publish --dry-run`, and `brew install` from
   a local tap. Nothing is published: no release, tag, crates.io upload, PyPI upload or tap commit.
3. **Local checks on this Linux host**, in sandboxed `HOME`, cache and tap directories: the shell
   installer against a local HTTP server, a Homebrew bottle built, poured and run
   (Homebrew 7.0.18 on Linux), `cargo binstall` resolution (cargo-binstall 1.29.0), `cargo publish
   --dry-run`, a maturin 1.16.0 `bindings = "bin"` wheel, and `dist plan` with a Windows target.
4. **Attestation verification** with `gh attestation verify` on every artifact downloaded from the
   passing run, on this host, outside CI.

## Evidence

### E1. The branch run, and what it took to get green

| Run | Result | What it showed |
|---|---|---|
| [46581736660](https://github.com/beadhive/beadhive/actions/runs/46581736660) | linux builds green, both macOS builds red | the prototype shim did not compile on macOS: `libc::SI_KERNEL` is Linux-only |
| [46582020964](https://github.com/beadhive/beadhive/actions/runs/46582020964) | macOS still red | the first fix used `libc::SI_USER`, which the `libc` crate also omits on Darwin |
| [46582273198](https://github.com/beadhive/beadhive/actions/runs/46582273198) | all builds green; Intel-mac install job red | the payload could not install on Intel macOS (E6) |
| [46582800275](https://github.com/beadhive/beadhive/actions/runs/46582800275) | **green** (after one `--failed` rerun) | the Intel-mac build had hit a transient crates.io network error on the first attempt |

The prototype's signal handler (`crates/bhshim/src/main.rs`) is the only source change: Linux keeps
`SI_KERNEL`, other Unix targets treat any `si_code` other than the literal `0x10001` (`SI_USER` on
Darwin) as terminal-generated. **The bootstrapper spike never compiled on macOS**, so its G2
evidence (signals, TTY) is Linux-only and the macOS handler is untested at runtime. That belongs
on the macOS on-device list in E5.

### E2. Per-target result (run 46582800275)

All four targets ran on native GitHub-hosted runners, so no cross toolchain was involved. `verify`
is `gh attestation verify --repo beadhive/beadhive --signer-workflow
beadhive/beadhive/.github/workflows/spike-shim-dry-run.yml`, run in CI by the `verify` job and
again on this host from downloaded artifacts: 12 of 12 subjects passed in both places.

| Target | Runner | Archive | Build | Attest | Verify | Installer | Bottle (tag) | Payload via shim |
|---|---|---|---|---|---|---|---|---|
| x86_64-unknown-linux-gnu | ubuntu-22.04 | 200 KiB tar.xz, 366 KiB binary | pass | pass | pass | pass | `x86_64_linux`, poured | pass |
| aarch64-unknown-linux-gnu | ubuntu-22.04-arm | 177 KiB | pass | pass | pass | pass | `arm64_linux`, poured | pass |
| aarch64-apple-darwin | macos-15 | 168 KiB | pass | pass | pass | pass | `arm64_sequoia`, poured | pass |
| x86_64-apple-darwin | macos-15-intel | 186 KiB | pass | pass | pass | pass | `sequoia`, poured | **fail** (E6) |

Also attested and verified: `bhshim-installer.sh`, `bhshim.rb`, `source.tar.gz` and `sha256.sum`
(global job), and the four bottles. Provenance for one archive, from `gh attestation verify
--format json`: issuer `https://token.actions.githubusercontent.com`, signer workflow
`.../spike-shim-dry-run.yml@refs/heads/spike/bh-jq2kyn-release-dry-run`, predicate
`https://slsa.dev/provenance/v1`, runner `github-hosted`, one transparency-log entry. The
operator accepted that these write permanent public Sigstore entries; this spike created them in
all four runs (the Linux targets attested in the two red runs too).

Wall time on the green run: build 25 to 58 s per target, global 19 s, install-and-bottle 64 to
172 s, `verify` 59 s. A cold dependency cache; the shim has three small dependencies.

### E3. cargo-dist 0.34.0 is usable for this, but not through its generated workflow

- **Verified, not assumed.** It builds, archives, checksums and attests (E2), generates the shell
  installer and a Homebrew formula, and is maintained: release v0.34.0 on 2026-11-02, repository
  pushed 2026-12-01, Apache-2.0 (`gh api` on `axodotdev/cargo-dist`).
- **Its generated `release.yml` collides with ours.** `dist generate` writes
  `.github/workflows/release.yml`, the name of our PyPI Trusted Publisher workflow, and `dist plan`
  reports our file as out of date. The prototype sets `allow-dirty = ["ci"]` and never runs the
  generated workflow. Its structure (plan, build-local-artifacts matrix, build-global-artifacts,
  host, announce) is mirrored by the hand-written spike workflow.
- **Its generated workflow is not pin-safe by default.** It uses floating tags (`@v6`). The
  `github-action-commits` key does rewrite them to SHAs (tested with a dummy value), but the
  generated `host` job creates the GitHub Release and the `publish-jobs` push to the tap, so the
  generated file cannot be used unreviewed.
- **Its default attestation covers only per-target archives** (`github-attestations`). The
  installer, formula and source tarball come from the global job, which the generated workflow does
  not attest. The spike workflow attests them explicitly (E2).
- **The installer embeds archive checksums only when the global job sees the local manifests.**
  Built alone, the installer printed `no checksums to verify`. In the workflow the global job
  downloads each target's `dist-manifest.json`, and `bhshim-installer.sh` then holds a SHA-256 for
  each of the four archives; the formula likewise carries a `sha256` per URL.
- **Tool installation is pinned.** The release asset's SHA-256 is checked per host before use;
  the `curl | sh` installer the generated workflow uses is avoided.
- **Linux binaries need glibc 2.34.** The x86_64 binary built on ubuntu-22.04 references
  `GLIBC_2.34` (`objdump -T`). RHEL 8 (glibc 2.28) hosts cannot run it. A `-musl` target is the
  usual answer and was not built.

### E4. The installer and Homebrew paths, on this host and on the runners

- **Shell installer**, run against a local HTTP server with `BHSHIM_DOWNLOAD_URL` and a sandboxed
  `HOME`: downloads the right archive, installs `bhshim` to `~/.cargo/bin`, writes a receipt, runs.
  With the shim's payload bootstrap it created the environment and printed `0.42.5`. The same
  steps passed on all four runners (E2). The installer prefers `~/.cargo/bin`; our install story
  (`~/.beadhive/`, ADR `beadhive-home-layout-contract.md`) needs `install-path` set deliberately.
- **cargo-dist's Homebrew output is a binary formula, not a bottle.** `bhshim.rb` points each
  OS/CPU pair at the per-target GitHub release archive; Homebrew downloads and unpacks it. Nothing
  is bottled and `brew` treats it as a source install of a prebuilt file.
- **A real bottle can be repacked from the same archive.** In a local tap, a formula whose `url`
  is the cargo-dist archive and whose `install` is `bin.install "bhshim"` went through
  `brew install --build-bottle`, `brew bottle --json`, then a bottle block with a `root_url`, then
  a reinstall that printed `Pouring bhshim-0.42.5...bottle.tar.gz` and recorded
  `poured_from_bottle: true`. Worked identically on this host (Debian 13, Homebrew 7.0.18) and on
  the four runners; each bottle was attested and verified (E2). Each bottle is about 210 to 225 KiB.
- **Bottle tags are per OS version.** The runners produced `arm64_sequoia` and `sequoia`.
  A binary-only formula still needs one bottle per macOS release the tap supports (sonoma,
  sequoia, tahoe, ...), or users on other releases fall back to the formula's own `url`. This is
  the cost of true bottles versus the dist formula.
- **Homebrew 7 gates untrusted taps.** `brew bottle`/`install` refused a formula from a new tap
  until `brew trust <tap>` ran. The existing `beadhive/homebrew-tap` is unaffected; local test taps
  need the step (the workflow runs it with `|| true`). `brew audit` against the formula hung in a
  sandbox that cannot clone `homebrew-core`; audit was not run.
- **Side effects on this host, cleaned up:** `brew` vendored its Ruby gems into the shared
  Homebrew tree (not removable cleanly) and twice started a `homebrew-core` clone (killed, partial
  directory deleted). The test tap and formula were uninstalled and untapped.

### E5. Attestation and manifest fit with `release.yml`

- **Same mechanism, different predicate.** `release.yml`'s `attest` job signs a version to
  measured-digest manifest over the wheel with `actions/attest` and the custom predicate
  `https://beadhive.ai/attestation/release-manifest/v1`. The shim's archives were attested with
  the default SLSA build provenance. Both use keyless OIDC (`id-token: write`,
  `attestations: write`) and the same pinned `actions/attest` SHA, so they coexist with no new
  trust root.
- **`release.yml` has no GitHub Release step today.** PyPI, the MCP registry, the tap dispatch and
  the `latest` channel are its outputs. A GitHub Release is the installer's and formula's download
  source (`releases/download/v<ver>/...`), so M1 adds one.
- **`homebrew-tap` today dispatches `pypi-release` to `beadhive/homebrew-tap`**, which bumps a
  from-source formula (drifted to 0.8.3, ADR context) and bottles it with test-bot. That path does
  not carry the shim.
- **The release job graph is gated, not parallel.** The prototype shows the shim jobs can run in
  the same workflow in 1 to 3 minutes, so putting them before `publish` adds little to the tag's
  critical path.

### E6. The macOS x86_64 payload does not install

On `macos-15-intel` the shim installed and ran, then bootstrapped the payload with
`uv pip install beadhive==0.42.5`, which resolved `cryptography==50.0.2` and tried to build it
from source (`maturin`; rustup had no default toolchain) and failed, exit 74. PyPI lists
`cryptography` 50.0.2 wheels for macOS arm64 only (`curl pypi.org/pypi/cryptography/50.0.2/json`).
`beadhive` requires `cryptography>=45`. This is a payload and dependency finding, independent of
the shim, and it also affects `uv tool install beadhive` on an Intel Mac today.

### E7. crates.io packaging

`cargo package --list` is clean (6 files, 22.6 KiB). `cargo publish --dry-run` **fails at the
verify build**: `build.rs` reads `docs/schemas/wire/index.json` from the repository root, which is
outside the packaged crate. With the build script's existing `BHSHIM_WIRE_INDEX` override it
passes (`aborting upload due to dry run`). A published crate would therefore not build for a
`cargo install` user. Also: a crate's `[profile.release]` is ignored inside a workspace (Cargo
warns), so the size profile moved to the workspace root. `crates.io/api/v1/crates/beadhive` and
`.../bhshim` return 404 (names free today); `bh` is taken.

### E8. cargo-binstall

A `[package.metadata.binstall]` table with a `pkg-url` template
(`{ repo }/releases/download/v{ version }/{ name }-{ target }{ archive-suffix }`),
`pkg-fmt = "txz"` and `bin-dir = "{ name }-{ target }/{ bin }{ binary-ext }"` is read correctly
(debug log shows the parsed `PkgMeta`), and binstall tried the expanded names for the host target.
The default template (`...-v{ version }.tar.gz`) does not match cargo-dist's archive names, so the
override is required. **An end-to-end fetch was not achieved**: no release exists to download
from, binstall refused a plain `http` mirror (`BadScheme`), and a self-signed `https` mirror timed
out in the TLS handshake in this sandbox. Resolution is shown; the fetch is an open item to repeat
against the first real release. cargo-binstall is GPL-3.0 and only run as a CLI.

### E9. maturin `bindings = "bin"`

A `pyproject.toml` with `[tool.maturin] bindings = "bin"` next to the shim built a wheel in 11 s:
`py3-none-manylinux_2_39_x86_64` (the host's glibc; older baselines need `--compatibility` or a
container), containing `<dist>.data/scripts/bhshim` (an ELF) and a CycloneDX SBOM. Installed with
`uv pip install`, `venv/bin/bhshim` is the binary and `bhshim --version` returned `0.42.5`.
**Slot-in constraint:** the shim's payload is the PyPI `beadhive` distribution. If `beadhive`
becomes the binary wheel (Decision 7, M3), the payload must move to another distribution name, or
the shim's `uv pip install beadhive==X` installs itself.

### E10. Windows (G6)

`dist plan` with `x86_64-pc-windows-msvc` added to `targets` plans `bhshim-x86_64-pc-windows-msvc.zip`
(binary `bhshim.exe`) and a `.sha256`; the `powershell` installer exists in dist's installer list
(`cargo-dist-installer.ps1` ships with its own release). The host's rustup already lists the
msvc target. A Windows artifact needs `windows-latest` (dist's generated matrix picks it). Nothing
was built. The shim's Unix-only code is already behind `cfg(unix)` (`bh-1avl8r`).

### E11. The `bh release` assumptions

- `bh release preview` reads only the clone's `[project]` table
  (`src/beadhive/release.py:1620`, `_project_pin`); on a repo without a version there it degrades
  to "could not check" (the case in `bh-g4ac8`). A Cargo version is invisible to it.
- The bump-recovery path hard-codes the release file set:
  `_RELEASE_METADATA_PATHS = {"CHANGELOG.md", "pyproject.toml", "uv.lock"}` (`release.py:85`) and
  `_RECOVERY_PATHS` (`release.py:996`), and refuses a bump whose diff is not exactly that set
  (`release.py:120-125`). A bump that also edits `Cargo.toml` and `Cargo.lock` would not be
  recognised.
- Commitizen is configured `version_provider = "pep621"` (`pyproject.toml:317`) with no
  `version_files`, so it does not touch a crate.
- `scripts/sync-mcp-version.py --check` is the existing pattern for a derived version that must
  equal `pyproject.toml`; it is wired into `release.yml`'s build job.

## Verdict — **GO on G3, with three conditions; G6 not foreclosed**

**G3 (binaries for four targets build and are attested in CI on a branch, next to the wheel's
attestation): GO.** Run 46582800275 built all four on native runners, attested the archives, the
installer, the formula, the source tarball, the checksum list and four bottles, and
`gh attestation verify` passed 12 of 12 on this host and in CI. The mechanism matches
`release.yml`'s existing `actions/attest` use. cargo-dist is workable, used as `dist build` plus
our own workflow, not as its generated pipeline.

Conditions that must hold for M1, each shown above:

1. **Do not adopt the generated `release.yml`.** Use `dist build` in a hand-written, SHA-pinned
   workflow, as the spike does (E3).
2. **The shim must compile on macOS.** The prototype did not, and its macOS signal path is
   untested at runtime (E1).
3. **The Intel-mac payload needs a decision**, because the shim cannot fix a dependency with no
   wheel (E6).

**G4, packaging half:** the installer, the bottle and the formula all work with the payload
bootstrapped online. An offline install from the shim was measured by `bh-1avl8r`, not here.
**G6:** the toolchain can emit an msvc zip and a PowerShell installer later; nothing chosen
forecloses it (E10). **Not verified:** a macOS install check on a real device, an end-to-end
cargo-binstall fetch, a musl build, `brew audit`.

## Recommendation

### Lockstep versioning with the wheel

One version, one tag, one workflow run.

1. **Single number.** `pyproject.toml` `[project] version` stays the source of truth (commitizen
   `pep621`). The workspace `Cargo.toml` carries `[workspace.package] version` and the shim crate
   inherits it (`version.workspace = true`). Add `version_files` to `[tool.commitizen]` so `cz
   bump` rewrites the Cargo version in the same bump commit, and refresh `Cargo.lock` in a
   `post_bump_hook` (`cargo update --workspace --offline`). Tag `v<version>` stays the single
   trigger. Verify the commitizen file-pattern syntax at M1; it was not tried here.
2. **A check, not trust.** Add `scripts/sync-shim-version.py --check [--version TAG]`, modelled on
   `sync-mcp-version.py`, asserting `pyproject == Cargo workspace == tag` and, as ADR Decision 6
   requires, that the embedded wire release equals `latest` in `docs/schemas/wire/index.json`.
   Run it in `release.yml`'s build job next to the MCP check, and as a unit test.
3. **Wire release is a build input, not a version.** The shim embeds it (`build.rs` already
   does); the payload must report it (ADR "Gap M1 must close"). The release gate fails when the
   built shim's embedded wire release and the wheel's reported one differ.
4. **Never a shim-only or wheel-only release.** The tag publishes both families or neither (next
   section). A Python-only fix still rebuilds the shim, which keeps the exact-version check in
   Decision 6 satisfiable.
5. **Rename before first publish.** The binary and Homebrew formula are named `bhshim` in the
   prototype. The product name is `bh`; the crate name `beadhive` is free on crates.io, `bh` is
   taken. Decide binary, formula and crate names at M1, before the first tag.

### Changes M1 needs in `release.yml`

Keep the PyPI Trusted Publisher workflow filename. All additions go in this file, as jobs, with
every action pinned to a SHA (the file's `actions/checkout@v4` is the one exception today).

1. **`shim-build` matrix** after the existing metadata check: the four targets on native runners
   (`ubuntu-22.04`, `ubuntu-22.04-arm`, `macos-15`, `macos-15-intel`), each running
   `dist build --artifacts=local --target=<t>` and attesting `target/distrib/bhshim-<t>.tar.xz`.
   Copy from `docs/spikes/scripts/bh-jq2kyn/spike-shim-dry-run.yml.md`.
2. **`shim-global`** that downloads the local manifests, runs `dist build --artifacts=global`,
   and attests the installer, formula, source tarball and checksum list.
3. **A lockstep gate:** make `publish` need `[build, shim-build, shim-global]`. PyPI is the point of
   no return for the wheel, so a shim target that fails to build or attest must stop the tag
   before the wheel is uploaded. The `latest` channel and tap jobs already hang off `publish`.
4. **GitHub Release creation**, after `publish`, attaching the archives, installer, formula,
   checksums and bottles. `release.yml` has none today; use the `gh release create` CLI, or
   `dist host --steps=upload --steps=release`, only after reading what the latter does.
5. **Verify the attestations in the workflow**, like the spike's `verify` job
   (`gh attestation verify ... --signer-workflow`).
6. **Smoke the shim on every platform** before publishing (the spike's installer and bottle
   steps), reusing `release-extras-smoke.py`'s role for the wheel.
7. **The manifest predicate.** The HQ release catalog verifies
   `https://beadhive.ai/attestation/release-manifest/v1` over the wheel. Decide whether a frame
   release should also bind the shim archives' digests (a `v2` predicate with a per-target digest
   list) so a catalog entry names the wheel and shim together. Not attempted here; it touches
   `docs/design/frame-release-range-adr.md` and `hq_release_catalog_sigstore.py`.
8. **Homebrew.** Replace the from-source tap formula. Either publish dist's binary formula
   (no bottles, one URL per target, hashes embedded) or the repacked-bottle flow tested here. The
   binary formula is the cheaper default; the bottle costs one runner per macOS release. Either
   way the `homebrew-tap` dispatch must carry the shim, and dist's `publish-jobs = ["homebrew"]`
   needs a tap token the spike never used.
9. **Glibc baseline.** Pick it deliberately: ubuntu-22.04 gives GLIBC_2.34. Add `-musl` targets if
   older hosts matter.

### Changes M1 needs in `bh release` (and the `bh-g4ac8` input)

1. **Generalise the version source.** `_project_pin` reads `[project]` only. Replace it with a
   small list of version readers (pyproject, workspace Cargo) and have `preview` report each one
   and fail the "agree" check if they differ. This also closes `bh-g4ac8`, which asked for a way
   to supply a version, and the same reader serves a Cargo-only repo such as beadhive-app.
2. **Widen the recovery file sets.** `_RELEASE_METADATA_PATHS` and `_RECOVERY_PATHS` must include
   `Cargo.toml` and `Cargo.lock` (or derive from the commitizen config), and the recovery check
   must compare the Cargo version before and after as it does the pyproject and `uv.lock` ones
   (`release.py:120-131`). Otherwise the first bump after M1 cannot be recovered with
   `bh release recover`.
3. **`preview` artifact checks** beyond the PyPI lookup: the GitHub Release exists with all four
   archives, the installer and checksums, and the tap formula version equals the tag.
4. **The attested gate** (`bh release attest`) keys on tree and command hash, so it already
   covers Rust files once the gate command does; its cost is `bh-k0z8wb`'s subject.
5. **`release_measurement.py`** derives a wheel digest; decide whether the shim digests join the
   frame's measured identity (item 7 above).

### Other follow-ups

- **Fix the macOS signal handler for real, and test it.** The spike's `0x10001` literal is a stopgap
  (E1); M1 owns a tested macOS path with a signal-forwarding test in the macOS CI leg.
- **Intel macOS payload (E6):** either constrain `cryptography<50` for `sys_platform == "darwin"
  and platform_machine == "x86_64"` in `pyproject.toml`, or drop Intel macOS from the supported
  set and from the build matrix. This is an operator question: it changes what `uv tool install
  beadhive` supports on Intel Macs today.
- **crates.io:** vendor or generate `index.json` inside the crate before packaging (for example a
  build step that copies it into `crates/<shim>/` and a CI check that the copy equals the source),
  keep `cargo publish --dry-run` as a gate on every tag, and publish only when the operator calls
  for it. Skip cargo-binstall until the first real release; it costs one metadata block and a
  fetch check against that release, and `cargo install` plus the installer cover most users.
- **maturin binary wheel (M3):** viable (E9). Rename the payload distribution first.
- **Windows (`bh-0mq18t`):** add the msvc target and the `powershell` installer, build on
  `windows-latest`, and exercise the spawn-and-wait path there.

### Open items (not resolved here)

1. A macOS install check on a real device. CI proved the installer, the bottle pour and the
   binary format on `macos-15` and `macos-15-intel` runners, not on a user's machine.
2. An end-to-end cargo-binstall fetch against a real release.
3. `brew audit`, a musl build, and Gatekeeper behaviour for a downloaded, unnotarised macOS
   binary (the archives are not code-signed or notarised; cargo-dist's `macos-sign` option was
   not tried).
4. The throwaway branch `spike/bh-jq2kyn-release-dry-run` and its four workflow runs remain on
   `origin` for the dispatcher and operator to delete. The public Sigstore entries cannot be
   deleted.
