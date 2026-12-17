# Spike `bh-wu4iq3`: rehearsing the bd 1.3.4 -> 1.4.0 store migration on copies

**Bead:** `bh-wu4iq3` · **Seat:** `dev/migprep` · **Molecule:** `bh-h4a82k` (bd 1.4.0 on the
/v0 HTTP API)
**Feeds decision on:** `bh-sdm68x` (GO/NO-GO on migrating the real bd to 1.4.0).
**Runbook:** [UPGRADING.md, "Prepared: bd 1.3.4 -> 1.4.0"](../UPGRADING.md#prepared-bd-134--140--the-store-migration-not-run).
**Test lane reused:** [`bh-2jtgy2`](bh-2jtgy2-bd-1-4-0-test-lane.md).

Run on 2026-12-14 on the x86_64 Linux factory. **Nothing was migrated for real.** Production
stays on bd 1.3.4; no pin in the tree moved (the [pin checklist](#pin-checklist-for-cutover-day-not-applied)
lists what moves on cutover day). bd 1.4.0 ran only as the test binary
`/home/bees/.local/lib/beadhive/bd-test-1.4.0/bd` (sha256 `f4c1bb23…`, `bd version 1.4.0
(98652e20e)`), never on `PATH`.

## Question

What does the one-way store migration (schema v66 -> v74, `bd migrate schema`) do to the
factory's real databases, how long does it take per database and per GB, what breaks, what is
the whole window, and does the multi-clone order (one migrator, the others adopt) work?

## Method

### The source: a cold copy that already existed

The brief expected to copy a subset of a 40 GB server. The 40 GB is mostly not data. A
metadata-only `du` (stat, no open) of the live data dir `/data/bees/beads/shared-server/dolt`:

| Part | Size |
|---|---|
| the 39 databases | 7.37 GB (`bh` 4.75 GB, `hq` 0.88 GB, `hl` 0.53 GB, `bhui` 0.44 GB, the other 35 under 0.25 GB each) |
| `.dolt/tmp` (7,658 `nbs-spool-*` files) | 14.93 GB |
| `.dolt_dropped_databases` (25 dropped databases kept for undrop: restore tests and rehearsals such as `bh_scr_*`, `bh_rh*`, `bh_cut_fresh*`) | 17.61 GB |
| total | 39.92 GB |

The rehearsal therefore copied **every database**, not a subset. The source was not the live server:
it was the cold copy taken on 2026-11-29 before the Dolt 2.7.7 move and verified file by file
against the source (`~/.beadhive/backups/dolt-pre-2.7.7-20261129/data`, 39 databases, 7.15 GB,
schema v66, written by Dolt 2.3.5; see its `ROLLBACK.md`). It differs from today's live set in age
(two weeks) and in one name (`beads` there is `bh_gw` now). It is a full rehearsal of the database
set as of 2026-11-29, not of today's data.

### The fence

Every command that opened a copy ran inside `docs/spikes/scripts/bh-wu4iq3/fence.py`, a
`bwrap` sandbox with:

- its own network namespace (loopback only), so the live server's `127.0.0.1:3308` and every
  per-hive `bd serve` port are unreachable;
- the host root bound read-only, so `/data` cannot be written;
- a tmpfs over `$HOME` (hides `~/.beads`, `~/.beadhive`, every endpoint record), with only the
  toolchain binaries, the checkout and the read-only source bound back;
- one writable directory, under `/home/bees/scratch-builds/`.

`scripts/isolate` was not used: its tmpfs `$HOME` hides the source and its only writable
scratch is removed when the command exits. Passes 1 to 3 and the adopt run used a shell version
of the same fence (`fence.sh`, the same `bwrap` arguments; the reports still name it). It was
ported to Python because the native impact map owns no `docs/spikes/**/*.sh` path, and pass 4
re-ran pass 3's databases through `fence.py` with the same results. The drivers re-check the
fence from inside before
doing anything (3308 refuses; the live data dir and the source are not writable; no
`BD_ALLOW_*` variable is set), and refuse otherwise.

### The drivers

- `rehearse.py` copies each database (`cp -a`) into the scratch dir after checking that the
  filesystem keeps 10 GB free once the copy and a growth allowance equal to its size are
  counted. It serves them from one scratch `dolt sql-server` (Dolt 2.7.7, the pin) and gives
  each a bd workspace (`dolt_mode: server`, the scratch port, `dolt.auto-start: false`). Per
  database: read with bd 1.3.4 (count, ready, schema, remotes, triggers, dirty tables);
  optionally `bd dolt commit` a dirty working set with bd 1.3.4; `bd migrate schema --json` with
  bd 1.4.0; then schema and triggers again, a second `migrate schema` (must be a no-op),
  `recompute-blocked`, the same counts, the head after those reads, one write (create + close),
  `bd doctor --json`, and bd 1.3.4 against the migrated store. `--rollback-db` replays the
  rollback for one database.
- `adopt.py` runs three scratch servers (A, B, C standing for three hosts), each with a copy of
  one database, all pointed at one `file://` remote in the scratch dir.

Copies carry their real `origin` remote (S3 or Git). bd 1.4.0 refuses to migrate a
remote-backed database without `--force` (the remote-migrate gate). The rehearsal did not use
`--force` or `BD_ALLOW_REMOTE_MIGRATE`: after recording the refusal it removed the copy's
remotes on the scratch server and migrated. That also guarantees nothing could be pushed.

### Commands run

```sh
W=/home/bees/scratch-builds/migprep/work
SRC=/home/bees/.beadhive/backups/dolt-pre-2.7.7-20261129/data
F=docs/spikes/scripts/bh-wu4iq3
R=$(git rev-parse --show-toplevel)   # the real path: the fence hides the ~/.beadhive symlink
# pass 1: all 39 databases, largest first; rollback replay on hq       (04:17Z, 709 s wall)
python3 $F/fence.py $W $SRC -- python3 -I "$R/$F/rehearse.py" --dbs bh,hq,hl,...,rst \
    --rollback-db hq --doctor-max-bytes 6000000000
# pass 2: bh again plus the 17 databases pass 1 could not migrate, with --commit-dirty
python3 $F/fence.py $W $SRC -- python3 -I "$R/$F/rehearse.py" --dbs bh,hl,bhui,...,agf \
    --commit-dirty --rollback-db hl --doctor-max-bytes 6000000000     # (04:30Z, 357 s wall)
# pass 3: guard trigger counts on three cut-over databases (bh_frame, bh_infra, hl)
python3 $F/fence.py $W $SRC -- python3 -I "$R/$F/rehearse.py" --dbs bh_frame,bh_infra,hl --commit-dirty
# pass 4: the same through fence.py, with a rollback replay on bh_frame
# the multi-clone half, on bh_hq
python3 $F/fence.py $W $SRC -- python3 -I "$R/$F/adopt.py" --db bh_hq
```

The reports are in [`scripts/bh-wu4iq3/results/`](scripts/bh-wu4iq3/results/). Host load was 10
to 28 (1-minute average, 32 cores) throughout: other agents were running.

## Results

### 1. Every database migrated; per database

Sizes are the 2026-11-29 copy. "migrate s" is the wall time of `bd migrate schema --json`.
Pass 1 had all 39 databases on the scratch server (the live layout), pass 2 had 18.

| db | size MB | copy s | remote | dirty tables before | migrate s, 39 dbs on server | migrate s, 18 dbs | growth MB | ready 1.3.4 -> 1.4.0 | write probe |
|---|---|---|---|---|---|---|---|---|---|
| `bh` | 4061.7 | 13.65 | s3 | `bh_write_mark` | 23.56 | 13.05 | 53.0 | 1042 -> 1042 | ok |
| `hq` | 857.1 | 2.62 | git+ssh | – | 20.15 | – | 4.0 | 198 -> 198 | ok |
| `hl` | 495.5 | 1.60 | git+ssh | `bh_write_mark`, `dependencies`, `issues`, `labels` | refused (dirty) | 7.29 | 4.1 | 120 -> 121 | ok |
| `bhui` | 431.2 | 1.04 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.07 | 8.1 | 112 -> 112 | ok |
| `bh_app` | 245.0 | 1.12 | git+ssh | – | 15.89 | – | 4.0 | 50 -> 51 | ok |
| `ah` | 199.9 | 0.82 | git+ssh | – | 19.71 | – | 4.0 | 64 -> 64 | ok |
| `bh_infra` | 146.6 | 0.44 | git+ssh | none | 17.40 | – | 4.0 | 40 -> 39 | refused by `bh-guard` (not the writer) |
| `bh_baml` | 107.4 | 0.45 | git+ssh | – | 16.20 | – | 4.0 | 12 -> 12 | ok |
| `_HUB_ISSUES_NO_IDS` | 92.7 | 0.36 | none | – | 17.90 | – | 28.4 | 1734 -> 1737 | ok |
| `beads` (now `bh_gw`) | 92.0 | 0.30 | git+ssh | – | 16.10 | – | 4.0 | 10 -> 9 | ok |
| `obs` | 91.6 | 0.29 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.28 | 4.0 | 56 -> 56 | ok |
| `bh_cp` | 71.1 | 0.21 | git+ssh | – | 16.09 | – | 4.0 | 21 -> 21 | ok |
| `bh_hp` | 68.2 | 0.21 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.78 | 4.0 | 3 -> 3 | ok |
| `ag_run` | 51.9 | 0.17 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.98 | 4.0 | 39 -> 39 | ok |
| `bh_frame` | 49.7 | 0.16 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 6.57 | 4.0 | 1 -> 1 | ok |
| `nvhack` | 48.8 | 0.14 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 6.89 | 4.0 | 91 -> 91 | ok |
| `bh_skls` | 45.6 | 0.13 | git+https | – | 16.22 | – | 4.0 | 8 -> 8 | ok |
| `bh_hq` | 24.8 | 0.10 | git+ssh | – | 16.05 | – | 4.0 | 20 -> 20 | ok |
| `bbox` | 22.3 | 0.07 | git+ssh | – | 17.37 | – | 4.0 | 3 -> 3 | ok |
| `ag_infra` | 16.8 | 0.11 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.30 | 4.0 | 73 -> 76 | ok |
| `dxnvh` | 14.2 | 0.17 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.08 | 4.0 | 22 -> 22 | ok |
| `bd_0xl0c1` | 13.6 | 0.14 | git+ssh | – | 16.12 | – | 4.0 | 1 -> 1 | ok |
| `jsmm` | 12.1 | 0.10 | git+https | – | 16.65 | – | 4.0 | 1 -> 1 | ok |
| `jsmd` | 9.4 | 0.12 | git+https | – | 16.74 | – | 4.0 | 2 -> 2 | ok |
| `bh_ap` | 9.0 | 0.08 | git+https | – | 17.12 | – | 4.0 | 1 -> 1 | ok |
| `fork_beads` | 8.8 | 0.05 | git+https | – | 16.75 | – | 4.0 | 0 -> 0 | ok |
| `bh_oci` | 8.4 | 0.06 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 8.34 | 4.0 | 15 -> 15 | ok |
| `orca` | 8.1 | 0.05 | git+https | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 8.14 | 4.0 | 1 -> 1 | ok |
| `bvend` | 4.2 | 0.06 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 7.52 | 4.0 | 1 -> 1 | ok |
| `sgen` | 2.7 | 0.03 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 8.19 | 4.0 | 0 -> 0 | ok |
| `beads_global` | 2.0 | 0.01 | none | – | 16.92 | – | 4.0 | 0 -> 0 | ok |
| `ag_cp` | 2.0 | 0.03 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 8.79 | 8.1 | 3 -> 3 | ok |
| `bh_ndl` | 1.9 | 0.03 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 8.95 | 4.0 | 1 -> 1 | ok |
| `ag_hp` | 1.6 | 0.03 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 10.26 | 4.0 | 6 -> 6 | ok |
| `agf` | 1.4 | 0.03 | git+ssh | `bh_write_mark`, `issues`, `labels` | refused (dirty) | 9.37 | 4.0 | 1 -> 1 | ok |
| `exh` | 1.1 | 0.03 | git+file | – | 16.54 | – | 4.0 | 2 -> 2 | ok |
| `unp` | 1.1 | 0.02 | git+file | – | 16.23 | – | 4.0 | 1 -> 1 | ok |
| `bex` | 1.0 | 0.03 | git+file | – | 17.03 | – | 4.0 | 0 -> 0 | ok |
| `rst` | 0.5 | 0.01 | none | – | 16.93 | – | 4.0 | 2 -> 2 | ok |

"–" in the dirty column: pass 1 did not record it; those databases migrated without a commit.
On every migrated database:

- the schema went from 66 to 74 in 8 commits (`0067_add_versioned_beads_schema` to
  `0074_create_id_tombstones`, committer `root`);
- a second `bd migrate schema` was a no-op (rc 0, under 0.4 s);
- the issue count was the same before and after;
- `recompute-blocked` corrected 0 rows, except `ag_infra` (3) and `_HUB_ISSUES_NO_IDS` (refused:
  "needs a clean working set", its `dependencies` table was dirty);
- bd 1.3.4 refused the migrated store, with rc 1 and `schema version mismatch: database is at
  v74, binary knows up to v66 (8 migrations ahead)`;
- `bd doctor --json` exited 1 everywhere, with warnings only (no error-status check). The
  warnings that appear on every database (Agent Documentation, Gitignore, Project Gitignore,
  Project Identity, Clone-Local FKs, Dolt Locks, Dolt Status) are mostly the scratch workspace
  not being a git checkout. **`bd doctor`'s exit code is not a usable gate**: read its checks.

The three cut-over databases checked in passes 3 and 4 (`bh_frame`, `bh_infra`, `hl`) had 44 `bh_*`
triggers before and after: **the writer fence survives the migration**, and on `bh_infra` (a
factory replica of a hive the Mac writes) it still refused the post-migration write.

The rollback replays (`hq` in pass 1, `hl` in pass 2, `bh_frame` in pass 4): stop the server
(0.1 to 0.6 s), replace the migrated directory with the source copy (0.1 to 2.2 s), start (0.5
to 2.5 s), and bd 1.3.4 read the restored store at schema 66 with the original count (1007, 1982
and 262).

### 2. Per GB: the migration is not proportional to size

| | pass 1 (39 dbs on the server) | pass 2 (18) | pass 3 (3) | pilot (2) |
|---|---|---|---|---|
| databases migrated | 22 | 18 | 3 | 2 |
| GB migrated | 5.88 | 5.23 | 0.68 | 0.03 |
| `migrate schema` total | 379.7 s | 147.8 s | 9.8 s | 3.2 s |
| seconds per GB (total / GB) | 64.5 | 28.2 | 14.4 | – |
| small database, median (min-max) | 16.7 s (15.9-20.2) | 7.8 s (6.6-10.3) | 3.1 s (2.8-3.9) | 1.6 s |
| `bh` (3.97 GB) | 23.6 s | 13.1 s | – | – |
| copy (`cp -a`, same disk) | 3.5 s/GB | 3.2 s/GB | 2.6 s/GB | – |

The 8 migrations themselves take 1.1 to 1.4 s on a small database (first to last schema commit
timestamp) and about 6 to 8 s on `bh`. The rest grows with **the number of databases on the server**,
about 0.42 s per database (16.7 s at 39, 7.8 s at 18, 3.1 s at 3, 1.6 s at 2), whatever the
database's size. A rough model for every pass: `t ≈ 1 s + 0.42 s × (databases on the server) +
1.5 s/GB`. Per GB the migration costs about 1.5 s (`bh` minus the median small database: 6.8 s
for 3.97 GB in pass 1, 5.3 s in pass 2). A seconds-per-GB figure for the whole set (64.5 s/GB
in the live layout) only means something for this server's mix of one 4 GB database and 38
small ones.

Growth: 4 MB per database (the new tables and the schema commits), 53 MB on `bh` and 28 MB on
`_HUB_ISSUES_NO_IDS`. Migration 0067 adds columns to every `issues` row (on `bh_hq`, 274 rows
modified and 822 cells added), which is the `bh` growth. Across all 39 databases the copies grew
by about 0.3 GB. Disk stayed at or above 16.9 GB free on `/` (the scratch filesystem) in every
pass; `/data` was never written.

### 3. Most stores have a dirty working set, and bd 1.4.0 refuses to migrate those

17 of the 39 databases refused in pass 1:

```text
Error: failed to open database: failed to initialize schema: schema migration: pending schema
migrations alter pre-existing dirty tables: issues; run 'bd dolt commit' to commit the working
set at the current schema, then re-run the migration (gastownhall/beads#4566)
```

All 17 had uncommitted `issues` and `labels` rows (`hl` also `dependencies`) in the working
set of the cold copy, beside the fence's `bh_write_mark`. Every cut-over database whose working
set was recorded had a dirty `bh_write_mark`. In pass 2 `bd dolt commit` with bd 1.3.4 (1.0 to
1.7 s each) made all 17 migrate. The live stores should be assumed to look the same: **commit
every working set with the old bd before migrating**, and look at what is in it first
(`SELECT * FROM dolt_status`), because committing someone's uncommitted change also publishes it
at the next push.

### 4. The multi-clone order (on `bh_hq`)

| Step | Clone | bd | Result |
|---|---|---|---|
| publish before | A | 1.3.4 | `bd dolt push` rc 0, 2.7 s |
| pull with the old bd first | B, C | 1.3.4 | `bd dolt pull` rc 0, 0.4 s each |
| migrate, remote-backed | A | 1.4.0 | refused, rc 1: `refusing to auto-apply 8 pending schema migrations to a remote-backed database (v66 -> v74)`. The JSON names two options: `migrate` (`bd migrate --force`, then `bd dolt push`) for the single designated migrator, `adopt` (`bd bootstrap`) for everyone else |
| migrate (remote removed for the step, added back after) | A | 1.4.0 | rc 0, 1.9 s, schema 74 |
| publish the migrated schema | A | 1.4.0 | `bd dolt push` rc 0, 0.3 s |
| the forgotten host pulls | C | 1.3.4 | `bd dolt pull` **rc 0**, 6.6 s: a fast-forward to schema 74 |
| the forgotten host reads | C | 1.3.4 | refused, rc 1, schema skew (v74 vs v66) |
| the adopter pulls | B | 1.4.0 | **refused**, rc 1: the same remote-migrate gate (pending migrations on a remote-backed database) |
| the adopter runs bd's own `adopt` option | B | 1.4.0 | `bd bootstrap --yes --json` rc 0 with `"action": "none"`, `"reason": "Database bh_hq already exists on server"`: it does nothing; schema stays 66 |
| the adopter reads | B | 1.4.0 | refused: `database is at v66, binary expects v74` |

So **an adopter cannot adopt with bd 1.4.0** when its database already exists: `bd dolt pull`
hits the gate and `bd bootstrap` does nothing. What works is the old bd's `bd dolt pull` after
the migrator has pushed (a fast-forward, because the adopter had nothing unpushed), then the
new bd. The runbook keeps the old bd's store path for that step. Not rehearsed: an adopter with
commits of its own (the pull would be a merge across the schema change: do not do it; push or
discard first), `bd migrate --force` itself (only removing the remote was), and real S3 or Git
remotes.

### 5. bd 1.4.0 changes that surfaced on real data

- **`external:` dependencies now hold a bead out of `bd ready`.** `bh-infra-h9sk.1` (blocked by
  three `external:…` capability deps) and `bh-gw-sv4` (one) were ready on 1.3.4 and not on
  1.4.0. Same family as bh-2jtgy2's finding that claim and close refuse them now. Any hive with
  `external:` deps will see fewer ready beads after the move.
- **Reads can write.** After the migration a read (`count` or `ready`) committed `bd: wake 1
  expired defer(s)` on `bh_app` and `hl`: a deferred bead whose `defer_until` had passed went
  back to open (`bh-app-78q6.7`, deferred until 2026-10-01, then ready). That is a write by a
  read verb. On a cut-over replica that is not the writer it would hit the guard; that case
  did not occur in the rehearsal and was not tested; `bh-h4a82k.8` (prove or contain a read that
  wakes an expired defer on a non-writer 1.4.0 replica) is the pre-GO bead for it. `ag_infra`
  (73 -> 76) and
  `_HUB_ISSUES_NO_IDS` (1734 -> 1737) gained ready beads too, not broken down per bead; on
  `ag_infra` `recompute-blocked` also corrected 3 stale `is_blocked` flags.
- **The migration adds versioned tables the fence does not know.** New in v74:
  `epoch_minted_addresses`, `id_tombstones`, `issue_versions`, `store_epoch` (versioned) and
  `wisp_id_tombstones` (ignored by the existing `wisp_%` pattern). `fence_schema.GUARDED_TABLES`
  lists the 14 versioned v66 tables; the four new ones are in neither it nor
  `UNGUARDED_BD_TABLES`, so they are unfenced until someone decides which list each belongs in.
  The guard's 44 triggers on the old tables are untouched (section 1).
- **A non-writer can migrate.** On `bh_infra`, a copy that is not its hive's writer, the
  migration succeeded (the guard does not fire on the DDL), and only the later write was
  refused. Nothing in bd or bh stops the wrong clone from migrating: the runbook has to choose
  the migrator per hive.
- **bd 1.3.4 with `BD_IGNORE_SCHEMA_SKEW=1`** would open a migrated store (bd says so in the
  refusal hint). The runbook's environment check refuses that variable on every host.

## The full window, estimated

From the measurements above, and from bh-hfjbtx.3 for pushes (whole-store pre-push `dolt fsck`
on `bh`: 469 to 475 s; production push median 391 s, maximum 620 s). Serial, factory only:

| Step | Estimate | Basis |
|---|---|---|
| stop loops, seats, `bd serve`, the city | 2 min | |
| commit working sets with bd 1.3.4 (39) | 1 min | 1.0-1.7 s each (pass 2) |
| push every remote-backed database with bd 1.3.4 | 10-15 min | `bh` 7-10 min (fsck), the other 2.6 GB a few minutes |
| stop the server, cold-copy the 39 databases (7.4 GB) | 2-3 min | 3.2-3.5 s/GB on one disk; `/data` to `/home` not measured |
| install the toolchain with bd 1.4.0, start the server | 2-3 min | |
| `bd migrate schema` (39) | 11-12 min | 15.9-23.6 s each with 39 on the server (pass 1) |
| `recompute-blocked`, a read and a write per database | 2 min | under 2.2 s each |
| `bd doctor --json` (39) | 5 min | 6-18 s each at 39 (pass 1); can run after reopening |
| push every migrated database with bd 1.4.0 | 10-15 min | the same fsck cost as before |
| start `bd serve`, loops; `bh hive ready` per hive | 5 min | |
| **total factory downtime** | **about 50-65 min** | two `bh` pushes are a third of it |

The migration itself is about 12 minutes; the pushes are the long pole. Running the per-database
migrations in parallel was not tested. The Mac (`xeno-mac`) and the frames add their own
migrate-or-adopt time after the factory's push; that was not measured (no access from here).

**Should a full rehearsal run once disk is freed?** The disk was not the limit: the whole
database set fits (7.4 GB plus 0.3 GB growth, with 16.9 GB or more left on `/`). What this
rehearsal lacks is fresh data: the copy is from 2026-11-29. Recommendation: run `rehearse.py`
once more on the cutover-day cold backup (a copy of it under `/home/bees/scratch-builds/`, about
12 minutes with every database on the server) if the operator wants today's data proved before
the first push. It is not needed to decide GO.

## Pin checklist for cutover day (NOT applied)

None of these moved in this bead: it changes only `docs/` (`git diff --stat` from the bead's
base, the molecule container `wt/bead/epic/bh-h4a82k`, lists `docs/UPGRADING.md`, this report
and `docs/spikes/scripts/bh-wu4iq3/` and nothing else), and `[tools.bd]` in
`scripts/toolchain.toml` still says 1.3.4 (the container's `[tools.bd-test]` entry is bh-2jtgy2's
test binary). On cutover day, as one change, after the operator's GO on `bh-sdm68x`:

| # | Where | Today | Cutover |
|---|---|---|---|
| 1 | `flake.nix` `beadsReleaseCommit`, `beadsReleaseAssets` (3 SRI hashes), `version`, the `v1.4.0` URL, and the comment above them (schema v66, "the v62 -> v66 migration") | 1.3.4, `7ef2fd05…` | 1.4.0: commit of the `v1.4.0` tag (`bd version` prints `98652e20e06d`); hashes from the release's `checksums.txt` (linux amd64 `aa15ed06…`, linux arm64 `aeeb3adf…`, darwin arm64 from the same file); comment: schema v74 |
| 2 | `docker/toolchain-metadata.json` | bd 1.3.4 | regenerate with `just toolchain-metadata` |
| 3 | `scripts/toolchain.toml` `[tools.bd]` (version, url, sha256, source) | 1.3.4 | 1.4.0; then drop `[tools.bd-test]` or point it at the next candidate |
| 4 | `tests/harness/trigger_canary.py` `DEFAULT_RANGES["bd"]`; `docs/CONFIGURATION.md` (`BH_FENCE_CANARY_BD_RANGE` default); the `flake.nix` PIN BUMP comment | `>=1.3.0,<1.4` | `>=1.3.0,<1.4 \|\| ===1.4.0` (the range bh-2jtgy2 proved, 39 canary checks green), after `just test-bd-next fence-canary` on the final binary |
| 5 | `src/beadhive/bd_version.py` `RELEASED_BD_ADVICE` | "a released bd 1.3.x, 1.3.0 or newer" | "a released bd 1.4.x, 1.4.0 or newer": a 1.3.x bd cannot open a migrated store |
| 6 | `src/beadhive/bd_floor.py` `MIN_ATOMIC_CLAIM_BD` (held together with 5 by `tests/test_dolt_fix_advisory.py`) | (1, 3, 0) | (1, 4, 0), so bh refuses a 1.3.x bd by name instead of bd's schema-skew error |
| 7 | `scripts/check-channel-toolchain.py` `MINIMUM_BEADS_VERSION` | (1, 3, 0) | (1, 4, 0) |
| 8 | `packages/beadhive-beads-client/.../session.py` `MIN_BD_VERSION` | (1, 3, 0) | optional (1, 4, 0); the client already negotiates with a 1.4.0 server (bh-2jtgy2) |
| 9 | `src/beadhive/fence_schema.py` `GUARDED_TABLES` / `UNGUARDED_BD_TABLES`, `fence_data.TRIGGER_COUNT` (44) and the canary's "node short of 44" | the 14 v66 tables | classify `epoch_minted_addresses`, `id_tombstones`, `issue_versions`, `store_epoch` (section 5). **A design decision; filed as `bh-h4a82k.6` (guard the four new v74 versioned tables in the fence), a pre-GO bead** |
| 10 | tests that pin the version: `tests/test_flake_toolchain.py` (version, asset names, SRI), `tests/test_toolchain_manifest.py:296`, `tests/test_fence_trigger_canary_pin.py` (`DEFAULT_RANGES`, `proof_line`) | 1.3.4 | 1.4.0 |
| 11 | bh-2jtgy2's causes: A (six real_service helpers pass no `own_store_env()`), B (`test_bd_incremental_pull_skips_an_issue_edited_during_a_sync` flips; decide `github_repull_argv`), C (range-gated test) | | fix A before the pin move (filed as `bh-h4a82k.9`, a pre-GO bead; see item 18); B and C with it |
| 12 | docs: `docs/DOLT.md` (tested pair bd 1.3.4 + Dolt 2.7.7), `docs/RUNTIME-INTEGRATION.md` (gc 1.5.1, bd 1.3.0 and 1.3.4), `docs/WORK.md` (1.3.0 floor), `docs/UPGRADING.md` (the release section), `CHANGELOG.md` | | 1.4.0 and gc 1.5.2 |
| 13 | Gas City: every host with a city (the factory's `gascity-trial`, whose `path/bd` links `~/.local/bin/bd`; the gc sandbox) | gc 1.5.1 | **gc 1.5.2 before bd 1.4.0 reaches `PATH`**: 1.5.1 cannot open a v74 store; 1.5.2 works with bd >= 1.3.0, < 1.5.0 and never migrates by itself |
| 14 | Dolt on every host | factory 2.7.7 | at least 2.6 (bd 1.4.0's requirement); check `dolt version` on the Mac and frames |
| 15 | host environment (units, profiles, launchd, running `bd` processes) | factory: none set | none of `BEADS_DOLT_SERVER_PORT`, `BEADS_DOLT_PORT` (1.4.0 reads either as "an external server, do not start one"), `BD_ALLOW_MIGRATE`, `BD_ALLOW_REMOTE_MIGRATE`, `BD_IGNORE_SCHEMA_SKEW` |
| 16 | `tests/test_epoch_fencing_int.py` (the `CLI_VIOLATION` text), `tests/test_dolt_remote_credentials.py` (embedded `s3://`), the oracle corpus recordings of the `bd/*` cases | 1.3.4 text and recordings | 1.4.0 text; re-record the corpus with the new binary |
| 17 | `src/beadhive/storage_migrate.py` (`bd init --reinit-local`) and its three integration tests | works on 1.3.4 | a 1.4.0 mechanism for `bh hive migrate-storage`, or refuse it on 1.4 by name: **filed as `bh-h4a82k.7` (`bh hive migrate-storage` refuses by name on bd 1.4.x), a pre-GO bead** |
| 18 | the real_service and integration helpers that run `bd init --server` without `own_store_env()` (bh-2jtgy2 cause A, plus `tests/test_hq_backup_server_mode_int.py`) | | pass `own_store_env()`; can land before the pin move; filed as `bh-h4a82k.9` (store-creating real_service helpers pass `own_store_env()`) |

**Amended 2026-12-17 (operator decision, option A: two toolchains; bh-evydg6).** Items 1, 3, 5, 6
and 7 above were written for one toolchain and are replaced by the per-channel and per-store
rules: the flake carries both bd releases (`beadsChannel`: stable 1.3.4, latest 1.4.0; `default`
and `beads` stay stable); `[tools.bd]` stays the stable toolchain's 1.3.4 and `[tools.bd-test]`
stays the 1.4.0 test binary; `RELEASED_BD_ADVICE` names a released 1.3.x, 1.3.4 or newer, and says
a store migrated to schema v74 needs bd 1.4.0 or newer; `MIN_ATOMIC_CLAIM_BD` stays (1, 3, 0), and
bh refuses a tagged 1.3.x bd by name only on a store at schema v74; `check-channel-toolchain.py`
takes `--channel` (stable: 1.3.4 up to, not including, 1.4.0; latest: 1.4.0 or newer). Reason:
`stable` is promoted by fast-forward from released tags of `main`, so a global 1.4.0 floor on
`main` would make the first stable promotion past the cutover refuse bd 1.3.x.

Item 15 on the factory, 2026-12-14: none of those names is set in `~/.bashrc`, `~/.profile`,
`~/.bash_profile`, `~/.zshrc`, `~/.zshenv`, `~/.config/environment.d`, `/etc/environment`,
`/etc/profile.d`, `/etc/beadhive/host-daemon/config.yaml`, the `beadhive-*` systemd units and
drop-ins, or the environment of the running `bd serve` processes (names read, values not
printed). This session's own environment has no `BEADS_*` or `BD_*` variable. The Mac and the
frames were not checked; the runbook gives the commands.

## Test lane run: `just test-bd-next all all 4 test` on the final candidate

bh-2jtgy2 ran the core integration subset; this is the whole `-m integration` lane
(`scope=all`), on the same binary (bd 1.4.0 `98652e20e`, sha256 `f4c1bb23…`), the final
candidate since 1.4.0 is the release in question. Run 2026-12-14 04:45Z through the light lane,
`TMPDIR=/home/bees/scratch-builds/bdnext-tmp`, wall time 3221 s; the log is
`build/test-bd-next/20261214T044518Z` in the bead worktree (not committed). Every suite asserted
the fence first (3308 refuses, the shared-server dir not writable) and `bd version 1.4.0` inside.

| Suite | bd 1.4.0 |
|---|---|
| real-service, beads-client | 3 passed |
| real-service, beadhive-core | 16 passed |
| real-service, root | 1 failed, 5 errors: bh-2jtgy2's cause A, unchanged |
| integration, root (`scope=all`: the whole lane) | **633 passed, 12 failed, 6 skipped** (43 min 28 s) |
| integration, `beadhive-bd-cli` | 86 passed |
| fence canary (range widened for the run only) | 39 passed |

The control: the 12 failing tests (27 cases with their parameters) on bd 1.3.4 in the same fence
all passed (331 s). So every failure below is the 1.4.0 binary meeting a test or code path
written against 1.3.4:

| Test | Cause |
|---|---|
| `test_fence_trigger_canary_int.py::test_installed_dolt_and_bd_satisfy_the_configured_ranges` | the range check (bh-2jtgy2 cause C): the integration suite runs with the default range, which stops at `<1.4` on purpose. Passes in the fence-canary suite, where the run widens it |
| `test_github_checkpoint_repro_int.py::test_bd_incremental_pull_skips_an_issue_edited_during_a_sync` | bh-2jtgy2 cause B: bd 1.4.0 fixed the bug the test reproduces |
| `test_hq_backup_server_mode_int.py::test_server_mode_hq_backup_and_restore_real_round_trip` | `bd init --server` without `own_store_env()` (`_init_server_store`): the shape of bh-2jtgy2's cause A; stderr was not captured |
| `test_epoch_fencing_int.py`: `test_s5_…[b-bd-pull-then-push]`, `test_s5_…[b-bd-sync]`, `test_s6_…[b-bd-dolt-pull-both-changed]`, `test_s3_partitioned_writer_is_fenced_…` | **the fence still holds** (the stale pull fails), but bd 1.4.0 says `Error: merge origin/main: conflicts found` where 1.3.4 said `CONSTRAINT VIOLATION (content): Merge created constraint violation in bh_write_mark`, and the tests assert the old text. No product code matches either text (`grep` of `src/beadhive`) |
| `test_oracle_corpus.py::test_the_whole_corpus_replays_at_100_percent_against_the_python_payload` | the 63 recorded `bd/*` oracle cases refuse to replay because the recording names bd 1.3.4: re-record at the pin move |
| `test_dolt_remote_credentials.py::test_pinned_embedded_bd_speaks_aws_but_not_s3` | bd 1.4.0's embedded engine accepts `s3://` (it tried the endpoint) where 1.3.4 said `unknown url scheme: 's3'`. bh does not use embedded mode |
| `test_storage_migrate_int.py`: `test_embedded_to_shared_server_real_round_trip`, `test_migrated_furnished_hive_does_not_untrack_the_moved_aside_store`, `test_bd_reinit_local_shared_server_leaves_metadata_stale_by_itself` | **a product change**: bd 1.4.0's `bd init --reinit-local` refuses when the workspace has a `project_id` and its database is not on the server yet ("bd init will NOT create an empty database here"). `bh hive migrate-storage` (embedded to shared server, `storage_migrate._reinit_shared_server`) depends on that call, so it does not work on 1.4.0 as written. Every factory hive is already off embedded storage, so the migration does not need it; new embedded hives would |

These add pin checklist items 16-18.

## Live stores: untouched

- Nothing in this bead opened the live data dir for write, connected to `127.0.0.1:3308`, or
  touched a running `bd serve`. Every command that opened a store ran in the fence (no route to
  3308; `/` read-only; asserted before each run).
- Outside the fence, read-only only: `du` and `stat` (sizes and inode numbers, no open) of
  `/data/bees/beads/shared-server/dolt`, `cat` of `/etc/beadhive/dolt-hive/server.yaml`,
  `systemctl cat`, `ps`, the names (not values) in `/proc/<pid>/environ` of three `bd serve`
  processes, `bh host beads status --all`, `bh backup list` and `bh backup usage`. bd 1.4.0 ran
  outside the fence never; inside, only against scratch copies.
- Not run anywhere: `bd migrate` on anything but a scratch copy; `bd compact`, `bd flatten`,
  `dolt gc`; any push or pull to a real remote. The copies lived under
  `/home/bees/scratch-builds/migprep/` and were deleted after each pass.

## Verdict

**The migration is ready to run, with four conditions.** On every database of the shared server
(as of 2026-11-29) bd 1.4.0 migrated v66 to v74 in seconds, kept the counts, kept the fence's
triggers, accepted writes from the writer and refused them elsewhere, and bd 1.3.4 refused the
result cleanly. The conditions, all in the runbook:

1. commit every dirty working set with the old bd first (17 of 39 would refuse otherwise);
2. adopters pull the migrated schema with the **old** bd, then upgrade (bd 1.4.0 cannot adopt
   an existing database);
3. decide the fence classification of the four new versioned tables (pin item 9) before GO
   (`bh-h4a82k.6`);
4. decide what `bh hive migrate-storage` does on 1.4.0 (pin item 17, `bh-h4a82k.7`) before GO. It
   is not part of the migration, but bd 1.4.0 breaks it.

The full test lane on 1.4.0 has no failure that 1.3.4 also has, and none that shows the store,
the fence or the HTTP client broken: 3 are known (bh-2jtgy2 causes A to C), 9 are tests or
recordings that pin 1.3.4 text or behaviour, and 3 are the `migrate-storage` change above.

The operator filed four pre-GO beads from these findings: `bh-h4a82k.6` (pin item 9), `bh-h4a82k.7`
(pin item 17), `bh-h4a82k.8` (section 5, "Reads can write") and `bh-h4a82k.9` (pin items 11 and 18,
bh-2jtgy2 cause A). The decision `bh-sdm68x` now depends on all four.
