# Spike `bh-jdidwg`: bh's bd and SQL calls, their cost, and fewer bd calls on bd 1.3.4 server mode

**Bead:** `bh-jdidwg` · **Seat:** `dev/bdapi1` · **Type:** research only (no product code)
**Parent:** `bh-8x855l` (SPIKE: cut bd subprocess calls and SQL: server-mode strategy on bd 1.3.4,
Beads HTTP API, and SQL HQ store retirement)
**Feeds decision:** `bh-g8n39h` (bd 1.3.4 server-mode strategy, and whether to fast-track
retiring the SQL HQ store). The sibling spike `bh-pngkmf` picks a server-mode strategy per
bead-data class from the classes this document defines.

## Question

Before a route is chosen, what does bh actually send to bd and Dolt? That means every `bd`
subprocess, every `bd sql` / `dolt sql` statement and every DB-API statement, what each is for,
and what each costs in the stateful and integration lanes and on the runtime hot paths.

Scope, per the operator's 2026-12-09 direction:

- **Server mode on bd 1.3.4 only.** bh never uses embedded mode. Embedded-mode numbers measured
  before that direction are kept in [one footnote](#footnote-embedded-mode-numbers-measured-before-the-direction)
  and are left out of the per-class totals and the verdict.
- **The SQL HQ store is being retired in favour of hq-service, not ported.** It gets its own
  class, "HQ SQL store: retire via hq-service", with its cost, its hot paths (including the
  per-invocation HQ config load from `bh-qrsec`) and the list of everything that still depends
  on the SQL HQ route. No HQ class is mapped to the Beads API.

Three questions follow:

1. **Cost per class.** For each class: call sites, calls and seconds per lane, and the runtime
   hot paths.
2. **Fewer bd calls on bd 1.3.4.** How much would `fence_data.BdServerEngine` save with one
   `bd sql` per statement batch, or with a held connection to bd's own server? Measure before and
   after on the fence-orphan and fence-cutover tests, and name what blocks batching. Where the
   Beads 1.3 HTTP API applies (bead CRUD), how does it compare with a held connection?
3. **Verdict.** Are the server-mode wins on bd 1.3.4 (held connection, Beads 1.3 HTTP API)
   enough to act on first?

This spike does **not** ask:

- which Beads 1.3 route each bead-data call site should take. That is `bh-pngkmf`. This
  document gives only the per-operation floor it needs.
- whether bh should move to bd 1.4.x. That is `bh-7xae3`. No bd 1.4.0-rc.4 was downloaded or
  run.

## Method

All numbers come from tree `c8a3c162` (`wt/bead/issue/bh-jdidwg` before this doc) on
2026-12-09. They were taken on the shared factory host while other seats were running
validation. Each run's starting load average is in its `meta.txt`. From the second round on,
every run started only when field 2 of `/proc/loadavg` (the 5-minute average) was 12 or less.
Binaries: bd **1.3.4 (7ef2fd05e)**, from
`/nix/store/ks17wgh76kx9h7yl1pqqh42f8jk8ic1l-beads-1.3.4/bin/bd` through the host's Nix profile,
and Dolt **2.7.7**. Every run printed, from inside the fence, which binary ran:
`fence: bd=…/shim/bin/bd -> REAL=/home/bees/.nix-profile/bin/bd ; bd version 1.3.4 (7ef2fd05e)`.

No real hive, shared Dolt server or `~/.beadhive` config was touched. Every run used
`scripts/hermetic.sh` (bwrap) and pytest `tmp_path` stores. HQ fixtures used the planted dummy
credential the existing HQ tests already plant. Env var names only appear here. The scratch
tooling lives under `/data/bees/beadhive/scratch-builds/disp-bdapi/`, and none of it is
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

   SQL literals are counted **once per file and line**. The AST walk visits an f-string twice,
   as the whole `JoinedStr` and as its leading constant part, so the raw scan overcounts f-string
   SQL (249 raw against 185 distinct in `src/beadhive`). Every SQL literal count below is the
   deduplicated one. The bd and dolt call-site counts are calls, not strings, and are not
   affected.

   A grep of `.query(` / `.execute(` calls added the modules that reach SQL only through a
   `FenceNode` / engine / `Sql` port object. Each module was assigned to one class by what it
   is for. The scanner is syntactic: dynamic argv built elsewhere, such as the 59
   `beadhive_bd_cli.routes` methods, counts at the call into the route, not inside the
   package. The SQL-HQ dependency list (Evidence 10) adds an import scan for `hq_sql_*` and
   `beadhive_hq_storage_dolt`, and the call sites of `hq_sql_guard.guard_sql_open`.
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
     server starts) are unattributed. The plugin also counts in-process PyMySQL
     `Cursor.execute` calls per test.
   - **Shard runs.** Each lane ran sharded under `hermetic.sh` at `-n 4 --dist worksteal`
     (the cap for ad-hoc pytest). Like the prototype runs in step 4, the lane runs used the
     `proto/` copy of the tree with `BH_PROTO_MODE=off`, which leaves `BdServerEngine` on the
     unchanged code path of the base `fence_data`. The integration lane used `-m integration`
     in nine shards and the stateful lane used `-m "not integration and not pants_profile"` in
     four. Shards were
     balanced from `tests/harness/test_durations.json` so that each fits a 570 s guard.

   The shim adds about **12 ms** per call (bd `--version` median 104 ms direct and 116 ms
   through the shim, 30 runs each). That is about 4% of a 0.3 s `bd sql`.

   *Seconds* below are summed per-process durations (process-seconds), not lane wall time.
   Calls in one test can overlap, for example when two cluster frames run side by side.
3. **Per-call floor and batching probe.** A scratch-only test
   (`proto/tests/test_zz_bdapi_probe_int.py`) ran against one disposable `bd-server`
   `rewound_cluster` frame. It timed `bd sql 'SELECT 1'`, what one `bd sql` call accepts
   (multi-statement text, trigger bodies, `delimiter`, stdin, a failing statement inside a
   batch, two SELECTs), a held PyMySQL connection to the frame's own server, the Dolt CLI client
   in server mode, and the full fence install sent each of those ways.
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

   Each mode ran the four server-mode tests, back to back at `-n 4`:
   - `test_fence_orphan_int.py::test_server_mode_divert_and_one_session_orphan_merge_through_bd`;
   - both `test_server_mode_failed_merge_mid_batch_restores_main_to_prev[guarded|unguarded]`;
   - `test_fence_cutover_int.py::test_cutover_status_rerun_and_rollback[bd-server]`.
5. **HQ SQL store rerun (round 2).** A second `sitecustomize.py` (`plugin-hq/`) adds, per test
   and per child process: PyMySQL connections and `Cursor.execute` calls with their seconds,
   keyed by the innermost product module; `hq_sql_transport.connect` (the verified TLS connect,
   which also fetches the credential through the broker); `SqlFleetConfigRevisionStore.load_snapshot`;
   `hq_sql_config._validate_carrier`; and `config_store.load` / `_load_sql`. It reran, at `-n 4`
   under `hermetic.sh`, every integration test that made an in-process DB-API statement in
   step 2 (127 tests) plus the seven integration files that name the SQL HQ route without
   making one (288 tests in all, 288 passed, run `hq-int-1`).
6. **Per-invocation HQ config load (round 2).** A scratch test
   (`proto/tests/test_zz_hq_sql_invocation_probe_int.py`) starts a disposable TLS Dolt HQ with a
   committed `fleet.yaml`, the same fixture shape as `tests/test_fleet_config_consumers_int.py`.
   It then runs fresh `bh` processes against three `BH_HOME`s: Git HQ (`hq.mode: git`, the
   baseline), SQL HQ (`hq.sql.enabled`), and SQL HQ with `BH_HQ_TENURE_CACHE=on`. Each verb ran
   five times per home (`hq-inv-1`), then twice more to record exit codes and outside wall times
   (`hq-inv-2`). The broker returns the planted dummy credential in-process, so the
   numbers do not include the `fnox` process a real host runs per connection; its process floor
   was timed separately (`fnox --version`, 20 runs).
7. **Bead CRUD over three transports (round 2).** A scratch test
   (`proto/tests/test_zz_bdapi_http_probe_int.py`) creates one disposable owned-mode
   `bd init --server` store, then times 20 runs each of the same operations as a `bd`
   subprocess, over a held PyMySQL connection to bd's own server (reads only), and over the
   Beads 1.3 HTTP API through `beadhive_beads_client.BeadsSession` against a disposable
   `bd serve` on loopback.

## Evidence

### 1. Call-site table, grouped by class (static, `src/beadhive`)

Site counts are `bd` subprocess sites (adapter + routes + argv) / `dolt` argv sites / SQL
string literals / DB-API execute sites.

| Class | Modules (sites bd/dolt/SQL/DB-API) | Transport | Purpose | Tables touched |
|---|---|---|---|---|
| **Bead CRUD and lifecycle** | 43 modules, 179/0/3/1. Largest: `plan` 16, `localloop` 12, `work_logic` 12, `work_group` 11, `worktree` 11, `coordination` 9, `work_reads` 9, `work_lifecycle` 8, `work_merge` 8, `contributor` 7, `mcp` 6, `work_metrics` 6, `work_show` 6; then `checkpoint`, `outcome`, `work_review`, `work_backup`, `plan_filing`, `registry`, `validate`, `release`, `host_daemon`, `heartbeat_report`, `escalate`, `intake_services`, `dispatch_hive_run`, `runtime_handle`, `git_linkage`, `github_projection`, `backfill_*`, `complexity_backfill`, `backup`, `cli`, `bd_passthrough_cli`, `fleet` (cross-hive `bd sql` reads), `hub_bulk` (3 SQL) | `bd <verb>` through `beadhive.bd.run` → `engine.invoke` → `run.run`, with argv shaped by the 59 `beadhive_bd_cli.routes` methods. The work and planning cohorts can take the Beads 1.3 HTTP API instead (`work.beads.route`, `docs/BEADS-SERVICE.md`). `hub_bulk` uses `bd sql` cross-database `INSERT … SELECT` | show, list, ready, create, update, close, reopen, dep, label, comment, gate, set-state, state, swarm, export/import, history | bd schema only (`issues`, `dependencies`, `labels`, `comments`, `events`, `config`, …), through bd verbs; `hub_bulk` writes bd tables directly |
| **Fence triggers and schema** | `fence_schema` 18 SQL, `fence_data` 1/1/17, `frame_merge` 23 SQL, `write_policy_publish` 3 SQL; through `FenceNode`: `fence_orphan`, `fence_cutover`, `fence_audit`, `writer_adopt`, `open_overlap`, `hive_fence_cli`, `doctor`. Package `beadhive-hq-storage-dolt`: `_fence` 21 and the fence half of `_capabilities` (46, shared) | `BdServerEngine`: **one `bd -C <hive> sql <stmt>` per statement**, plus `bd dolt commit` and `bd dolt push` | install and uninstall the fence; guard procedure; 44 triggers; seed rows; identity row; divert; orphan merge and restamp; frame merge; cutover and rollback; audit | bh-owned: `bh_writer`, `bh_epoch_live`, `bh_write_mark`, `bh_local_ident`, the `bh_guard_check()` procedure and 44 `bh_*` triggers. The triggers are **attached to 14 bd tables** (`issues`, `dependencies`, `labels`, `comments`, `config`, `issue_counter`, `issue_snapshots`, …). Also `dolt_ignore` rows, and reads of bd `issues`, `labels` and `config` (`bh.%` keys) |
| **HQ SQL store: retire via hq-service** | 16 `hq_sql_*` modules, 0/0/52/65: `hq_sql_config` 33/35, `hq_sql_runtime_schema` 15/0, `hq_sql_runtime` 0/13, `hq_sql_operator` 0/10, `hq_sql_receiver` 0/5, `hq_sql_session` 0/2, `hq_sql_placement` 2/0, `hq_sql_capabilities` 2/0 (SQL/DB-API), plus `hq_sql_transport`, `hq_sql_session_provision`, `hq_sql_guard`, `hq_sql_signatures`, `hq_sql_deadline`, `hq_sql_inbox_retention`, `hq_sql_peer_liveness`, `hq_sql_adapter`; `hq_placement_ops` 2/3, `hq_release_catalog` 1, `hq_storage_composition`. Package `beadhive-hq-storage-dolt`, HQ half: `_runtime` 79, `_hq` 48, `_schema` 22, `_config` 16, `_incarnation` 14, `_release_catalog` 4, `_failover` 3, `_placement` 1 (187 literals), plus its `contract` harness (32). Openers and callers: see Evidence 10 | **DB-API (PyMySQL)** through `hq_sql_transport.connect` to the HQ Dolt server, so no bd process. **One fresh verified TLS connection per operation**, each with one credential fetch through the `fnox` broker; nothing is held or retried | HQ config publications and the committed fleet snapshot, authority and leases, live registrations, sessions and evidence, receipts and floors, principal registry, release catalog, placement grants, failover policy | bh-owned `hq_*` tables, `frame_<principal>_<epoch>_session` / `_evidence` tables, `information_schema`, `mysql.user` and grants, and `dolt_*` history in the HQ databases. No bd schema |
| **Health and diagnostics** | 7 modules, 14/5/18/0: `corpus_fingerprint` 12 SQL, `doctor` 6/0/2, `dolt_health` 3/2/3, `store_identity` 1/2/1, `runtime/conformance/bdhive` 2, `safety` 2, `native_backup` 1 | `bd --version`, `bd sql` (`schema_migrations`), `dolt --data-dir … sql`, `dolt version`, `dolt clone --depth 1` (store identity) | engine up, schema readable, bd floor and version, store identity, corpus fingerprint | bd schema (read-only: `schema_migrations`, `config`, `metadata`) and Dolt system tables (`dolt_hashof_table`, `dolt_branches`) |
| **Forwarding, sync and reset** | 9 modules, 12/15/14/4: `backup_scratch` 0/3/10, `engine` 1/10/2, `storage_migrate` 5/1, `hive_forward` 4 DB-API, `hive_local_only`, `sync_remote`, `hive_sync_loop` (1 SQL), `config_leak_guard`, `hive_forward_cli` (1 SQL) | `bd dolt push/pull/commit/remote`, `bd vc`, `CALL DOLT_FETCH/RESET/PUSH/MERGE` through `bd sql`, `dolt backup restore` into a scratch dir, and DB-API `DbapiSql` for forwarder accounts | auto-push and auto-pull, reset to remote, forwarder provisioning and quiesce (`PROCESSLIST`/`KILL`), backup scratch restore, storage migration | Dolt procedures and system tables; `mysql.user` and grants (forwarder accounts) |
| **Store setup and config** (added: it fits none of the others) | 5 modules, 41/1/4/0: `onboard` 20, `hive_repair` 10, `hub` 9/1, `store_bootstrap`, `sync_policy` | `bd init`, `bd bootstrap`, `bd config get/set/unset`, `bd hooks`, `bd repo add/sync`, `bd dolt start/stop` | onboard a hive, repair prefix and config, hub store | bd's own config |
| *Out of scope* | `activity_publisher`, `daemon_activity`, `host_heartbeat_core` (31 SQL, 51 execute) | **SQLite** (local outbox, activity and observation state) | host daemon local state | none in Dolt |

`src/beadhive` contains **185 distinct SQL string literals in 22 modules** (the raw scan's 249
counted f-strings twice). `packages/beadhive-hq-storage-dolt` holds **286** more in its source
(424 raw; the round-1 figure of about 500 also overcounted): 187 in its HQ half, 32 in its
`contract` harness, and 67 in `_fence` and `_capabilities`. The package's own tests hold another
155, not counted here. `src/beadhive` also has **~250 bd subprocess call sites in 59 modules**,
with the argv itself shaped in `packages/beadhive-bd-cli` (59 route methods, 92 argv literals),
and **23 `dolt` argv sites**. The run-time picture below is the better guide to cost. The
static count says where to look.

### 2. Cost per class: integration lane, server mode

631 tests in 9 shards. Summed test time is 11,360 s, which matches the 11,590 s in
`test_durations.json`. The lane started **313 `dolt sql-server`** processes and made **20,887
top-level bd/dolt calls** worth **9,013 process-seconds**. Of those, **4,198 calls / 641 s are
product `dolt` calls from `DoltCliEngine`**, bh's embedded-mode fence engine. They are left out
of the table below; see the [footnote](#footnote-embedded-mode-numbers-measured-before-the-direction).
That leaves **9,952 product calls / 4,464 s** in server mode, plus 6,737 harness calls /
3,908 s. bd ran another 823 nested `dolt` children inside those bd seconds (437 s).

| Class | bh product code (P): calls / s / s per call | Test harness (T and ?): calls / s | Main items (product only unless marked) |
|---|---|---|---|
| Bead CRUD and lifecycle (`bd` verbs) | **4,692 / 1,666 / 0.355** | 780 / 400 | `show` 1,530 (520 s), `gate` 1,132 (311 s), `update` 555 (197 s), `list` 320, `sql` on bd tables 236 (79 s), `dep` 216, `q` 142, `create` 135 (84 s, 0.62 s each), `set-state` 98 (0.79 s each), `export` 70, `ready` 57, `label` 51, `close` 50, `comments` 37, `state` 30, `assign` 23. Split by Beads 1.3 coverage in Evidence 7 |
| Raw SQL outside the fence verbs (bd tables, and SQL the classifier left as *other*) | `bd sql` 237 / 77 / 0.33, all labelled *other SQL*; `dolt sql` 546 / 73 / 0.13 (294 / 39 s on bd tables, 252 / 34 s *other*) | 561 / 69 (`dolt sql` on bd tables 261 / 31 s, *other* 300 / 38 s) | The 237 *other* `bd sql` calls are `backup_scratch` row counts of bd tables the classifier's pattern misses (`wisp_*`, `leases`, `bd_events_*`, …, 152), `fence_data` reads of `dolt_history_bh_writer` and conflict tables (51) and `fleet` (34). The `dolt sql` calls are `backup_scratch` working on a restored scratch copy, plus `corpus_fingerprint`, `native_backup` and `store_identity`. `bd sql` on bd tables that the pattern does match (236) is in the bead CRUD row; the harness's `dolt sql` on bd tables (`writer_fencing`, `trigger_canary`) is filed here, like the product's |
| Fence triggers and schema | `bd sql` **1,746 / 523 / 0.300**; `dolt` 30 / 4 | 1,716 / 267 | **`fence_data` 1,731 `bd sql` = 518 s at 0.30 s.** Entry points: `fence_data.install` (1,287 calls, 345 s), `fence_cutover.cutover` (1,134, 265 s), `writer_adopt.run_step2`, `fence_orphan.divert_if_superseded`, `provision_ident`, `frame_merge.merge_hive` |
| **HQ SQL store: retire via hq-service** | **0 bd or dolt subprocesses.** In the pytest workers: **23,260 statements / 34.5 s** (1.5 ms each) over **3,587 connections / about 33 s** (one verified TLS connect per operation, about 11 ms each, 6.5 statements per connection). 255 `load_snapshot` calls, 11.5 s. Child processes that run product receiver code add 469 statements / 0.7 s over 52 verified connects / 0.9 s (Evidence 4). 110 tests, 597 s summed test time | 109 `dolt sql-server` starts (one HQ server per test), 184 `dolt`/`bd` fixture calls (57 s), 4,565 harness statements over 733 connections (16 s) | Detail and per-file split in Evidence 4. Largest: `beadhive_hq_storage_dolt._runtime` 16,668 statements, `hq_sql_config` 3,867, `_hq` 1,422, `hq_sql_runtime` 653, `_config` 566 |
| Health and diagnostics | 257 / 61 / 0.24 | 46 / 68 | `bd --version` 49 at 0.13 s, `bd sql` health 96, `bd status`, `dolt version` |
| Forwarding, sync and reset | `bd` **1,485 / 517**; `dolt` 381 / 50 | 2,617 / 931 | Product and harness together: **`bd dolt push` 307 at 1.30 s (398 s; product 80 / 85 s)**, `bd dolt pull` 130 at 0.74 s (product 41), `CALL DOLT_*` through `bd sql` 1,135 (361 s; product 1,011 / 314 s). `dolt` here is `backup_scratch` and `native_backup` working on a scratch copy |
| Store setup and config | 377 / 1,413 / 3.75 | 1,000 / 2,165 | Product and harness together: **`bd init` 325 at 8.0 s = 2,600 s (product 66 / 746 s)**, **`bd bootstrap` 27 at 27.4 s = 739 s (product 12 / 578 s)**, `bd config` 249 (product 230), `bd hooks` 207 (all harness, `?`), `bd dolt start/stop` 87 (product 7) |
| Other `bd` verbs | 201 / 79 / 0.39 | 17 / 8 | `reclaim`, `heartbeat`, `merge-slot`, `swarm` |

The integration lane's largest single cost is **creating stores** (`bd init` / `bd bootstrap`,
about 3,340 process-seconds, 37% of all bd/dolt time, 2,016 s of it from the harness). Next come
the bead CRUD verbs (about 2,070 s with the harness) and forwarding (about 1,500 s with the
harness). The **per-statement fence `bd sql`** class is 523 s of product calls (12% of
server-mode product seconds), and it all sits on one seam. The **HQ SQL store** class costs about
70 s of connect and statement time across its 110 tests, in the pytest workers and the child
processes together (Evidence 4). Its tests are expensive for other reasons: one
`dolt sql-server` per test and Python-side signing and validation.

### 3. Cost per class: stateful lane

19,406 tests in 4 shards; summed test time 4,622 s. The lane made **1,008 top-level bd/dolt
calls worth 197 process-seconds** (4% of summed test time), started 1 `dolt sql-server`, and
made 0 in-process DB-API statements. No call in this lane was embedded mode. The stateful lane
is **not** a bd-call problem: most of its tests use fakes or never reach bd.

| Class | Calls / s / s per call | Main items |
|---|---|---|
| Health and diagnostics | 521 / 115 / 0.22 | `bd --version` from `dolt_health` (336), `safety` (60), `setup` (60), `fleet` (37), each about 0.11–0.12 s. **`dolt version` costs 3.07 s inside the fence** (17 calls, 52 s): it is the slowest call per invocation in this lane |
| Store setup and config | 371 / 55 / 0.15 | `onboard` `bd config get/set` (350) against stores that are not initialised |
| Bead CRUD and lifecycle | 111 / 27 / 0.25 | `runtime.conformance` CLI test: 105 calls in one test (`gate` 37, `update` 30, `show` 22, `q` 15) |
| Fence / forwarding | 4 / 0.5 | n/a |
| **HQ SQL store: retire via hq-service** | **0 / 0** | No real SQL: every SQL-HQ test in this lane runs against fakes. 76 stateful files (2,841 tests, 449 s of test time) still import or name SQL HQ code; Evidence 10 lists them as retirement scope |

Test failures in the measurement runs were all artifacts of the scratch copy, not of bd. The
stateful shards had 17 failed and 10 errors: git-object and module-inventory checks (the
scratch copy is not a git checkout and carries the extra probe file), and `.venv` and uv cache
probes. None of these tests calls bd. In the integration shards, 2 tests are expected to fail
under a shim (a bd-binary wording probe and a no-venv parity probe), 1 is a canary
(`test_bd_itself_still_leaks_so_the_guard_is_load_bearing`, which reports that bd 1.3.4 no
longer leaks `sync.remote`), and 2 needed `bh` on `PATH` and passed when rerun with `PATH`
fixed.

### 4. HQ SQL store: retire via hq-service, in detail

**Integration lane (run `hq-int-1`, 288 tests, 288 passed, 525 s wall at `-n 4`).** 110 tests
reach the HQ store. Product-side, split into calls made inside the pytest worker processes and
calls made by child processes the tests spawn. The only children that reached HQ SQL were 32
`tests/harness/sql_receiver_worker.py` processes, all from `test_hq_sql_runtime_int.py`, which
run the product's receiver (`hq_sql_receiver`, `hq_sql_runtime`,
`beadhive_hq_storage_dolt._runtime`):

| Measure | In pytest workers | Child processes | Total |
|---|---|---|---|
| Statements (`Cursor.execute`) from HQ modules | 23,260 / 34.5 s | 469 / 0.7 s | 23,729 / 35.2 s |
| Connections opened by HQ modules (PyMySQL) | 3,587 | 52 / 0.6 s | 3,639 |
| of which through the verified transport (`hq_sql_transport.connect`: TLS, auth, credential fetch) | 3,005 / 32.9 s | 52 / 0.9 s | 3,057 / 33.8 s |
| Credential fetches through the broker (a fake in tests, `fnox` on a host) | 3,025 / 0.06 s (fake) | 52 | 3,077 |
| `SqlFleetConfigRevisionStore.load_snapshot` | 255 / 11.5 s (includes its own connects and statements) | 0 | 255 |
| `hq_sql_config._validate_carrier` | 1,032 / 1.1 s | 16 / 0.2 s | 1,048 / 1.3 s |
| `config_store.load` / `_load_sql` (the full config read, SQL selected) | 288 / 22, 6.8 s / 5.2 s | 0 | 288 / 22 |
| Forwarder accounts (`hive_forward.DbapiSql`, not HQ) | 493 statements over 17 connections, 0.5 s | 0 | 493 / 17 |

By file (product statements / their seconds / verified connects / their seconds, pytest workers
and child processes together):

| Test file | Tests | Statements / s | Connects / s |
|---|---|---|---|
| `test_hq_sql_provision_history_int.py` | 38 | 4,555 / 8.4 | 419 / 5.7 |
| `test_fleet_membership_e2e_int.py` | 2 | 3,697 / 4.8 | 660 / 8.2 |
| `test_hq_sql_runtime_int.py` | 1 | 3,369 / 4.5 (469 / 0.7 in child processes) | 594 / 7.8 (52 / 0.9 in child processes) |
| `test_hq_authority_modes_acceptance_int.py` | 3 | 2,206 / 2.8 | 394 / 2.5 |
| `test_frame_release_rotation_int.py` | 1 | 1,308 / 1.6 | 228 / 2.7 |
| `test_director_failover_int.py` | 6 | 1,406 / 1.5 | direct (no transport) |
| `test_frame_release_upgrade_cli_int.py` | 3 | 1,138 / 1.6 | 160 / 2.0 |
| `test_hq_sql_config_int.py` | 7 | 899 / 1.3 | 101 / 1.3 |
| 13 more files | 49 | 5,151 / 8.6 | 501 / 3.6 |

So the HQ class is cheap per statement (1.5 ms) but **connection-bound**: one verified TLS
connect per operation costs about 11 ms in the fixture, 7 times a statement. On a host each of
those connects also starts one `fnox` process for the credential. Its process floor is 12 ms
(`fnox --version`, median of 20); a real `fnox get` also reads and decrypts its config, which
was not measured here.

**Per `bh` invocation: the HQ config load (`bh-qrsec`).** Fresh `bh` processes against the
disposable TLS HQ fixture (runs `hq-inv-1`, 5 processes per verb and home, and `hq-inv-2`, 2
more with exit codes and outside wall times). The counts were the same in every process of a
verb, except that with the cache on the first process seeds it:

| Verb (fresh process) | HQ snapshot loads, SQL route | SQL calls | SQL route, tenure cache on |
|---|---|---|---|
| `bh --version` | 0 | 0 | 0 |
| `bh config get …`, `bh config path` | 1 | 1 connect + 6 statements | 0 (the first process seeds the cache) |
| `bh hq status` | 2 | 2 + 12 | 1 + 6 |
| `bh bd …` (any passthrough; refused here by the passthrough guard after the load) | 3 | 3 + 18 | 0 |
| `bh config show` | 7 | 7 + 42 | 5 + 30 |

| Per process, median | Git HQ (baseline) | SQL route | SQL route, tenure cache on |
|---|---|---|---|
| `config_store.load`, all calls in the process | 0.23–0.26 s | 0.44–0.52 s | 0.38–0.42 s |
| of which `_load_sql` (snapshot read, `fleet.yaml` parse, validation, merge) | n/a | 0.21–0.27 s | 0.15–0.16 s |
| of which `load_snapshot` (connect, 6 statements, carrier check) | n/a | 0.04 s per load (0.16 s for `config show`) | 0 s (0.12 s for `config show`) |
| Whole `bh` process, outside wall | 3.3–4.1 s | 3.4–4.1 s | 3.2–4.4 s |

On this fixture, one load is about 40 ms: a 15 ms loopback TLS connect, six statements in
7 ms and a 3 ms carrier check. The SQL route adds about 0.2 s of `config_store.load` per process.
Most of that is the derivation (parse, validate, merge), not SQL, and it also runs with the cache
on. Against a 3.3–4.1 s process on a loaded host, that is inside the noise. The fixture's
`fleet.yaml` is one small document on loopback, so it **understates** a host. On the factory the
planner measured `_load_sql` at **4.0 s of an 8.5 s profiled `bh bd show`** (`bh-qrsec` notes,
main `c8a3c162`, load 21), with the real fleet snapshot, a remote HQ server and one `fnox` process
per connection. The counts per verb carry over to a host; the seconds do not.

**Runtime hot paths on the SQL route.** These are the paths that open HQ SQL from a frame or
CLI today, from the openers `hq_sql_guard.guard_sql_open` names and their callers:

| Path | When | SQL HQ work per run |
|---|---|---|
| Every `bh` invocation whose HOST selects central config (`config_store.load` → `_load_sql` → `attach_fleet_config` → `load_snapshot`) | each process, once, unless the elected-tenure cache serves it | see the probe above. **The same path runs on `hq.route: api`** (`config_store.sql_selected` is true for `hq.sql.enabled` *or* `hq.route: api`); there it is an HTTP read from hq-service, so retiring SQL does not remove this per-process cost. The route-agnostic cross-process cache is `bh-2l3b03` |
| Host daemon heartbeat (`heartbeat_sender` → `heartbeat_report`: `SessionRenewer`, `publish_evidence`) | every beat on an `hq.route: sql` host | one verified connect plus the session-row `UPDATE` and the evidence write per beat. An `hq.route: api` host beats through hq-service's session renew instead |
| Host daemon elected-tenure refresher (`hq_tenure_refresh`, `bh-ofszz`) | each refresh tick, SQL-HQ hosts with `hq.tenure_cache` on | one `load_snapshot` per tick |
| Host daemon failover loop (`director_failover` → `SqlPlacementDirector`) | `host.daemon.failover.enabled` (off by default) | placement survey and grants over SQL |
| Release catalog auto-import (`release_catalog_auto_import`) and `bh hq release-catalog` | timer when `hq.release_catalog.auto_import` (off by default) / on demand | `ReleaseCatalogStore` over SQL on the SQL route; `hq_release_catalog_cli` has an API route |
| `bh hq authority …`, `bh hq placement`, `bh hq migrate`, `bh hq authority prune-inbox` | on demand; the last three are HQ-host-local | `SqlControlPlane`, `SqlRuntimeOperator`, `SqlPlacementDirector` |
| `host_release_check`, `host_runtime_gate` | on host release checks and runtime staging | the HQ runtime floor and committed config (`SqlRuntimeFloorRefusal`, `SqlConfigError`) |

### 5. Runtime hot paths: bead and fence calls per `bh` invocation

These are per-invocation numbers for bh's own entry points. They come from a tagged rerun of
the verb-driving integration files (`test_two_store_e2e_int`, `test_agf_modalities`,
`test_localloop_int`, `test_work_container_refresh_int`, `test_open_shared_gates_int`,
`test_work_local_lock_int`, `test_daemon_live_contract`: 34 passed) plus shard 8. An invocation
is one call of the outermost product frame, keyed by pid and frame. The call counts do not
depend on the storage mode. Those test hives read the fence through `DoltCliEngine`, so the
*server-mode s* column replaces each such fence read with the measured server-mode cost of
`BdServerEngine.query`, one `bd sql` at 0.30 s. The other calls are measured.

| Entry point | Invocations | bd/dolt calls per invocation (median, max) | Server-mode s per invocation (median) | Mix per invocation |
|---|---|---|---|---|
| `bh work submit` (`work.submit`) | 23 | 20, 30 | 7.8 | fence reads 5.3 (mean), `bd show` 2.8, `bd gate` 2.7, `bd config` 1.6 |
| `bh work merge` | 4 | 18, 29 | 7.8 | `bd show` 5.5, fence reads 4.0, `bd merge-slot` 2.2, `bd gate` 2.0 |
| `bh work approve` / `bounce` | 3 / 2 | 19, 21 | 7.3 / 7.8 | fence reads 10–12, `bd gate` 3, `bd show` 2–3, `bd label` 2 |
| `bh work assign` | 10 | 15.5, 47 | 5.8 | `bd show` 6.6, fence reads 4.8, `bd gate` 2.1, `bd assign` 2.1, `bd dolt commit` 2.1 |
| `bh work claim` | 30 | 11, 21 | 4.0 | `bd show` 5.5, fence reads 2.5, `bd gate`, `bd dolt pull`, `bd config`, and one `bd --version` (`dolt_health`, 0.11 s; 316 in the stateful lane) |
| `bh work resume` / `start` | 2 / 3 | 13 / 5 | 4.6 / 1.9 | fence reads, `bd show`, `bd dolt pull`, `bd state` |
| Local runtime pass (`localloop.run_pass`) | 11 | 13, 34 | 5.2 | `bd list` 4.7, `bd show` 3.2, `bd gate` 1.4, `bd reclaim` 1.3, `bd ready` 0.9 |
| `frame_merge.merge_hive` (open-policy writer merge) | 3 | 33, 45 | 9.9 | 32.7 fence statements, one process each |
| `onboard._act_bd_init` (hive onboard) | 6 | 19 | 27.9 | `bd init` (8 s), `bd dolt remote`, `bd config`, `bd sql` |
| Host daemon `hive.sync` loop (static; no daemon test drives real bd) | per hive, per tick | 1 + push | ≈0.3 + 1.3 | one `bd sql --json` (ahead/dirty), then `bd dolt commit` + `bd dolt push` when ahead (`hive_sync_loop.py:445`) |

Each row is in addition to the per-process HQ config load in Evidence 4.

Every guarded bd write also reads the fence twice, through `fence_data.query`:
`SELECT … FROM bh_writer` and `SELECT COUNT(*) … information_schema.tables`. That is where the
"fence reads" in the work verbs come from: 61 + 50 such reads under `submit` and 45 + 27 under
`claim` in this run. On a server-mode hive they are `BdServerEngine.query` calls at 0.30 s
each. A held session in a long-lived process, or a single combined query, removes most of that
cost.

### 6. The per-call floor (probe, one disposable `bd-server` frame)

`E1`–`E11` below are the probe's experiment keys, and each run's `runs/probe-*/probe.json`
holds the raw results. The experiments are: `E1` a `DROP` and a trigger joined by `;`; `E2` a
trigger body alone; `E3` a `delimiter` script; `E3b` stdin; `E4` two triggers joined by `;`;
`E5` a held PyMySQL connection; `E6` the Dolt CLI client against the server; `E7` today's
per-statement install; `E8` the whole install in one `bd sql`; `E9` a batch with a failing
middle statement; `E10` two SELECTs; `E11` `dolt_status` after a batch.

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

About two thirds of a `bd sql` call is bd's own work after the process starts: config, server
discovery and connection setup. Only about one third is process creation.

### 7. Bead CRUD: held connection compared with the Beads 1.3 HTTP API

Bead CRUD is the one class where the Beads 1.3 HTTP API applies. Its product calls in the
integration lane split by what `packages/beadhive-beads-client/.../operation_matrix_v1.json`
classifies as `api-ready`:

| Verbs | Product calls / s | Beads 1.3 route |
|---|---|---|
| `show`, `update`, `list`, `dep`, `create`, `q`, `close`, `label`, `ready`, `comments`, `assign`, `note` | **3,118 / 1,147** | `api-ready` (issues get, list, update, create, close, claim, dependencies, comments; ready list) |
| `gate` 1,132 (311 s), `set-state` 98, `state` 30, `sql` on bd tables 236, `export` 70, `import` 7, `delete` 1 | **1,574 / 519** | none: gates, state dimensions, leases, merge slot and molecule filing are `cli-compatibility`; export/import are administrative; delete is denied |

The same operations over three transports, against one disposable owned-mode `bd init --server`
store on bd 1.3.4 (run `http-1`, 20 runs each, about 45 issues by the end):

| Operation | `bd` subprocess p50 / p95 | Beads 1.3 HTTP API p50 / p95 | Held PyMySQL to bd's server p50 / p95 |
|---|---|---|---|
| show one issue | 0.214 / 0.225 s | **0.028 / 0.030 s** (`get_issue`) | 0.0023 / 0.0027 s (raw `issues` row) |
| list | 0.212 / 0.230 s | **0.037 / 0.039 s** (`list_issues`) | 0.0021 / 0.0037 s (raw rows, no bd filters) |
| ready | 0.214 / 0.225 s | **0.052 / 0.056 s** (`list_ready`) | n/a (bd's ready logic is not one query) |
| update notes | 0.359 / 0.372 s | **0.100 / 0.105 s** (`update_issue`) | n/a: bypasses bd |
| add comment | 0.337 / 0.360 s | **0.049 / 0.056 s** (`add_comment`) | n/a: bypasses bd |
| create | 0.443 / 0.509 s | **0.095 / 0.101 s** (`create_issue`) | n/a: bypasses bd |
| one-off cost | none | `bd serve` ready in 0.63 s, session open 0.067 s | connect 0.005 s, plus an endpoint resolver |

The HTTP API is **3.6–7.6 times faster per operation** than a subprocess, with typed results and
bd's own semantics (ids, events, validation, compare-and-set). A held connection is about 10 times
faster again for reads, but it reads bd's internal tables and so re-implements bd's projections
(labels, dependencies, ready, the default filters), and it cannot be used for writes without
bypassing bd. Projected onto the integration lane's 3,118 `api-ready` product calls (1,147 s), the
HTTP API at these per-verb medians would cost about 176 s, saving about **970 s (−85%)**, if every
one of those call sites used a running service. The held connection would save a further 54 s
or so, on the 1,907 read calls only (`show`, `list`, `ready`). The 1,574 calls (519 s) with no
Beads 1.3 route, led by `gate`, stay `bd` calls under either strategy. `bh-pngkmf` maps which call
sites can move, and what a running service per test store costs the lanes.

### 8. Fewer-calls prototype on bd 1.3.4: before and after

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
to −55% for `held`. All four modes passed all four tests. Under `held`, each test still takes
43–49 s in rep 1 and 47.6–53.8 s in rep 2. Most of that is the fixture: two frames' `bd init`,
`bd dolt start` and `bd create`, which are 9 bd calls and 26–35 process-seconds per test in rep
1 (28–39 in rep 2).

Where the 870 `off`-mode engine calls come from (`srv-off-1`):

| Engine method ← caller | Calls | s |
|---|---|---|
| `execute` ← `FenceNode.install` (the 94–97-statement install, once per test: 389 over the four) | 389 | 109.5 |
| `query` ← `beadhive_hq_storage_dolt._capabilities` (merge and publish capability reads) | 110 | 30.7 |
| `query` ← `FenceNode.query` | 82 | 22.9 |
| `query` ← `beadhive_hq_storage_dolt._fence._query` | 63 | 17.9 |
| `execute` ← `FenceNode.uninstall` (cutover rollback) | 48 | 12.5 |
| `fetch` (50), `reset_hard` (14), and the `query` reads of `commit` (its `dolt_status` probe, 16) and `reset_hard` (14) | 94 | 30.0 |
| `execute` ← `provision_ident` (14), `commit_bump` (12); `execute_session` (orphan merge, 7) | 33 | 9.3 |
| Commit and push: `bd dolt commit` (11, 0.3 s each), `bd dolt push` (9) and `push_branch`'s `CALL DOLT_PUSH` through `bd sql` (3) | 23 | 22.5 |
| Other: `query` ← `hq_storage_composition` (14); `query` ← `_fence._writer`, `_history_max`, `commit_bump` (9); `execute` ← `guard_check`, `drop_ident` (4); `execute` ← `_capabilities` (1) | 28 | 7.6 |
| **Total** | **870** | **263.1** |

By statement shape: 355 single writes (including the 3 `CALL DOLT_PUSH`), **308 `--json`
reads**, **180 trigger or procedure bodies**, 20 `bd dolt commit` / `bd dolt push` processes,
and 7 joined `execute_session` batches.

### 9. What blocks batching on bd 1.3.4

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
   the frame env (`BEADS_DOLT_SERVER_PORT`, bd's login from `BdServerEngine.login()`, an empty
   password) and the database name from one `SELECT DATABASE()` through `bd sql`. A product
   version would need a resolver for bd's server host, port, user and password (env, `.beads`
   metadata, shared-server mode). It would also need to convert PyMySQL's typed values to the
   strings and ints that `bd sql --json` returns. The prototype decodes bytes to `str`, keeps
   `int`, `float`, `str` and `None` as they are, and turns anything else (`Decimal`, dates) into
   `str()`, and the tests passed. bh's existing DB-API paths
   (`hive_forward.DbapiSql`) show the connect shape; `hq_sql_transport` is on the retirement
   list (Evidence 10) except for its credential broker, so a new resolver should not build on
   it.
6. **Session semantics held.** `bd sql` writes leave the working set dirty, and bd does not
   Dolt-commit them (E11: `dolt_status` lists the written tables). So a held `autocommit`
   session followed by `bd dolt commit` is equivalent. The forwarder quiesce
   (`hive_forward.quiesce_before_reset`) kills forwarder logins only, and the held session uses
   bd's own login, so the reset path ran unchanged under `held`.

### 10. What still depends on the SQL HQ route (scope of a retirement molecule)

`bh-6se58` (0.40.0) moved every frame and CLI path to hq-service (`hq.route: api`), and
`bh-d9anb` added `hq_sql_guard.guard_sql_open`, which warns or refuses when an HQ SQL opener runs
off the marked hq-service host. The SQL route itself is still in the tree. A retirement
molecule in this repo means: frames and CLI paths no longer carry a SQL HQ route; whatever HQ SQL
remains runs only behind hq-service on its own host. Static scan, tree `c8a3c162`:

**Openers** (each calls `guard_sql_open`): `SqlControlPlane` (`hq_control_plane`),
`SqlFleetConfigRevisionStore` (`hq_sql_config`), `SqlRuntimeOperator` (`hq_sql_operator`),
`ReleaseCatalogStore` (`hq_release_catalog`), `SqlPlacementDirector` (`hq_sql_placement`), and
the host-local commands `bh hq migrate` (`hq_migrate_cli`) and `bh hq authority prune-inbox`
(`hq_authority_cli`).

**Modules that are SQL HQ and go away with the route** (13, about 9,500 lines):
`hq_sql_config` (1,651), `hq_sql_runtime` (1,830), `hq_sql_receiver` (1,252),
`hq_sql_placement` (1,216), `hq_sql_operator` (1,055), `hq_sql_adapter` (601),
`hq_sql_session` (593), `hq_sql_session_provision` (419), `hq_sql_capabilities` (269),
`hq_sql_runtime_schema` (190), `hq_sql_guard` (163), `hq_sql_inbox_retention` (158),
`hq_sql_peer_liveness` (111); and the HQ half of `beadhive-hq-storage-dolt` (`_runtime`, `_hq`,
`_schema`, `_incarnation`, `_config`, `_release_catalog`, `_failover`, `_placement`, about
3,300 lines, plus its `contract` harness).

**Shared pieces that must move first, because the API route or other classes use them:**

| Piece | Used by (outside the SQL route) |
|---|---|
| `hq_sql_signatures` (signing, `canonical`, `sql_principal`, `verify_authority`) | `hq_service_adapter`, `hq_service_verifier`, `hq_api_operator`, `hq_frame_grant`, `hq_grant_rules`, `hq_admission_signing`, `hq_open_admission`, `hq_rebind_principal`, `hq_signed_hive_lease`, `hq_authority_expiry`, `frame_release_upgrade` |
| `hq_sql_transport.FnoxBroker` (credential broker) | `hive_forward`, `dolt_remote_credentials`, `beadlog_store_credentials`, `backfill_judge_setup`, `hq_storage_composition` |
| `hq_sql_deadline.flock_until` | `hq_service_verifier`, `hq_seed` |
| `hq_sql_config` errors and `_digest` | `cli`, `host_runtime_gate`, `hq_beadyard`, `hq_tenure_cache`, `hq_seed`, `config_store` |
| `hq_sql_placement.parse_grant`, `DoltAccounts` in `_capabilities` | `hive_forward` (forwarder accounts on hive databases) |
| `_fence`, `DoltHistory`, `DoltMerge` in `beadhive-hq-storage-dolt` | the fence class (`fence_data`, `fence_orphan`, `fence_cutover`, `fence_audit`); they stay, so the package has to be split, not deleted |

**Callers that branch on the route or reach SQL HQ** (each needs its SQL arm removed):
`hq_control_plane` (route selection, `attach_fleet_config`), `config_store` (`_load_sql`
naming, the SQL arm of `attach_fleet_config`), `hq_service_adapter` (its `sql` route),
`heartbeat_report` and `heartbeat_sender` (SQL beats), `failover_policy`, `failover_observer`,
`director_failover`, `hq_operator_settings`, `hq_placement_ops`, `hq_release_catalog`,
`hq_release_catalog_cli`, `hq_tenure_cache` and `hq_tenure_refresh` (SQL-HQ-only),
`host_release_check`, `host_runtime_gate`, `hq_storage_composition`, `doctor` (`hq_sql_guard`
report), `hq_seed`, `hq_migrate_cli`, `hq_authority_cli`, plus the config contracts for the
`hq.sql.*`, `hq.sql_guard` and `hq.service_host` keys (`modules/config/contracts`,
`docs/CONFIGURATION.md`).

**Verbs:** `bh hq migrate` (to-sql / to-git), `bh hq authority prune-inbox`, `bh hq placement`,
`bh hq release-catalog` (SQL arm), `bh hq authority …` (SQL arm), `bh hq seed` (SQL arm), and
`bh doctor`'s `# HQ route` SQL lines.

**Host daemon paths:** the SQL heartbeat (`heartbeat_sender` on `hq.route: sql`), the
elected-tenure refresher (`_tenure_loop`, SQL-HQ hosts only), the failover loop
(`_failover_loop` → `SqlPlacementDirector`), and the release catalog auto-import's SQL store.

**Tests:** 30 integration files (137 tests, 1,778 s of recorded duration) and 76 stateful files
(2,841 tests, 449 s) import or name SQL HQ code, plus 19 harness and other-lane files
(`tests/harness/hq_session_stack.py`, `sql_receiver_worker.py`, `hq_parity.py`,
`hq_read_parity.py`, …). The 110 integration tests in Evidence 4 are the ones that really reach
an HQ server. The core files are `test_hq_sql_*` (7 integration, 14 stateful). Some of the 76
stateful files only name SQL HQ in a route parametrisation or a fake, so the count is an upper
bound on what a retirement rewrites.

## Verdict

**GO on bd 1.3.4 server mode. Act on the fence class first (one `bd sql` per batch, then a held
connection), and on bead CRUD through the Beads 1.3 HTTP API once `bh-pngkmf` has mapped the call
sites. Do not move bead CRUD to a held connection. Retiring the SQL HQ store is not a cost
lever.**

**Are the server-mode wins on bd 1.3.4 enough to act on first? Yes.** Nothing in them waits for
bd 1.4.x, and nothing in bd 1.3.4 blocks them. Together they reach about 1,500 of the 4,464
server-mode product process-seconds in the integration lane: up to about 520 s in the fence
class and about 970 s in bead CRUD. Most of the rest is store setup, which is a fixture problem
(`bh-n3m9n8`), and `bd dolt push`, which neither strategy removes.

*Fence class.* On the four server-mode fence-orphan and fence-cutover tests:

- **One `bd sql` per `execute()` batch** cut engine calls by 51% (870 → 422) and summed test
  wall by 27–31% over two reps. It needs no new transport.
- **A held connection** to the hive's bd server cut calls by 96% (870 → 34) and wall by
  49–55%.
- The full fence install falls from about 30 s to 0.4–0.7 s in both shapes.

The fence class is 1,746 product `bd sql` calls and 523 s in the integration lane, and the
fence reads cost 0.3 s **per read**, with 2–12 reads per guarded `bh work` verb (Evidence 5).
No Beads API will own this SQL: it is DDL and bh-owned tables on bd's schema.

*Bead CRUD: held connection compared with the Beads 1.3 HTTP API.* The HTTP API is the lever
here. It is 3.6–7.6 times faster per operation than a `bd` subprocess (show 0.028 s against 0.214
s, create 0.095 s against 0.443 s, Evidence 7), it keeps bd's semantics, and bh already has the
client, the operation matrix and the per-hive service (`docs/BEADS-SERVICE.md`). Projected onto
the 3,118 `api-ready` product calls, it saves about 970 of their 1,147 process-seconds. A held
connection is faster still for reads (about 2 ms), but it only applies to reads, it ties bh to
bd's internal schema, and on top of the HTTP API it would save only about 54 s more in the lane.
It is the right tool for the fence, whose SQL is bh's own, and the wrong one for bead data. The
1,574 calls with no Beads 1.3 route (gates, state dimensions, leases, merge slot, 519 s) stay
`bd` calls under either strategy.

The order is fence first because it is ready now: one engine, a measured prototype, no service
to run. The CRUD move depends on `bh-pngkmf`'s per-site map and on a running `bd serve` per hive
(0.63 s to start in the probe; one per test store in the lanes).

**SQL HQ store.** The class makes no bd or dolt subprocess. In the integration lane it is about
70 s of in-process connect and statement time over 110 tests, and 0 s in the stateful lane. The
large HQ cost on a host is the per-process config load, which runs on `hq.route: api` as well,
so retirement does not remove it; `bh-2l3b03` does. The case for retiring the SQL route is
the size of what it keeps alive (Evidence 10: 13 modules of about 9,500 lines, the HQ half of a
package, four daemon paths, seven verbs, up to 125 test files), not its runtime cost. It should
not be scheduled ahead of the fence work on speed grounds.

What remains to design for the fence work:

- batch error semantics (bd continues past a failing statement);
- reads, which do not batch through `bd sql`;
- server endpoint and credential resolution for the held connection.

## Recommendation

For `bh-g8n39h`:

1. **Item 1 (bd 1.3.4 server-mode strategy): GO for the fence class.** File an implementation
   molecule with three beads, in this order:
   1. **Batch `BdServerEngine.execute()`** into one `bd sql` call per batch, and drop the stale
      `;` refusal in `execute_session`. This is the small, low-risk change: a fence install
      drops from 94–97 calls (about 28–30 s) to 1 call (under 1 s) per install, with no new
      transport.
      - Keep the guard-report and postflight verification after every batched write.
      - Raise `SqlFailed` with the whole batch named.
      - Add a fence-canary case that pins this bd behaviour: a `;` batch carries trigger
        bodies intact and continues past an error. A bd that changes it then fails
        `just fence-canary` instead of silently corrupting an install.
   2. **A held DB-API session for `BdServerEngine`**, behind a flag that is off by default (per
      the configurable-opt-in rule).
      - It needs an endpoint and credential resolver for bd server and shared-server hives,
        with the typed-value normalisation pinned by tests against `bd sql --json` output. Do
        not build it on `hq_sql_transport`, which is on the retirement list.
      - `bd dolt commit` / `bd dolt push` stay bd calls.
      - This is the large win (−96% engine calls). Inside a test, or a long-running process
        such as the host daemon, it removes about 0.3 s per statement. One `bh` CLI verb is a
        fresh process, so its runtime saving is (statements per verb − 1) × 0.3 s.
   3. **Re-measure the integration lane after (1) and (2).** The ceiling is the fence classes:
      about 520 process-seconds of product `bd sql`, plus the fence part of 1,135 `CALL DOLT_*`
      calls. The lane's larger costs are a separate track: `bd init` / `bd bootstrap` (about
      3,340 process-seconds, mostly from fixtures) and `bd dolt push` (1.3 s each). Fixture-side store
      templates (`rewound_cluster`-style restore instead of `bd init`) are the matching lever for
      the setup class. They belong with the fixture and mock-provider spike in `bh-n3m9n8`, not
      here.

   For bead CRUD, `bh-pngkmf` maps each call site to the Beads 1.3 HTTP API or to "keep as a bd
   call". Do not move bead CRUD to a held connection.
2. **Item 2 (fast-track retiring the SQL HQ store): no fast-track on cost grounds.** File it as
   its own molecule when the hq-service work schedules it, scoped by Evidence 10. Its first bead
   should move the shared pieces (signatures, the credential broker, deadlines, errors, the
   fence half of `beadhive-hq-storage-dolt`) out of the `hq_sql_*` namespace, so the rest can be
   deleted without touching the API route or the fence. The per-process HQ config load is
   `bh-2l3b03`'s, whichever route a host uses.
3. **Item 3 (bd 1.4.x, `bh-7xae3`):** nothing here depends on it. The 1.3.4 fence numbers above
   are the baseline any later bd has to keep.

Do not batch reads through `bd sql` (bd returns only the first result set).

## Footnote: embedded-mode numbers measured before the direction

bh never uses embedded mode, so none of this is in the per-class totals or the verdict. Before
the 2026-12-09 direction the integration lane recorded 4,198 product `dolt` calls / 641 s from
`fence_data.DoltCliEngine` (fence 1,899 / 232 s; forwarding `dolt fetch/push/reset/merge/commit`
1,751 / 326 s; `dolt sql` scripts 268 / 49 s; other 280 / 34 s), and the hot-path rerun's test
hives read the fence through it at about 0.12 s per read. `DoltCliEngine` already sends one `dolt
sql` process per batch, through a `delimiter //` script. The 12 `DoltCliEngine` tests in the
fence-orphan and fence-cutover files made 0 `BdServerEngine` calls in the full `off` run (215–226
s wall at `-n 4`, 870 engine calls from the four server-mode tests). No further embedded runs
were made.
