# Spike `bh-ez4hp4` — where do assign, claim, submit and check spend their minutes?

**Bead:** `bh-ez4hp4` · **Seat:** `dev/perf-verbs` · **Type:** measurement plus one fix
**Feeds decision on:** the top causes of `bh work` verb wall time (spike `bh-37jb2y` ranked
assign, submit, claim and check as about 81 % of all `bh` wall time on the factory)

## Question

Four `bh work assign` runs on 2026-12-01 each took 5m15s to 5m28s of wall time and 5m10s to
5m20s of user CPU. The cache mode made no difference: uv copy mode, cold hardlink mode and warm
hardlink mode all cost the same. None of the steps assign prints (worktree add, `mise trust`,
`uv sync`, `just setup`, the repowise step) explains five CPU minutes. Where do they go, and
what do claim, check and submit spend their time on?

Not asked: Python startup in general (bh-bpi6ws) or the Rust front end (bh-2y1exo).

## Method

All runs were on the factory host (bh 0.42.5 installed, `bd` 1.3.4, `dolt` 2.7.7), on
2026-12-01, against the `bh` hive only. No verb was run on any bead other than `bh-ez4hp4`.

1. **Process sampling.** A small `/proc` sampler wrapped each run. Every 0.2 s it recorded
   every descendant process with its command line, lifetime and CPU time, and at the end
   `RUSAGE_CHILDREN`. `/usr/bin/time` is not installed. py-spy was not used: the first py-spy
   call was refused by the permission system, so cProfile and the sampler were used instead.
2. **Provisioning in isolation.** `worktree.ensure(cfg, "bh", branch="scratch/ez4hp4-prof")`
   was called in-process on a scratch branch, once under cProfile and once with per-step
   timers. The scratch worktree and branch were removed afterwards.
3. **Read-only assign steps.** For `bh-ez4hp4` itself, each read-only step was timed in
   process: `config.load`, `worktree.locate`, `bd show`, the intake-hold gate, the
   molecule-convention gate and `parent_epic`.
4. **The state push.** The push was not run on its own. Instead the `bd` 1.3.4 source (the
   `briancripe/beads` fork) was read for what `bd dolt push` does first, and that step was
   timed on a byte copy of the store: `dolt fsck --quiet` in a copy of
   `~/.beads/shared-server/dolt/bh/.dolt` (`noms/` is 2.5 GB, the whole directory 4.1 GB).
5. **Re-claim.** `bh work claim bh-ez4hp4 --as dev/perf-verbs` (already claimed, so the
   idempotent path) under the sampler.
6. **uv copy vs hardlink.** `uv sync` into a fresh `.venv` in a scratch checkout on `/data`,
   once with the old cross-device cache (`/home/bees/.cache/uv`, `UV_LINK_MODE=copy`) and
   once with the same-device durable cache (`UV_LINK_MODE=hardlink`), twice each.

Load averages are noted per measurement. The factory is never idle: another developer's
check and submit were running for part of the window.

## Evidence

### 1. Five minutes of assign is `dolt fsck` on the whole store

`bh work assign` ends its write phase with a best-effort state push
(`beadhive_core.lifecycle.Lifecycle.assign`, `self._workspace.publish(...)`, which is
`work._push_state`, which is `BdEngine.push_state`, which is `bd dolt commit` then
`bd dolt push`). In bd, `pushToRemote` routes this store's push to the CLI path
(`doltCLIPush`), and that path first runs `prePushFSCK`: `exec.CommandContext(ctx, "dolt",
"fsck", "--quiet")` in the store's directory (`internal/storage/dolt/store.go`). In
shared-server mode that directory is the server's own store,
`~/.beads/shared-server/dolt/bh`, so the scan covers every chunk of the hive's history, not
the change being pushed. bh widens the timeout for exactly this scan
(`engine._fsck_timeout`: 300 s plus 60 s per GiB of store, capped at 900 s).

`dolt fsck --quiet` on a copy of that store:

| Run | Wall | User | Sys | Load (1 min) |
|---|--:|--:|--:|--:|
| `dolt fsck --quiet`, copy of `bh` store | 293.1 s | 303.2 s | 18.5 s | 11 |

Today's assigns, from the bead's comments, for comparison:

| assign | uv cache mode | Wall | User | Sys |
|---|---|--:|--:|--:|
| bh-k0z8wb | copy | 5m17s | 5m10s | n/a |
| bh-jq2kyn | hardlink, cold | 5m28s | 5m20s | 28 s |
| bh-jq2d7v | hardlink, warm | 5m27s | 5m18s | 25 s |
| bh-ez4hp4 | hardlink, warm | 5m16s | 5m13s | 25 s |

The fsck alone accounts for about 303 of about 313 user seconds and 18.5 of 25 sys seconds.
Everything else in assign adds up to roughly 20 s (section 2). The fsck scales with the
store, so every assign and every submit pays it again, and the cost grows as the store does.

### 2. Assign, phase by phase (standalone bead, warm cache)

| Phase | Wall | Share | Source |
|---|--:|--:|---|
| bh startup (imports, CLI tree) | ~4.0 s | 1.3 % | spike bh-37jb2y verb floor |
| HQ / authority and guards (`guard_primary`, `locate`, `bd show`, intake-hold gate, convention gate, `parent_epic`) | ~4.5 s | 1.4 % | in-process timers (method 3) |
| bd write (assignee) | ~1 s | 0.3 % | `bd update`, sampler |
| **state push: `dolt fsck` over the store** | **~293 s** | **93 %** | method 4 |
| state push: `dolt commit` + fence + transfer | ~5 s | 1.6 % | estimate from claim's pull (8.6 s) |
| container refresh | 0 s | 0 % | standalone bead: no parent epic |
| worktree add (`git worktree add`, checkout) | ~0.3 s | 0.1 % | method 2 |
| init: `mise trust`, `uv sync`, `just setup`, repowise | 2.0 s | 0.6 % | method 2 (`uv sync` 0.9 s wall, ~6 s CPU) |
| repeated `config.load` inside provisioning (15 calls) | 3.8 s | 1.2 % | method 2 |
| identity stamp, claim record | ~1 s | 0.3 % | sampler |
| **Total** | **~315 s** | | operator runs: 315 to 328 s |

What scales with what: the fsck scales with the size of the hive's Dolt store (all history),
not with the bead or the repo. Worktree add and `uv sync` scale with the repo (checkout size,
number of workspace packages: `uv sync` rebuilds the 16 local packages with hatchling on every
new worktree, about 6 s of CPU in parallel). Nothing in assign scales with the change, which
does not exist yet at assign time.

### 3. The uv cache mode does not matter

Full `uv sync` of this repo into an empty `.venv`, same scratch checkout:

| Cache | Link mode | Wall | User | Sys |
|---|---|--:|--:|--:|
| `/home/bees/.cache/uv` (other device) | copy | 2.7 s / 1.4 s | 10.3 s / 0.8 s | 7.0 s / 5.1 s |
| `/data/.../framework-cache/uv` (same device) | hardlink | 1.4 s / 0.5 s | 9.9 s / 0.2 s | 2.7 s / 0.8 s |

(first run / second run; the first run of each also built the local packages.) Copy mode costs
about 1 to 2 s of wall time and 4 s of sys time per new worktree. That is real, but it is under
1 % of assign. The cache-root product fix is worth doing for disk space and tidiness; it is not
a top cause.

### 4. Claim

An idempotent re-claim of `bh-ez4hp4` (already in progress, so no dispatch gate and no lease
write):

| Phase | Wall | Share |
|---|--:|--:|
| bh startup | ~4 s | 19 % |
| writer-fence reads (`bd sql` on `bh_writer`, twice, plus a table probe) | ~4.5 s | 21 % |
| `bd dolt pull` (refresh before claim) | 8.6 s | 41 % |
| bead reads, identity stamp, claim record, config list | ~4 s | 19 % |
| **Total** | **21.2 s wall, 5.6 s user, 0.9 s sys** | |

Claim does not push, so it never pays the fsck. A first claim adds the dispatch gate (about
1.5 s for a standalone bead), the lease write and, when the worktree is not there yet, the
5 s of provisioning from section 2. The spike's 34 s p50 fits.

### 5. Check: a quarter to almost half of it is reading old validation runs

`bh work check bh-ez4hp4`, installed bh 0.42.5, through the shared validation lock. The
docs-only case is this note alone on top of 0.42.5; the code case adds the two fixes below.

| Phase | Docs-only: wall | Share | Code: wall | Share |
|---|--:|--:|--:|--:|
| bh startup, bead and config reads, tree archive | 10.4 s | 8 % | 11.1 s | 7 % |
| attest-catalog check | 1.1 s | 1 % | 0.9 s | 1 % |
| **verdict and carry lookups (in-process, no child)** | **60.3 s** | **44 %** | **45.6 s** | **30 %** |
| clean checkout (`git worktree add`, `uv sync`) | 2.1 s | 2 % | 2.3 s | 2 % |
| `work.validate.precheck` (`just generated-evidence-check`) | 38.5 s | 28 % | 37.1 s | 24 % |
| second checkout for the side-by-side group (`uv sync --all-packages`) | 7.5 s | 5 % | 4.6 s | 3 % |
| keys (docs-only: `docs`; code: `architecture-contracts`, `docs`, `unit` in parallel) | 15.2 s | 11 % | 45.5 s | 30 % |
| record, tear down | 3.3 s | 2 % | 3.7 s | 2 % |
| **Total** | **138.4 s** (150.6 s user, 28.3 s sys) | | **153.3 s** (269.3 s user, 32.2 s sys) | |

The lookups are `validation_ledger.verdict` reading the newest run for each key:
`validation_records.latest_run` lists and JSON-parses every manifest under
`.git/bh/validation/runs/`, 12,712 of them (101 MB), about 1.5 s per scan, and one check
makes 17 scans (a verdict miss scans twice, once before and once after the legacy-ledger
migration probe). cProfile of a docs-only re-check: 216,104 manifest reads, 43.3 s of 54.4 s.
This phase scales with the hive's validation history, not with the change, and grows with
every run. The precheck scales with the repo (it regenerates the checked-in evidence) and
runs even for a docs-only change. Only the keys scale with the change.

### 6. Submit: validation plus one more fsck

The sampler saw another developer's `bh work submit` of a code bead end to end (passive
observation only, nothing was run on that bead):

| Phase | Wall | Share |
|---|--:|--:|
| bh startup, guards, history checks, impact selection and verdict lookups | ~81 s | 9 % |
| validation from clean checkouts (two checkouts, keys) | ~520 s | 57 % |
| gate, review state, local commit | ~23 s | 3 % |
| **state push: `dolt fsck --quiet` (286 s wall, 316.7 s CPU) + `dolt push origin main` (3.3 s)** | **292 s** | **32 %** |
| **Total** | **916 s** | |

This bead's own submit (code change, installed bh 0.42.5, sampled the same way) had the same
shape:

| Phase | Wall | Share |
|---|--:|--:|
| bh startup, guards, history checks, impact selection and verdict lookups | 58 s | 7 % |
| `root-composition` key in a clean checkout | 147 s | 17 % |
| `stateful` key in a second clean checkout | 360 s | 41 % |
| gate, review state, local commit | 23 s | 3 % |
| **state push: `dolt fsck --quiet` (284 s wall, 314.8 s CPU) + `dolt push origin main` (3.7 s)** | **290 s** | **33 %** |
| **Total** | **879 s** (442.6 s user, 51.8 s sys) | |

### 7. What the fixes change

**`work.state_push: background`** (new key, default `sync`): assign and submit hand the push
to a detached, coalescing child. The verb no longer waits for the fsck. Assign drops from
about 315 s to about 20 s of wall time (the 295 s push leaves the verb; nothing else moves),
and submit loses its last ~290 s. The fsck still costs its CPU in the background, but a burst
of verbs pays for at most two pushes. Measured: the push phase itself (fsck 293 s) and every
other assign phase above; the after-number is the sum of the phases that remain, since
assigning another bead was out of scope for this bead. The installed bh predates the fix, so
the operator measures it after the next release by setting the key:
`bh config set work.state_push background --scope host`.

**Scoped manifest cache** (`validation_records.manifest_cache()`, opened by every
`selective_validation.run`): a manifest is parsed once per validation and reused while its
file identity is unchanged.

| Measurement | Before | After |
|---|--:|--:|
| 17 `latest_run` lookups on the factory store, in-process | 29.4 s wall, 23.2 s user | 5.6 s wall, 4.4 s user |
| `bh work check bh-ez4hp4`, every key reused (installed bh vs this branch, twice each) | 28.8 / 29.5 s wall, 22.6 / 23.2 s user | 11.9 / 11.7 s wall, 9.2 / 9.1 s user |

(The installed bh runs Python 3.14 and the branch's venv Python 3.12; the lookup benchmark
ran both variants on the same interpreter.) On a check that runs keys, the 45 to 60 s lookup
phase drops by the same factor.

## Coverage

The bead asks for each verb on a quiet host, once for a docs-only bead and once for a code
bead. This is what was measured and what was not:

| Verb | Measured | Not measured, and why |
|---|---|---|
| assign | Phases from in-process timers on a scratch branch and on `bh-ez4hp4` itself, the fsck on a store copy, and the operator's four timed assigns, all of them standalone docs beads | No code bead, and no end-to-end assign under the sampler: assigning any bead other than this one was out of scope. Assign does no validation, so a code bead would only differ when it already has commits on its branch. |
| claim | An idempotent re-claim of `bh-ez4hp4` | The first claim is estimated from its parts (dispatch gate, lease write, provisioning), because the bead was already claimed before profiling began. No code-bead claim, for the same reason as assign. |
| check | Both cases: docs-only (138.4 s) and code (153.3 s) | — |
| submit | The code case twice: this bead (879 s) and another developer's bead, observed passively (916 s) | No docs-only submit: each bead submits once, and this bead already carried code when it was submitted. The state push, a third of submit, does not depend on the change. |

- **Load.** The host was not quiet. The 1-minute load average was 2.3 to 4.8 for most runs,
  11 during the fsck run and 15 to 18 during the uv timings, while another developer's check
  and submit were running. Wall
  times are therefore upper bounds. CPU times (user and sys) are less affected and were used
  to attribute the five minutes.
- **State-push "after" figures.** The about 20 s assign and the submit without its 290 s push
  are the sum of the phases that stay in the verb, not a measured run. The installed bh
  predates the fix, so they can only be measured on the live hive after release with
  `work.state_push: background` set.

## Verdict — **root cause found: the pre-push `dolt fsck`**

Five of assign's five and a quarter minutes are bd's `dolt fsck --quiet` over the whole
4.1 GB `bh` store before `bd dolt push`. It is not the uv cache mode (1 to 2 s per worktree),
not the init chain (2 s) and not bh's own Python (about 10 s). Submit pays the same scan.
Check's biggest in-process cost is the unindexed scan of 12,712 validation manifests, repeated
17 times. Both are fixed or mitigated on this branch.

## Recommendation

1. Release this branch and set `work.state_push: background` on the factory host.
2. Fix the fsck at its source in bd (proposed follow-up): skip the pre-push scan when the
   store has not changed since the last clean scan, make it opt-out per store, or push
   through the shared server's `CALL DOLT_PUSH`, which does not scan.
3. The remaining check overhead (the precheck on docs-only changes, the second checkout,
   the unindexed run directory) and the repeated `config.load` in provisioning are proposed
   as follow-ups in the bead's report.
4. Keep the host's same-device uv cache; the product cache-root fix is a small,
   low-priority follow-up.
