# Spike `bh-k0z8wb` — what a Cargo workspace with our Rust enforcement and sccache costs the gate

**Bead:** `bh-k0z8wb` · **Seat:** `dev/rust-workspace` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-axeruy` (M0 GO criteria G5 and G6), then the M1 workspace bead and the
ADR [Decision
10](../design/rust-front-end-python-payload-adr.md#decision-10--a-cargo-workspace-in-this-repo-configured-like-our-rust-repos)

## Question

Can a `crates/` Cargo workspace configured like beadhive-app (pinned toolchain, date-pinned nightly
rustfmt, workspace lints, cargo-deny, sccache through the justfile) run inside this repo's gate
with:

- a measured cost per Rust-touching change (**G5**),
- near-zero cost for a Python-only change,
- sccache shared across worktrees with a measured hit rate,
- no new validation slots, and
- nothing that forecloses Windows (**G6**)?

It is not asking whether Rust is the right language (Decision 1) or what the shim does (other M0
spikes). It also finds out how the gate's impact selection must learn `crates/`, because the
previous spike (`bh-1avl8r`) could not commit `.rs`, `.toml` or `.gitignore` files.

## Method

1. **Read the conventions** at the sources Decision 10 cites: beadhive-app `Justfile` (lines
   16–172),
   `rust-toolchain.toml`, `rustfmt.toml`, `rustfmt-nightly.toml`, `deny.toml`, `Cargo.toml`
   (lines 53–85) and its `docs/design/sccache-cross-worktree-cache.md`.
2. **Read the gate**: `justfile` (`check-native`, the `attest-*` recipes),
   `scripts/check_attest_catalog.py`
   (`KEY_RECIPES`), `scripts/check_native_impact_map.py`, `src/beadhive/adapters/impact_paths.py`,
   `src/beadhive/modules/work/domain/impact.py`, `src/beadhive/validation_reservations.py`,
   `src/beadhive/validation_admission.py`. The key catalog itself is HQ config
   (`work.attest.keys` for the `beadhive` hive), read from the HQ floor snapshot, not a file in this
   repo.
3. **Generate a throwaway workspace** with
   [`gen_workspace.py`](scripts/bh-k0z8wb/gen_workspace.py) into a scratch directory (not
   committed):
   - `ws-base`: three members (`bh-wire`, `bh-catalog`, `bh-shim`) over `serde`, `serde_json`,
     `semver`, `sha2`, `thiserror`, `toml`, `clap` (74 lines of `cargo tree`). Unit tests in two
     crates and an integration test that spawns the built binary.
   - `ws-heavy`: the same plus `tokio`, `tracing-subscriber` and `reqwest` with rustls (316 lines
     of `cargo tree`), standing in for where M2–M3 will land.
   - Both carry every Decision 10 file and are clean under `fmt --check`, `clippy -D warnings`,
     `cargo test` and `cargo deny check`.
4. **Measure** with [`measure.py`](scripts/bh-k0z8wb/measure.py), which drives the real `just`
   recipes, with `CARGO_BUILD_JOBS=4`, on the factory (32 CPUs, load average 1–7 from other
   tenants; repeated cold builds varied by under 1.5 s).
   - Cross-worktree cases use two copies under `/home/bees/.beadhive/worktrees/` (on `/data`, ext4;
     `/tmp` is a 32 GiB tmpfs and was not used) at different path depths and with every file
     re-stamped "now", as a git checkout would.
   - Tools were provisioned the way mise would provide them, in a scratch `MISE_DATA_DIR` /
     `RUSTUP_HOME` / `CARGO_HOME`, not system-wide (see Evidence 12).
5. **Prototype the impact key** in [`impact_proposal.py`](scripts/bh-k0z8wb/impact_proposal.py),
   which applies the native backend's own matching (`fnmatch.fnmatchcase`, newline-separated
   selectors, `*` crossing `/`) and its fail-closed rule to the live key selectors plus the
   proposal.
6. Raw rows: [`results/measurements.json`](scripts/bh-k0z8wb/results/measurements.json). The impact
   map, the gate config and the real justfile were **not** changed.

Reproduce: provision with mise, then
`gen_workspace.py SCRATCH/ws-base`, `gen_workspace.py SCRATCH/ws-heavy --heavy`, `cargo fetch` in
each, then `measure.py SCRATCH {probe,baseline,sharedtarget,sccache,basedirs,gate,disk} [--heavy]`.
`gen_workspace.py --lazy` writes the recommended justfile shape from Recommendation 3.

## Evidence

### Build and test (`just rust-test`, `-j4`)

| Case | base workspace | heavy workspace |
|---|---|---|
| No sccache, cold target (worktree A) | 15.8 s | 39.3 s |
| No sccache, warm target, no change | 0.4 s | 0.6 s |
| No sccache, warm target, leaf crate edited | 1.4 s | 1.6 s |
| No sccache, second worktree B, empty target | 15.6 s | 39.6 s |
| sccache, cold cache, cold target | 16.5 s (+4%) | 38.5 s (-2%) |
| sccache, warm cache, target wiped (a verify checkout) | 5.8 s, 46/46 hits | 10.9 s, 164/164 hits |
| sccache, warm target, no change | 0.35 s | 0.5 s |
| sccache, warm target, leaf edited | 1.9 s | 2.0 s |
| sccache, **other worktree B**, empty target | 11.6 s, 36/46 = **78.3%** | 15.1 s, 150/164 = **91.5%** |
| sccache, B, **same `CARGO_TARGET_DIR` path** as A | 5.8 s, 44/46 = 95.7% | 10.8 s, 162/164 = 98.8% |
| No sccache, one **shared fixed-path target dir**, B after A | 1.5 s | 1.6 s |

Non-cacheable calls: 19 of 67 requests (base) and 31 of 195 (heavy), almost all `crate-type`
(proc-macros, build-script binaries, bins and test binaries) plus two `-vV` probes. They always
recompile and always link.

### Cost per Rust-touching change (fmt + clippy + test + deny, seconds)

| State | base | heavy |
|---|---|---|
| No sccache, cold target | 0.2 + 11.8 + 9.8 + 0.8 = **22.6** | 0.2 + 24.0 + 27.5 + 1.3 = **53.0** |
| sccache, cold cache and target | 0.2 + 13.3 + 10.7 + 0.8 = 25.0 | 0.2 + 28.0 + 28.1 + 1.2 = 57.5 |
| sccache, warm cache, wiped target (verify checkout) | 0.3 + 5.3 + 2.6 + 0.8 = **8.9** | 0.2 + 10.2 + 6.2 + 1.2 = **17.7** |
| Warm target, no change (no sccache / sccache) | 1.7 / 1.9 | 2.8 / 2.6 |
| Warm target, leaf edit (no sccache / sccache) | 3.1 / 3.7 | 3.9 / 4.4 |

`cargo deny check` is 0.7–1.4 s once the advisory database is cached (the first run per
`CARGO_HOME` fetches it). `fmt --check` under the date-pinned nightly is 0.2 s. Clippy and test each
compile the dependency graph (check metadata versus codegen), which is why both are large cold.

### Python-only cost

- **E1.** **Selection.** Today any path no key owns invalidates **every** key
          (`ImpactReason.UNOWNED_PATH`,
  `domain/impact.py:425`). `impact_proposal.py` shows every `crates/**`, `Cargo.*`, toolchain, fmt
  and deny path is unowned today (all 10 keys run) and that no Python path (`src/`, `tests/`,
  `packages/`, `uv.lock`, `justfile`, docs) is captured by the proposed key.
- **E2.** **Eager justfile wiring costs ~34 ms per `just` call.** `just` evaluates every top-level
  assignment, and every `mod` module's, before running any recipe, even one that never uses
  them (tested: a backtick in a module that the recipe does not use still ran). The beadhive-app
  wiring (a `RUSTC_WRAPPER` assignment that runs
  ``command -v sccache || mise which sccache``) measured **40.3 ms vs
  6.1 ms** median over 30 `just noop` calls. The lazy shape (Recommendation 3) measured **6.9 ms**.
- **E3.** **Full gates are not impact-selected.** `release: all` and `push-main: all` (and
  `check-all-native`, generated from every `attest-*` recipe) run `rust` unconditionally: about
  9–18 s with a warm cache on a gate whose single keys already take 100–500 s.

### Cross-worktree sharing: what sccache does and does not share

- **E4.** Basedirs have **no measurable effect** here. With sccache 0.17.0, `SCCACHE_BASEDIRS`
          unset,
  set to the symlinked path `justfile_directory()` returns (`/home/bees/.beadhive/...`) and set to
  the resolved path rustc reports (`/data/bees/beadhive/...`) all gave identical counts (36 hits,
  10 misses base; 150 and 14 heavy). The server did take the setting (`Base directories` shown).
- **E5.** The misses are consistent with the **`OUT_DIR` path** (the target-dir path) entering the
          key. With
  debug logging, base misses were `serde_core`, `serde`, `thiserror` (crates with build scripts) and
  everything downstream:
  `serde_json`, `serde_spanned`, `toml_datetime`, `toml_edit`, `toml`, `bh_wire`, `bh_catalog`.
  Pointing both
  worktrees at the same `CARGO_TARGET_DIR` path (so `OUT_DIR` matches) lifts the rate to 95.7% /
  98.8% and the time to 5.8 s / 10.8 s. The only misses left are the two workspace crates, which
  basedirs also did not recover. This agrees with beadhive-app's own note
  (`sccache-cross-worktree-cache.md`, "residual misses ... `OUT_DIR`").
- **E6.** Other cache-key levers tried: `--remap-path-prefix=<root>=/bh` **breaks** sharing (0 hits
          base,
  18% heavy) because the flag text carries the root. `CARGO_PROFILE_DEV_DEBUG=0` does not change
  hits.
- **E7.** sccache's wall-time win is bounded by what it cannot cache and by the miss cascade: base B
  went 15.6 s to 11.6 s (-26%), heavy 39.6 s to 15.1 s (-62%). A **fixed shared target dir** for the
  gate
  gave 1.5 s / 1.6 s for a brand-new worktree (cargo evidently fingerprints workspace crates by
  relative path; only the crates are rebuilt), at the price of cargo's target-dir lock serialising
  concurrent builds.
- **E8.** An **empty** `CARGO_INCREMENTAL` is not unset. beadhive-app's `export CARGO_INCREMENTAL :=
          if
  RUSTC_WRAPPER == "" { "" } else { "0" }` therefore disables incremental builds on hosts without
  sccache (measured: `target/debug/incremental` 12.1 MB when unset, 0 when empty), contradicting
  its comment. `RUSTC_WRAPPER=""` is a true no-op, as claimed.

### Disk, tmpfs and memory

| | base | heavy |
|---|---|---|
| `target/` after clippy + test (dev profile) | 342 MB (deps 240, build scripts 72) | 815 MB (deps 652, build scripts 133) |
| plus `cargo build --release` | +103 MB | +332 MB (1.15 GB total) |
| `target/` with `CARGO_PROFILE_DEV_DEBUG=0` (test only) | 124 MB (-62%) | 370 MB (-51%) |
| `target/` with `debug = "line-tables-only"` | 257 MB (-21%) | 599 MB (-20%) |
| sccache store after the cases above | 28 MB cold, 39 MB after B | 105 MB cold, 123 MB after B |
| peak RSS of the largest process (`-j4`) | 347 MB | 487 MB |

- **E9.** Per worktree `target/` is roughly 0.3–0.8 GB today and will scale with M2–M5.
          beadhive-app's
  measured 3–4 GB per worktree, 52 GB over 17 worktrees (`bh-c5b0t`), is the realistic ceiling.
  On this host worktrees are on `/data` (ext4, 49 GB free). `/tmp` is a 32 GiB tmpfs (5.5 GB used);
  `worktrees.allow_tmpfs` is on, so a worktree rooted in memory would spend RAM on `target/`: at
  815 MB, 20 live worktrees is 16 GB, half the tmpfs; at 3 GB, 10 worktrees fills it.
- **E10.** Memory: four concurrent `rustc` at ~330–490 MB is 1.3–2 GB. Unknown keys get the broker
           fallback
    `Reservation(cpu_min=2, cpu_max=8, memory 1024 MiB)` (`validation_reservations.py:65`), which
    would
    over-grant CPUs and under-grant memory for this key.

### Where the impact map and keys live

- **E11.** The key catalog is **HQ config**, not repo code: `work.attest.keys` for the `beadhive`
           hive, each
    key with `name`, `cmd` and `selectors.paths` (newline-separated fnmatch patterns, `*` crosses
    `/`). Beside it, in the repo: `justfile` `attest-<key>` recipes, `KEY_RECIPES` in
    `scripts/check_attest_catalog.py` (which also compares against the live catalog), the gate
    `subsets` and `profiles` in HQ config, `DEFAULT_RESERVATIONS` and `DEFAULT_EXPECTED_SECONDS` in
    `validation_reservations.py`, and `scripts/check_native_impact_map.py` (fails when any tracked
    path has no owner). Today `Cargo.toml`, `*.rs`, `rust-toolchain.toml`, `.cargo/` and anything
    under `docs/spikes/scripts/` that is not `.py` / `.json` / `.yaml` / `.patch` is unowned; the
    `unit` key lists `docs/spikes/*.py` and `.json` only. That is the `bh-1avl8r` finding,
    reproduced.

### Tooling on this host

- **E12.** `rustup` and a 1.97.1 toolchain exist at `~/.cargo/bin` (not on the agent shell's PATH).
           The
    pinned nightly (`nightly-2026-08-01`), **sccache** and **cargo-deny** were missing. Provisioning
    used `rustup toolchain install nightly-2026-08-01 --profile minimal -c rustfmt` and
    `mise use -g sccache@0.17.0 aqua:EmbarkStudios/cargo-deny@latest` (0.22.2), all inside a scratch
    prefix. Bare `cargo-deny` is **not** in the mise registry; the `aqua:EmbarkStudios/cargo-deny`
    backend is. `mise which sccache` resolves through the **checkout's own** `.mise.toml`, which is
    what makes the justfile's second lookup work inside a verify checkout.

### Pants

- **E13.** `pants.toml` has `unowned_dependency_behavior = "error"` and
           `scripts/check_pants_ownership.py`
    fails on any tracked file with no owning target ("No allowlist"). Pants has no Cargo backend.
    `pants_ignore` alone would leave every `crates/` file "unowned" to that check.

### Windows (G6)

- **E14.** `cargo check --workspace --target x86_64-pc-windows-msvc` passes on the base workspace
           (13.4 s).
    The heavy workspace fails only in `ring`'s C build (`cc-rs: failed to find tool "lib.exe"`), a
    host-toolchain gap that a Windows runner or `cargo-xwin` closes; no convention causes it.

## Verdict — **GO** for G5, with conditions; G6 holds

**G5: GO.** The workspace with fmt, clippy, deny and tests fits the gate:

- A Rust-touching change costs **9–18 s** on a verify checkout with a warm cache, **2–4 s** on a
  warm target, and **23–57 s** only on a cold host with a cold cache (3-crate, then 316-line tree).
- A Python-only change costs **0 s** of Rust once the key exists and the wiring is lazy.
- sccache shared across worktrees has a **measured hit rate of 78% (base) to 91.5% (heavy)**, 100%
  for the same worktree after a wipe, inside the existing flock.

Conditions, each measured above:

1. **An impact key must own `crates/**` before the first Rust file lands**, or every Rust change
   (and every `check_native_impact_map.py` run) fails closed to the full gate (Evidence 1, 11).
2. **The sccache wiring must be lazy**, not root justfile backticks (+34 ms per `just` call on
   Python-only work, Evidence 2).
3. **Do not promise cross-worktree gain from `SCCACHE_BASEDIRS`**. It had no effect (Evidence 4–5);
   the gain is 26–62% of wall time, bounded by `OUT_DIR` and uncacheable proc-macros and binaries.
4. **Give the key its own reservation** (the broker fallback is wrong for it, Evidence 10).

**G6: holds.** Nothing chosen forecloses Windows; the items to keep honest are below.

## Recommendation

### 1. The impact key

Add one key, `rust`, to the `beadhive` hive's `work.attest.keys` (HQ config, operator-published):

```yaml
- name: rust
  cmd: just attest-rust
  selectors:
    paths: |
      crates/*
      Cargo.toml
      Cargo.lock
      rust-toolchain.toml
      rustfmt*.toml
      deny.toml
      .cargo/*
      .mise.toml
      scripts/rust-*
      docs/schemas/wire/*
  resources:
    cpu_min: 2
    cpu_max: 4
    memory_mb: 2048
    expected_s: 20
```

- **Owned globs.** `crates/*` (fnmatch's `*` crosses `/`, so this is the whole tree), the root Cargo
  files, `rust-toolchain.toml`, `rustfmt*.toml` (covers `rustfmt-nightly.toml`), `deny.toml`,
  `.cargo/*`. Add `.mise.toml` (the sccache and cargo-deny pins) and `scripts/rust-*` (the wiring
  helper). Add `docs/schemas/wire/*` because M2's `bh-catalog` compiles the published catalog in; a
  Python change that regenerates the catalog should run the Rust conformance, and only that one.
- **Deliberately not owned: `justfile`.** A justfile edit is not a Rust change;
  `check-attest-catalog`
  already proves the recipe graph. Existing Python keys are unchanged. `crates/**/README.md` is
  already owned by `docs`.
- **Recipes** (root `justfile`, names prefixed so they cannot collide with Python recipes):
  `attest-rust` runs `rust-fmt-check`, `rust-lint`, `rust-test`, `rust-deny`. Convenience:
  `rust-fmt`, `rust-build`, `rust-check`, `rust-cache-stats`. Register
  `"rust": ("attest-rust", ("rust-fmt-check", "rust-lint", "rust-test", "rust-deny"))` in
  `KEY_RECIPES`.
- **Also change in M1**: add `rust` to the gate `fast` and `inner` subsets; add
  `"rust": _res(2, 4, 2048)` and an expected-seconds entry to `validation_reservations.py` (and its
  test); keep the catalog drift check green by publishing the config in the same step as the first
  `crates/` commit; add a `rust` row to any test that lists every key.
- **Python-only proof**: the table in `impact_proposal.py` (all rows without `crates/**`, `Cargo.*`,
  toolchain, fmt, deny, `.mise.toml` or `docs/schemas/wire/*` have **no** `rust` key).

| Change | Today | With `rust` |
|---|---|---|
| `src/` + `tests/` | 6 Python keys | same 6, no `rust` |
| `packages/*` + `uv.lock` | 9 keys | same 9, no `rust` |
| docs only | `docs`, `root-composition` | same |
| `crates/**`, `Cargo.lock`, `rust-toolchain.toml`, `rustfmt.toml`, `deny.toml` | **all 10** (unowned) | `rust` only |
| `.mise.toml` | `unit` | `unit`, `rust` |
| regenerated wire catalog | 5 keys | the same 5 plus `rust` |

### 2. Pants: ignore it as a build system, own the files as inert targets

Pants has no Rust support and the native gate is primary (attest keys never run a Pants step), so
Pants should **not orchestrate** `crates/`. Do not use `pants_ignore` for them either: the ownership
check has no allowlist and would go red. Add one inert target, with no dependency edges so no Python
target or test selection changes:

```python
files(
    name="rust-workspace",
    sources=["crates/**/*", "Cargo.toml", "Cargo.lock", "rust-toolchain.toml",
             "rustfmt*.toml", "deny.toml", ".cargo/**/*"],
    tags=["category:rust"],
)
```

Un-ignore `.cargo/` in `pants_ignore.add` (`"!.cargo/"`), as `.beads/` and `.claude/` are. `target/`
stays hidden through `.gitignore`. Both M1 edits are one commit with the key.

### 3. The justfile wiring: lazy, in a sourced helper

Keep beadhive-app's behaviour (resolve from `PATH`, then `mise which`, bounded `SCCACHE_CACHE_SIZE`,
`CARGO_INCREMENTAL=0` only with a wrapper, per-checkout `SCCACHE_BASEDIRS`) but move it out of root
assignments. `gen_workspace.py --lazy` writes a tested example (cold gate 25.4 s, verify checkout
9.2 s with 82/82 hits, `just noop` 6.9 ms):

```bash
# scripts/rust-env.sh, sourced by the Rust recipes only
wrapper="$(command -v sccache 2>/dev/null || mise which sccache 2>/dev/null || true)"
if [ -n "$wrapper" ]; then
    export RUSTC_WRAPPER="$wrapper" CARGO_INCREMENTAL=0
    export SCCACHE_CACHE_SIZE="${SCCACHE_CACHE_SIZE:-30G}"
    export SCCACHE_BASEDIRS="$(pwd -P)"
fi
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-4}"
```

Each recipe is a shebang recipe that does `. scripts/rust-env.sh` first. Format through
`cargo "+nightly-<date>" fmt --all -- --check`, the date read from `rustfmt-nightly.toml`, never a
bare `cargo fmt`. Add the pins to `.mise.toml`: `sccache = "0.17.0"` and
`"aqua:EmbarkStudios/cargo-deny" = "0.22.2"`; the nightly rustfmt comes from
`rustup toolchain install nightly-<date> --profile minimal -c rustfmt` (a mise `rust` core-tool
route was not tried here).

### 4. Inside the validation-slot flock, without raising slots

`bh work check` / `submit` already hold one host slot (`validation_admission.host_slot`) for the
whole run, and keys run inside that grant. Nothing in the Rust recipes takes a lock or raises
`BH_VALIDATION_SLOTS`. Instead: declare the key's reservation (`cpu_max: 4`, `memory_mb: 2048`) so
the broker budget accounts for it, and pin `CARGO_BUILD_JOBS` to `cpu_max` so cargo does not
oversubscribe the grant. The sccache server is a shared per-user daemon outside the flock by design;
concurrent slots may use it. Cargo's own target-dir lock serialises two cargo runs that share a
directory.

### 5. The relationship to `bh-c5b0t`, `bh-n9gkm.7` and `bh-ftstx`

This spike adds no second cache mechanism. The justfile wiring in Recommendation 3 is Decision 10's
M1 stopgap, a trimmed copy of the beadhive-app wiring, and is replaced by the first-party
capability.
What these beads should take from the evidence:

- **`bh-n9gkm.7`** (sccache setup capability; "ensures `SCCACHE_BASEDIRS` configuration"): its
  acceptance should check a **measured hit rate** (`sccache --show-stats --stats-format json`)
  rather
  than that the variable is set, since the variable did nothing in these runs. It should also set
  `CARGO_INCREMENTAL` only when a wrapper resolves, by leaving it unset otherwise (Evidence 8).
- **`bh-c5b0t`** (worktrees leak build dirs, no shared compilation): owns the lever sccache cannot
  give. A **fixed-path shared `CARGO_TARGET_DIR` for gate runs** (1.5 s for a new worktree versus
  11–15 s)
  would be a policy in that plugin, along with reclaiming per-worktree `target/` and refusing a
  memory-backed `target/` when the worktree root is memory-backed. Not recommended for M1: it
  weakens
  clean-checkout hermeticity, needs a sweep policy, and serialises concurrent gates on one lock.
- **`bh-ftstx`** (landing preserved beadhive-app compiler-cache changes): any change that lands
  there
  should be checked against Evidence 4, 5 and 8 before the workspace copies it.

### 6. Disk and memory policy

Keep per-worktree `target/` on disk, never tmpfs: set `CARGO_TARGET_DIR` outside the worktree when
`is_memory_backed(root)` is true (the check already exists in `config_paths.py`). Set
`[profile.dev] debug = "line-tables-only"` for the workspace (-20% disk, backtraces kept), and
consider `debug = 0` for the gate's own runs (-50% disk, 5–10% faster). Bound the sccache store with
`SCCACHE_CACHE_SIZE` (30G default is ample; 123 MB for the heavy closure).

### 7. G6 notes (Windows stays open; nothing built)

- Kept open: pure-Rust workspace checks for `x86_64-pc-windows-msvc` (Evidence 14); the toolchain
  pin,
  rustfmt, clippy, cargo-deny and sccache all publish Windows MSVC builds (not run here); the mise
  aqua
  backends used above should provide the latter two there (not verified); no `.cargo/config.toml`
  linker settings are
  proposed, so there is nothing Linux-only in the defaults.
- The POSIX-bound part is `scripts/rust-env.sh` and the shebang recipes (`command -v`, bash).
  Keep recipe bodies to single cargo commands and the env logic in that one helper, so a Windows
  twin (or a `cargo xtask`) can replace it without touching the key.
- Per Decision 2 item 6, any C-building dependency (`ring` via rustls) needs a recorded Windows
  toolchain answer before it enters the shim's default graph.

### Open questions for the operator and the M1 bead

1. **Config publication.** The key lives in HQ config the operator publishes. The first `crates/`
   commit and the `rust` key must land together or `check_native_impact_map.py` and the catalog
   drift check go red. Who publishes, and when relative to the M1 bead?
2. **Wire catalog in the selector.** Should a Python-side catalog regeneration run `rust`
   (recommended, since lockstep conformance is a Rust concern), or only a Rust-side change?
3. **Advisory database offline.** `cargo deny check` fetches the RustSec database on first use. Does
   the hermetic gate (`scripts/hermetic.sh`) need an offline form (`--disable-fetch` plus a
   scheduled
   refresh)? Not measured.
4. **Shared gate target dir.** Worth a design under `bh-c5b0t`, given the 5–10x it showed? It trades
   hermeticity for speed.
5. **Scaling.** The two workspaces here bound M1 to M3. M4–M5 sizes (beadhive-app's 3–4 GB) should
   be
   re-measured when `bh-catalog` generates a CLI tree, because the miss cascade and link cost grow
   with the number of workspace crates, not with dependencies.
