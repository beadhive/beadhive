# Spike `bh-64mw8a` — a shared Rust compile cache for validation runs: speed, trust and cost

**Bead:** `bh-64mw8a` · **Seat:** `dev/sccache` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-gdm9u6` (GO/NO-GO on a shared sccache for validation runs), under
molecule `bh-en19rc`; related to the broker-trust direction (`bh-0wkdo2`, spike `bh-c996y0`,
decision `bh-c1a5t4`) and the remote-verdict trust ADR, section 1, condition 9.

## Question

Can a shared Rust compile cache make GitHub validation of the `rust` key faster **without letting
a cache decide a verdict**, and if so, which shape? Four options are judged, each GO or NO-GO:

- **(a)** sccache's GitHub Actions cache backend, shared by every runner. Every
  `validate-dispatch` run executes on the default branch, so all runs share one cache scope.
- **(b)** an S3-compatible backend (the hive's Garage, which holds the Dolt remotes) shared by the
  factory and the runners.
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
3. **Factory-side local measurement** (option b's local half). In this bead's worktree, with a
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

All probe results are untrusted measurements: nothing signed, nothing ingested, no verdict.

## Evidence

### E1 — After the split, rust is no longer the full run's long pole

Job durations (seconds; start offsets are all ~15 s after the run is created):

| Run | fmt (1) | clippy (2) | test (3) | bd-client (4) | deny (5) | run wall |
|---|---|---|---|---|---|---|
| 50679636198 (post-split, rust only) | 144 | 219 | **402** | 179 | 147 | 462 |
| 50681087625 (post-split, rust only) | 121 | 261 | **401** | 163 | 142 | 458 |

Pre-split, `rust-1-of-1` ran 579 s and 565 s while the slowest shard of the same full runs ran
540 s (`integration-4-of-8`, 50673276239) and 555 s (`integration-6-of-8`, 50675446214); those
runs took 631 s and 626 s. The integration and stateful shards are unchanged by the split, so in
a **full** run the critical path is now the slowest integration shard (~540-555 s), and the
slowest rust leg (~400 s) has ~140-150 s of slack. **A faster rust leg does not shorten a full
run at all.** It shortens only runs whose keys are rust alone (both post-split runs were), where
the test leg (~400 s) sets the wall clock: plan ~12 s, test leg ~400 s, legs-verdict ~16 s,
attest ~20 s.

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
compile cache (Recommendation, item 6).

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

### E5 — Option (b), local half: the factory's warm sccache is fast, but shares no key with the runners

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
across worktrees. sccache **v0.22.0** (released 2026-12-19) strips basedirs from Rust arguments,
env-deps, `CARGO_*` values and `cwd` (`rust.rs`, `strip_basedirs_os`, `cargo_build_root_basedir`);
*not tested here*.

### E6 — Who can write a GitHub Actions cache entry, and what sccache's knobs do

- **Every job holds a cache-write capability for its ref's scope.** `ACTIONS_RUNTIME_TOKEN` is
  the job's cache credential; the threat table already records that candidate code holds it
  (`bh-qpxui` E10 row 2; ADR section 1, condition 9). `sccache-action` makes that explicit: it
  `core.exportVariable`s `ACTIONS_RUNTIME_TOKEN` and `ACTIONS_RESULTS_URL` into `GITHUB_ENV`
  (`src/setup.ts:70-80` at fc920bf), so every later step, the candidate's `build.rs`, proc-macros
  and tests included, has it in its environment. The rust legs run unfenced on the bare runner
  (`FENCE_NOT_APPLICABLE_KEYS` includes `rust`), where the runner user has passwordless sudo.
- **`SCCACHE_GHA_RW_MODE=READ_ONLY` is client configuration, not a capability.** It stops
  sccache from writing; it does not stop the candidate's code from calling the cache API with the
  token it holds.
- **Scope.** Entries saved by a run on `refs/heads/main` are readable by runs on every ref; a run
  on another ref writes only to its own scope. Every `validate-dispatch` run is on `main`, so
  every candidate writes into the one scope every other run reads (ADR condition 9's own
  statement of the problem).
- **Entries are immutable and keys are predictable.** The first writer of a key wins until the
  entry is evicted (7 days unused, or LRU when over 10 GB). Dependency keys are deterministic
  (E5: the same 306 keys recurred across namespaces) and computable by anyone with the same
  toolchain, and dependency objects are exactly what a warm run reuses.
- **S3 is different.** `SCCACHE_S3_NO_CREDENTIALS=true` reads a public bucket anonymously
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
and (2) every writer is trusted. On GHA (1) cannot hold for a job that runs candidate code (E6).

| Option | Who can write | Who reads | Poisoning path | What would make a cached run count |
|---|---|---|---|---|
| (a) sccache, GHA backend | every job of every dispatch (all on `main`), through the runtime token sccache-action exports to every step | every run on every ref, release tag runs included if they enabled it | a candidate writes a predictable dependency key first; entries are immutable, so it persists until evicted and every later candidate (and anything else reading `main`'s scope) links it: cross-candidate false green or red | nothing: no per-entry verification exists, so it stays advisory |
| (b) sccache, Garage S3, factory + runners | the factory (bead build scripts and tests run as the user holding the key) and any runner given a write key | runners with a read key (or anonymous read) and the factory | any bead's `build.rs` on the factory, or any candidate on a runner holding a key, writes any key; a key in a public repository's workflow must be assumed exfiltrated | only a write key held by a trusted seeder alone, with anonymous read for runners; still no per-entry proof, so condition 9 would need a new rule |
| (c) tiered, as a seeded signed snapshot | the seed workflow on `main`'s own tree; nothing else is ever trusted | candidate legs, read-only by construction (they verify and never save) | a candidate can still save junk under a seed key on GHA, but the leg's verification against the signed manifest rejects it and runs cold; if the junk claims the key before the seed does (entries are immutable), the seed cannot save and every leg runs cold: a denial of the warm path, never a false verdict | already written: condition 9's `restore-verified` |
| (d) `LEG_CACHE` on, as today | the first leg to miss on a key (any candidate) | every later leg with that exact key | the first candidate after a `Cargo.lock` or toolchain change seeds `target/` for everyone | nothing as it stands; with a signed seed it becomes (c) |

Cost and limits:

- **GHA cache:** 10 GB per repository, entries evicted after 7 days unused or least recently
  used beyond the limit. Measured footprints: sccache ~250-370 entries and ~280 MB per cold pair
  of legs; `target/` snapshots ~0.5 GB (clippy) and ~1.0 GB (test). No egress charge to the
  hive; the probe briefly took the repository to 7.08 GB.
- **S3 egress (b):** a warm test leg reads roughly the size of its hits, ~230 MB (E5's cold
  cache for the test compile was 232 MB), plus clippy's share; every runner download would leave
  through the factory's uplink. Twenty dispatches a day would be ~5-10 GB a day.
- **Secret exposure:** (a), (c) and (d) need no secret. (b) needs a credential in a public
  repository's workflow that runs candidate code; treat it as public.
- **Cache unreachable:** `actions/cache` fails open (the step is `continue-on-error`), but
  today a restore that failed partway records `restore-unverified`, which is advisory, because it
  may have left files behind. Under the proposal (Amendment LC.2) the leg deletes whatever was
  restored and records `none`, so an outage costs speed, never the proof. sccache fails
  **closed** at server start (E7) unless guarded.

## Verdict — **(a) NO-GO · (b) NO-GO · (c) GO · (d) NO-GO**

In short: (b) is NO-GO *for now*; (c) is GO only as a seeded, signed snapshot (NO-GO as a live
read-only backend); (d) is NO-GO as a switch but its `target/` snapshot is what (c) should carry.

- **(a) sccache GHA backend, shared: NO-GO.** It cannot count: every candidate on `main` can
  write any predictable key into the one shared scope, and read-only mode is configuration, not a
  capability (E6). It is also barely worth it as advisory: −30 s warm on the test leg, ~0 on
  clippy, +18-71 s cold, ~30 % failed writes, ~250-370 cache entries per leg (E3), and a full
  run gains nothing because rust is off the critical path (E1).
- **(b) Garage S3 shared by factory and runners: NO-GO for now.** Runners would need Garage
  reachable from the internet and a credential in a public repository's workflow that runs
  candidate code (E6). The factory is not a trusted producer: bead branches' build scripts and
  tests run as the same user that would hold the write key. And with sccache 0.17.0 the factory
  and the runners share **no** keys (E5: 0 of 291), so the shared tier would not even hit until
  sccache ≥ 0.22 and aligned `CARGO_HOME` and checkout roots. Revisit only after (c) lands, the
  sccache pin moves to ≥ 0.22, and the operator offers a read-only, anonymous endpoint.
- **(c) tiered, trusted writers only: GO, in one shape.** A live tier on GHA is NO-GO for the
  same reason as (a): no job that runs candidate code can be read-only there. The shape that
  works is the one condition 9 already describes: a **seeding run of `main`'s own tree** builds
  the cache, a **separate job signs a manifest** of its digest under `seed_identity`, and a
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
2. **Build condition 9's seed manifest for the leg cache (the GO of (c) + (d)).** Suggested
   molecule for `/bh:replan`, not filed here:
   - **Seed workflow** (new, dispatched on `main` only, never with a candidate input): checks
     out `main`'s own tree, runs the two compiling rust leaves (`rust-lint`, `rust-test`) to fill
     `target/` (no `id-token`), saves it by today's exact key (`validate_runner.py cache-key`),
     and uploads a content digest of the saved files (a deterministic tree digest computed by
     the validator's own script) as an artifact. A **second job** with `id-token: write`,
     which never checks out or runs anything, signs a manifest `{key, content digest, tree,
     toolchain, lock}` under its own predicate type and `seed_identity` (ADR section 8;
     distinct from the verdict signer's identity, refused by config otherwise).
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
     runs cold, which is valid. Two snapshots per seed (~0.5 + ~1.0 GB) fit the 10 GB budget with
     room for the uv caches.
   - **Expected gain:** a rust-only run's test leg from ~400 s to ~300 s (E4: −98 s net), so its
     wall from ~460 s to ~360 s. A full run is unchanged (E1); the integration shards decide it.
   - **Residual, stated:** a restored `target/` carries cargo's incremental state from the seed;
     an incremental-compilation bug could differ from a cold build. A seed is `main`'s own
     trusted tree, so this is an accuracy risk, not a poisoning path. If the operator wants it
     gone, set `CARGO_INCREMENTAL=0` for seed and legs and accept a smaller gain (the sccache
     numbers of E3 and E5 bound it from below).
3. **Interim, if speed is wanted before step 2: advisory-only shadow runs.** A small workflow
   change could turn `LEG_CACHE` on for `purpose: shadow` dispatches only (the workflow already
   keeps `gate` and `shadow` runs apart), while gate runs keep `none`. This gives early signal
   without touching any counting run; it does not shorten a gate.
4. **Fallback rule for every cache path:** a restore failure, a verification failure or an
   unreachable store makes the leg run cold and record `none`, never red. For any sccache use,
   start the server in a guard step and leave `RUSTC_WRAPPER` unset if it does not start (E7).
5. **Factory sharing later, as a reader only.** After step 2, the factory could read the same
   signed snapshot (verify, then use as a read-only lower tier with sccache's multilevel cache or
   as a `target/` seed). It must never be a writer for runners: it runs untrusted bead code under
   the same user, and it has no OIDC identity to sign a seed (only Amendment BT.5's insecure
   `authority: trusted` could accept it, and this spike recommends against extending BT.5 to cache
   modes, below). For sccache, bump the factory pin to ≥ 0.22 first (E5) and measure the
   cross-path hit rate before building anything.
6. **Bigger lever, outside this spike: setup time.** `validate-setup` costs 96-134 s on every job
   of every key, of which building git 2.55.0 from source is ~56 s (E2). A pinned, prebuilt git
   (or skipping it for keys that do not need oracle-corpus parity) would save more wall clock on
   every full run than any rust cache can. Worth its own bead.
7. **Follow-up on E10** (the release build restoring `setup-uv` caches from `main`'s scope,
   which candidates can write): worth a small bead to check whether `uv` re-verifies cached
   artifacts, and otherwise to turn `enable-cache` off for the release build. Not tested here.

### Proposed trust-ADR text (only if step 2 is approved)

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
> seed predicate type. `seed_identity` equal to `identity` stays refused.
>
> **LC.2 What a candidate leg may do.** Restore by exact key only; verify the manifest's
> signature and identity, and recompute the restored content's digest, from the tooling checkout
> before any candidate code runs; on success record `restore-verified` with `manifest_sha256`; on
> any failure delete the restored content and run cold with `none`. A candidate run never saves a
> cache, in any mode. A live shared compile cache (sccache on GHA, S3, or any store a candidate
> job can write) is never `restore-verified`, whatever its client configuration.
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
> runs cold and records `none`, as before this amendment.

### Probe refs and Actions runs used

- Production runs read (read-only): 50679636198, 50681087625 (post-split); 50673276239,
  50675446214 (pre-split).
- Probe runs: 50681589483, 50682240928, 50682999141, 50684044643, all on
  `refs/heads/bh/validate/sccache-probe-bh-64mw8a` (probe commits 993c7d5f6, 742d20c4c,
  fe85a1da7, 7c96f8c2b).
- Created: that one ref. Deleted after the runs: the ref and all 1,507 of its cache entries.
- Not touched: repository settings and variables (`BH_VALIDATE_LEG_CACHE` included), secrets,
  environments, trusted pins, the validator digest allow-list, fleet config, `main`, tags, the
  factory's own sccache directory and server.
