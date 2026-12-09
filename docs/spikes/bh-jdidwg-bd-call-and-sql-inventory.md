# Spike `bh-jdidwg`: bh's bd and SQL calls, their cost, and fewer bd calls on bd 1.3.x

**Bead:** `bh-jdidwg` · **Seat:** `dev/bdapi1` · **Type:** research only (no product code)
**Parent:** `bh-8x855l` (SPIKE: replace bd subprocess calls and raw SQL with the Beads HTTP API)
**Feeds decision on:** `bh-g8n39h` (move bh from bd subprocesses and SQL to the Beads HTTP API on
bd 1.4.x: go or no-go). The sibling spike `bh-pngkmf` maps bd 1.4.0 HTTP coverage against the
call classes this document defines.

## Question

Before a route is chosen, what does bh actually send to bd and Dolt? That means every `bd`
subprocess, every `bd sql` / `dolt sql` statement and every DB-API statement, what each is for,
and what each costs in the stateful and integration lanes and on the runtime hot paths.

A second, cheaper question: on bd 1.3.x, with no move to 1.4.x, how much would
`fence_data.BdServerEngine` save by making fewer bd calls? The options are one bd session per
statement batch, multi-statement input, or a held connection to bd's server. Measure it
before and after on the fence-orphan and fence-cutover tests, and name what blocks batching.

This spike does **not** ask:

- whether bd 1.4.x's HTTP API covers these classes. That is `bh-pngkmf`, and no 1.4.0-rc.4
  binary was run here.
- whether bh should move to bd 1.4.x at all. That is `bh-g8n39h`.

## Method

All numbers come from tree `c8a3c162` (`wt/bead/issue/bh-jdidwg` before this doc) on
2026-12-09. They were taken on the shared factory host while other seats were running
validation. The 1-minute load average was between 5 and 23 during the runs, and each run's
starting load is in its `meta.txt`. Binaries: bd **1.3.4 (7ef2fd05e)**, from
`/nix/store/ks17wgh76kx9h7yl1pqqh42f8jk8ic1l-beads-1.3.4/bin/bd` through the host's Nix
profile, and Dolt **2.7.7**. Every run printed, from inside the fence, which binary ran:
`fence: bd=…/shim/bin/bd -> REAL=/home/bees/.nix-profile/bin/bd ; bd version 1.3.4 (7ef2fd05e)`.
No bd 1.4.0-rc.4 was downloaded or run. No real hive, shared server or `~/.beadhive` config was
touched. Every run used `scripts/hermetic.sh` (bwrap) and pytest `tmp_path` stores. The
scratch tooling lives under `/data/bees/beadhive/scratch-builds/disp-bdapi/`, and none of it is
committed.

1. **Static inventory.** An AST scanner (`inv/scan.py`) walked every `src/beadhive/**/*.py`
   and recorded:
   - calls into the `beadhive.bd` adapter (`bd.run/json/show/state/…`);
   - calls into `bd_cli` routes;
   - argv literals that start with `"bd"` or `"dolt"`;
   - DB-API `cursor/conn.execute` calls;
   - every non-docstring string literal that starts with an upper-case SQL keyword
     (`SELECT|INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|DROP|CALL|SHOW|WITH|START TRANSACTION|…`),
     together with the tables and `DOLT_*` procedures it names.

   A grep of `.query(` / `.execute(` calls added the modules that reach SQL only through a
   `FenceNode` / engine / `Sql` port object. Each module was assigned to one class by what it
   is for. The scanner is syntactic: dynamic argv built elsewhere, such as the 59
   `beadhive_bd_cli.routes` methods, counts at the call into the route, not inside the
   package.
2. **Recorded-seam runs of both lanes.** This was a scratch-only harness with four parts:
   - **PATH shims.** `shim/bin/bd` and `shim/bin/dolt` are first on `PATH`. Each logs one
     record per process (argv, start and end time from `$EPOCHREALTIME`, rc, the bh call site,
     and the ancestor pid chain), then runs the real binary. `dolt sql-server` is `exec`'d and
     counted as a start without a duration. A `dolt` run by bd itself is marked *nested*: its
     time is inside the parent bd call and is not counted again.
   - **`sitecustomize.py` on `PYTHONPATH`.** It wraps `subprocess.Popen` and stamps each
     bd/dolt child with `BH_SHIM_CALLER`. The stamp holds the innermost three product frames
     that are not seams, the outermost product entry point, and a per-invocation key. `P` means
     bh product code spawned the call, `T` means the test harness did, and `?` means a process
     without `PYTHONPATH` did (frame agents and bd's own children).
   - **A pytest plugin.** It logs each test's window per xdist worker pid, which attributes
     every call to a test. Only 20 of 21,200 integration records (20,887 timed calls and 313
     server starts) are unattributed. The plugin
     also counts in-process PyMySQL `Cursor.execute` calls per test.
   - **Shard runs.** Each lane ran sharded under `hermetic.sh` at `-n 4 --dist worksteal`
     (the cap for ad-hoc pytest). The integration lane used `-m integration` in nine shards and
     the stateful lane used `-m "not integration and not pants_profile"` in four. Shards were
     balanced from `tests/harness/test_durations.json` so that each fits a 570 s guard.

   The shim adds about **12 ms** per call (bd `--version` median 104 ms direct and 116 ms
   through the shim, 30 runs each). That is about 4% of a 0.3 s `bd sql`.

   *Seconds* below are summed per-process durations (process-seconds), not lane wall time.
   Calls in one test can overlap, for example when two cluster frames run side by side.
3. **Per-call floor and batching probe.** A scratch-only test
   (`proto/tests/test_zz_bdapi_probe_int.py`) ran against one disposable `bd-server`
   `rewound_cluster` frame. It timed:
   - `bd sql 'SELECT 1'`, 10 runs;
   - what one `bd sql` call accepts: multi-statement text, trigger bodies, `delimiter`, stdin,
     a failing statement inside a batch, and two SELECTs;
   - a held PyMySQL connection to the frame's own server;
   - the Dolt CLI client in server mode with a `delimiter //` script;
   - the full fence install sent each of those ways.
4. **Fewer-calls prototype.** A `git archive` copy of the tree (`proto/`) carries a patched
   `fence_data.BdServerEngine` (diff in `proto/src/beadhive/fence_data.py`). The env var
   `BH_PROTO_MODE` selects one of four modes:
   - `off`: today's behaviour, one `bd sql` per statement;
   - `multi`: consecutive statements without `;` are joined into one `bd sql`, and a trigger
     body is sent alone, as today's `execute_session` rule assumes;
   - `one`: every `execute()` / `execute_session()` batch is one `bd sql`, and the `;`
     refusal is dropped;
   - `held`: `query`, `execute`, `execute_session`, `fetch`, `reset_hard` and `push_branch`
     go over one PyMySQL connection per engine to the frame's server, with `autocommit=True`.
     `bd dolt commit` and `bd dolt push` stay subprocesses.

   Each mode ran the four server-mode tests:
   - `test_fence_orphan_int.py::test_server_mode_divert_and_one_session_orphan_merge_through_bd`;
   - both `test_server_mode_failed_merge_mid_batch_restores_main_to_prev[guarded|unguarded]`;
   - `test_fence_cutover_int.py::test_cutover_status_rerun_and_rollback[bd-server]`.

   The runs used `-n 4` and went back to back so they saw comparable load. All 16 tests in
   both files were also run once in `off` mode. The other 12 tests use `DoltCliEngine`, which
   already sends a whole batch as one `dolt sql` script, so they serve as the control.

## Evidence

### 1. Call-site table, grouped by class (static, `src/beadhive`)

Site counts are `bd` subprocess sites (adapter + routes + argv) / `dolt` argv sites / SQL
string literals / DB-API execute sites.

| Class | Modules (sites bd/dolt/SQL/DB-API) | Transport | Purpose | Tables touched |
|---|---|---|---|---|
| **Bead CRUD and lifecycle** | 42 modules, 178/0/4/1. Largest: `plan` 16, `localloop` 12, `work_logic` 12, `work_group` 11, `worktree` 11, `coordination` 9, `work_reads` 9, `work_lifecycle` 8, `work_merge` 8, `contributor` 7, `mcp` 6, `work_metrics` 6, `work_show` 6; then `checkpoint`, `outcome`, `work_review`, `work_backup`, `plan_filing`, `registry`, `validate`, `release`, `host_daemon`, `heartbeat_report`, `escalate`, `intake_services`, `dispatch_hive_run`, `runtime_handle`, `git_linkage`, `github_projection`, `backfill_*`, `complexity_backfill`, `backup`, `cli`, `bd_passthrough_cli`, `hub_bulk` (4 SQL) | `bd <verb>` through `beadhive.bd.run` → `engine.invoke` → `run.run`, with argv shaped by the 59 `beadhive_bd_cli.routes` methods. `hub_bulk` uses `bd sql` cross-database `INSERT … SELECT` | show, list, ready, create, update, close, reopen, dep, label, comment, gate, set-state, state, swarm, export/import, history | bd schema only (`issues`, `dependencies`, `labels`, `comments`, `events`, `config`, …), through bd verbs; `hub_bulk` writes bd tables directly |
| **Fence triggers and schema** | `fence_schema` 31 SQL, `fence_data` 1/1/25, `frame_merge` 39 SQL, `write_policy_publish` 5 SQL; through `FenceNode`: `fence_orphan`, `fence_cutover`, `fence_audit`, `writer_adopt`, `open_overlap`, `hive_fence_cli`, `doctor`. Package `beadhive-hq-storage-dolt` (`_fence`, `_capabilities`): 424 SQL literals | `BdServerEngine`: **one `bd -C <hive> sql <stmt>` per statement**, plus `bd dolt commit` and `bd dolt push`. `DoltCliEngine` (embedded): one `dolt sql` per batch (delimiter script) | install and uninstall the fence; guard procedure; 44 triggers; seed rows; identity row; divert; orphan merge and restamp; frame merge; cutover and rollback; audit | bh-owned: `bh_writer`, `bh_epoch_live`, `bh_write_mark`, `bh_local_ident`, the `bh_guard_check()` procedure and 44 `bh_*` triggers. The triggers are **attached to 14 bd tables** (`issues`, `dependencies`, `labels`, `comments`, `config`, `issue_counter`, `issue_snapshots`, …). Also `dolt_ignore` rows, and reads of bd `issues`, `labels` and `config` (`bh.%` keys) |
| **HQ / fleet tables bh owns** | 13 modules, 4/1/59/70: `hq_sql_config` 35/35, `hq_sql_runtime_schema` 18, `hq_sql_runtime` 13, `hq_sql_operator` 10, `hq_sql_receiver` 5, `hq_placement_ops`, `hq_sql_capabilities`, `hq_sql_placement`, `hq_sql_session`, `hq_git_broker`, `hq_release_catalog`, `hq`, `fleet`. Callers through `hq_sql_transport` / `hq_sql_session`: `heartbeat_*`, `failover_policy`, `hq_api_eligibility`, `hq_control_plane`, `hq_signed_hive_lease`, `hq_service_verifier`, `beadlog_store_credentials`, `dolt_remote_credentials`, `backfill_judge_setup`, `hq_storage_composition` | **DB-API (PyMySQL)** over `hq_sql_transport.connect` to the HQ Dolt server, so no bd process. `fleet.sql` is the exception: `bd -C <store> sql -q … --json` for cross-hive reads | HQ config publications, authority and leases, live registrations, receipts and floors, principal registry, release catalog, placement grants | bh-owned `hq_*` tables in the HQ database, `information_schema`, `mysql.user` and grants, and `dolt_*` history. No bd schema |
| **Health and diagnostics** | 7 modules, 14/5/26/0: `corpus_fingerprint` 20 SQL, `doctor` 6/0/2, `dolt_health` 3/2/3, `store_identity` 1/2/1, `runtime/conformance/bdhive` 2, `safety` 2, `native_backup` 1 | `bd --version`, `bd sql` (`schema_migrations`), `dolt --data-dir … sql`, `dolt version`, `dolt clone --depth 1` (store identity) | engine up, schema readable, bd floor and version, store identity, corpus fingerprint | bd schema (read-only: `schema_migrations`, `config`, `metadata`) and Dolt system tables (`dolt_hashof_table`, `dolt_branches`) |
| **Forwarding, sync and reset** | 9 modules, 12/15/24/4: `backup_scratch` 0/3/19, `engine` 1/10/2, `storage_migrate` 5/1, `hive_forward` 4 DB-API, `hive_local_only`, `sync_remote`, `hive_sync_loop`, `config_leak_guard`, `hive_forward_cli` | `bd dolt push/pull/commit/remote`, `bd vc`, `dolt remote/commit/fetch/backup restore`, `CALL DOLT_FETCH/RESET/PUSH/MERGE` through `bd sql`, and DB-API `DbapiSql` for forwarder accounts | auto-push and auto-pull, reset to remote, forwarder provisioning and quiesce (`PROCESSLIST`/`KILL`), backup scratch restore, storage migration | Dolt procedures and system tables; `mysql.user` and grants (forwarder accounts) |
| **Store setup and config** (added: it fits none of the five) | 5 modules, 41/1/4/0: `onboard` 20, `hive_repair` 10, `hub` 9/1, `store_bootstrap`, `sync_policy` | `bd init`, `bd bootstrap`, `bd config get/set/unset`, `bd hooks`, `bd repo add/sync`, `bd dolt start/stop` | onboard a hive, repair prefix and config, hub store | bd's own config |
| *Out of scope* | `activity_publisher`, `daemon_activity`, `host_heartbeat_core` (32 SQL, 51 execute) | **SQLite** (local outbox, activity and observation state) | host daemon local state | none in Dolt |

`src/beadhive` contains **~249 SQL string literals in 22 modules**, plus **424** in
`packages/beadhive-hq-storage-dolt`. It has **~250 bd subprocess call sites in 59 modules**,
with the argv itself shaped in `packages/beadhive-bd-cli` (59 route methods, 92 argv
literals), and **23 `dolt` argv sites**. The run-time picture below is the better guide to
cost. The static count says where to look.

### 2. Cost per class: integration lane

631 tests in 9 shards. Summed test time is 11,360 s, which matches the 11,590 s in
`test_durations.json`. The lane started **313 `dolt sql-server`** processes and made **20,887
top-level bd/dolt calls** worth **9,013 process-seconds**: **bd 11,247 calls / 7,431 s** and
**dolt 9,640 calls / 1,582 s**. bd ran another 823 nested `dolt` children inside those bd
seconds (437 s). In-process DB-API made **28,377 statements in 42.8 s**, about 1.5 ms each.

| Class | bh product code (P): calls / s / s per call | test harness (T and ?): calls / s | Main items |
|---|---|---|---|
| Bead CRUD and lifecycle (`bd` verbs) | 4,692 / 1,666 / 0.355 | 780 / 400 | `show` 1,611 (551 s), `gate` 1,198 (343 s), `update` 648 (247 s), `list` 410, `create` 389 (247 s, 0.64 s each), `dep` 225, `q` 187, `set-state` 105 (0.78 s each), `close` 80 (0.69 s each), plus `reclaim`, `heartbeat`, `merge-slot` |
| Bead data over raw SQL (bd schema) | `bd sql` 256 / 85 + 237 / 77 (reads of bd's internal tables) | 18 / 5 | `backup_scratch` row counts of every bd table, `fence_data` reads of `issues`, `labels` and `config` |
| Fence triggers and schema | `bd sql` 1,746 / 523 / 0.300; `dolt sql` 2,197 / 285 / 0.13 (embedded mode) | 1,716 / 267 | **`fence_data` 1,731 `bd sql` = 518 s at 0.30 s.** Entry points: `fence_data.install` (1,287 calls, 345 s), `fence_cutover.cutover` (1,134, 265 s), `writer_adopt.run_step2`, `fence_orphan.divert_if_superseded`, `provision_ident`, `frame_merge.merge_hive` |
| HQ and fleet tables | 0 subprocesses: all DB-API | n/a | 28,377 DB-API statements / 42.8 s in-process |
| Health and diagnostics | 308 / 66 / 0.215 | 46 / 68 | `bd --version` 49 at 0.13 s, `bd sql` health 96, `bd status`, `dolt version` |
| Forwarding, sync and reset | `bd` 1,485 / 517; `dolt` 2,132 / 376 | 2,617 / 931 | **`bd dolt push` 307 at 1.30 s (398 s)**, `bd dolt pull` 130 at 0.74 s, `CALL DOLT_*` through `bd sql` 1,135 (361 s), `dolt fetch/push/reset` (embedded) |
| Store setup and config | 377 / 1,413 / 3.75 | 1,000 / 2,165 | **`bd init` 326 at 8.0 s = 2,605 s**, **`bd bootstrap` 27 at 27.4 s = 739 s**, `bd config` 249, `bd hooks` 207, `bd dolt start/stop` 87 |

The integration lane's largest single cost is **creating stores** (`bd init` / `bd bootstrap`,
about 3,350 process-seconds, 37% of all bd/dolt time). Next come bead CRUD verbs (about 2,070 s)
and forwarding (about 1,830 s with the harness). The **per-statement fence `bd sql`** class
is 523 s of product calls (6% of the lane's bd/dolt seconds), but it all sits on one seam.

### 3. Cost per class: stateful lane

19,406 tests in 4 shards; summed test time 4,622 s. The lane made **1,008 top-level bd/dolt
calls worth 197 process-seconds** (4% of summed test time), started 1 `dolt sql-server`, and
made 0 in-process DB-API statements. The stateful lane is **not** a bd-call problem: most
of its tests use fakes or never reach bd.

| Class | Calls / s / s per call | Main items |
|---|---|---|
| Health and diagnostics | 521 / 115 / 0.22 | `bd --version` from `dolt_health` (336), `safety` (60), `setup` (60), `fleet` (37), each about 0.11–0.12 s. **`dolt version` costs 3.07 s inside the fence** (17 calls, 52 s): it is the slowest call per invocation in this lane |
| Store setup and config | 371 / 55 / 0.15 | `onboard` `bd config get/set` (350) against stores that are not initialised |
| Bead CRUD and lifecycle | 111 / 27 / 0.25 | `runtime.conformance` CLI test: 105 calls in one test (`gate` 37, `update` 30, `show` 22, `q` 15) |
| Fence / forwarding | 4 / 0.5 | n/a |

Test failures in the measurement runs were all artifacts of the scratch copy, not of bd. The
stateful shards had 17 failed and 10 errors:

- git-object and module-inventory checks, because the scratch copy is not a git checkout and
  carries the extra probe file;
- `.venv` and uv cache probes.

None of these tests calls bd. In the integration shards:

- 2 tests are expected to fail under a shim: a bd-binary wording probe and a no-venv parity
  probe.
- 1 is a canary, `test_bd_itself_still_leaks_so_the_guard_is_load_bearing`, which reports
  that bd 1.3.4 no longer leaks `sync.remote`.
- 2 needed `bh` on `PATH` and passed when rerun with `PATH` fixed.

### 4. Runtime hot paths

These are per-invocation numbers for bh's own entry points. They come from a tagged rerun of
the verb-driving integration files (`test_two_store_e2e_int`, `test_agf_modalities`,
`test_localloop_int`, `test_work_container_refresh_int`, `test_open_shared_gates_int`,
`test_work_local_lock_int`, `test_daemon_live_contract`: 34 passed) plus shard 8. An
invocation is one call of the outermost product frame, keyed by pid and frame. Seconds are
the summed bd/dolt process time inside that one invocation. The rows are measured in
embedded-mode test hives. In a bd-server hive, each `dolt sql` fence read below is a
`bd sql` at about 0.3 s instead of about 0.12 s.

| Entry point | Invocations | bd/dolt calls per invocation (median, max) | s per invocation (median) | Mix per invocation |
|---|---|---|---|---|
| `bh work submit` (`work.submit`) | 23 | 20, 30 | 7.2 | 5.3 fence reads (`dolt sql`), 2.8 `bd show`, 2.7 `bd gate`, 1.6 `bd config` |
| `bh work merge` | 4 | 18, 29 | 7.6 | `bd show` 5.5, fence reads 4.0, `bd merge-slot` 2.2, `bd gate` 2.0 |
| `bh work approve` / `bounce` | 3 / 2 | 19, 21 | 5.4 / 5.5 | fence reads 10–12, `bd gate` 3, `bd show` 2–3, `bd label` 2 |
| `bh work assign` | 10 | 15.5, 47 | 5.3 | `bd show` 6.6, fence reads 4.8, `bd gate` 2.1, `bd assign` 2.1, `bd dolt commit` 2.1 |
| `bh work claim` | 30 | 11, 21 | 3.9 | `bd show` 5.5, fence reads 2.5, `bd gate`, `bd dolt pull`, `bd config`, and one `bd --version` (`dolt_health`, 0.11 s; 316 in the stateful lane) |
| `bh work resume` / `start` | 2 / 3 | 13 / 5 | 3.6 / 1.9 | fence reads, `bd show`, `bd dolt pull`, `bd state` |
| Local runtime pass (`localloop.run_pass`) | 11 | 13, 34 | 5.0 | `bd list` 4.7, `bd show` 3.2, `bd gate` 1.4, `bd reclaim` 1.3, `bd ready` 0.9 |
| `frame_merge.merge_hive` (open-policy writer merge) | 3 | 33, 45 | 4.6 | 32.7 `dolt sql` statements, one process each |
| `onboard._act_bd_init` (hive onboard) | 6 | 19 | 27.9 | `bd init` (8 s), `bd dolt remote`, `bd config`, `bd sql` |
| Host daemon `hive.sync` loop (static; no daemon test drives real bd) | per hive, per tick | 1 + push | ≈0.3 + 1.3 | one `bd sql --json` (ahead/dirty), then `bd dolt commit` + `bd dolt push` when ahead (`hive_sync_loop.py:445`) |

Every guarded bd write also reads the fence twice, through `fence_data.query`:
`SELECT … FROM bh_writer` and `SELECT COUNT(*) … information_schema.tables`. That is where the
"fence reads" in the work verbs come from: 61 + 50 such reads under `submit` and 45 + 27 under
`claim` in this run. On a bd-server hive they are `BdServerEngine.query` calls. A held
session in a long-lived process, or a single combined query, removes most of that cost.

### 5. The per-call floor (probe, one disposable `bd-server` frame)

`E1`–`E11` below are the probe's experiment keys, and each run's `runs/probe-*/probe.json`
holds the raw results. The experiments are:

- `E1`: a `DROP` and a trigger joined by `;`;
- `E2`: a trigger body alone;
- `E3`: a `delimiter` script;
- `E3b`: stdin;
- `E4`: two triggers joined by `;`;
- `E5`: a held PyMySQL connection;
- `E6`: the Dolt CLI client;
- `E7`: today's per-statement install;
- `E8`: the whole install in one `bd sql`;
- `E9`: a batch with a failing middle statement;
- `E10`: two SELECTs;
- `E11`: `dolt_status` after a batch.

| Operation | Cost |
|---|---|
| `bd sql --json 'SELECT 1'` (10 runs) | **0.287–0.333 s**, median 0.31 s |
| `bd --version` (process start only) | 0.104 s |
| Held PyMySQL connection: connect | 0.005–0.007 s, once |
| Held PyMySQL: `SELECT 1` (50 runs) | median **0.0007–0.0008 s**, max 0.0015 s |
| Full fence install (94–97 statements, 45 trigger and procedure bodies), today's path: one `bd sql` each | **29.3–30.1 s** (3 probe runs) |
| Same install, **one `bd sql` call** with every statement joined by `;` | **0.67–0.71 s**, rc 0. Starting from an uninstalled store (`0 of 44` triggers, no `bh_writer`), it left `44 of 44 bh_* triggers installed` and the seeded `bh_writer` row |
| Same install over a held PyMySQL connection, one execute per statement | 0.39–0.40 s |
| Same install as one multi-statement PyMySQL round trip | 0.42–0.59 s, 44 of 44 |
| Same install through the Dolt CLI client against the server (`dolt --host … --no-tls sql` with a `delimiter //` script on stdin) | 0.68–0.69 s, 44 of 44. `hub_bulk`'s docstring records this `--host` path failing TLS negotiation. With `--no-tls` on Dolt 2.7.7 it works |

About two thirds of a `bd sql` call is bd's own work after the process starts: config,
server discovery and connection setup. Only about one third is process creation.

### 6. Fewer-calls prototype on bd 1.3.4: before and after

The four server-mode tests ran at `-n 4`, back to back, as one rep per mode. *Engine calls*
counts the `bd` processes spawned by `fence_data.BdServerEngine`. *All bd* adds the harness's
own calls: cluster `bd init` / `bd dolt start` and the test's `bd create`. *Wall* is the
test's own window, including the `rewound_cluster` fixture.

| Test | off: wall / engine calls / engine s | multi | one | held |
|---|---|---|---|---|
| `cutover_status_rerun_and_rollback[bd-server]` | 117.5 s / 267 / 77.7 s | 97.5 / 212 / 61.9 | 82.4 / 122 / 42.1 | **48.8 / 9 / 6.3** |
| `server_mode_divert_and_one_session_orphan_merge_through_bd` | 95.9 / 202 / 63.2 | 88.2 / 190 / 58.6 | 71.5 / 101 / 37.6 | **45.4 / 9 / 8.8** |
| `server_mode_failed_merge_mid_batch…[guarded]` | 92.9 / 198 / 60.3 | 85.4 / 186 / 56.1 | 68.4 / 97 / 34.7 | **43.5 / 8 / 6.9** |
| `server_mode_failed_merge_mid_batch…[unguarded]` | 95.0 / 203 / 61.9 | 86.3 / 191 / 57.3 | 70.4 / 102 / 36.5 | **43.1 / 8 / 6.9** |
| **Total** (4 tests, summed) | **401.3 s / 870 / 263.1 s** (all bd 906) | 357.3 / 779 / 233.8 (815) | 292.6 / 422 / 150.8 (458) | **180.7 / 34 / 28.9 (70)** |
| Change against `off` | n/a | −11% wall, −10% calls | **−27% wall, −51% calls** | **−55% wall, −96% calls** |

A second rep (`srv-*-2`; `multi` not repeated; the 1-minute load average was 8, 7.5 and 14
at the starts) reproduced the call counts exactly. This is deterministic: off 870, one 422,
held 34. The times were:

| Rep 2 | off | one | held |
|---|---|---|---|
| Summed test wall / engine calls / engine s | 390.9 s / 870 / 267.3 s | 270.4 s / 422 / 143.7 s (**−31% wall**) | 199.0 s / 34 / 30.5 s (**−49% wall**) |
| pytest wall at `-n 4` | 117.8 s | 79.0 s | 58.0 s |

Across both reps, the change against `off` was −27% to −31% summed wall for `one` and −49%
to −55% for `held`.

All four modes passed all four tests. A full `off` run of all 16 tests in both files took
215–226 s wall at `-n 4` and 870 `BdServerEngine` calls. The 12 `DoltCliEngine` control
tests made 0 engine calls, as expected. Under `held`, each test still takes 43–49 s. Most of
that is the fixture: two frames' `bd init`, `bd dolt start` and `bd create`, which are 9 bd
calls and 26–35 process-seconds per test.

Where the 870 `off`-mode engine calls come from (`srv-off-1`):

| Engine method ← caller | Calls | s |
|---|---|---|
| `execute` ← `FenceNode.install` (97-statement install, run once per frame) | 389 | 109.5 |
| `query` ← `beadhive_hq_storage_dolt._capabilities` (merge and publish capability reads) | 110 | 30.7 |
| `query` ← `FenceNode.query` | 82 | 22.9 |
| `query` ← `beadhive_hq_storage_dolt._fence._query` | 63 | 17.9 |
| `execute` ← `FenceNode.uninstall` (cutover rollback) | 48 | 12.5 |
| `fetch` / `reset_hard` / `reset_to_remote` / `commit` (dolt_status probe) | about 90 | about 30 |
| `execute` ← `provision_ident`, `commit_bump`; `execute_session` (orphan merge) | 33 | 9 |
| `bd dolt commit` / `bd dolt push` | 20 | 19.0 (0.95 s each) |

By statement shape: 355 single writes, **308 `--json` reads**, **180 trigger or procedure
bodies**, 20 `bd dolt commit/push`, and 7 joined `execute_session` batches.

### 7. What blocks batching on bd 1.3.4

1. **bh's own `;` rule is stale, not bd.** `BdServerEngine.execute_session` refuses any
   statement that contains `;` ("bd would split it", measured on bd 1.3 / Dolt 2.3.5). On bd
   1.3.4 / Dolt 2.7.7, one `bd sql` call carried two trigger bodies joined by `;` (E4), a
   `DROP TRIGGER; CREATE TRIGGER … begin …; …; end` pair (E1), and the whole 97-statement
   install (E8). The trigger body was stored intact
   (`begin\n  set @zz_a = 1;\n  set @zz_b = 2;\nend`). The trigger bodies do **not** block
   batching on this bd. The *order-preserving* `multi` variant, which keeps that rule and sends
   each body alone, saves only 10%: `DROP TRIGGER` and `CREATE TRIGGER` alternate, so the 97
   install statements still make 90 calls. This is why bh-jpwap4's in-test batching "gave no
   gain".
2. **Error semantics change.** In a `;` batch, bd **runs every statement and does not stop at
   a failure**. A middle `INSERT` into a missing table returned rc 1 with
   `Error 1146 … table not found`, and the third statement was still applied (rows `[1, 2]`,
   E9). Today `execute()` stops at the first failing statement and names it. A batched
   `execute()` loses the failing statement's identity, and the statements after it still
   land. Install already re-verifies through `require_writer_ready()` (the guard report), and
   the orphan merge re-verifies through its postflight. Any other batched writer would need
   the same verification step.
3. **Reads do not batch through `bd sql`.** `bd sql --json 'SELECT 1 AS a; SELECT 2 AS b'`
   returned only the first result set (E10). The 308 `--json` reads (35% of engine calls)
   stay one process each unless they are rewritten as one query. This is why `one` stops at
   −51% of calls.
4. **No script input.** `bd sql` does not accept `delimiter` (syntax error at `delimiter`,
   E3) or stdin (`bd sql -` is parsed as SQL, E3b). Batching means one argv string. A large
   install is about 30 KB of argv, which is far below the Linux argument limit.
5. **The held connection needs the server endpoint.** In the prototype the endpoint came from
   the frame env (`BEADS_DOLT_SERVER_PORT`, bd's login from
   `BdServerEngine.login()`, an empty password) and the database name from one
   `SELECT DATABASE()` through `bd sql`. A product version would need a resolver for bd's
   server host, port, user and password (env, `.beads` metadata, shared-server mode). bh already
   has the machinery: `hq_sql_transport.connect` and `hive_forward.DbapiSql`. It would also need
   to convert PyMySQL's typed values to the strings and ints that `bd sql --json` returns. The
   prototype normalises bytes to `str` and everything else to `str()`, and the tests passed.
6. **Session semantics held.** `bd sql` writes leave the working set dirty, and bd does not
   Dolt-commit them (E11: `dolt_status` lists the written tables). So a held `autocommit`
   session followed by `bd dolt commit` is equivalent. The forwarder quiesce
   (`hive_forward.quiesce_before_reset`) kills forwarder logins only, and the held session uses
   bd's own login, so the reset path ran unchanged under `held`.
7. **Embedded mode has no server to hold.** `DoltCliEngine` already sends one `dolt sql`
   process per batch through a `delimiter //` script, so the fewer-calls change applies to
   `BdServerEngine` (bd server and shared-server hives) only.

### 8. SQL that bh owns compared with SQL that touches bead data

| Touches | Statements and sites | Transport today |
|---|---|---|
| **bh-owned tables in the hive database**: `bh_writer`, `bh_epoch_live`, `bh_write_mark`, `bh_local_ident`, the `bh_guard_check()` procedure, 44 `bh_*` triggers, `dolt_ignore` `bh_local_%` rows | `fence_schema` (31), `fence_data` (25), `frame_merge` (39), `write_policy_publish` (5), `beadhive_hq_storage_dolt._fence` and `_capabilities` | `bd sql` per statement (server) or `dolt sql` script (embedded) |
| **bh-owned objects attached to bd tables**: 42 guard triggers `BEFORE INSERT/UPDATE/DELETE` on 14 bd tables | `fence_schema.guard_statements` | same. **No bd API can own these.** They are DDL on bd's schema, so a bd version that changes those tables has to be re-qualified against the fence (`just fence-canary`) |
| **bh-owned HQ database**: `hq_config_*`, `hq_authority`, `hq_live_*`, `hq_principal_registry`, release catalog, placement | `hq_sql_*` (59 literals, 70 execute sites) | DB-API (PyMySQL) held connection: already the fewer-calls shape |
| **Bead data in bd's schema, read** | `fence_data` (`issues`, `labels`, `config` `bh.%` keys), `store_identity` (`config`, `metadata`), `dolt_health` (`schema_migrations`), `backup_scratch` (`COUNT(*)` of every bd table), `corpus_fingerprint` (`dolt_hashof_table` of bd tables), `onboard` (`dolt_status`) | `bd sql`, `dolt sql`, `bd sql` cross-database |
| **Bead data in bd's schema, written by raw SQL** | `hub_bulk` (`INSERT … SELECT` into `issues`, `dependencies`, …, cross-database), `frame_merge` (conflict resolution on bd tables through `dolt_conflicts_*`), the fence restamp of `bh_write_mark` during the orphan merge (the bd rows travel inside `DOLT_MERGE`) | `bd sql` |
| **Dolt versioning procedures and system tables** (not bd, not bh) | `CALL DOLT_FETCH/RESET/PUSH/MERGE/COMMIT/ADD`, `dolt_status`, `dolt_log`, `dolt_remotes`, `dolt_merge_status`, `hashof` | `bd sql` / `dolt` CLI |
| **Everything else bh does to bead data** | the about 250 `bd <verb>` sites in class 1 | bd verbs (not raw SQL) |

## Verdict: **GO**

Taking fewer bd calls in `BdServerEngine` on bd 1.3.x pays, and nothing in bd 1.3.4 blocks
it. On the four server-mode fence-orphan and fence-cutover tests:

- **One `bd sql` per `execute()` batch** cut engine calls by 51% (870 → 422) and summed test
  wall by 27–31% over two reps (401 → 293 s, and 391 → 270 s). It needs no new transport.
- **A held connection** to the hive's bd server cut calls by 96% (870 → 34) and wall by
  49–55% (401 → 181 s, and 391 → 199 s).

The full fence install falls from about 30 s to 0.4–0.7 s in both shapes.

The blocker that bh-jpwap4 named (trigger bodies) is bh's own stale `;` rule, not bd: bd 1.3.4
carries trigger bodies in a `;` batch intact. What remains to design:

- batch error semantics (bd continues past a failing statement);
- reads, which do not batch through `bd sql`;
- server endpoint and credential resolution for the held connection.

## Recommendation

For `bh-g8n39h`: this result does not depend on bd 1.4.x. It should be counted as the 1.3.x
baseline that any HTTP-API route has to beat on the fence and SQL classes. bd verbs for bead
CRUD (class 1) are the HTTP API's territory (`bh-pngkmf`). The fence's DDL on bd tables, and
the bh-owned fence and HQ tables, are SQL that no bead API will own.

If the decision is GO on fewer calls, an implementation molecule would hold three beads, in
this order:

1. **Batch `BdServerEngine.execute()`** into one `bd sql` call per batch, and drop the stale
   `;` refusal in `execute_session`. This is the small, low-risk change: a fence install drops
   from 94–97 calls (about 28–30 s) to 1 call (under 1 s) on each frame, with no new
   transport.
   - Keep the guard-report and postflight verification after every batched write.
   - Raise `SqlFailed` with the whole batch named.
   - Add a fence-canary case that pins this bd behaviour: a `;` batch carries trigger bodies
     intact and continues past an error. A bd that changes it then fails
     `just fence-canary` instead of silently corrupting an install.
2. **A held DB-API session for `BdServerEngine`**, behind a flag that is off by default (per
   the configurable-opt-in rule), using `hq_sql_transport`'s connect path.
   - It needs an endpoint and credential resolver for bd server and shared-server hives, with
     the typed-value normalisation pinned by tests against `bd sql --json` output.
   - `bd dolt commit` / `bd dolt push` stay bd calls.
   - This is the large win (−96% engine calls). Inside a test, or a long-running process
     such as the host daemon, it removes about 0.3 s per statement.
   - One `bh` CLI verb is a fresh process, so its runtime saving is (statements per verb − 1)
     × 0.3 s.
3. **Re-measure the integration lane after (1) and (2).** The ceiling is the fence classes:
   about 520 process-seconds of product `bd sql`, plus the fence part of 1,135 `CALL DOLT_*`
   calls. The lane's larger costs are a separate track: `bd init` / `bd bootstrap`
   (about 3,350 process-seconds, from fixtures) and `bd dolt push` (1.3 s each). Fixture-side
   store templates (`rewound_cluster`-style restore instead of `bd init`) are the matching
   lever for the setup class. They belong with the fixture and mock-provider spike in
   `bh-n3m9n8`, not here.

Do not batch reads through `bd sql` (bd returns only the first result set). Do not apply any
of this to `DoltCliEngine`, which is already one process per batch.
