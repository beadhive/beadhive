# Spike `bh-dv4eo` — is a GitHub Actions round trip competitive per attest key?

**Bead:** `bh-dv4eo` · **Seat:** `dev/ghawalls` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-9isos` (DECISION: remote attest-key offload), under epic `bh-wjscr`.
**Read by:** the advisory GitHub Actions lane `bh-ggzzgt`. Its validate-workflow bead `bh-d0q7vs`
takes the request file, concurrency, checkouts, cache plan and shard counts (Recommendation items
1, 2, 4, 5 and 7). Its correlate/fetch bead `bh-ggzzgt.5` takes the ref strategy, correlation and
fetch (items 1–4 and 6). Builds on `bh-q442v`
([bh-q442v-gh-runner-capability.md](bh-q442v-gh-runner-capability.md)).

Results are **advisory**. The Verdict below is this spike's timing finding only. It is not the
epic's GO/NO-GO, which belongs to the DECISION bead `bh-9isos`; this spike does not touch it.

## Question

Can a validation key be run on a free GitHub-hosted runner as one call (push the candidate,
dispatch, find the run, wait, fetch a verdict JSON) fast enough to compete with the factory,
and in what shape? Specifically:

1. **Ref and dispatch.** Can `workflow_dispatch` / `gh workflow run --ref` target a non-branch ref
   such as `refs/bh/validate/<id>`? If not, what does production need, given that a dispatch
   workflow is looked up on the default branch: a trusted default-branch workflow with a `sha`
   input, or a temporary branch?
2. **Run-id discovery.** Does `gh workflow run` print the run, or is a correlation id in the run
   name plus `gh run list` polling needed?
3. **Per-key walls.** For every attest key: the wall cold, then warm (cached toolchain, git build,
   uv cache, Rust), with checkout, setup and test time separated, and the cache hits attributed.
4. **Sharding.** `stateful` at 1, 4 and 8 shards with pytest-split durations and xdist inside each
   shard, with the JUnit counts reconciled against the collected total. `integration` too.
5. **Limits.** The Free plan's 20 concurrent jobs against a full fan-out plus shards.

It does **not** ask whether a remote verdict can count as an attestation (`bh-qpxui`, `bh-buazy`,
`bh-9isos`), how Gitea `act_runner` compares (`bh-uf4cd`), or whether the runner can run the keys
at all (settled by `bh-q442v`). It changes no product code, no tests and nothing on `main`.

## Method

**Prototype, kept in [`artifacts/bh-dv4eo/`](artifacts/bh-dv4eo/).** Bash carried in `.py` files
for the reason `bh-q442v` gives (the path-ownership map covers `docs/spikes/*.py` and `*.yaml`,
not `*.sh` / `*.yml`); the `.py` carriers run their bash body unchanged.

| File | Role |
|---|---|
| `dv4eo-roundtrip.yaml` | the workflow: `push` (paths-filtered to its own files) and `workflow_dispatch` (inputs `corr`, `mode`, `keys`, `shards`, `max_parallel`, `sha`); a `plan` job builds the key matrix; one key job per key or shard; `concurrency` per correlation id |
| `plan.py` | dispatch inputs → matrix; one job per shard per shard count, plus one `collect` job per sharded key; ordered longest-first by estimated warm job span (changed after the runs, which used input order; Recommendation item 7) |
| `setup_runner.py` | the `bh-q442v` pins (sha256 on every download) plus bubblewrap, made cache-aware: a warm job reuses the downloads, the `.deb`, npm's cache and a `DESTDIR` build of git 2.55.0 |
| `run_key.py` | runs one key or shard and writes the verdict (below) |
| `split_durations.py` | turns the tree's `tests/harness/test_durations.json` into pytest-split's format |
| `verdict.py` | the verdict JSON, with vacuity checked per pytest sub-run |
| `roundtrip.py` | the client: the shell function `bh_gha_validate` (push, dispatch, discover, wait, fetch, verify) |
| `analyze.py` | the tables: job and step timings from the Actions API, local walls from manifests, shard reconciliation and disjointness |
| `dv4eo-dispatch-probe.yaml` | a one-job, dispatch-only workflow for the registration question (E7) |

**The key command.** An unsharded job runs `just attest-<key>`, the command `check-all-native`
loops over. Its `cmd_hash` (sha256 of the command, first 16 hex, as `validation_records`
computes it) therefore equals the local manifests' hash for the same key: `b0908bfd4c07f4d7` for
`stateful`, `a00230144882db2d` for `hq-storage`, and so on. Runner environment as in `bh-q442v`:
4 vCPU, `BH_GRANT_CPUS=4`, `GITHUB_ACTIONS` and `CI` removed, `NO_COLOR=1`,
`OTEL_SDK_DISABLED=true`, one `UV_CACHE_DIR`, `TMPDIR=/tmp/dv4eo-tmp`, git 2.55.0, the bubblewrap
fence enabled with `bh-q442v`'s `fence.py sysctl` (unchanged). Pants is out of scope; the probe-only
launcher binary is placed as in `bh-q442v` E7.

**Shards.** A sharded job expands the key's recipe with `just --dry-run` (recursing into
`just <recipe>` lines), runs the lines in order under `sh -cu`, and appends to the one
`scripts/pytest_with_report.py` line:
`-p pytest_split.plugin --splits N --group G --splitting-algorithm least_duration --durations-path <file>`.
It fails closed unless exactly one such line exists (`run_key.py`). xdist keeps running inside the
shard (`-n 4`). Two choices keep the shard faithful to the lane:

- The arguments go on the lane's own command line, **not** `PYTEST_ADDOPTS`. The suite starts
  nested pytest runs that inherit the environment (`tests/test_data_read_guard.py:93`,
  `tests/test_workspace_native_gate.py:303`, `tests/test_oracle_corpus.py:367`, and others), and an
  inherited `--splits` would split their collections too.
- pytest-split 0.11.0 (MIT, wheel sha256 `899d7c0f…f382`) is unpacked **without** its dist-info
  into `/opt/bh-dv4eo/pyextra`. It registers no `pytest11` entry point, so it loads only through
  that `-p`, and the collection prefilter's installed-plugin digest is unchanged.

**Durations.** They come from the tree's own `tests/harness/test_durations.json`, which
`scripts/refresh_test_durations.py` writes from the FACTORY's validation JUnit (the median per
test over the newest full-lane reports). `split_durations.py` maps each `classname::name` key back
to a node id by inverting `harness.duration_order.junit_key`. It mapped 22548 of 22552 keys, and
19458 of the 19996 collected `stateful` items have a duration (97.3%); pytest-split gives the
other 538 the mean. No runner-measured durations were used. To check that the split used the
durations, `LeastDurationAlgorithm` was rerun offline on the 19996 node ids the collect job
printed. It reproduced the observed group sizes exactly (4 × 4999; 2499, 2499, 2498, 2499, 2500,
2501, 2500, 2500), with 1018 s (4 shards) and 509 s (8 shards) of factory-time per group.

**Reconciliation.** Every sharded set has a `collect` job. It runs the same expanded lines with
`--collect-only -q` (xdist steps aside under `--collect-only`) and parses
`<selected>/<total> tests collected (<deselected> deselected)`. A set **reconciles** when its
groups are exactly `1..N`, the JUnit case counts sum to the selected count, no shard is vacuous,
and the shards' `classname::name` sets (`junit-keys.txt.gz`) are pairwise disjoint
(`analyze.py remote`'s reconciliation, `analyze.py disjoint`). The JUnit files are **not merged**:
each shard's case count comes from its own verdict, and the per-shard key lists stand in for a
merged report when checking for duplicates and gaps.

**Verdict and vacuity.** `verdict.py` tallies every JUnit report file separately (one per pytest
invocation), so a key or shard is `vacuous` if **any** of its pytest sub-runs has no cases or
skipped all of them. This addresses the `bh-q442v` reviewer nit (`summarize_junit.py:54` checked
the whole key). A pytest key or shard with no report at all is also vacuous. The job then exits 3.

**Cold and warm.** Cold restores nothing. In the cold run, the `docs` job saved the tools, git
and uv caches right after setup, before its key ran, and the `rust` job saved the Rust cache after
its key, because that cache needs the built `target/`. Warm restores all four. Each job records
`actions/cache/restore`'s `cache-hit` and each setup phase's own hit or miss in its verdict.

**Local walls.** These come from the main clone's recorded manifests only, read-only, with no
local gate run: `analyze.py local <out> <git_dir> 2026-12-11` over
`.git/bh/validation/runs/*/manifest.json`, for every completed green `just attest-<key>` started
since 2026-12-11 (`finished_at - started_at`). The cut-off is there because the suite grew under
an unchanged command. `stateful` (`cmd_hash` `b0908bfd4c07f4d7`) went from 16.8k–17.1k tests on
12-01 to 19.8k–20.4k from 12-11, and its daily median rose from 352 s to 454 s (12-11) and 469 s
(12-12). `integration` (`78234c2b0124c2f2`) went from 598 to 651 tests. A window from 12-01
therefore mixed suites of different sizes and understated the long keys (the first round of this
doc quoted 399 s for `stateful`). The remote runs collected 19996 `stateful` and 651
`integration` cases, so 12-11 onward is the comparable window. Cross-check by test count instead
of date: `stateful` runs with 19.7k–20.4k tests give 455 s (p10–p90 366–487, n 83; the latest
five 481–535 s), and `integration` runs with 650–651 tests give 940 s (n 4). The epic's 10-05
walls (`stateful` 543 s at 9.6k tests, `integration` 260 s) are superseded by the same growth:
same command hashes, and at 10-03..10-06 the manifests show 9.3k–9.8k `stateful` and 74–157
`integration` tests. The factory runs 16 workers for `stateful` and up to 24 for `integration`, on
a shared, loaded host.

**Runs** (all on `spike/gha-probe`, x86_64 `ubuntu-24.04`, image `ubuntu24/20261129.29.1`):

| Run | Trigger | What | Span |
|---|---|---|---|
| [49051847187](https://github.com/beadhive/beadhive/actions/runs/49051847187) | push (`ac3395623`) | **cold**: 11 keys | 2407 s |
| [49052137471](https://github.com/beadhive/beadhive/actions/runs/49052137471) | dispatch | **warm**: 11 keys | 2267 s |
| [49052605844](https://github.com/beadhive/beadhive/actions/runs/49052605844) | dispatch | warm `stateful` at 1, 4, 8 shards + collect (14 jobs, one run) | 884 s |
| [49053194430](https://github.com/beadhive/beadhive/actions/runs/49053194430) | dispatch | warm `integration` at 4, 8 shards + collect, plus `docs` | 782 s |
| [49051879321](https://github.com/beadhive/beadhive/actions/runs/49051879321) | dispatch | the first dispatch on a non-default branch (`unit`) | — |
| [49054534587](https://github.com/beadhive/beadhive/actions/runs/49054534587) | dispatch | `sha` input = a commit reachable only from `refs/pull/172/merge`. **FAILED**: the checkout by sha worked, then `plan.py` was missing from that tree (`can't open file …/plan.py`, exit 2) and the key job was skipped (E6) | — (plan job 6 s) |
| 49052487525, 49052565926 | dispatch | cancelled at once: an empty, then a whitespace `keys` input fell back to all keys (`plan.py` now takes `none`) | — |

Every push was a fast-forward of `spike/gha-probe` alone with an explicit refspec, through the
`pre-push` hook (`bh-fence`, `main-gate`), never `--no-verify`. The first push added a `paths:`
filter to `bh-q442v`'s `gha-probe.yml` on that branch only, so later pushes do not rerun its
20-job matrix. It was too late for one run: `bh-qpxui`'s push at 01:28Z (`ff2ef8f26`) had already
rerun it (run 49051258427, not mine, not cancelled).

## Evidence

### E1. Per-key walls: local, remote cold, remote warm

"Wall" is the key command alone (the verdict's `wall_s`). The **job** is the job's whole span,
from runner start to completion. Overhead is job minus wall. The CPU model is per job, and it
varies (`bh-q442v` E1).

| Key | Local wall s since 12-11: median (p10–p90, n) | Remote cold: wall / job / overhead | Remote warm: wall / job / overhead | CPU cold / warm | Result (cold / warm) |
|---|---|---|---|---|---|
| `docs` | 20 (18–28, 62) | 6.5 / 169 / 163 | 6.1 / 62 / 56 | 6975P-C / 6975P-C | pass / pass |
| `unit` | 3.4 (2.7–7.3, 115) | 3.4 / 122 / 119 | 3.4 / 36 / 33 | EPYC 7763 / EPYC 7763 | pass / pass |
| `stateful` | **461** (367–489, 70) | 684 / 826 / 142 | 668 / 718 / 50 | 6975P-C / 6975P-C | fail (10) / fail (9): host couplings, E5 |
| `root-composition` | 159 (151–278, 82) | 99 / 185 / 86 | 159 / 199 / 40 | EPYC 9V45 / Xeon 8573C | fail (2) / fail (2): `bh-q442v` E5g |
| `integration` | **993** (823–1015, 3) | 2275 / 2394 / 119 | 2221 / 2253 / 32 | EPYC 7763 / EPYC 7763 | pass 646/651, 5 skips / same |
| `architecture-contracts` | 53 (47–66, 103) | 39 / 171 / 132 | 41 / 81 / 40 | Xeon 8573C / Xeon 8370C | fail / fail: host config, `bh-q442v` E5c |
| `packages` | 65 (61–105, 66) | 36 / 180 / 144 | 35 / 75 / 40 | 6975P-C / 6975P-C | pass / pass |
| `bd-cli` | 52 (42–68, 66) | 53 / 176 / 123 | 36 / 88 / 53 | EPYC 7763 / 6975P-C | pass / pass |
| `hq-storage` | 31 (21–40, 66) | 9.9 / 158 / 148 | 10 / 60 / 50 | 6975P-C / 6975P-C | pass / pass |
| `rust` | 87 (43–118, 55) | 50 / 171 / 121 | 22 / 62 / 40 | EPYC 9V45 / EPYC 7763 | pass / pass |
| `demos` | 188 (185–195, 3) | 95 / 221 / 126 | 92 / 134 / 42 | EPYC 7763 / EPYC 7763 | pass / pass |

- Warm saves 80–110 s of **setup per job** and changes **no key's test wall**, with one
  exception: `rust` drops from 50 s to 22 s with a warm `target/`. The other differences track the
  CPU model (`root-composition` 99 s on an EPYC 9V45 and 159 s on a Xeon 8573C; `bd-cli` 53 s and
  36 s).
- **Unsharded, the two long keys lose badly**: `stateful` 668–831 s against 461 s locally
  (1.4–1.8×), and `integration` 2221–2275 s against 993 s (2.2–2.3×). A 4-vCPU runner cannot
  match 16–24 local workers. Every other key is at or below its local median (`bd-cli` cold
  53 s against 52 s is level), but each pays at least ~35 s of warm job overhead. `integration`
  and `demos` ran green locally only 3 times since 12-11; the test-count filter gives
  `integration` 940 s (n 4, Method).
- Failures repeat `bh-q442v`'s host couplings, not caching. Cold `stateful` adds 2 intermittent
  `tests/test_oracle_anticheat.py` failures (`FileNotFoundError: 'maintenance.lock'` in an `rmtree`
  racing git's background maintenance). Warm adds the known intermittent
  `test_work.py::test_leaf_landed_on_main_proof_refuses_broken_provenance[nonancestor]`
  (`bh-q442v` E5f). The 8 host-coupled tests fail in every sample.
- Every key job of every run reported `fence.state=fenced` where the key has a fenced leg (sysctl
  mechanism), and `n/a(no-hermetic-leg)` for `docs`, `unit`, `architecture-contracts` and `rust`.

### E2. Remote overhead breakdown

**Server side, per key job** (job step timings from the Actions API, seconds; median, with the
range in brackets, over the 11 key jobs of each run):

| Phase | Cold (run 49051847187) | Warm (run 49052137471) |
|---|---|---|
| queue (job created → started) | 3 [2–3] | 3 [3–4] |
| runner set-up + post/cleanup | 1–4 | 1–4 |
| checkout (full history, `fetch-depth: 0`) | 5 [4–8] | 6 [5–9] |
| cache restore (4 caches) | 0 (skipped) | 9 [3–17]; `rust` 17 (900 MB) |
| setup: bubblewrap + binaries + markdownlint + git (+ Rust toolchain) | **111 [71–132]** | **19 [8–29]** |
| `uv sync` (+ offline warm-up) | 4 [3–5] | 3 [2–4] |
| fence (`fence.py sysctl`) | 0–1 | 0 |
| cache save (seeding jobs only) | 10 (`docs`), 19 (`rust`) | 0 |
| **test** (the key) | per E1 | per E1 |
| artifact upload (verdict + JUnit) | 3 [1–3] | 2 [1–3] |
| **job overhead total (job − wall)** | **~125 [86–163]** | **~41 [32–56]** |

**Cold setup, by phase** (each job's `setup.tsv`, in its verdict): git 2.55.0 source build
50–85 s, the bubblewrap `apt-get update` + install 6–22 s, release binaries 4–20 s,
markdownlint 2–7 s, Rust toolchains 16 s (`rust` only). **Warm**: git 0.1 s (copy of the cached
`DESTDIR`), bubblewrap 1–6 s (`dpkg -i` of the cached `.deb`), binaries 2–3 s (re-verified
against their sha256), markdownlint 1–6 s, Rust 1 s.

**Run level.** The `plan` job adds 3 s of queue and 5–6 s of run time before the key jobs are
created. Each run ends within ~5 s of its last job (cold: run span 2407 s against a 2394 s
`integration` job plus ~8 s of plan).

**Client side** (`bh_gha_validate`'s own timings, `client-start.json` / `client.json`):

| Phase | Measured | Notes |
|---|---|---|
| push | 5.6 s | `git push`, including the `pre-push` hook (3.8 s `bh-fence`) |
| dispatch | 1.4 s | `gh workflow run`; for a push trigger the push is the dispatch |
| run-id discovery | **0 s** after a dispatch (gh 2.97 prints the run URL); **7.4 s / 3 list polls** after a push | the first poll of a new workflow file returned HTTP 404 until its first run registered it (E7) |
| polling | ≤ 15 s of latency (the poll interval), `ceil(span / 15)` calls of `gh run view` | a bounded loop; it fails closed at `DV4EO_TIMEOUT` |
| verdict fetch | 4.2–5.9 s for 11–14 `verdict-*` artifacts | `gh run download -p 'verdict-*'`; about 1.4 KB each |
| verify | 0.75–0.82 s | commit, tree, run id, corr; one verdict per key job; VERIFY OK on all four runs |
| JUnit fetch (on demand) | `stateful` shard 146–271 KB, collect 351 KB | `-p 'junit-<slug>'`; not needed for the verdict |

A warm, unsharded round trip therefore costs about **65–90 s more than the key itself**: client
~25 s, plan ~9 s, job overhead 32–56 s. Cold costs about 85 s more on top of that.

### E3. `stateful` at 1, 4 and 8 shards (warm, one run, 49052605844)

| Shards | Test wall per shard, s (CPU) | Max | Median | Max job | Cases per shard | Sum | Collected (selected) | Reconciles |
|---|---|---|---|---|---|---|---|---|
| 1 | 831 (EPYC 9V74); other samples 684 (6975P-C, cold), 668 (6975P-C, warm) | 831 | — | 869 | 19996 | 19996 | 19996 | yes |
| 4 | 334 (Xeon 8370C), 218, 220, 241 (6975P-C) | **334** | 230 | 373 | 4999, 4999, 4999, 4999 | 19996 | 19996 | **yes**: groups 1–4, disjoint union 19996, 0 duplicates |
| 8 | 172 (8573C), 190 (9V74), 230, 216 (7763), 140, 152, 151 (6975P-C), 209 (7763) | **230** | 181 | 263 | 2499, 2499, 2498, 2499, 2500, 2501, 2500, 2500 | 19996 | 19996 | **yes**: groups 1–8, disjoint union 19996, 0 duplicates |

- The collect job (`stateful collect`, 52.7 s) printed `19996/20503 tests collected (507
  deselected)`. The same count as `bh-q442v` run 7 and the unsharded JUnit.
- Outcomes are preserved across the split: failures 8 / 4+1+2+1 / 0+1+1+1+1+0+1+3 (the same 8
  host-coupled tests), skips 108 / 108 / 108, no vacuous shard.
- Scaling flattens. Each shard pays fixed costs whatever its size: collection of the whole suite
  (53 s single-process in the collect job; every xdist worker collects too, and the collection
  prefilter falls back to full collection on the runner, E8), `root-composition-validate`, and
  ~45 s of warm job overhead. The tail is the slowest CPU drawn: shard 1/4 ran on a Xeon 8370C at
  334 s, while its siblings on 6975P-C finished in 218–241 s.

### E4. `integration` at 1, 4 and 8 shards (warm, run 49053194430)

| Shards | Test wall per shard, s | Max | Median | Max job | Cases per shard | Sum | Collected (selected) | Reconciles |
|---|---|---|---|---|---|---|---|---|
| 1 | 2275 (cold), 2221 (warm), both EPYC 7763 | 2275 | — | 2394 | 651 | 651 | 651 | yes |
| 4 | 426 (6975P-C), 729 (EPYC 9V74), 547 (9V45), 562 (6973P-C) | **729** | 555 | 770 | 165, 161, 165, 160 | 651 | 651 | **yes**, disjoint |
| 8 | 241, 327, 367, 267, 310, 331, 254, 314 | **367** | 312 | 401 | 79, 82, 83, 82, 79, 81, 83, 82 | 651 | 651 | **yes**, disjoint |

`integration collect` (46.1 s) printed `651/23153 tests collected (22502 deselected)`. Every shard
passed; skips 5 / 1+3+1+0 / 0+1+0+1+0+1+0+2. `integration` scales almost linearly (its tests are
Dolt- and process-bound, so 4 vCPUs per shard is the bottleneck): 2221 → 729 → 367 s at the max.

### E5. Cache attribution

| Cache (key) | Size | Holds | Saved by (cold run) | Restore (warm) | What it removes |
|---|---|---|---|---|---|
| `dv4eo-v1-tools-X64-<hash of setup_runner.py>` | 155 MB | release tarballs, bubblewrap `.deb`, npm cache | `docs` job, after setup | hit on all 11 warm jobs and every shard job | 7 downloads, `apt-get update`; ~10–35 s |
| `dv4eo-v1-git-2.55.0-X64-ubuntu24` | 64 MB | `DESTDIR` install of git 2.55.0 | `docs` job | hit everywhere | the 50–85 s source build |
| `dv4eo-v1-uv-X64-<hash of uv.lock>` | 74 MB | `UV_CACHE_DIR` after `uv sync` + warm-up | `docs` job | hit everywhere | ~1–2 s; the cold uv sync is already 3–5 s |
| `dv4eo-v1-rust-X64-<hash of Cargo.lock, rust-toolchain.toml, rustfmt-nightly.toml>` | 900 MB | rustup toolchains, cargo registry, `target/` | `rust` job, after the key | hit (`rust` job) | 16 s of toolchain + 28 s of compile (`rust` 50 → 22 s) |

Every warm verdict records `cache: {tools: true, git: true, uv: true}` (and `rust: true` on the
`rust` job), with every setup phase marked `hit`. No warm job missed. The four entries total
1.19 GB of the repository's 10 GB cache.

**The cache scope matters in production.** These hits are on one branch: every run here used
`refs/heads/spike/gha-probe`. GitHub documents that a run restores only caches created on its own
ref or on the default branch. So a fresh `refs/heads/validate/<bead>-<short-sha>` per candidate
restores nothing unless a default-branch run seeded the caches. That rule is GitHub's documented
behaviour; this spike did not test it, because it could push no second branch. Two consequences
for production (Recommendation item 5):

- **Phase 1 is always cold.** No workflow runs on `main` to seed caches, and every candidate is a
  fresh ref. A phase-1 run must also **save nothing**: a save lands in that candidate's own ref
  scope, which no later candidate can restore. At these sizes (1.19 GB per seeding run) the
  10 GB repository cap starts evicting after ~8 candidates, least recently used first, which
  includes the uv cache that `release.yml` enables (`enable-cache: true`).
- **Phase 2 runs candidate code in `main`'s cache scope**, because the dispatch is on `main`. A
  candidate job that saves a cache writes into the scope every later run restores from. Hence:
  caches are seeded only by trusted runs of `main`'s own tree, candidate jobs are restore-only,
  and the signing job restores nothing (`bh-qpxui` E10 row 2).

### E6. Ref strategy: what `workflow_dispatch` accepts

All VERIFIED against `beadhive/beadhive` with the registered `dv4eo-roundtrip.yaml`:

| `--ref` given | Result |
|---|---|
| `spike/gha-probe` / `refs/heads/spike/gha-probe` (a non-default branch) | **runs** (49051879321 and the warm and shard runs); gh prints the run URL |
| a commit sha (`ac3395623…`) | HTTP 422 `No ref found` |
| `refs/bh/epoch` (an existing non-branch ref on origin) | HTTP 422 `No ref found` |
| `refs/pull/172/head`, `pull/172/head` | HTTP 422 `No ref found` |
| `refs/tags/v0.47.0` | resolves; fails only because that tag's copy has no `workflow_dispatch` trigger |

So `workflow_dispatch` takes **a branch or a tag only**, and `refs/bh/validate/<id>` cannot be
dispatched. No such ref was pushed; the existing `refs/bh/epoch` answers the question. A `sha`
**input** reaches a non-branch candidate, but only the checkout half of that was shown. Run
49054534587 was dispatched on the branch with `sha=bbfe074f…`, a merge commit reachable only from
`refs/pull/172/merge`. `actions/checkout` fetched it by sha (`* branch bbfe074f… -> FETCH_HEAD`,
`HEAD is now at bbfe074`), and the run's `GITHUB_SHA` stayed the workflow's own commit. **The run
then failed.** The `plan` job had checked out the candidate's tree (sparse, at
`docs/spikes/artifacts/bh-dv4eo`), which is older than the spike and has no `plan.py`, so
`python3 …/plan.py` exited 2 (`can't open file`) and the key job was skipped. No key ran on that
candidate. The run shows what a trusted-workflow run must do: check out its own tooling at
`github.workflow_sha` and the candidate separately (`bh-qpxui` E10 row 3). This prototype checks
out only the candidate, so it is not yet that shape (Recommendation item 4).

### E7. Registration and run-id discovery

- A workflow file pushed to a non-default branch is unknown by file name until its first run.
  `gh run list --workflow dv4eo-roundtrip.yaml` returned HTTP 404 `not found on the default
  branch` until the push run registered it (id 451731978, 3 list polls, 7.4 s). After that,
  `gh workflow run dv4eo-roundtrip.yaml --ref spike/gha-probe` worked. GitHub documents exactly
  this (`events-that-trigger-workflows`, `workflow_dispatch`, as `bh-qpxui` E5 quotes it): the
  Run button needs the workflow on the default branch, but "once a workflow has run at least
  once, you can dispatch it against any branch or tag via the API or GitHub CLI".
- **A dispatch-only workflow that is on no default branch is never registered.**
  `dv4eo-dispatch-probe.yaml` (only `workflow_dispatch`, pushed in `29d738914`) still returned
  HTTP 404 on `gh workflow run` more than 2 minutes later, and it never appeared in
  `/actions/workflows`. Something must register the path: its presence on the default branch, or
  one push-triggered run.
- **gh 2.97 prints the run URL** (`https://github.com/<repo>/actions/runs/<id>`) on dispatch
  (`gh workflow run --help`: "The created workflow run URL will be returned if available"). The
  client took the id from that line with 0 list polls on every dispatch. As a fallback,
  `run-name: dv4eo ${{ inputs.corr }} …` lets `gh run list --json displayTitle` find the run;
  after a push, the head sha and branch identify it.

### E8. Limits and fan-out arithmetic

- **20 concurrent jobs** (Free plan) for the whole account, shared with `bh-qpxui`'s probe,
  `disp/ghalane`'s lane and any other run. GitHub queues jobs beyond the limit. This spike's peak
  was about 21 (7 still running, counting the other run's leftovers, plus 14 dispatched), and the
  measured queue stayed at 2–4 s per job because each shard run started only as slots freed.
- A full fan-out at the recommended shards, with every small key in its own job, needs
  9 + 4 + 8 = 21 key jobs plus 2 `collect` jobs = 23, over the limit. Packing the seven small keys
  (`docs`, `unit`, `hq-storage`, `bd-cli`, `packages`, `architecture-contracts`, `rust`) into one
  job brings it to 15 key jobs + 2 `collect` = **17**, leaving 3 slots. Their warm walls add up
  to 153 s. Estimated job: ~200 s with overhead. NOT MEASURED as one job. The slot arithmetic is
  in Recommendation item 7.
- The collection prefilter (`tests/harness/collection_prefilter.py`) falls back to full collection
  on the runner (`global digest mismatch`, in the unsharded runs too: interpreter 3.12.3 against
  the factory's index). That cost is paid once per shard.

### E9. Overlap with the deferred marker-split / testmon selection work (`bh-i6gua`)

Flagged, not resolved here:

- **Same durations source.** The shards balance on `tests/harness/test_durations.json`, the file
  that `duration_order` / worksteal packing (bh-xqtp8) already use. A refresh cadence or format
  change made for selection work changes shard balance too. Stale durations unbalance shards; they
  never drop tests (reconciliation would catch a drop).
- **Order of hooks.** pytest-split deselects in a `trylast` `pytest_collection_modifyitems`, after
  `-m`. Any selection plugin (a marker split, a coverage map, testmon) must deselect before it, so
  that shards split the SELECTED set. Shard counts must then reconcile against the selection's own
  collect, not the full lane.
- **Warm state.** testmon's `.testmondata` or a coverage map is warm state that a fresh runner
  lacks. The E5 cache-scope rule applies to it as well.
- **Prefilter index.** The collection index is keyed to the factory's interpreter and plugin set,
  so on the runner it falls back (E8). Selection work that relies on that index will see the same
  fallback remotely.

## Verdict — **GO** (round trip competitive when sharded; advisory)

This is the spike's **timing finding only**. It is **advisory** and is **not the epic's
GO/NO-GO**, which belongs to `bh-9isos`.

A function-in / verdict-out round trip works end to end on a branch, with a verified verdict per
job (commit, tree, run id, correlation) and about 25 s of client cost. It is competitive with the
factory **only when the long keys are sharded**. Against the local medians since 2026-12-11, the
window whose suite matches what the runner collected (Method):

- `integration` at 8 shards: 367 s max (401 s job) warm, ~490–510 s job cold, against 993 s;
- `stateful` at 4 shards: 334 s max (373 s job) warm, ~460 s job cold, against 461 s; at 8
  shards, 230 s (263 s job) warm;
- every other key: at or below its local median, plus ~35–55 s of job overhead warm and
  ~120–165 s cold.

Unsharded, the long keys are 1.4–2.3× slower than local. Cold costs 85–110 s more per job, mostly
the git 2.55.0 build. The shard sets reconcile exactly: 19996 cases at 4 and 8 shards, 651 at 4
and 8; disjoint, with outcomes preserved.

The restated baseline strengthens the finding. The first round compared against 399 s
(`stateful`) and 965 s (`integration`), medians from 12-01 onward that mixed in a 16.8k-test
suite. At today's size the local walls are 461 s and 993 s. The epic's 10-05 walls (543 s at
9.6k tests, 260 s) predate the same growth under the same command hashes and are superseded.

End to end, a full fan-out (17 jobs) takes **~8.5–9 min in phase 1**, which is always cold, and
**~7–7.5 min in phase 2** once `main` has seeded the caches and 17 slots are free. The same keys
take ~35 min summed in sequence locally (Recommendation item 9).

Three conditions:

1. **Warm needs phase 2.** Phase 1 is always cold (E5), and phase 2 is warm only after a trusted
   `main` run seeds the caches (Recommendation item 5).
2. **CPU variance sets the tail.** The same shard varies by 1.5–1.7× across the runner CPU
   models.
3. **The phase-2 shape is not proven end to end.** The one `sha`-input run (49054534587) failed
   before any key ran (E6). Only its checkout by sha is verified.

## Recommendation

**The minimal advisory backend** for `bh-ggzzgt`: the validate workflow `bh-d0q7vs` and the
correlate/fetch backend `bh-ggzzgt.5`. It is concrete enough to implement as is, and it changes
no gate: remote verdicts stay advisory. Items marked NOT TESTED are design, not measurement.

1. **Ref strategy and the request file.** Push to `refs/heads/validate/<bead>-<short-sha>`, where
   `<short-sha>` is the candidate commit C's. That is the operator's push rule (never merged, no
   PRs, pruned after 7 days), and a branch is required: `workflow_dispatch` refuses a sha and any
   non-branch ref (E6). Do not use `refs/bh/validate/<id>`.

   **Chosen: a request-file wrapper commit.** The pushed head is W, whose only parent is C and
   whose tree is C's plus the request file, as `bh-d0q7vs` and `bh-ggzzgt.4` specify. A push
   carries no inputs, so W is the only way a phase-1 run can take keys and shard counts per
   candidate. This replaces the first round's "no wrapper commit". Consequences, all binding:
   - The run's head sha (`github.sha`, the run's `head_sha`) is W, not C. Correlation uses W
     (item 3). The branch name still carries C's short sha.
   - The request file carries C's commit and tree (`bh-ggzzgt.3`). The workflow reads it from W,
     then checks out C (`request.commit`, which must equal W's parent) and runs every key there.
     No key runs on W's tree, where the extra file could trip the tree-shape checks (`docs`,
     path ownership, `architecture-contracts`).
   - Verdicts name C: `commit` is C and `tree` is C's tree. The client verifies every verdict
     against the candidate's tree, never W's. It also checks that W's parent is C, that the
     request's tree is C's tree, and that W differs from C only in the request file. Advisory
     records are keyed by C's tree.
   - With no request file, the workflow falls back to its defaults (item 7), so a bare candidate
     push still runs.
   - Cost: one local `git commit-tree` and one small extra object on the 5.6 s push.

   The alternative, no wrapper and defaults only, keeps the run's tree equal to the candidate's
   but cannot pick keys or shards per candidate in phase 1. It is not chosen. NOT TESTED: this
   spike's push runs had no wrapper and used the defaults.
2. **Concurrency.** A workflow-level `concurrency.group` can use only the `github`, `inputs` and
   `vars` contexts. A push has no inputs, and the expression language has no function that cuts
   `validate/<bead>-<short-sha>` down to its bead. So:
   - **Phase 1:** `group: bh-validate-${{ github.ref }}`, `cancel-in-progress: true`. That only
     collapses re-pushes of the same ref. A newer candidate of the same bead is a different ref
     and does not cancel the older run. The client does that instead: after its push it lists
     `gh run list --event push --json databaseId,headBranch,status`, keeps the runs whose
     `headBranch` starts with `validate/<bead>-` and is not its own and whose status is `queued`
     or `in_progress`, and cancels each with `gh run cancel`. Or it lets them finish, at the cost
     of their slots.
   - **Phase 2:** `group: bh-validate-${{ inputs.bead }}` with a `bead` dispatch input,
     `cancel-in-progress: true`.

   NOT TESTED: this spike's only group was per correlation id
   (`dv4eo-${{ inputs.corr || github.sha }}`), and no run was superseded through it.
3. **Trigger and run-id correlation, phase 1** (the workflow exists only in candidate trees, not
   on `origin/main`). Use `on: push: branches: ['validate/**']`. The push is the dispatch (one
   call, 5.6 s including the hook), and its run registers the workflow path (E7). Correlate with
   `gh run list --branch validate/<bead>-<short-sha> --commit <W> --event push --json
   databaseId,workflowName -L 5` and keep the row whose `workflowName` is the validate workflow's
   `name:`. Poll every 2–3 s for up to 120 s. Without `--workflow` there is no HTTP 404 on the
   first-ever run of a path (E7). Today no other workflow fires on a push to `validate/**`
   (`release.yml` takes `v*` tags and `release-rehearsal/**`), but filter by name anyway. Do not
   add a dispatch-only file in phase 1: it cannot be dispatched (E7).
4. **Trigger, correlation and checkouts, phase 2** (after the workflow is on `origin/main`, at
   the next release push). Use a trusted default-branch dispatch: `gh workflow run <file> --ref
   main -f sha=<40-hex C> -f bead=<id> -f corr=<uuid> -f keys=… -f shards=…`. Keep pushing the
   validate ref, so that C is reachable by sha, and drop the push trigger.
   - **Two checkouts.** Every job checks out the workflow's own tooling at
     `github.workflow_sha` into a separate path (for example `path: .bh-tooling`, sparse) and C
     by `inputs.sha` into the workspace, and runs every script from the tooling path. That is
     the shape `bh-qpxui`'s signing needs (E10 row 3: the validator is `main`'s copy, not the
     candidate's). NOT TESTED: run 49054534587 verified only the checkout by sha. It failed
     precisely because its tooling came from the candidate's tree (E6).
   - Take the run id from gh's printed URL (0 polls with gh 2.97). Keep `run-name: bh-validate
     ${{ inputs.corr }}` and a `gh run list --event workflow_dispatch --json displayTitle` match
     as the fallback for an older gh.
   - Pass dispatch inputs to scripts through `env:` and quote them in the shell. Never put
     `${{ inputs.* }}` inside `run:`, where it is script injection. Check `sha` against 40 hex
     and the keys against the allow-list before any use. The prototype puts matrix values
     straight into `run:` (`dv4eo-roundtrip.yaml:194`). That is safe there only because
     `plan.py` admits allow-listed keys and integers. Production should not depend on it.
5. **Cache plan, per phase** (E5).
   - **Phase 1: no cache steps.** There is nothing to restore (a fresh ref per candidate, no
     `main` seed), and a save is never reused but still counts against the 10 GB cap: 1.19 GB
     per candidate starts evicting after ~8 candidates. Plan with the cold figures (item 9).
     Cold setup is 111 s per job (median), of which the git 2.55.0 build is 50–85 s, so item 10's
     git fix is the cheapest phase-1 win.
   - **Phase 2: seed on `main`, restore in candidates.** Caches are saved only by a job that
     runs `main`'s own tree (on a push to `main` or a schedule), never by a job that runs a
     candidate. Candidate jobs use `actions/cache/restore` only, never `actions/cache` or
     `actions/cache/save`. Their keys come from the tooling checkout (the setup script's hash at
     `github.workflow_sha`) and the candidate's lock files (`uv.lock`, `Cargo.lock`), with
     `restore-keys` prefixes so that a candidate with changed locks still restores `main`'s
     nearest entry. The `bh-qpxui` signing job restores no cache.
   - Residual: restore-only constrains the workflow, not the code. `bh-qpxui` E10 row 2 lists
     poisoning a cache in the run's ref scope among what candidate code can do from its job, so
     a hostile candidate can still create a key that `main` has not saved yet. That is tolerable
     for advisory verdicts, and it is why the signing job restores nothing.
   - The warm figures (item 9) hold in phase 2 only, and only once a `main` run has seeded the
     caches for the current lock files.
6. **Artifacts and the verdict fetch.** Each job uploads two artifacts, with 7-day retention:
   - `verdict-<key>[-s<g>of<n>]`: about 1.4 KB of JSON;
   - `junit-<…>`: the JUnit XML, the log and `junit-keys.txt.gz`; 150–350 KB for `stateful`
     shards.

   The client fetches `gh run download <id> -p 'verdict-*'` (4–6 s for 11–14 jobs), verifies,
   and fetches JUnit only for a failed key or a reconciliation (`-p 'junit-<key>-*'`). It fails
   closed in four cases:
   - a job with no verdict;
   - a verdict whose `commit` or `tree` differs from the candidate C's (not the wrapper W's,
     item 1), or whose `run.id` differs from the correlated run's;
   - a `vacuous` or `error` result;
   - a shard set that does not reconcile (groups 1..N, the sum equals the collect count, a
     disjoint union).
7. **`max_parallel`, ordering and shards** within the 20-job Free limit, which every other run
   on the account shares.
   - **Defaults: 17 jobs, `max-parallel: 17`.** One packed small-keys job, `root-composition`,
     `demos`, `stateful` × 4 and `integration` × 8 make 15 key jobs, and each sharded key adds a
     `collect` job (95–107 s warm, measured). That leaves 3 slots for `bh-qpxui`, the probe and
     anything else. A second full candidate queues; the queue shows in its jobs' created →
     started time.
   - **Order the matrix longest-first**, as `plan.py` now does: `integration` shards, `stateful`
     shards, `root-composition`, the small-keys job, `demos`, then the `collect` jobs. With
     max-parallel below the job count, GitHub starts the first entries and the rest wait for a
     free slot. This spike never ran with fewer slots than jobs, so the start order is NOT
     TESTED. Longest-first, a cap of 15 costs nothing on the critical path. The two `collect`
     jobs take the slots that `demos` (134 s) and the small-keys job (~200 s, estimated) free,
     and end by ~235–300 s, before `integration` × 8 at ~401 s. Below ~13 slots, `stateful` or
     `integration` shards wait, and the end-to-end time grows by that wait.
   - The first round's input order (unsharded keys, then each sharded key's shards and its
     `collect`) puts `integration` 8/8 and both `collect` jobs last. At a cap of 15 it would hold
     `integration` 8/8 back by ~134–200 s, to ~535–600 s, overrunning the 7–7.5 min estimate.
   - **Keep `collect` by default.** The fail-closed reconciliation needs its count. Drop it (15
     jobs) only when the unsharded selection's count was already recorded for the same tree.
   - **Shard defaults: `stateful` 4, `integration` 8.** Use `stateful` 8 (230 s against 334 s)
     only when ≥ 4 extra slots are free: its per-shard fixed cost (~50 s collection + ~45 s job
     overhead) caps the gain. `integration` scales almost linearly, so 8 is the best use of slots.
   - The **fast profile** (today's submit gate: `docs`, `unit`, `architecture-contracts`,
     `packages`, `bd-cli`, `hq-storage`, `rust`) fits as 7 parallel jobs. Phase 1 (cold): the
     slowest job is 180 s (`packages`; 122–180 s), so ~3.5 min end to end. Phase 2 (warm): 88 s
     (`bd-cli`), so ~2 min.
8. **Verdict JSON fields** (`verdict.py`):
   - identity: `schema`, `corr`, `tree`, `commit`, `ref`, `key`, `shard {group, of}`, `mode`,
     `label`, `cmd`, `cmd_hash` (the first 16 hex of the command's sha256, equal to the local
     manifest's for an unsharded key);
   - outcome: `rc`, `result` (pass / fail / vacuous / error), `wall_s`, `started_at`;
   - `fence {state, mechanism}`;
   - `runner {image (ImageOS/ImageVersion), os, arch, nproc, cpu, grant_cpus}`;
   - `run {id, attempt, event, workflow_sha}`;
   - `cache {mode, tools, git, uv, rust}` and `setup [{phase, seconds, cache}]`;
   - `junit {tests, passed, failed, errors, skipped, sub_runs[{report, tests, …, vacuous}],
     top_skips}`;
   - `collected {selected, total, deselected}` (collect jobs only).

   Keep `cpu`: it explains most of the wall variance.
9. **Expected walls** (test wall + job overhead). Phase 1 is always cold; phase 2 is warm once
   seeded (item 5):

   | Key / shape | Phase 2: warm, per job | Phase 1: cold, per job | Local median since 12-11 |
   |---|---|---|---|
   | small keys, one job each | 36–88 s | 122–180 s | 3.4–87 s each; 311 s in sequence |
   | small keys packed (one job) | ~200 s (estimated) | ~290 s (estimated) | 311 s in sequence |
   | `root-composition` | 199 s (Xeon 8573C) | 185 s (EPYC 9V45) | 159 s |
   | `demos` | 134 s | 221 s | 188 s |
   | `stateful` × 4 (max shard) | 373 s | ~460 s | 461 s |
   | `stateful` × 8 (max shard) | 263 s | ~350 s | 461 s |
   | `integration` × 8 (max shard) | 401 s | ~490–510 s | 993 s |
   | `collect` (each) | 95–107 s | ~180–215 s (estimated) | — |
   | **full fan-out, 17 jobs, end to end** (client ~25 s + plan ~9 s + the slowest job) | **~7–7.5 min** (~435 s; 17 free slots, or ≥ 15 longest-first) | **~8.5–9 min** (~525–545 s) | ~35 min summed in sequence (2110 s) |
   | **fast profile, 7 jobs, end to end** | **~2 min** (~122 s) | **~3.5 min** (~214 s) | 311 s summed in sequence |

10. **Before an attesting backend:** cache the git 2.55.0 build, or end the corpus's host-git pin
    (`bh-q442v` row 5). It is two thirds of cold setup. Fix the host couplings that `bh-q442v`
    lists (rows 6–12), so that a remote `stateful` / `root-composition` /
    `architecture-contracts` can agree with the factory. Keep pytest-split out of the lock file
    and off `PYTEST_ADDOPTS` (Method), or adopt it as a dev dependency together with a prefilter
    digest that ignores it.

This spike files nothing. The planner turns item 10 and the E9 overlaps into beads if
`bh-9isos` goes ahead.
