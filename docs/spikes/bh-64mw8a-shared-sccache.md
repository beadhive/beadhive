# Spike `bh-64mw8a` — a shared Rust compile cache for validation runs: speed, trust and cost

**Bead:** `bh-64mw8a` · **Seat:** `dev/sccache` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-gdm9u6` (GO/NO-GO on a shared sccache for validation runs), under
molecule `bh-en19rc`; related to the broker-trust direction (`bh-0wkdo2`, spike `bh-c996y0`,
decision `bh-c1a5t4`) and the remote-verdict trust ADR, section 1, condition 9.
**Revision 2 (2026-12-20, operator scope change):** option (b) is replaced. The operator does
not want a shared cache exposed from inside the homelab, so the question for (b) is now whether
the factory's **local** sccache can gain an added, read-mostly layer that pulls, **outbound
only**, from whatever the public runners use. The earlier (b), a homelab Garage reached by the
runners, is recorded once below as NO-GO by operator constraint. Evidence E12-E18 and the
second probe round (Method 6-8) are new; E1-E11 and the (a), (c), (d) measurements are kept.
**Revision 3 (2026-12-20, review):** E1 now covers three run shapes (rust only, rust + stateful,
full) and Recommendation 4's gain is bounded per shape; E11 and E6 are reconciled with E13's
`cache-mode`; untested claims are labelled; sccache's basedirs history (E5) and E16's hit
cascade are added.

## Question

Can a shared Rust compile cache make validation of the `rust` key faster (on GitHub's runners,
and for (b) on the factory) **without letting a cache decide a verdict**, and if so, which
shape? Four options are judged, each GO or NO-GO:

- **(a)** sccache's GitHub Actions cache backend, shared by every runner. Every
  `validate-dispatch` run executes on the default branch, so all runs share one cache scope.
- **(b)** the factory's local sccache gains an added, read-mostly layer that pulls from what the
  public runners build, with every connection opened **from** the homelab, never into it.
  Sub-questions: (b1) can the factory read the GitHub Actions cache at all outside a workflow
  run; (b2) which other transports a runner can publish to and the factory can pull from; (b3)
  whether sccache supports a local-first, remote-read-only chain natively or needs a sync step;
  (b4) whether a runner-built entry is a hit on the factory (toolchain, target, paths, glibc);
  (b5) the trust direction of the factory consuming runner-compiled objects, and what restricts
  the writers to runs of pushed `main`.
- **(b, withdrawn)** an S3-compatible backend in the homelab (the hive's Garage) shared by the
  factory and the runners. NO-GO by operator constraint; see the Verdict.
- **(c)** a tiered cache: only trusted producers (runs of pushed `main`, or the factory) write;
  candidate runs only read.
- **(d)** keep today's exact-key `actions/cache` of `target/` and turn on `LEG_CACHE`
  (repository variable `BH_VALIDATE_LEG_CACHE`).

Sub-questions: after the v0.54.0 leg split, what is each job's critical path and how much of a
rust leg is compile time a cache could remove; how a poisoned entry could change a verdict or a
shipped artifact under each option; what condition 9 and the broker-trust work would need to say
for a cached run to count; and the cost and limits (GHA's 10 GB, S3 egress, secret exposure on
public runners, behaviour when the cache is unreachable).

It does **not** ask whether to change the trusted pins, the validator digest allow-list, fleet
config or any repository setting (none were touched), nor how to speed up the integration and
stateful shards, except where the evidence shows they now set the run's wall clock.

## Method

1. **Post-split production runs, read-only.** `gh run list` / `gh api .../jobs` / `gh run view
   --log` on `validate-dispatch` for the two runs at `main` 504948ebf (v0.54.0, the first with
   `rust:5`): **50679636198** and **50681087625** (both rust-only dispatches, 2026-12-20, 13:03
   and 13:16 PST). Per job: queue, duration, end offset; per step: setup vs leg; inside the leg,
   cargo's own `Finished ... in Ns` lines (the compile time) and the test binaries' output. For
   comparison, the pre-split full runs **50673276239** and **50675446214** (job timings only).
   Revision 3 adds the job timings of three later production runs at other trees:
   **50684896980** and **50687154760** (rust + stateful) and **50688442608** (full), 13:53-14:40
   PST.
2. **Four probe runs on one throwaway ref**, `refs/heads/bh/validate/sccache-probe-bh-64mw8a`.
   Each probe commit is `main` 504948ebf with `.github/workflows/validate.yml` replaced by a probe
   workflow, so the push ran the probe instead of the advisory lane (`validate.yml` is the only
   workflow triggered by `bh/validate/**`). The probe is a matrix of five jobs on
   `ubuntu-24.04`: the real `validate-setup` action (key `rust`), then one rust leg through the
   production entrypoint `scripts/validate_runner.py leg --key rust --leg N --legs 5` (leg 2 is
   clippy, leg 3 is the test leg), in three variants:
   - `none`: no cache (today's counting configuration);
   - `sccache-gha`: option (a), `mozilla-actions/sccache-action` pinned by sha (v0.0.11) with
     sccache **0.17.0** (the factory's pin), `SCCACHE_GHA_ENABLED=on`, a per-probe
     `SCCACHE_GHA_VERSION` namespace;
   - `legcache`: option (d), `actions/cache` restore and save of `target/` plus the cargo
     registry by an exact key (leg, `Cargo.lock`, `rust-toolchain.toml`), as the workflow's
     `LEG_CACHE` does, forced on in the probe file only (the repository variable was not touched).

   | Run | Probe commit | What it measured | Outcome |
   |---|---|---|---|
   | 50681589483 | 993c7d5f6 | first cold attempt | lint legs valid; test legs failed (shallow checkout: the anti-cheat gate test needs history) |
   | 50682240928 | 742d20c4c | cold, full history, fresh namespace | lint legs valid; test legs failed (the leaf recipe run outside `validate_runner.py`'s environment) |
   | 50682999141 | fe85a1da7 | **cold**, production entrypoint, fresh namespace `v3` | all five green |
   | 50684044643 | 7c96f8c2b | **warm** from `v3`, with a one-line change in `crates/beadhive/src/lib.rs` (a realistic candidate) | all five green |

   Cargo's compile times from the two failed runs are still valid (the compile finished before
   the failing test) and are reported where used.
3. **Factory-side local measurement, sccache 0.17.0.** In this bead's worktree, with a
   separate `SCCACHE_DIR` inside the worktree and a separate server port (4299), so the factory's
   real cache and server were never touched: `cargo test --workspace --no-run` with
   `CARGO_BUILD_JOBS=4` (the runner's width), `CARGO_INCREMENTAL=0`, fresh `target/` each time:
   no wrapper, sccache cold, sccache warm, and sccache warm after a one-line edit to the
   workspace crate. Then the cache's object count and bytes, and the intersection of the
   factory's object keys with the runners' (from `gh cache list`).
4. **Source and docs read.** sccache v0.17.0 `src/compiler/rust.rs` (the hash), `src/server.rs`
   and `src/cache/cache.rs` (startup storage check, read and write error handling), `docs/GHA.md`,
   `docs/S3.md`, `docs/Configuration.md`, `docs/MultiLevel.md`; v0.22.0 `src/compiler/rust.rs`
   (basedirs); `mozilla-actions/sccache-action` `src/setup.ts` at the pinned commit; this repo's
   `.github/workflows/validate-dispatch.yml`, `.github/actions/validate-setup/action.yml`,
   `scripts/validate_runner.py` (`compile_cache_key`, `cmd_leg`), `scripts/rust-env.sh`,
   `.github/workflows/release.yml`; the trust ADR (condition 9, section 6's `cache` field, the
   threat table); `docs/spikes/bh-qpxui-remote-verdict-signing.md` (E10);
   `docs/spikes/bh-c996y0-broker-trusted-carry.md` (merged at 2901b8ca4).
5. **Cleanup.** After the four runs, every cache entry of the probe ref was deleted with
   `gh cache delete --all --ref refs/heads/bh/validate/sccache-probe-bh-64mw8a`, and the ref was
   deleted (`git push origin --delete`). No other ref, cache, variable or setting was changed.
6. **Round 2: two producer runs on a second throwaway ref**,
   `refs/heads/bh/validate/sccache-pull-bh-64mw8a`, the same way (a probe file in place of
   `validate.yml` on top of `main` 504948ebf). One job on `ubuntu-24.04` with `cache-mode: none`
   (the job could neither read nor write any Actions cache): the real `validate-setup` (key
   `rust`), sccache **0.22.0** from the release tarball (sha256-pinned), then the same command as
   Method 3, `cargo test --workspace --no-run` (4 jobs, `CARGO_INCREMENTAL=0`) on a **local disk**
   cache with `SCCACHE_BASEDIRS` = checkout + `CARGO_HOME`, and the cache directory uploaded as a
   one-day artifact (`actions/upload-artifact`, the workflow's own pin).

   | Run | Probe commit | Variant | Pushed (PST) |
   |---|---|---|---|
   | 50688706284 | 7a4914bcb | plain | 14:29 |
   | 50690171199 | 6ae06bed2 | `RUSTFLAGS` = `--remap-path-prefix` of checkout and `CARGO_HOME` | 14:42 |

7. **Round 2, factory side.** The factory downloaded each artifact with `gh run download`
   (outbound HTTPS, the existing read token) and ran the same command with a separate sccache
   0.22.0 binary (not installed; `~/.cache` scratch), its own `SCCACHE_DIR`s and server port 4299,
   so the factory's 0.17.0 install, cache and server were never touched: cold; seeded (the
   runner's directory copied into an empty cache); native multi-level (`disk` + a read-only
   `webdav` level served by a static HTTP server on 127.0.0.1 over the runner's objects); the same
   with that level down; and a second checkout of the same tree at another path, seeded from the
   factory's own cold cache, with 0.22.0 and with 0.17.0. Builds ran while other dispatchers were
   busy (load average 6-24), so wall times are noisy; the hit counts are exact.
8. **Round 2, docs and source.** GitHub's REST description (`github/rest-api-description`,
   every `/actions/cache*` path), `actions/toolkit` `packages/cache` (the service client and its
   token), `github/docs` (dependency caching, the `cache-mode` workflow key and its feature flag,
   Actions billing), sccache's `src/cache/multilevel.rs` and `docs/MultiLevel.md` at v0.17.0 and
   v0.22.0 (and the first release carrying `multilevel.rs`), v0.22.0 `src/util.rs`
   (`hash_all_externs`, `strip_basedirs_from_arg`) and `docs/Rust.md`.

All probe results are untrusted measurements: nothing signed, nothing ingested, no verdict.

## Evidence

### E1 — After the split, the rust test leg is the long pole only when no slower shard runs

Job durations (seconds; start offsets are all ~10-15 s after the run is created). The rust legs
are numbered as in the column heads; "slowest other job" is the longest non-rust leg of the
same run:

| Run | shape | fmt (1) | clippy (2) | test (3) | bd-client (4) | deny (5) | slowest other job | run wall |
|---|---|---|---|---|---|---|---|---|
| 50679636198 (post-split) | rust only | 144 | 219 | **402** | 179 | 147 | none | 462 |
| 50681087625 (post-split) | rust only | 121 | 261 | **401** | 163 | 142 | none | 458 |
| 50684896980 | rust + stateful | 123 | 265 | **417** | 160 | 148 | 386 (`stateful-1-of-6`) | 473 |
| 50687154760 | rust + stateful | 151 | 212 | **452** | 149 | 118 | 442 (`stateful-2-of-6`) | 515 |
| 50688442608 | full | 133 | 211 | 447 | 159 | 145 | **743** (`integration-2-of-8`) | 808 |

(50684896980, 50687154760 and 50688442608 are production `validate-dispatch` runs of
2026-12-20, 13:53-14:40 PST, read with `gh run view` / `gh api .../jobs`; 50688442608's
`stateful-4-of-6` was red, which does not change its timings.)

Pre-split, `rust-1-of-1` ran 579 s and 565 s while the slowest shard of the same full runs ran
540 s (`integration-4-of-8`, 50673276239) and 555 s (`integration-6-of-8`, 50675446214); those
runs took 631 s and 626 s. The integration and stateful shards are unchanged by the split, so
what a faster rust test leg buys depends on the run's shape:

- **Rust only** (both post-split runs above): the test leg (~400 s) sets the wall clock: plan
  ~12 s, test leg ~400 s, legs-verdict ~16 s, attest ~20 s. Every second off the test leg comes
  off the run, down to the next rust leg (clippy, ~210-260 s).
- **Rust + stateful** (50684896980, 50687154760): the test leg is still the long pole, but only
  by 31 s and 10 s over the slowest stateful shard (386 s, 442 s). A faster test leg shortens
  these runs by at most that margin, ~10-30 s, after which the stateful shard decides.
- **Full** (rust + stateful + integration, 50688442608 and the pre-split pair): the slowest
  integration shard (~540-745 s) is the critical path and the slowest rust leg has ~140-300 s of
  slack. **A faster rust leg does not shorten a full run at all.**

### E2 — Inside a rust leg: setup ~2 min, compile ~2 min, tests ~3 min

Per-step durations of the post-split legs:

| Run · leg | setup (`validate-setup`) | leg step | of which cargo compile (sum of `Finished` lines) |
|---|---|---|---|
| 50679636198 · test | 114 | 270 | 109 (71 + 28.3 + 9.8) |
| 50681087625 · test | 102 | 282 | 113 (74 + 29.1 + 9.8) |
| 50679636198 · clippy | 124 | 76 | 75 (51.6 + 23.8) |
| 50681087625 · clippy | 134 | 114 | 112 (77 + 34.5) |
| fmt / bd-client / deny | 104-126 | < 3 / 39-46 / 6 | n/a |

The test leg runs three cargo invocations (`rust-test`: the workspace, then two `uv-download`
feature runs); the rest of the leg step, ~160-170 s, is the test binaries themselves (for example
`native_replay` 84 s, `native_config_write` 37 s, `native_config_parity` 15 s), which no compile
cache touches. Inside setup (leg 3 of 50679636198): pinned tool downloads ~25 s, apt build
dependencies ~6 s, **git 2.55.0 built from source ~56 s**, the two rust toolchains ~15 s, fence
~2 s, uv sync ~5 s. Every job of every key pays this setup, so it is a larger lever than any
compile cache (Recommendation, item 8).

### E3 — Option (a), measured: sccache's GHA backend gains ~30 s warm and costs up to ~70 s cold

Compile seconds (sum of cargo's `Finished` lines in the leg), same run, same runner image:

| Leg | Run | `none` | `sccache-gha` | sccache hits / misses / write errors |
|---|---|---|---|---|
| test | 50681589483 (cold, first compile only) | 78 | 96 | 0 / 259 / 17 |
| test | 50682240928 (cold, first compile only) | 82 | 114 | 0 / 259 / 90 |
| test | 50682999141 (cold) | 133.9 | 132.2 | 48 / 283 / 92 (the 48 hits are the concurrent clippy job's writes) |
| test | **50684044643 (warm + one-line edit)** | **127.5** | **97.7** | 238 / 93 / 0 (71.9 %) |
| clippy | 50681589483 (cold) | 90.5 | 119.2 | 46 / 325 / 106 |
| clippy | 50682240928 (cold) | 74.3 | 145.8 | 32 / 339 / 113 |
| clippy | 50682999141 (cold) | 85.5 | 93 | 2 / 369 / 111 |
| clippy | **50684044643 (warm + one-line edit)** | n/a | **88** | 271 / 100 / 0 (73.1 %) |

(The probe had no `none` clippy job. On the three cold runs the clippy `none` column is the
`legcache` job of the same run, which had nothing to restore and so ran uncached; on the warm run
that job restored a snapshot, so its 13.9 s belongs to E4.)

- **Warm saving is small.** Test: 127.5 → 97.7 s (−30 s, −23 %). Clippy: ~88 s warm, about what
  a cold clippy takes. Clippy's cost is linting the workspace crate's own targets, which the
  edit invalidates and sccache cannot cache.
- **Cold runs pay +18 to +71 s** for writing ~250-370 entries per leg through the cache API (the
  average write took 0.25-0.27 s; average hit read 0.05-0.19 s).
- **~30 % of the cold run's writes failed** (17-113 write errors per job). sccache does not log
  why; the likely causes are two jobs writing the same key at once (GHA cache entries are
  immutable) and the cache service's rate limits. Every failed write is a miss on the next run:
  the warm run's 93-100 misses include them, so a cold run's write errors cap the next warm gain.
- **What sccache cannot cache:** 85-134 calls per leg are non-cacheable (bins, test harnesses,
  proc-macros: `crate-type` in sccache's stats), and every crate that depends on the changed
  workspace crate misses.
- **Footprint:** the four probe runs left 1,501 sccache entries (1.06 GB) plus six `target/`
  snapshots (4.0 GB) on the probe ref, taking the repository from 2.0 GB to 7.08 GB of its
  10 GB; deleted afterwards (Method 5).

### E4 — Option (d), measured: a `target/` snapshot gains ~110 s on the test leg and ~75 s on clippy

The same warm run (50684044643), `legcache` variant, restoring the cold run's `target/` snapshot:

| Leg | Compile, warm | Compile, `none` same run | Restore step | Snapshot size |
|---|---|---|---|---|
| test | **16.5 s** (10.05 + 3.1 + 3.4) | 127.5 s | 13 s | 979 MB (1,026,584,981 B) |
| clippy | **13.9 s** (6.6 + 7.3) | ~74-90 s (cold runs) | 8 s | 472 MB (495,432,005 B) |

Cargo's incremental state and fingerprints in the restored `target/` reuse almost everything,
including the edited workspace crate's unchanged parts (the runner sets no `RUSTC_WRAPPER`, so
`scripts/rust-env.sh` leaves incremental on). Net of the restore, this saves ~98 s on the test
leg (127.5 − 16.5 − 13) and ~50-70 s on clippy, about three times what sccache's GHA backend
saved. The saves took 5 s
(clippy) and 12 s (test). The key is exact (no prefix fallback), so a `Cargo.lock` or toolchain
change misses entirely and runs cold.

### E5 — Factory side, sccache 0.17.0: a warm cache is fast, but shares no key with the runners

Local, `cargo test --workspace --no-run`, 4 jobs, factory under other dispatchers' load (load
average 2-8, so the absolute numbers are noisy):

| Build | Wall | sccache stats |
|---|---|---|
| no wrapper | 134.7 s | n/a |
| sccache cold (empty dir) | 113.0 s | 0 hits / 259 misses / 85 non-cacheable |
| sccache warm | **48.8 s** | 259 hits / 0 misses |
| sccache warm + one-line edit in `crates/beadhive/src/lib.rs` | **46.1 s** | 258 hits / 1 miss |

The cold build left **291 objects, 232 MB** (221 MiB) for this command. The runners' probe
entries held 552 distinct sccache keys when sampled (after the second probe run); **0 of the
factory's 291 keys are among them**, even with
`SCCACHE_BASEDIRS` set to the checkout and `$HOME/.cargo` on both sides. The reason is in
sccache 0.17.0's Rust hash (`src/compiler/rust.rs`, lines ~1500-1600): it hashes the full
command line ("TODO: there will be full paths here, it would be nice to normalize them so we can
get cross-machine cache hits"), every `CARGO_*` variable (`CARGO_MANIFEST_DIR` is absolute) and
the compile's `cwd`. In 0.17.0 `basedirs` is applied only to C/C++ (`src/compiler/c.rs`,
`preprocessor_cache.rs`); the same search in `rust.rs` finds nothing. Runner to runner, keys do
repeat: 306 keys were written in two different probe namespaces, because the runner's paths
(`/home/runner/work/beadhive/beadhive`, `/home/runner/.cargo`) are fixed. Factory worktrees each
have their own path, so on the factory today only registry crates (one `CARGO_HOME`) are shared
across worktrees. Rust basedirs **first shipped in sccache 0.20.0** (2026-11-23: "`SCCACHE_BASEDIRS`
now applies to Rust compiles", #2918, with listed env-deps hashed verbatim, #3022); **0.21.0**
(2026-12-04) added a per-compile `SCCACHE_BASEDIRS` read from each compile's environment (#3065)
and strips the Cargo build directory from env-dep values (#3051); **v0.22.0** (released
2026-12-19) strips basedirs from Rust arguments, env-deps, `CARGO_*` values and `cwd` (`rust.rs`,
`strip_basedirs_os`, `cargo_build_root_basedir`). Only 0.22.0 was measured, in round 2 (E16,
E17); release notes are the only evidence for 0.20.0 and 0.21.0.

### E6 — Who can write a GitHub Actions cache entry, and what sccache's knobs do

- **By default, without `cache-mode`, every job holds a cache-write capability for its ref's
  scope** (E13 adds the opt-in exception). `ACTIONS_RUNTIME_TOKEN` is the job's cache
  credential; the threat table already records that candidate code holds it
  (`bh-qpxui` E10 row 2; ADR section 1, condition 9). `sccache-action` makes that explicit: it
  `core.exportVariable`s `ACTIONS_RUNTIME_TOKEN` and `ACTIONS_RESULTS_URL` into `GITHUB_ENV`
  (`src/setup.ts:70-80` at fc920bf), so every later step, the candidate's `build.rs`, proc-macros
  and tests included, has it in its environment. The rust legs run unfenced on the bare runner
  (`FENCE_NOT_APPLICABLE_KEYS` includes `rust`), where the runner user has passwordless sudo.
- **`SCCACHE_GHA_RW_MODE=READ_ONLY` is client configuration, not a capability.** It stops
  sccache from writing; it does not stop the candidate's code from calling the cache API with the
  token it holds. (GitHub's `cache-mode` key, found in round 2, does make read-only a property
  of the token itself; see E13.)
- **Scope.** Entries saved by a run on `refs/heads/main` are readable by runs on every ref; a run
  on another ref writes only to its own scope. Every `validate-dispatch` run is on `main`, so
  every candidate writes into the one scope every other run reads (ADR condition 9's own
  statement of the problem).
- **Entries are immutable and keys are predictable.** The first writer of a key wins until the
  entry is evicted (7 days unused, or LRU when over 10 GB). Dependency keys are deterministic
  (E5: the same 306 keys recurred across namespaces) and computable by anyone with the same
  toolchain, and dependency objects are exactly what a warm run reuses.
- **S3 is different from GHA's default (without `cache-mode`).** `SCCACHE_S3_NO_CREDENTIALS=true`
  reads a public bucket anonymously
  (`docs/S3.md`: "useful for implementing a readonly cache for pull requests"), so a reader can
  hold **no** write capability at all. Any credential given to a workflow that runs candidate code
  can be read by that code; on a public repository it must be assumed exfiltrated.

### E7 — When the cache is unreachable, sccache does not fall back by itself

`src/server.rs:470-486` (v0.17.0): at server start sccache runs a storage check; if the read
check fails with anything but `NotFound` or `RateLimited`, the server **refuses to start**
(`cache storage failed to read`), and with `RUSTC_WRAPPER=sccache` every rustc call fails: the
leg turns red for an infrastructure reason. After a successful start, a failed `get` is a miss
(`cache.rs:236-240`) and a failed write is counted and ignored (the probe's write errors did not
fail any leg). A failed write check downgrades to read-only (`cache.rs:283-296`). So a cold,
still-valid run on an outage needs a guard step that starts the server first and leaves
`RUSTC_WRAPPER` unset when it cannot. `actions/cache/restore` already fails open: the workflow
marks it `continue-on-error` and records the outcome.

### E8 — The trust ADR already has the shape a counting cache needs

Condition 9 (ADR lines 227-245) admits exactly two cache modes for a counting run: `none`, or
`restore-verified`: exact-key restores whose content digest matched a manifest signed by a
trusted seeding run of `main`'s own tree, under a `seed_identity` distinct from the verdict
signer's, checked from the tooling checkout before candidate code runs. The section-6 `cache`
field already carries `restore-verified` with `manifest_sha256` (line 475), the config already
has `seed_identity` (line 831), and the threat table (line 942) names the poisoning case. What is
missing is the seeding workflow and the verifier step ("*Design, not tested*: no seed manifest
exists yet"). Today `validate-dispatch` records `save` or `restore-unverified` for `LEG_CACHE`
and the verifier counts neither (`validate-dispatch.yml:90-97`).

The broker-trust spike (`bh-c996y0`, proposed Amendment BT) moves the decision "does this result
count" into one broker record per `(tree, cmd_hash)`, keeps every correctness check under the
insecure `authority: trusted` waiver, and only waives *authenticity* checks (signature, pins,
fence proof). The cache condition is neither: it is cross-candidate integrity, a check BT does not
mention.

### E9 — Turning `LEG_CACHE` on makes every rust verdict advisory

With the variable `on`, a leg either saves (miss) or restores (hit); both are advisory under
condition 9 (E8). So every remote `rust` verdict would stop counting, and the gate would need a
local run of `rust` for every boundary that today accepts the remote one. That is slower, not
faster, for any gate that relies on the remote proof.

### E10 — Adjacent finding (not tested): the release workflow restores from the same scope

`release.yml`'s `build` job runs `astral-sh/setup-uv` with `enable-cache: true` (line 74-76) on
tag pushes. Its saved entries today are all in tag scopes (`gh cache list`: four per tag, v0.45.1
to v0.54.0), but a tag run can also restore an entry from the default branch's scope. A
`validate-dispatch` candidate runs on `main` and holds the cache token (E6), so it could save a
`setup-uv-…-pruned-<uv.lock hash>` entry into `main`'s scope ahead of a release whose `uv.lock`
it can predict. Whether `uv` re-verifies the cached artifacts it then uses was not checked. This
is independent of sccache and predates this spike.

### E11 — Trust and cost, per option

Does sccache's input hashing close the poisoning path? **No, not by itself.** The reader computes
the key from its own inputs, so a stale or mismatched *key* cannot be served; but sccache never
checks that the *content* stored under a key is what those inputs compile to (it cannot without
compiling). Whoever writes a key first decides what every later reader of that key links. Read-only
candidates close the path only when (1) read-only is a missing capability, not a client setting,
and (2) every writer is trusted. On GHA, (1) does not hold by default (E6: every job's token can
write), but it does hold for a job declared `cache-mode: read` (or `none`), whose token cannot
save (E13; that enforcement is documented, not yet tested here). Condition (2) still does not
hold for a live shared tier: any workflow left at `write` (every one today) is a writer, and even
with writers confined to trusted workflows, nothing verifies an entry's content per entry, so a
reader cannot tell a trusted writer's entry from a wrong one. Only a signed digest checked before
use (LC.2) closes that.

| Option | Who can write | Who reads | Poisoning path | What would make a cached run count |
|---|---|---|---|---|
| (a) sccache, GHA backend | every job of every dispatch (all on `main`), through the runtime token sccache-action exports to every step | every run on every ref, release tag runs included if they enabled it | a candidate writes a predictable dependency key first; entries are immutable, so it persists until evicted and every later candidate (and anything else reading `main`'s scope) links it: cross-candidate false green or red | nothing: no per-entry verification exists, so it stays advisory |
| (b, withdrawn) sccache, homelab Garage S3, factory + runners | the factory (bead build scripts and tests run as the user holding the key) and any runner given a write key | runners with a read key (or anonymous read) and the factory | any bead's `build.rs` on the factory, or any candidate on a runner holding a key, writes any key; a key in a public repository's workflow must be assumed exfiltrated | only a write key held by a trusted seeder alone, with anonymous read for runners; still no per-entry proof, so condition 9 would need a new rule |
| (b) factory pulls a runner-built layer, outbound only | whoever produced what the factory selects: any run can upload artifacts to its own run, so the selection (workflow file, event, commit) or an attestation decides (E14, E18) | the factory, read-only (never writes back) | a candidate-built object selected by mistake runs as factory code in the next local test binary; sccache never checks content (E11) | only seeds of pushed `main`, verified before use (proposed LC.6); otherwise advisory |
| (c) tiered, as a seeded signed snapshot | the seed workflow on `main`'s own tree; nothing else is ever trusted | candidate legs, read-only by construction (they verify and never save) | a candidate can still save junk under a seed key on GHA, but the leg's verification against the signed manifest rejects it and runs cold; if the junk claims the key before the seed does (entries are immutable), the seed cannot save and every leg runs cold: a denial of the warm path, never a false verdict (closed outright by `cache-mode: read` on every candidate job, E13) | already written: condition 9's `restore-verified` |
| (d) `LEG_CACHE` on, as today | the first leg to miss on a key (any candidate) | every later leg with that exact key | the first candidate after a `Cargo.lock` or toolchain change seeds `target/` for everyone | nothing as it stands; with a signed seed it becomes (c) |

Cost and limits:

- **GHA cache:** 10 GB per repository, entries evicted after 7 days unused or least recently
  used beyond the limit. Measured footprints: sccache ~250-370 entries and ~280 MB per cold pair
  of legs; `target/` snapshots ~0.5 GB (clippy) and ~1.0 GB (test). No egress charge to the
  hive; the probe briefly took the repository to 7.08 GB.
- **S3 egress (b, withdrawn):** a warm test leg reads roughly the size of its hits, ~230 MB (E5's cold
  cache for the test compile was 232 MB), plus clippy's share; every runner download would leave
  through the factory's uplink. Twenty dispatches a day would be ~5-10 GB a day.
- **Secret exposure:** (a), (c) and (d) need no secret. The withdrawn (b) needed a credential in
  a public repository's workflow that runs candidate code; treat it as public. The new (b) needs
  none on the runner when it publishes an artifact (E14), and only the factory's existing read
  token to pull it.
- **Cache unreachable:** `actions/cache` fails open (the step is `continue-on-error`), but
  today a restore that failed partway records `restore-unverified`, which is advisory, because it
  may have left files behind. Under the proposal (Amendment LC.2) the leg deletes whatever was
  restored and records `none`, so an outage costs speed, never the proof. A single-backend
  sccache fails **closed** at server start (E7) unless guarded; a 0.22.0 multi-level chain does
  not (E15).

### E12 — (b1) The factory cannot read the GitHub Actions cache outside a job

- **The REST API lists and deletes, it does not download.** Every `/actions/cache*` path in
  GitHub's REST description: list caches, delete by key, delete by id, usage, and (for owners
  with a payment method) storage and retention limits. There is no `GET` of an entry:
  `GET /repos/beadhive/beadhive/actions/caches/<id>` answers 404, and the limit endpoints answer
  402 for this account. `gh cache list` reads the same listing (keys, refs, sizes), nothing more.
- **Reads go through the job-only cache service.** `@actions/cache` (`actions/toolkit`,
  `packages/cache`) reaches it at `ACTIONS_RESULTS_URL` (v2) or `ACTIONS_CACHE_URL` (v1) and
  authenticates with `ACTIONS_RUNTIME_TOKEN` (`cacheUtils.ts`, `getRuntimeToken`: "Unable to get
  the ACTIONS_RUNTIME_TOKEN env variable"). The runner mints that token per job, scoped to the
  job's run and cache scopes, and it expires with the job. sccache's GHA backend
  (`src/cache/gha.rs`, OpenDAL's `Ghac` service) reads the same `ACTIONS_*` variables and token
  (OpenDAL `core/services/ghac/src/core.rs`), so it cannot run on the factory. A direct call to
  the service from the factory was not made from this seat; the evidence is the client source
  and the API description.
- **Workarounds that exist, rejected:** (1) a job hands its runtime token to the factory (as an
  artifact, say) and the factory reads the cache with it while the job is alive: this deliberately
  exports a job credential that can also *write* `main`'s cache scope, and it lasts only as long
  as the job; (2) a self-hosted runner on the factory, which polls GitHub outbound and would get
  a runtime token natively: it registers homelab hardware to run jobs of a public repository,
  which GitHub advises against and which runs repository code, not just reads a cache. Neither is
  acceptable, so **(b1) is impossible in any acceptable form**: the factory can only consume what
  a runner publishes somewhere else.

### E13 — GitHub now enforces a read-only cache token per job (`cache-mode`)

GitHub added a `cache-mode` workflow key (`github/docs` feature `actions-cache-mode`, versions
`fpt` and `ghec`, documented 2026-09-10): `read`, `write`, `write-only` or `none`, at workflow or
job level. "Access is enforced with scoped cache tokens, so a job cannot restore or save caches
beyond the mode it is granted"; the runner exposes the effective mode as `ACTIONS_CACHE_MODE` and
a denied save fails as `cache write denied:` without failing the job. Defaults: `write` for
trusted triggers (`push`, `workflow_dispatch`, `schedule`, ...), `read` for low-trust ones
(`pull_request_target`, `issue_comment`, `workflow_run`). Both round-2 runs set `cache-mode:
none` on their job and GitHub accepted it (the job log's "Set up job" prints `Cache mode: none`).
**Untested here: the server-side enforcement itself.** Neither run attempted a save, so that a
`read` (or `none`) token is actually refused when it calls the cache API directly, bypassing any
client setting, rests on GitHub's documentation; Recommendation 2's probe tests it.

This corrects E6 in part: a candidate job **can** be read-only by capability, not just by client
configuration. Every `validate-dispatch` run is a `workflow_dispatch` on `main`, so today it gets
the `write` default; declaring `cache-mode: read` (or `none`) on every job that runs candidate
code would stop candidates writing `main`'s scope at all. That strengthens (c) (the junk-first
denial in E11 closes), mitigates E10 (candidates could no longer plant a `setup-uv` entry for a
release build), and makes a trusted-writer live tier for (a) possible in principle; it does not
give per-entry content verification, so condition 9 still counts only `restore-verified`.

### E14 — (b2) Transports a runner can publish to and the factory can pull from

| Transport | Who can write | What the factory needs | Fit |
|---|---|---|---|
| Actions **artifact** (measured) | any job, into its **own** run only (the runtime token is run-scoped; no `permissions:` entry needed) | its existing read token: `GET /actions/artifacts/<id>/zip` (a one-minute blob redirect), i.e. `gh run download` | **measured**: 230 MB (230,014,891 B, `compression-level: 0`) uploaded in ~2 s, downloaded to the factory in **19.2 s** and 19.1 s; retention 1-90 days (the repository allows 90); provenance is the run (workflow file, event, commit), plus an attestation if the producer adds one |
| Release asset | a job with `contents: write` | nothing (anonymous HTTPS) | works, but needs a broader write capability than a cache deserves and litters the releases page |
| GHCR package (OCI, e.g. `oras`) | a job with `packages: write` | nothing for a public package | works; extra tooling; digest-addressed, so easy to pin |
| Object store **outside** the homelab (S3, R2, B2, GCS) | the seed workflow alone, through OIDC federation conditioned on its `job_workflow_ref` at `refs/heads/main` (no stored secret) | anonymous read of a public bucket (`SCCACHE_S3_NO_CREDENTIALS`) or a read-only key | the only transport sccache can read **live** as a remote level (E15); needs a cloud account and its egress pricing; paper only, no credentials created |
| The GHA cache itself | every trusted-trigger run on `main` | impossible (E12) | none |

An artifact or a bucket both keep every connection outbound from the homelab. For a cache
directory of this size (~230 MB) the artifact path is cheap: no new account, no new secret, and
the factory decides which run's output it trusts.

### E15 — (b3) Multi-level storage is native, since sccache 0.15.0; measured on 0.22.0

- `src/cache/multilevel.rs` first appears in **v0.15.0** (2026-04-29; absent in v0.10.0 to
  v0.14.0), so the factory's 0.17.0 pin already has it. `SCCACHE_MULTILEVEL_CHAIN` lists levels
  fast to slow (`disk`, `redis`, `memcached`, `s3`, `gcs`, `azure`, `gha`, `webdav`, `oss`, `cos`);
  each backend appears at most once and there is **one** `disk` level (the `SCCACHE_DIR`), so a
  downloaded directory cannot be a second, read-only disk level: a pulled layer must be a remote
  backend, or be merged into the one disk level by a sync step.
- Per level, `SCCACHE_<BACKEND>_RW_MODE=READ_ONLY` makes the level skipped on every write. A hit
  in a slower level is returned at once and **backfilled** asynchronously into every faster
  level, so a runner-built entry, once hit, lives on in the factory's own disk cache.
- Startup (documented from 0.22.0; the paragraph is absent at 0.17.0): with the default write
  policy `l0`, L0 must pass its startup check and slower levels are best-effort, which removes the
  fail-closed start of E7 for a multi-level chain.
- **Measured** (0.22.0, factory, runner objects from run 50690171199 served read-only on
  127.0.0.1 as a `webdav` level behind an empty `disk` L0): 173 L1 hits, 173 backfills into L0,
  no write attempted on L1 (264 requests, all `GET`), 0 errors, 90.0 s. With L1 **down**, the
  server started and the build finished cold and green: 0 hits, 0 errors, 136.7 s.
- **Sync step instead:** copying the downloaded directory into an empty `SCCACHE_DIR` (no
  multi-level support or server configuration needed) gave the same 173 hits (106.5 s under load 23).
  It merges provenance into the one cache from the start; the multi-level chain does the same,
  only lazily, through backfill.

So no wrapper is needed with an S3-compatible bucket outside the homelab (`disk,s3` with the S3
level read-only, natively). With artifacts, either a sync step, or a local read-only shim
serving the downloaded objects (as measured), is needed.

### E16 — (b4) A runner-built entry hits on the factory for about two thirds of the crates

Same tree (504948ebf), same command, sccache 0.22.0 on both sides, both `rustc 1.97.1
(8bab26f4f 2026-07-14)` for `x86_64-unknown-linux-gnu` from `rust-toolchain.toml`; the runner is
Ubuntu 24.04 (glibc 2.39), the factory Debian 13 (glibc 2.41, gcc 14.2). 259 cacheable compiles
(228 Rust, 31 C and assembly from `ring`'s `cc` build), 85 non-cacheable (bins, test harnesses,
proc-macros):

| Factory run | Keys shared with the runner's (cold) | Hits | Wall |
|---|---|---|---|
| cold, 0.22.0 | 79 of 259 (plain) | 0 | 118.4-122.0 s |
| seeded from run 50688706284 (plain) | n/a | **155** (Rust 155 of 228, C 0 of 31) | 91.4-101.9 s |
| cold, 0.22.0, path remap | 149 of 259 | 0 | 148.6 s (load 24) |
| seeded from run 50690171199 (path remap) | n/a | **173** (Rust 173 of 228, 75.9 %; C 0) | 106.5 s (load 23) |
| multi-level, same objects as a read-only L1 (E15) | n/a | **173** | 90.0 s |

Why 155 hits when only 79 cold keys matched: a crate's key includes the **content** of the
extern rlibs it links (`util.rs:hash_all_externs`), so once a dependency hits, the factory links
the runner's bytes and its dependents' keys become the runner's keys too; in a cold factory
build the factory's own rlibs (different embedded paths) push every dependent's key away. Hits
cascade up the graph; cold keys do not.

What still misses, and why:

- **C and assembly (31 of 31):** the C compiler is part of the key, and the hosts' compilers
  differ. `ring` then misses (its static C library is an input) and so does everything that
  links it (`rustls`, `tokio_rustls`, `hyper_rustls`, `reqwest`, ...).
- **Host paths in metadata:** an extern rlib or proc-macro is hashed by content
  (`util.rs:hash_all_externs`; a proc-macro by its `.rustc` metadata section), and both embed
  absolute source paths. Proc-macros are never cached, so each host's own build embeds its own
  `CARGO_HOME` path, and a crate that uses a derive can miss on the other host.
  `--remap-path-prefix` of the checkout and `CARGO_HOME` (stripped from the key by basedirs)
  recovers 18 more hits.
- **The remaining 55 Rust misses** (with remap; `ring`'s chain plus crates such as `serde_core`,
  `thiserror`, `ahash` and their dependents) **were not root-caused.** The non-`ring` part is
  not a path effect: a second factory checkout at a different path hit 258 of 259 (E17).
  Something host-specific (a build script's output, an environment value) differs.
- **Correctness hazard of cross-path hits:** with basedirs, a library that bakes
  `env!("CARGO_MANIFEST_DIR")` can hit from another checkout and carry that checkout's path
  (`docs/Rust.md`, 0.22.0); `SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS=CARGO_MANIFEST_DIR,CARGO_MANIFEST_PATH`
  keys those crates per checkout. This workspace reads it only in tests, a build script and a
  bin (never cached); its dependencies were not audited.

So a runner layer saves the factory ~15-40 s of a ~2 min cold compile (noisy), and the
remap variant would require the same `RUSTFLAGS` on the gate's compile everywhere (it changes
the paths that panics and `file!()` report). Under 0.17.0 the overlap is 0 (E5).

### E17 — The bigger factory lever: 0.22.0 shares across the factory's own checkouts

The same factory, the same tree copied to a second path (`git archive`), seeded from the first
checkout's cold cache:

| sccache | Hits | Wall |
|---|---|---|
| 0.17.0 (the factory's pin) | 31 of 259 (the C objects only; every Rust crate misses) | 116.8 s (its cold: 115.4 s) |
| 0.22.0, plain | **258 of 259** | **45.6 s** |
| 0.22.0, path remap | 258 of 259 | 45.4 s |

Every bead worktree, review checkout and `bh verify` checkout has its own path, so under 0.17.0
each one compiles every Rust crate cold even with a warm factory cache; 0.22.0 turns that into a
warm build (~45 s instead of ~2 min at 4 jobs). Since 0.21.0 sccache also reads `SCCACHE_BASEDIRS`
from each compile's environment, which is what `scripts/rust-env.sh` sets per checkout, instead
of only the server's (E5). The factory builds every tree before any runner does (beads land
locally and are pushed only at a release), so its own cache already holds almost everything a
runner layer could add.

### E18 — (b5) Trust direction: the factory would execute runner-compiled code

- **The pull is outbound; the code is inbound.** A pulled rlib is linked into the test
  binaries the factory runs during `check`, `submit`, `merge` and attest, as the factory user who
  holds the HQ binding, signing keys and Dolt remotes. A poisoned entry is code execution on the
  factory and a wrong local verdict, not only a wrong remote one. sccache never checks that an
  entry's content is what its key's inputs compile to (E11), so the only control is **who could
  have written what the factory reads**.
- **What restricts writers to pushed `main`:**
  - *GHA cache:* nothing today; every `validate-dispatch` candidate runs on `main` with write
    access (E6), unless `cache-mode: read` is declared (E13). Moot for (b): unreadable (E12).
  - *Artifacts:* an artifact belongs to the run that uploaded it, so the factory's selection is
    the control. The branch alone is not enough (candidate runs are on `main` too); the
    discriminators are the **workflow file** (a dedicated seed workflow, never
    `validate-dispatch.yml`, accepting no candidate input) and the **commit**, which the factory
    can check is on its own `main`. The cryptographic form: the seed workflow's separate signing job
    attests the artifact's digest (`actions/attest-build-provenance`), and the factory runs
    `gh attestation verify <file> --repo beadhive/beadhive --signer-workflow
    beadhive/beadhive/.github/workflows/<seed>.yml --source-ref refs/heads/main
    --deny-self-hosted-runners` before the objects reach any sccache level. That signer identity
    is what condition 9 calls `seed_identity`. **Untested:** no attestation was produced or
    verified in this spike; this flow is designed from `gh attestation verify`'s documented
    flags only.
  - *External bucket:* the write role trusts only the seed workflow's OIDC `job_workflow_ref` at
    `refs/heads/main`; a `validate-dispatch` job cannot mint that identity. Objects are read
    live, one by one, with no manifest, so trust rests on the bucket's ACL; a signed manifest of
    object digests would restore per-object verification but needs the wrapper sccache lacks.
- **What the seed itself runs** is `main`'s own pushed tree and its dependencies' build scripts
  and proc-macros: code the factory already runs when it builds `main`. The added trust is in
  GitHub's hosted runner image and artifact and OIDC services, which the broker-trust direction
  already trusts for remote verdicts (`bh-c996y0`); no new root.
- **Residuals:** backfill (E15) or a sync step copies runner bytes into the factory's own cache,
  so provenance mixes; rollback is wiping that cache, or keeping runner-backed runs on a separate
  `SCCACHE_DIR`. No cross-host ABI mixing was observed: C objects never crossed (keyed by the
  compiler), proc-macros are not cached by default, and rlibs are linked locally.

## Verdict — **(a) NO-GO · (b) NO-GO · (c) GO · (d) NO-GO**

In short: (b) is feasible but NO-GO *for now*: its gain is small and the factory's own pin bump
is worth more; the withdrawn homelab variant is NO-GO by operator constraint; (c) is GO only as
a seeded, signed snapshot (NO-GO as a live backend); (d) is NO-GO as a switch but its `target/`
snapshot is what (c) should carry.

- **(a) sccache GHA backend, shared: NO-GO.** It cannot count: every candidate on `main` can
  write any predictable key into the one shared scope (E6). `cache-mode: read` on candidate jobs
  (E13) would now confine writers to trusted workflows, but nothing verifies an entry's content,
  so condition 9 still would not count it. It is also barely worth it as advisory: −30 s warm on
  the test leg, ~0 on clippy, +18-71 s cold, ~30 % failed writes, ~250-370 cache entries per leg
  (E3), and a full run gains nothing because rust is off the critical path (E1); a rust +
  stateful run gains at most its 10-30 s margin.
- **(b, withdrawn) homelab Garage S3 shared by factory and runners: NO-GO by operator
  constraint.** The operator will not expose a shared cache from inside the homelab, and the
  evidence agreed independently: runners would need Garage reachable from the internet and a
  credential in a public repository's workflow that runs candidate code, which must be assumed
  leaked (E6); the factory could not be a trusted producer for runners, because bead branches'
  build scripts and tests run as the user who would hold the write key; and with sccache 0.17.0
  the two sides share no key (E5). Not to be revisited in this form.
- **(b) the factory's sccache gains an outbound-only layer of runner builds: feasible, NO-GO for
  now.** (b1) The GHA cache itself is unreadable outside a job (E12), so the runners would have to
  publish elsewhere. (b2) An Actions artifact works with no new credential: 230 MB in ~2 s up and
  ~19 s down (E14); a bucket outside the homelab works too, at the cost of a cloud account. (b3)
  sccache chains a read-only remote level natively since 0.15.0, backfills L0, and with 0.22.0
  starts and builds cold when that level is down (E15); an artifact needs a sync step or a local
  shim, a bucket needs neither. (b4) The gain is small: with 0.22.0 and basedirs the factory hits
  155-173 of 259 runner entries (Rust 68-76 %, C never), saving ~15-40 s of a ~2 min cold
  compile (noisy), and 0 under the factory's 0.17.0 pin (E16, E5). (b5) It turns
  runner-compiled code into factory-executed code, so it needs attested seeds of pushed `main`
  and verification before use (E18). Against that, the factory compiles every tree before any
  runner does, and bumping its own pin to 0.22.0 makes every checkout share the factory's cache
  at 258 of 259 hits, ~45 s instead of ~2 min (E17). Revisit only for a host that is cold and
  downstream of the runners (a new frame or orb), after (c) exists, consuming the same attested
  seed (Recommendation 7).
- **(c) tiered, trusted writers only: GO, in one shape.** A live tier on GHA is NO-GO for the
  same reason as (a): even with `cache-mode: read` on candidate jobs (E13), no entry's content is
  verified. The shape that works is the one condition 9 already describes: a **seeding run of
  `main`'s own tree** builds the cache, a **separate job signs a manifest** of its digest under
  `seed_identity`, and a
  candidate leg **restores by exact key, verifies the digest against the signed manifest from
  the tooling checkout before any candidate code runs**, and then uses it only locally (nothing
  is ever saved back from a candidate run). The run then records `restore-verified` and can
  count. The cache's transport does not matter once the content is verified, so GHA's cache is a
  fine carrier.
- **(d) `LEG_CACHE` on, as today: NO-GO** as a switch, because it turns every remote rust
  verdict advisory (E9). Its mechanism is the fastest one measured (E4: −111 s test compile,
  −60 to −76 s clippy compile, 8-13 s restore), so it is **GO as the content of (c)**: the seeded, signed
  snapshot should be the `target/` snapshot (d) already saves, not a sccache directory.

## Recommendation

A ranked plan. Each step stands on its own; stop after any of them.

1. **Leave `BH_VALIDATE_LEG_CACHE` off, and do not adopt sccache's GHA backend** (E3, E9). No
   change needed; record this verdict on `bh-gdm9u6`.
2. **Declare `cache-mode` in `validate-dispatch.yml` (E13).** `read` at workflow level, so no
   job that runs candidate code can save into `main`'s scope; only a seed workflow (step 4)
   declares `write`. It costs nothing today (`LEG_CACHE` is off), closes the junk-first denial
   of (c) and the `setup-uv` path of E10. A small bead; verify on a probe ref that the existing
   restore steps still work under `read`, and that a **direct save is refused** under `read`: a
   probe step that calls the cache API with the job's own `ACTIONS_RUNTIME_TOKEN` (not through
   an action that honours the mode) must fail with `cache write denied:` and leave no entry.
   That server-side refusal is untested so far (E13) and is what LC.2 relies on.
3. **Bump the factory's sccache pin to 0.22.0 (E17).** The cheapest compile-speed lever on the
   factory: every new worktree and verify checkout becomes a warm build (258 of 259 hits, ~45 s
   instead of ~2 min at 4 jobs); under 0.17.0 each one compiles every Rust crate cold. The pin
   bump may choose a lower floor (E5): Rust basedirs first shipped in 0.20.0, but the factory's
   one shared server needs 0.21.0's per-compile `SCCACHE_BASEDIRS` to honour what
   `rust-env.sh` sets per checkout; only 0.22.0 was measured. With it,
   set `SCCACHE_BASEDIRS_VERBATIM_ENV_DEPS=CARGO_MANIFEST_DIR,CARGO_MANIFEST_PATH` in
   `scripts/rust-env.sh` unless an audit of the dependencies shows no library bakes those paths
   (E16). `.mise.toml` and `rust-env.sh` are product config, so this is its own bead.
4. **Build condition 9's seed manifest for the leg cache (the GO of (c) + (d)).** Suggested
   molecule for `/bh:replan`, not filed here:
   - **Seed workflow** (new, dispatched on `main` only, never with a candidate input): checks
     out `main`'s own tree, runs the two compiling rust leaves (`rust-lint`, `rust-test`) to fill
     `target/` (no `id-token`), saves it by today's exact key (`validate_runner.py cache-key`),
     and uploads a content digest of the saved files (a deterministic tree digest computed by
     the validator's own script) as an artifact. A **second job** with `id-token: write`,
     which never checks out or runs anything, signs a manifest `{key, content digest, tree,
     toolchain, lock}` under its own predicate type and `seed_identity` (ADR section 8;
     distinct from the verdict signer's identity, refused by config otherwise). It is the only
     workflow that declares `cache-mode: write` (step 2).
   - **Leg change** (`validate-dispatch.yml` leg job): before the candidate runs, the tooling
     checkout fetches the signed manifest, verifies it against the pinned trusted root and
     `seed_identity`, restores by exact key, recomputes the content digest of what was restored
     (~1 GB for the test leg) and compares; match →
     `restore-verified`, anything else → delete what was restored and run cold (`none`). Never
     save from a candidate run.
   - **Verifier change:** count `restore-verified` legs whose `manifest_sha256` verifies; keep
     `save` and `restore-unverified` advisory.
   - **Cadence:** a workflow dispatched on `main` builds GitHub's `main`, so a seed reflects the
     last **pushed** `main`; with pushes held until a release, seeds refresh at release pushes.
     A candidate whose `Cargo.lock` or toolchain differs from the seed's misses the exact key and
     runs cold, which is valid. Evidence that this is rare: since `v0.52.0`, the only commits
     touching `Cargo.lock` are the five `bump:` commits (15a835e31, 2b17c379f, e6e5251c4,
     504948ebf, c8a9e4e04) of 98 on `main`, and `rust-toolchain.toml` has not changed since
     2026-12-02 (b55bd2563). So the key changes once per release, at the bump; a seed refreshed
     at that release's push matches every candidate until the next local bump, and candidates
     between a local bump and its push run cold. Two snapshots per seed (~0.5 + ~1.0 GB) fit
     the 10 GB budget with room for the uv caches.
   - **Expected gain, per run shape (E1):** the test leg drops by ~98 s net (E4), so
     - *rust only:* wall from ~460 s to ~360 s (the test leg sets it; clippy, ~210-260 s, is
       next);
     - *rust + stateful:* ~10-30 s, because the slowest stateful shard was only 31 s and 10 s
       behind the test leg (50684896980, 50687154760) and takes over as the long pole;
     - *full:* nothing; the slowest integration shard (~540-745 s) decides it.
     Not in these figures: the manifest verification (recomputing the digest of ~1 GB restored
     plus a signature check, unmeasured), and cargo's file-mtime ordering: cargo judges workspace
     (path) crates fresh by comparing source mtimes against the restored fingerprints, so a seed
     several commits behind the candidate (seeds refresh only at release pushes) can rebuild
     more workspace crates than E4's probe did, where the snapshot was one edit behind.
   - **Residual, stated:** a restored `target/` carries cargo's incremental state from the seed;
     an incremental-compilation bug could differ from a cold build. A seed is `main`'s own
     trusted tree, so this is an accuracy risk, not a poisoning path. If the operator wants it
     gone, set `CARGO_INCREMENTAL=0` for seed and legs and accept a smaller gain (the sccache
     numbers of E3 and E5 bound it from below).
5. **Interim, if speed is wanted before step 4: advisory-only shadow runs.** A small workflow
   change could turn `LEG_CACHE` on for `purpose: shadow` dispatches only (the workflow already
   keeps `gate` and `shadow` runs apart), while gate runs keep `none`. This gives early signal
   without touching any counting run; it does not shorten a gate.
6. **Fallback rule for every cache path:** a restore failure, a verification failure or an
   unreachable store makes the leg run cold and record `none`, never red. For a single-backend
   sccache, start the server in a guard step and leave `RUSTC_WRAPPER` unset if it does not start
   (E7); a 0.22.0 multi-level chain with the default `l0` policy already starts and builds cold
   when a slower level is down (E15).
7. **Option (b), later and only where it pays: a pulled layer for cold hosts.** Not for the
   factory now (Verdict (b)): step 3 gives it more for less. If a host appears that is cold and
   downstream of the runners (a new frame or orb), give it a read-only lower tier built from
   **attested seeds of pushed `main`** only (proposed LC.6), outbound only:
   - the step-4 seed workflow also builds with sccache 0.22.0 and uploads the cache directory as
     an artifact, and its signing job attests that artifact's digest;
   - the host selects the newest run of that seed workflow file whose commit is on its own
     `main`, downloads it (`gh run download`, ~19 s for ~230 MB), runs `gh attestation verify
     --signer-workflow <seed workflow> --source-ref refs/heads/main --deny-self-hosted-runners`
     (untested: no attestation was produced or verified in this spike, E18),
     and only then exposes it, read-only, as a lower level (a local shim, or a sync into a
     separate `SCCACHE_DIR` used only for such runs); a bucket outside the homelab with
     OIDC-restricted writes and anonymous reads is the native alternative (`disk,s3`, E15);
   - both sides use the same `--remap-path-prefix` `RUSTFLAGS` only if the extra ~7 % of hits
     (E16) is worth changing the gate's compile command; plain basedirs already give 155 of 259;
   - the host never writes back, never reads a `validate-dispatch` or candidate run's output, and
     a run that used an unverified layer is advisory.
   The factory must never be a writer for runners: it runs untrusted bead code under the same
   user, and it has no OIDC identity to sign a seed (only Amendment BT.5's insecure `authority:
   trusted` could accept it, and this spike recommends against extending BT.5 to cache modes,
   below).
8. **Bigger lever, outside this spike: setup time.** `validate-setup` costs 96-134 s on every job
   of every key, of which building git 2.55.0 from source is ~56 s (E2). A pinned, prebuilt git
   (or skipping it for keys that do not need oracle-corpus parity) would save more wall clock on
   every full run than any rust cache can. Worth its own bead.
9. **Follow-up on E10** (the release build restoring `setup-uv` caches from `main`'s scope,
   which candidates can write): step 2 closes the write side; still worth a small bead to check
   whether `uv` re-verifies cached artifacts, and otherwise to turn `enable-cache` off for the
   release build. Not tested here.

### Proposed trust-ADR text (only if step 4 is approved)

To be appended to `docs/design/remote-verdict-trust-adr.md` as an amendment; it narrows nothing
above it and adds no new trust root.

> ## Amendment LC (proposed 2026-12-20) — the seeded leg cache
>
> **Bead:** `bh-64mw8a` · **Molecule:** `bh-en19rc` · **Amends:** section 1 condition 9 (adds
> the seeding procedure it presupposes), section 6 (`cache` field), section 8 (`seed_identity`).
>
> **LC.1 What may be seeded.** Only a run of the seed workflow, dispatched on `refs/heads/main`
> with no candidate input, building the tree it checked out, may produce a seed. Its build job
> holds no `id-token`; a separate signing job that checks out and runs nothing signs a manifest
> `{cache_key, content_digest, tree, toolchain_digest, lock_digest}` under `seed_identity` and the
> seed predicate type. `seed_identity` equal to `identity` stays refused. The seed workflow is
> the only workflow that declares `cache-mode: write`.
>
> **LC.2 What a candidate leg may do.** Restore by exact key only; verify the manifest's
> signature and identity, and recompute the restored content's digest, from the tooling checkout
> before any candidate code runs; on success record `restore-verified` with `manifest_sha256`; on
> any failure delete the restored content and run cold with `none`. A candidate run never saves a
> cache, in any mode, and this is enforced by the token: every job that runs candidate code runs
> under `cache-mode: read` (or `none`). A live shared compile cache (sccache on GHA, S3, or any
> store a candidate job can write) is never `restore-verified`, whatever its client
> configuration.
>
> **LC.3 What counts.** The verifier counts `none` and `restore-verified` only. `save` and
> `restore-unverified` stay advisory. This holds under `authority: signed` and under Amendment
> BT.5's `authority: trusted`: the cache condition protects one candidate's verdict from another
> candidate's code, which is a correctness check, not an authenticity check, so BT.5 does not
> waive it. An operator who wants unverified caches to count must say so in a separate, global,
> default-off `accept_unverified_cache` setting that warns like BT.5 does.
>
> **LC.4 Residual risk, stated plainly.** A restored seed carries cargo's incremental state from
> `main`'s build; a compiler or cargo incremental bug could make a warm build differ from a cold
> one. The seed is trusted code, so this is an accuracy risk, not a poisoning path; a cold run
> of the same tree (`none`) remains the tie-breaker.
>
> **LC.5 Rollback.** Stop dispatching the seed workflow, or remove `seed_identity`: every leg
> runs cold and records `none`, and every host of LC.6 drops its pulled layer, as before this
> amendment.
>
> **LC.6 Hosts outside GitHub (proposed with revision 2).** The factory or a frame may read a
> seed only as a read-only lower tier of its own compile cache, pulled over its own outbound
> connection, and only after verifying the seed's attestation under `seed_identity` (signer
> workflow = the seed workflow, source ref `refs/heads/main`, GitHub-hosted runner). It never
> reads the output of a `validate-dispatch` run, a candidate run or another host, and never
> writes back. A local verdict produced with an unverified layer is advisory. No host outside
> GitHub ever produces a seed for the runners.

### Probe refs and Actions runs used

- Production runs read (read-only): 50679636198, 50681087625 (post-split, rust only);
  50684896980, 50687154760 (rust + stateful), 50688442608 (full); 50673276239, 50675446214
  (pre-split).
- Probe runs: 50681589483, 50682240928, 50682999141, 50684044643, all on
  `refs/heads/bh/validate/sccache-probe-bh-64mw8a` (probe commits 993c7d5f6, 742d20c4c,
  fe85a1da7, 7c96f8c2b).
- Created: that one ref. Deleted after the runs: the ref and all 1,507 of its cache entries.
- Round 2 probe runs: **50688706284** (commit 7a4914bcb, plain) and **50690171199** (commit
  6ae06bed2, path remap), both on `refs/heads/bh/validate/sccache-pull-bh-64mw8a`, each with
  `cache-mode: none` (no Actions cache entry created). Deleted after the runs: the ref and both
  one-day artifacts (17391741572, 17391523665).
- Factory side, round 2: a separate sccache 0.22.0 binary and every cache directory, target
  directory and second checkout under a scratch directory outside the worktree, server port
  4299; removed after the measurements.
- Not touched: repository settings and variables (`BH_VALIDATE_LEG_CACHE` included), secrets,
  environments, trusted pins, the validator digest allow-list, fleet config, `main`, tags, the
  factory's own sccache install (0.17.0), directory and server. No cloud credential was created.
