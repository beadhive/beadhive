# Spike `bh-rvznw` — the write guard on Dolt 2.7.7, and a version-aware canary

**Bead:** `bh-rvznw` · **Seat:** `dev/guard27` · **Type:** spike with test-harness changes (no
change to the guard DDL)
**Follows:** [`bh-2uwj1`](bh-2uwj1-dolt-latest-stable.md), which found that the guard leaves one
mark per row on Dolt 2.7.7. **Feeds:** `bh-bwo53`, `bh-9adc1`, `bh-6q7g3`, `bh-e11pm` (the chain
to the operator's 2026-11-28 decision to move to the latest stable Dolt 2.7.x, with 2.3.5 best
effort).

Run on 2026-11-28 on the x86_64 Linux factory, branch based on main `e5bb47bb`.

## Question

The write guard (`src/beadhive/fence_schema.py`, prototype `tests/harness/write_guard.py`,
design in [`bh-sieai`](bh-sieai-write-guard-and-nonprimary-writes.md)) was shaped around Dolt
2.3.5 trigger bugs. Dolt 2.7.7 fixed three of them. Is the guard still a fence there? The
standard: **nothing the guard refuses on 2.3.5 may be accepted on 2.7.x.** Specifically:

1. Does every refusal still hold on 2.7.7 (non-writer, every statement shape, autocommit and
   explicit transactions, sql-server sessions, `dolt_force_transaction_commit`), and does a
   refused statement still leave no row and no mark?
2. Is one mark per row acceptable for everything that counts or reads marks (`fence_audit`, the
   adopt sentinel lookup, the orphan merge, the epoch retire), and what does it cost on large
   writes, sync and merge?
3. Does the mark-in-procedure shape become viable?
4. What should the canary assert per version?

## Method

### Binaries

| Binary | Version | SHA-256 |
|---|---|---|
| Dolt (host, nix `3gsing0y…-dolt-2.3.5`) | 2.3.5 | `e80cfb6e5952d67751c70bb15f1f0bf4d028767326aca9fce2fc15a1501b3e53` |
| Dolt, latest stable | 2.7.7 | `1a2860c712b6f82ec631a3fa3a6d4f50d630e99ee4399b5862d8ba466acb2a36` |
| bd (host, nix) | 1.3.0 | `fb387d28410390eb9f0ef81f242a0c789c632f0024f58fe6a8b02d3f06ea20ef` |

2.7.7 is still the newest Dolt release (`gh release list -R dolthub/dolt`, 2026-11-28: 2.7.7
of 2026-11-25 is "Latest"; 2.7.0 to 2.7.6 came out from 2026-11-04 on), so nothing new was
downloaded. The `bh-2uwj1` archive (`~/scratch/dolt-latest/dl-2.7.7/`) was re-checked against
the digest GitHub publishes for the asset (`sha256:087d3bca…bd92`, match), and the binary
re-hashed before a read-only copy went into this spike's own scratch tree under `/data`.

### Fence

The `bh-2uwj1` method, in this spike's own scripts (kept outside the repo, under
`/data/bees/beadhive/scratch/rvznw/`, non-durable): a scrubbed environment (`env -i`), then the
repo's `scripts/hermetic.sh` (read-only host, empty `HOME`, loopback-only network, own PID
namespace), then a nested `bwrap` that binds the chosen Dolt over every `/nix/store/*-dolt-*/bin/dolt`,
puts a tmpfs over `/data` and re-exposes only the checkout, its git common dir (read-only) and
this spike's scratch root. Stores and temporary data lived on `/data`, not the RAM `/tmp`. No
real hive, shared server or running `bd serve` was reachable, nothing was installed, and no
process was signalled except servers the probes started (by their own pid).

Proof per run: the shell preflight prints `command -v`, real path, SHA-256 and `dolt version`
and refuses to start on a mismatch; a `/proc` sampler hashes the executing image of every live
`dolt`/`bd` process (including every `sql-server`); the pytest plugin records which binary each
pytest process resolves and spawns. In every run below, every sampled `dolt` process (every
`sql-server` included) carried that run's wanted hash, with one kind of exception: two `dolt` and
two `bd` samples (the 2.7.7 writer-fence lane and one 2.3.5 canary run) whose image hashed as
`/usr/bin/dash` (`a6f559e0…`), with an empty or `/bin/sh … git` command line. Those are reads
racing a process that was exec'ing a shell (the fixture's git wrapper) or exiting, not another
Dolt or bd; `bh-2uwj1` saw the same.

| Run | Dolt | Sampled `dolt` processes (wanted hash) | `sql-server`s |
|---|---|---|---|
| canary before the change (`test_fence_trigger_canary_int.py`, range widened) | 2.7.7 | 169 | 1 |
| probe matrix | 2.3.5 / 2.7.7 | 658 / 649 | 2 / 2 |
| mark growth | 2.3.5 / 2.7.7 | 206 / 195 | 0 / 0 |
| mark history | 2.3.5 / 2.7.7 | 56 / 46 | 0 / 0 |
| marks per bd operation | 2.3.5 / 2.7.7 | 43 / 43 | 1 / 1 |
| canary after the change (`tests`, `-m fence_canary`) | 2.3.5 / 2.7.7 | 1253 / 1378 | 2 / 2 |
| wrong-profile cross-check | 2.3.5 / 2.7.7 | 117 / 117 | 1 / 1 |
| full `just fence-canary` scope (`tests` + `packages/beadhive-hq-storage-dolt/tests`) | 2.3.5 | 1318 | 3 |
| writer-fence and forward lanes (10 files) | 2.7.7 | 7972 (+2, see below) | 66 |

The probes are scratch scripts that render the **product** DDL from `fence_schema`
(`install_statements`, `ident_statements`) onto stand-in bd tables, then drive the Dolt CLI and,
for sessions, a private `dolt sql-server` through PyMySQL. The bd-operation probe was a
throwaway test file (never committed) over the repo's `harness.writer_fencing.Cluster`.

## Evidence

### 1. Refusal: identical on 2.3.5 and 2.7.7

A non-writer (`bh_local_ident` names `B`, `bh_writer` names `A`) on `main`, product guard. Each
shape was run under autocommit and inside `BEGIN … COMMIT`, on the CLI and through a
`sql-server` session. In the session case the client ignores the refusal, runs an unguarded
write in the same transaction and `COMMIT`s anyway.

| Statement | 2.3.5 | 2.7.7 |
|---|---|---|
| `INSERT` 1 row / 3 rows | refused, 0 marks, no data change | the same |
| `UPDATE` 3 rows, `DELETE` 2 rows | refused, 0 marks, no data change | the same |
| `INSERT … SELECT` 3 rows | refused, 0 marks, no data change | the same |
| `REPLACE` 2 rows (1 existing) | refused, 0 marks, no data change | the same |
| `INSERT … ON DUPLICATE KEY UPDATE` 2 rows (1 duplicate) | refused, 0 marks, no data change | the same |
| `INSERT` 2 rows into `labels` | refused, 0 marks | the same |
| `UPDATE` matching 0 rows | accepted, nothing written (no trigger fires) | the same |
| session: refused statement, then unguarded write, then `COMMIT` | the refused statement leaves no row and no mark | the same |
| session with `SET @@dolt_force_transaction_commit = 1`, autocommit and `BEGIN … COMMIT` | refused, 0 rows, 0 marks | the same |

36 non-writer cases per version (2 engines × 2 transaction modes × 9 shapes), 32 of them guarded
writes, plus the forced-commit session; every refusal on 2.3.5 is a refusal on 2.7.7, with the
guard's own `SIGNAL` text.

Also unchanged on 2.7.7:

- **Guarded/unguarded split.** All 14 `GUARDED_TABLES` refuse a non-writer; `child_counters`
  and `metadata` accept, and the multi-table `DELETE … JOIN` on `child_counters` (bd's migration
  0011) is accepted. `information_schema.triggers` lists the same 44 triggers (3 on each guarded
  table, one monotonic trigger on each of `bh_writer` and `bh_epoch_live`).
- **Identity.** An unprovisioned node on `main` fails `table not found: bh_local_ident` with no
  mark; it writes a side branch freely; `role = branch` writes `main` (by design); a non-writer
  writes a side branch freely and leaves no mark; a detached tag is read-only; and
  `active_branch()` is `NULL` there, so `COALESCE(…, 'main')` fails closed.
- **Merge is not guarded on either version.** A non-writer's `dolt_merge` of a branch carrying
  three guarded rows into `main` succeeds and adds no mark on 2.3.5 and on 2.7.7. This is the
  bypass `bh-sieai` already documents (triggers do not fire on merge); it is neither new nor
  wider on 2.7.7.
- **R5.1, R5.5, R5.6, R5.8** (fail-open `@` variables, `information_schema` in a procedure,
  multi-table `DELETE` with triggers, scalar subquery in `VALUES`) are still bugs on 2.7.7, so
  the guard's workarounds for them are still needed.

### 2. What changed: marks per row

Writer `A`, same matrix, marks left by one accepted statement:

| Statement | 2.3.5 | 2.7.7 |
|---|---|---|
| `INSERT` 1 row | 1 | 1 |
| `INSERT` 3 rows, `UPDATE` 3 rows, `INSERT … SELECT` 3 rows | 1 | 3 |
| `DELETE` 2 rows | 1 | 2 |
| `REPLACE` 2 rows (1 existing) | 1 | 2 |
| `INSERT … ON DUPLICATE KEY UPDATE` 2 rows (1 duplicate) | 1 | 3 (2 `BEFORE INSERT` + 1 `BEFORE UPDATE`) |
| `UPDATE` matching 0 rows | 0 | 0 |

The same on the CLI and on the `sql-server`, autocommit and in transactions. Every mark carries
the writer's epoch. Every row is now also **checked**: on 2.3.5 the first row's check stood for
the statement; on 2.7.7 the procedure runs for every row. That is strictly more checking.

**Real bd writes do not change.** Through bd 1.3.0's own `sql-server` (Dolt 2.3.5 or 2.7.7) and
through bd's embedded engine, the marks per operation are identical on both versions: `create` 1
(`issues`), `update` 1, `label add` 1 (`labels`), `dep add` 1 `dependencies` + 1 `issues`,
`comments add` 1, `close` 2, `import` of 50 issues with 2 labels each 50 `issues` + 100
`labels`. bd writes one row per statement, so per-row marking only changes multi-row statements
from other SQL clients (bh's own SQL, an operator's ad hoc SQL).

### 3. Everything that counts or reads marks

| Reader | What it does with marks | Per-row marks |
|---|---|---|
| `fence_audit` `stale_marks` (`stale_marks_at`) | counts marks **not** at the live epoch | verdict unchanged: zero stays zero, non-zero stays non-zero. A stale writer's 5-row insert committed past the FK under `dolt_force_transaction_commit` counts 2 stale marks on 2.3.5 (statement + sentinel) and 6 on 2.7.7; both flag it. The evidence list is `LIMIT`ed (`evidence_limit`). |
| `fence_audit` `late_writes` / `epoch_regressed` | read `bh_writer` history and `dolt_log`, not marks | unaffected |
| adopt sentinel lookup (`_fence.lookup_bump`) | `COUNT(*) … WHERE id = 'adopt-<e>'`, then `dolt_history_bh_write_mark WHERE id = …` | primary-key filter, does not scale with mark count (below) |
| orphan merge (`fence_orphan`, `merge_restamping`) | re-stamps every mark not at the live epoch, logs how many | count is reporting only; the re-stamp is one `UPDATE` (cost below) |
| adopt bump (`_schema` bump statements) | `DELETE FROM bh_write_mark WHERE epoch < e` | one `DELETE` (cost below) |
| `writer_adopt`, `hive_forward` grants | need `INSERT` on `bh_write_mark` | unaffected |

No reader treats the mark count as a write count, and no test outside the canary and
`test_fence_data_int.py` asserted one (`bh-2uwj1` ran writer-fence A and B on 2.7.7: only that
test failed). Re-run on this branch on 2.7.7: `test_fence_composed_int.py`, `test_fence_orphan_int.py`,
`test_fence_data_int.py`, `test_fence_cutover_int.py`, `test_writer_adopt_int.py`,
`test_guard_writer_gate_int.py`, `test_host_fence_int.py`, `test_hive_forward_int.py`,
`test_placement_authority_int.py` and `test_epoch_fencing_int.py`: **99 passed**, including the
server-mode orphan merges (guarded and unguarded) and the forward path.

### 4. Cost of one mark per row

Single-statement `INSERT` of N rows into the stand-in `issues` (short rows), CLI, then commit and
push to a `file://` remote. "Plain" is the same rows on a store without the guard.

| N rows | marks 2.3.5 / 2.7.7 | push bytes guarded, 2.3.5 / 2.7.7 | push bytes plain | write time 2.3.5 / 2.7.7 |
|---|---|---|---|---|
| 100 | 1 / 100 | 4,139 / 13,733 | 3,341 | 0.51 s / 0.23 s |
| 1,000 | 1 / 1,000 | 17,633 / 108,105 | 16,835 | 3.2 s / 0.87 s |
| 10,000 | 1 / 10,000 | 151,027 / 1,038,917 | 150,233 | 28.6 s / 6.9 s |

So a mark costs about **90 bytes per written row** in the pushed delta on 2.7.7 (UUID key,
epoch, table name), and it stays in Dolt history after the next adopt deletes it. With these
short stand-in rows that is about 7× the plain delta; bd's real rows are much wider, so the ratio
is smaller in practice, but the absolute cost is the number to plan with: 1 MB per 10,000 rows
written in multi-row statements. 2.7.7 wrote the guarded rows 3 to 4 times faster than 2.3.5.
Commit and push times stayed within 0.13 to 0.27 s on both. Timings are one run each on a busy
host, evidence for orders of magnitude only.

Reads that touch marks, on the same stores and on a 200-commit history:

| Read | 2.3.5 | 2.7.7 |
|---|---|---|
| stale-mark count, 10,000 marks live | 0.17 s | 0.20 s |
| all mark ids `AS OF` (orphan-merge before/after), 10,000 marks | 0.19 s | 0.17 s |
| `DELETE … WHERE epoch < e` retiring 10,000 marks (adopt bump) + commit | 0.41 s | 0.44 s |
| 200 commits × 50 rows: marks live / `dolt_history_bh_write_mark` rows | 201 / 20,301 | 10,001 / 1,005,201 |
| adopt sentinel `dolt_history_bh_write_mark WHERE id = …` on that history | 0.20 s | 0.17 s |
| full `COUNT(*)` of `dolt_history_bh_write_mark` on that history (no product path does this) | 0.30 s | 0.86 s |

Nothing in the product path scans mark history without a key filter. Marks between two adopt
bumps grow linearly with rows written; the bump retires them in one statement.

### 5. The mark-in-procedure shape

On 2.7.7 the two shapes the canary used to reject as broken now work: a guard with the mark
insert moved into the procedure, and a guard with the mark after the `CALL`, both leave the
expected per-row marks under autocommit and in transactions, and refusals roll them back. On
2.3.5 both lose marks (in transactions, and after the `CALL`). **Not adopted.** The guard is
committed data: every replica of a hive runs the same triggers on whatever Dolt it has, and with
2.3.5 kept as best effort a mixed fleet is possible, where either shape would let a 2.3.5
replica's writes go unmarked (no stale-epoch FK violation, no `stale_marks`). The inline shape
works on both and costs nothing extra. The static shape check (`guard_shape_violations`) keeps
refusing both shapes on every version; the engine check pins them as working on 2.7 so a change
there is seen.

## Changes made

The guard DDL is **unchanged**. The canary and the product-guard test are made version-aware:

- `tests/harness/trigger_canary.py`: `DoltProfile` and `DOLT_PROFILES`, one profile per
  measured band: `>=2.3.5,<2.4` (measured 2.3.5) and `>=2.7.7,<2.8` (measured 2.7.7), with the
  five behaviours that differ (R5.2, R5.3, R5.4, R5.7, `DATETIME(6) - INTERVAL`).
  `dolt_profile(version)` refuses any version in no band (2.4.x to 2.6.x, 2.7.0 to 2.7.6, 2.8+,
  unparsable), with a message naming condition 9. `check_guard_marks` takes the profile and
  asserts `expected_marks` (one per statement on 2.3, one per row on 2.7, never zero); its
  matrix gained a multi-row `UPDATE` and `DELETE`, and its refusal half now runs four non-writer
  shapes (single and multi-row, autocommit and transaction, `INSERT`/`UPDATE`/`DELETE`), each
  checked to leave neither rows nor marks.
- `tests/test_fence_trigger_canary_int.py`: every engine assertion reads the installed profile
  and asserts that band's state in both directions (a fix where a bug is expected, or a
  regression where a fix is expected, is red). New `test_installed_dolt_has_a_measured_trigger_profile`.
  The `active_branch()` check compares a string the guard's own `COALESCE` yields instead of a
  rendered boolean (CSV `true` became `1` from 2.4.2). The flipped-guard non-vacuity test gained
  `_mark_dropped`, which fails the engine check on every band; the other two flips fail it where
  the engine loses the mark (2.3) and are pinned as working where it does not (2.7). R5.7 on the
  fixed band asserts the server answers both merge parents.
- `tests/test_fence_data_int.py`: the product-guard matrix uses the same statements and
  `expected_marks`; refusal checks rows and marks for every non-writer shape.
- `tests/test_fence_trigger_canary_pin.py` (fast gate): every Dolt pin must have a measured
  profile; band selection, refusal of unmeasured versions, non-overlap and `expected_marks` are
  unit-tested.
- Docs: `fence_schema.py`, `write_guard.py` and the `bh-sieai` spike (addendum) state the 2.7
  behaviour and why the shape is kept.

**Not changed, on purpose:** `DEFAULT_RANGES` stays `dolt >=2.3.5,<2.4` (the pin move,
`bh-e11pm`, owns it), so on 2.7.7 the canary is run with
`BH_FENCE_CANARY_DOLT_RANGE='>=2.7.7,<2.8'`. The range is the pin tripwire; the profile is the
engine expectation, and a version needs both.

### Canary results, this branch

| Suite | Dolt 2.3.5 | Dolt 2.7.7 (range `>=2.7.7,<2.8`) |
|---|---|---|
| `tests -m fence_canary` (canary + `test_fence_data_int.py`) | **24 passed** | **24 passed** |
| `test_fence_trigger_canary_int.py` before the change | passed (`bh-2uwj1`) | 4 of 10 failed: guard marks, R5.2 (first of R5.2–R5.4), R5.7, `DATETIME` |
| wrong-profile cross-check (each engine check given the other band's profile) | 5 of 5 refused | 5 of 5 refused |
| full `just fence-canary` scope, with `packages/beadhive-hq-storage-dolt/tests` | **26 passed** | not run (`bh-9adc1`, below) |
| `tests/test_fence_trigger_canary_pin.py` (fast gate, no engine) | 44 passed | — |

The wrong-profile cross-check was a throwaway test that hands each engine check the other band's
profile and requires `AssumptionBroken`: it proves the per-version assertions discriminate, so a
2.7 engine cannot pass the 2.3 expectations or the reverse.

`packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py` also carries the
`fence_canary` marker (merge/cherry-pick/revert trigger contract, invoker-checked trigger DML);
its module fixture pins it to 2.3.5, which is `bh-9adc1`'s to make version-aware. It passed on
2.3.5 here (the 26 above); this spike's merge probe covers the merge half on 2.7.7.

## Verdict — **safe on Dolt 2.7.7 with the changes made**

The guard DDL is safe on 2.7.7 as is: every refusal measured on 2.3.5 holds on 2.7.7, with the
same rollback of the refused statement's rows and marks, across statement shapes, transaction
modes, engines, sessions that ignore the error and `dolt_force_transaction_commit`. Nothing the
guard refuses on 2.3.5 was accepted on 2.7.7. What changes is the mark count (one per row) and
with it more checking per statement; nothing reads the count as a write count, and the cost is
about 90 bytes of pushed history per row written in a multi-row statement, nothing for bd's own
single-row writes. What was not safe as shipped is the **canary**: it encoded 2.3.5 bugs and so
could only be passed on 2.7.7 by weakening it. It now asserts each measured version's behaviour
and refuses unmeasured ones.

Scope of the verdict: Dolt 2.7.7 only (not 2.7.0 to 2.7.6, which the canary refuses), x86_64
Linux, bd 1.3.0, the Dolt CLI and a single private `sql-server`.

## Recommendation

- **`bh-bwo53`** (one supported-version check for HQ SQL): nothing in the guard blocks it any more.
  Its range must not be wider than what the canary has a profile for; today that is 2.3.5 and
  `>=2.7.7,<2.8`. Accepting 2.4.x to 2.6.x or 2.7.0 to 2.7.6 would need those measured first.
- **`bh-9adc1`** (version-aware semantics tests): make
  `test_dolt_semantics_int.py`'s module pin version-aware the same way (it is still
  `fence_canary`-marked and still pinned to 2.3.5, so `just fence-canary` fails on 2.7.7 until
  then); consider reusing `harness.trigger_canary.dolt_profile` for its bands. The merge,
  cherry-pick and revert trigger contract there should be re-run on 2.7.7 (only merge was probed
  here).
- **`bh-6q7g3`** (remaining setups): the shared-server shape (several hives on one server) was not
  run; neither were TLS, S3/`aws://` remotes or the full integration lane. Of the guard, only a
  single private `sql-server` was exercised. A **mixed fleet** (one replica on 2.3.5, another on
  2.7.7, same hive) was reasoned about, not run: run the composed fence on one with one of each.
- **`bh-e11pm`** (the pin move): set `DEFAULT_RANGES["dolt"]` to the qualified band and update
  `test_the_default_ranges_are_pinned_and_admit_todays_pins`. If 2.3.5 stays accepted as best
  effort, the range needs a union (`>=2.3.5,<2.4` or `>=2.7.7,<2.8`), which `SpecifierSet`
  cannot express: either add `||` support to `canary_ranges` or keep the range at the pin's band
  and leave 2.3.5 to its profile. Then run `just fence-canary` on the installed binary.
  Published wording (for the operator to approve, not changed here): the guard is qualified on
  Dolt 2.3.5 and 2.7.7; on 2.7.x it leaves one mark per row.
- **2.3.5 best effort, what is no longer tested on it after the pin moves:** nothing in this
  bead; the canary keeps its 2.3.5 profile and passes on 2.3.5. Once the pin and the installed
  hosts move, the 2.3.5 band is only exercised where someone runs the canary on a 2.3.5 binary.

### Not verified

- Dolt 2.7.0 to 2.7.6 (the profile table refuses them) and any 2.7.x after 2.7.7 (inside the
  2.7 band, so the canary holds it to 2.7.7's expectations, but not run here).
- The shared-server shape, TLS, S3 remotes, non-x86_64 platforms, bd 1.3.4 against 2.7.7 for the
  guard (`bh-2uwj1` ran bd 1.3.4 on 2.7.7 for other lanes), and a mixed-version fleet.
- Merge-time cost beyond the probes above (no long-lived hive history was replayed), and the
  operator's or bh's own multi-row SQL volumes in practice.
- `hq-service` (separate repository).
