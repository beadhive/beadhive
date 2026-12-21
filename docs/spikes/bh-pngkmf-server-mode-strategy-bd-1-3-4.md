# Spike `bh-pngkmf`: bd 1.3.4 server-mode strategy per class — held connection or Beads API

**Bead:** `bh-pngkmf` · **Seat:** `dev/bdapi2` · **Type:** research only (no product code)
**Parent:** `bh-8x855l` (SPIKE: cut bd subprocess calls and SQL: server-mode strategy on bd 1.3.4,
Beads HTTP API, and SQL HQ store retirement)
**Feeds decision:** `bh-g8n39h` (bd 1.3.4 server-mode strategy). It builds on the merged sibling
[`bh-jdidwg`](bh-jdidwg-bd-call-and-sql-inventory.md), which defines the call classes, the lane
costs and the fence prototype. Those are cited here, not measured again. "jdidwg E*n*" below means
that document's Evidence section *n*.

## Question

For each bead-data call class in the `bh-jdidwg` inventory, which server-mode strategy is best on
bd 1.3.4, the pinned release?

- **(a) Held connection:** one DB-API connection, held open, to the hive's bd-run
  `dolt sql-server`.
- **(b) Beads 1.3 HTTP API:** `bd serve`, which bh already uses for the work and planning cohorts
  ([`docs/BEADS-SERVICE.md`](../BEADS-SERVICE.md)).
- **(c) Keep:** stay a `bd` call, because neither strategy covers the class today.

For every class, the spike also has to settle:

- what each strategy saves per operation, per lane and per runtime hot path;
- what blocks each strategy;
- which SQL that bh sends against bd's schema can go away on 1.3.4, and which needs a Beads API
  addition.

Out of scope, per the operator (2026-12-09):

- embedded mode;
- bd 1.4.0 / rc.4 (`bh-7xae3`; nothing here was downloaded or run on it);
- the SQL HQ store. HQ classes are listed with a pointer to their retirement through hq-service.
  They are not mapped to the Beads API.

## Method

All runs used bd **1.3.4 (7ef2fd05e)** and Dolt **2.7.7**. Each run proves this from inside its
fence. The run's `meta.txt` records
`fence: bd=…/shim/bin/bd -> REAL=/home/bees/.nix-profile/bin/bd ; bd version 1.3.4 (7ef2fd05e)`,
and each probe also writes the `bd --version` it saw into its JSON as `bd_version`.

Every probe ran inside `scripts/hermetic.sh` (bwrap) against a disposable
`bd init --server` store in pytest's `tmp_path`, with its own owned `dolt sql-server` and its own
`bd serve` on loopback. No hive, no shared Dolt server, no running service and no `~/.beadhive`
config was touched. No secret was used: the owned store's root login has an empty password, and
the service ran without a bearer token. The tree under test is the `bh-jdidwg` scratch copy
(`proto/`, `c8a3c162`); the fence and client code it imports is unchanged on this branch's base.
The scratch tooling is in `/data/bees/beadhive/scratch-builds/disp-bdapi/`, never committed:

- the probe tests are `proto/tests/test_zz_pngkmf_probe{,3,4}_int.py`;
- the analysis scripts are `pngkmf/` (`project.py` computes every derived number here; its output
  is `pngkmf/project.{txt,json}`; earlier rounds' outputs are kept beside it as
  `project.round1.*` and `project.round2.*`; `tests127.py` lists the embedded tests by file);
- the raw results are `runs/png-*`.

Each run started only when field 2 of `/proc/loadavg` was 12 or less (8.91, 8.56, 7.32 and 6.16).

1. **What is reused, not remeasured.**
   - The `bh-jdidwg` recorded-seam lane runs (`runs/lane-int-*`, `runs/lane-st-*`).
   - Its hot-path rerun (`runs/hot-1` + `lane-int-8`).
   - Its fence prototype numbers (jdidwg E8).
   - Its `http-1` probe: show, list, ready, update notes, add comment and create, 20 runs each.
2. **Probe `png-1`, repeated as `png-2`.** These measure the operations `http-1` lacked, 30 runs
   each per transport, and repeat show as a cross-check. Raw samples are kept, and the two reps
   are pooled (n = 60).
   - **Subprocess:** `bd close`, `bd update --claim`, `bd dep add`, `bd dep list`, `bd label add`,
     `bd show`, `bd comments <id>`, `bd gate create --blocks … --type human`,
     `bd gate list --limit 0`, `bd gate resolve`, `bd set-state`, `bd state`, a fence-shaped
     `bd sql --json` read (`information_schema.tables` count), a `bd sql` write to a bh-owned
     table, `bd dolt commit`, and `bd dolt push` to a `file://` remote (10 runs per rep).
   - **Held PyMySQL:** the same fence-shaped read and bh-table write, `dependencies`, `comments`
     and `labels` rows, `CALL DOLT_COMMIT`, and `CALL DOLT_PUSH`.
   - **API:** `close_issue`, `claim_issue`, `add_dependencies`, `list_dependencies`,
     `update_issue(add_labels)`, and `get_issue` with and without comments.
   - **Trigger check.** The probe then installs the real bh fence (`fence_schema.install_statements`
     plus a `bh_local_ident` row) over the held connection. It writes as the writer and as a
     non-writer through all three transports, counting `bh_write_mark` rows.
3. **Probe `png-3`** records:
   - the 1.3.4 service's `/v0/beads/context` and capability list;
   - `bd config get` against `GET /v0/beads/config/{key}` and `GET /v0/beads/config`;
   - `bd list --status in_progress` against `GET /v0/beads/issues?status=in_progress`;
   - the raw HTTP answer to a write the fence refuses.
4. **Probe `png-4`** reads `dolt_status` after a fresh `bd init --server` and after one create.
   This tests whether bd's dirty-config bug (GH#2455, which bh works around in `onboard`) is still
   present on 1.3.4.
5. **Percentiles.** p50 is `statistics.median`. p95 is `sorted[int(0.95 × (n − 1))]`, the same
   formula as the `http-1` probe. Both are wall seconds measured in the test process. Subprocess
   times include the PATH shim's ~12 ms per call (jdidwg Method 2), in `http-1` and here alike.
6. **Projection method.**
   - **Lane.** Every product call recorded in the lane runs is mapped to a strategy, and that
     strategy's probe p50 for the operation replaces the call's measured seconds. This is the
     method of jdidwg E7, applied per sub-operation (for example `update --claim` →
     `claim_issue`; `dep list` → `list_dependencies`).
   - **Server versus embedded tests.** For this split, each recorded call belongs to the test
     whose exact pytest window (setup, call and teardown, on the same worker) contains it. The
     jdidwg loader widens every window by ±0.5 s and takes the first match, so a fixture's
     `dolt sql-server` start in a test's first half second landed on the previous test on that
     worker whenever that test had ended less than 0.5 s before. Round 2 of this document used
     that widened window and put 7 tests in the wrong class. The widened window is now used only
     when no exact window contains the call. Lane totals keep the loader's attribution (it
     decides which calls a rerun replaces), so they still match jdidwg.
   - **The rule.** A test counts as server-mode if the shim saw it start a `dolt sql-server`,
     **or** if it ran on the same pytest worker, in the same module, after a test of that module
     started one under a `tmp_path_factory.mktemp` directory (a module- or session-scoped
     fixture; a per-test `tmp_path` is named after the test). The second half catches the
     module-shared `bd_hive` fixtures (`scope="module"`, a server-mode `BdHive`) of
     `test_runtime_conformance.py` and `test_seat_manager_conformance.py`: their later tests
     reuse the server without starting one.
   - **The check.** Every CRUD-using test's class was then compared with its fixture in the test
     source (`project.py`'s fixture check, 0 mismatches; Evidence 5 table) and with its measured
     seconds per call. Server-mode tests average 0.245–0.249 s per call. The three embedded
     fixture families average 0.45–0.49 s. The four tests on their own helpers average 0.35 s
     (plain `bd init`, 2 tests) and 0.50 s (`embedded_env`, 2 tests).
   - **Held `CALL DOLT_*`.** It is priced at the held `CALL DOLT_PUSH` p50 against a `file://`
     remote (0.012 s). For `DOLT_FETCH`, `DOLT_PUSH` and `DOLT_MERGE` against a real remote, the
     network and remote I/O remains, so that part of a held projection is a floor.
   - **Hot path.** The baseline is the mean operation mix per invocation (`pngkmf/hotmix.py`, the
     same runs as jdidwg E5) times the probe p50 of each operation as a subprocess.
   - **Hot-path fixed costs.** One service resolve and session open (0.31 s) is added to each
     API-using invocation, and one connect (0.005 s) to each held one.
   - **Operations with no probe** use their lane mean: `dolt pull` 0.478 s, `merge-slot` 0.506 s,
     `reclaim` 0.272 s, `heartbeat` 0.279 s, and `CALL DOLT_FETCH` via `bd sql` 0.308 s.

## Evidence

### 1. Per-operation latency on bd 1.3.4: subprocess, held connection, Beads 1.3 API

p50 / p95 in seconds, with n per transport. "—" means the operation does not exist on that
transport.

| Operation | `bd` subprocess | Held PyMySQL to bd's server | Beads 1.3 HTTP API | Run |
|---|---|---|---|---|
| show one issue | 0.214 / 0.225 (20) | 0.0023 / 0.0027 (raw `issues` row) | **0.0283 / 0.0304** `get_issue` | http-1 |
| show, issue with 30–60 labels | 0.201 / 0.216 (60) | 0.0010 / 0.0014 (`labels` rows, 200) | 0.0407 / 0.0478 | png-1+2 |
| list | 0.212 / 0.230 (20) | 0.0021 / 0.0037 (raw rows, no bd filters) | **0.0369 / 0.0390** | http-1 |
| list `--status in_progress` | 0.181 / 0.201 (30) | — | **0.0282 / 0.0315** | png-3 |
| ready | 0.214 / 0.225 (20) | — (bd's ready logic) | **0.0522 / 0.0563** | http-1 |
| update (notes) | 0.359 / 0.372 (20) | — (would bypass bd) | **0.1003 / 0.1049** | http-1 |
| create | 0.443 / 0.509 (20) | — | **0.0946 / 0.1014** | http-1 |
| add comment | 0.337 / 0.360 (20) | — | **0.0485 / 0.0562** | http-1 |
| read comments | 0.171 / 0.195 (60) | 0.0009 / 0.0014 (200) | **0.0435 / 0.0497** (`get_issue(include_comments)`) | png-1+2 |
| close | 0.350 / 0.392 (60) | — | **0.172 / 0.198** | png-1+2 |
| claim | 0.312 / 0.369 (60) | — | **0.0511 / 0.0593** | png-1+2 |
| dep add | 0.337 / 0.368 (60) | — | **0.0718 / 0.0818** | png-1+2 |
| dep list | 0.187 / 0.232 (60) | 0.0041 / 0.0070 (100) | **0.0206 / 0.0252** | png-1+2 |
| label add | 0.292 / 0.359 (60) | — | **0.0857 / 0.0990** (`update_issue(add_labels)`) | png-1+2 |
| config get | 0.234 / 0.259 (30) | — | **0.0052 / 0.0060** | png-3 |
| config list | not timed as a subprocess (priced at config get's 0.234 s, Evidence 7) | — | **0.0045 / 0.0053** | png-3 |
| gate create | 0.373 / 0.426 (60) | — | — | png-1+2 |
| gate list | 0.161 / 0.177 (60) | — | — | png-1+2 |
| gate resolve | 0.371 / 0.396 (30) | — | — | png-2 |
| set-state | 0.444 / 0.515 (60) | — | — | png-1+2 |
| state | 0.264 / 0.290 (60) | — | — | png-1+2 |
| fence-shaped read (`bd sql --json`) | 0.225 / 0.248 (60) | **0.0026 / 0.0042** (200) | — | png-1+2 |
| bh-table write (`bd sql`) | 0.232 / 0.252 (60) | **0.0024 / 0.0041** (200) | — | png-1+2 |
| `bd dolt commit` | 0.245 / 0.281 (60) | `CALL DOLT_COMMIT` 0.0120 / 0.0194 | — | png-1+2 |
| `bd dolt push` (file remote) | 1.375 / 1.452 (20) | `CALL DOLT_PUSH` 0.0121 / 0.0266 (not equivalent, item 4) | — | png-1+2 |

One-off costs:

| Cost | Value |
|---|---|
| `bd serve` ready | 0.339–0.626 s over six starts on these small owned stores (median 0.489 s). `docs/BEADS-SERVICE.md` records 2.5–2.7 s cold on a real hive (1.3.0) |
| Context-verified session open | 0.067–0.210 s (median 0.2005 s) |
| Service resolve, warm | about 0.11 s (`docs/BEADS-SERVICE.md`) |
| Held connect | 0.0048–0.0056 s (median 0.0052 s) |

The rep-to-rep spread of the subprocess p50s is 3–16%: close 0.359 → 0.349, claim
0.332 → 0.298, gate create 0.408 → 0.343. The pooled row covers both reps.

How the transports compare:

- **API against subprocess.** The API is **2–9 times faster per operation**: close 2.0× (the API's
  slowest write), show 5–8×, claim 6.1×, dep list 9.1×.
- **Settings plane.** API reads are **45 times faster** (config get, 0.0052 against 0.234 s).
  `bd config list` was not timed as a subprocess, so its ratio is not measured.
- **Held connection against API.** A held connection is a further 5–50× faster for reads, but only
  for raw rows (item 5).
- **bh-owned SQL.** For bh's own SQL a held connection is **~90 times faster** than `bd sql`: a
  read 0.0026 against 0.225 s, a write 0.0024 against 0.232 s.

### 2. What the 1.3.4 service offers

`png-3`, `GET /v0/beads/context`:

- `bd_version: 1.3.4` and `api_version: v0`;
- context keys `api_version, backend, bd_version, beads_dir, capabilities, database, dolt_mode,
  project_id, repo_root, schema_version`;
- 40 capabilities: `config.get, config.list, config.set, config.unset, dependencies.add,
  dependencies.blocking, dependencies.count, dependencies.cycles, dependencies.list,
  dependencies.remove, dependencies.tree, events.list, events.watch, issues.addComment,
  issues.batchApply, issues.batchClose, issues.batchCreate, issues.casMetadata, issues.claim,
  issues.claimNext, issues.close, issues.count, issues.create, issues.delete, issues.get,
  issues.list, issues.query, issues.related, issues.release, issues.reopen, issues.sweep,
  issues.update, memories.forget, memories.get, memories.list, memories.remember,
  project.enforce, ready.count, ready.list, stats.get`.

**There is no gate, state-dimension, merge-slot, lease-heartbeat or reclaim capability.** That
matches the `cli-compatibility` rows of `operation_matrix_v1.json`, which was written against
1.3.0.

Other findings from `png-3`:

- **In-progress list.** `GET /v0/beads/issues?status=in_progress` returns `id`, `assignee`,
  `labels` and `status` per item, which is everything `fence_data.claims()` reads (item 9).
- **Settings plane.** `GET /v0/beads/config` is the plane `bd config list` reads. A key whose
  name looks credential-bearing is withheld: the probe's `bh.probe.key` came back
  `{"redacted": true}` with no value. `kv.` keys are omitted.
- **Client gap.** bh's `BeadsSession` has no settings method yet. The generated
  `get_setting` / `list_settings` exist in `beads_v1_3`, but the session wrapper does not expose
  them.

### 3. Triggers do not block either strategy; the API hides a fence refusal

The real fence was installed on the probe store: 44 `bh_*` triggers, plus the seed and an ident
row. Then the probe wrote through each transport (`png-1` and `png-2`, identical results):

| Write | As the writer (`bh_local_ident` = `bh_writer`) | As a non-writer |
|---|---|---|
| Beads API `update_issue(add_labels)` | ok, 1 `bh_write_mark` row | **refused**, 0 marks, surfaced as `Beads 500 internal` |
| `bd label add` | ok, 1 mark | refused, rc 1: `Error 1644 (45000): bh-guard: this replica is not the bh_writer for main` |
| Held `INSERT INTO labels` | ok, 1 mark | refused: `(1644, 'bh-guard: this replica is not the bh_writer for main')` |
| Held `INSERT` into a bh-owned table | — | allowed, 0 marks. By design: bh tables are not in `GUARDED_TABLES` |

The fence lives in the data, so **every transport is fenced the same way**. The fence's node
identity comes from the `bh_local_ident` table, not from the session (`fence_schema` docstring),
so none of the three needs anything extra to be guarded.

**The API loses the refusal's identity.** The raw answer (`png-3`) is
`500 application/problem+json` with
`{"code":"internal","detail":"internal server error",…}`, so the `bh-guard` text is gone. On the
API route bh cannot tell a fence refusal from a service fault. That is acceptable today, because
the work verbs call `guard.guard_capability` / `require_capability` before writing
(`work_lifecycle.py:251,323,348`). It still needs an upstream change (Recommendation, draft A3).

Fenced write cost:

| Write | Fenced p50 (`png-1`, `png-2`) | Unfenced p50 (`http-1`) |
|---|---|---|
| API `update_issue` | 0.114 / 0.108 s | 0.100 s |
| `bd update` | 0.327 / 0.303 s | 0.359 s |

The triggers add about 0.01 s to an API write. That is within run-to-run noise for the subprocess.

### 4. `bd dolt commit` and `bd dolt push` on 1.3.4

**`bd dolt commit`** is 0.245 s p50, which is the `bd` process floor and not about 1 s. It ran no
nested `dolt` process. Over a held connection, `CALL DOLT_COMMIT('-Am', …)` takes 0.012 s.
Whether that matches bd's commit was not shown: bd stamps its own commit identity. So it is a
candidate, not a recommendation.

**`bd dolt push`** is 1.375 s p50 against a `file://` remote. In 22 pushes over `png-1` and
`png-2`, bd's nested `dolt` children were:

| Child | p50 |
|---|---|
| `dolt remote -v` | 0.192 s |
| **`dolt fsck --quiet`** | **0.743 s** |
| `dolt push origin main` | 0.195 s |

`CALL DOLT_PUSH` over a held connection takes 0.012 s, but **it skips bd's pre-push `fsck`**, so it
is not equivalent. The fsck scales with store size: bh already sizes its timeout to the store and
honours an explicit `BEADS_FSCK_TIMEOUT` (`src/beadhive/engine.py`, `FSCK_ENV`). Push stays a bd
call under both strategies.

The lane numbers agree:

| Lane, product calls | Calls | Mean |
|---|---|---|
| `bd dolt commit` from `BdServerEngine` | 30 | 0.309 s |
| `bd dolt push` from `BdServerEngine` | 20 | 1.833 s |
| `bd dolt push`, all product and harness calls | 307 | 1.30 s (jdidwg E2) |

### 5. Strategy map: every bead-data class in the `bh-jdidwg` inventory

The calls and seconds are the integration lane's product calls (jdidwg E2), split further by this
spike's scripts. 186 integration tests made product bead-CRUD calls. (The widened window counted
187: one `test_intake_bead_store_int.py` case's only call ran inside the next test's window.) By
the rule in Method 6, and by each test's fixture in the source:

| Store the test's CRUD ran against | Tests | CRUD calls / s | `api-ready` calls / s | s per call |
|---|---|---|---|---|
| Server mode, the test started its own `dolt sql-server`. This includes the two files that mix store kinds: `test_hive_forward_int.py`'s 4 `tls_hive` / `operator_replica` tests (a TLS `dolt sql-server` primary) and `test_native_backup.py`'s 2 `private_server` tests | 59 | 2,251 / 560.3 | 1,299 / 324.8 | 0.249 |
| Server mode, a module-shared `bd_hive` fixture (`test_runtime_conformance.py` 10, `test_seat_manager_conformance.py` 5) | 15 | 236 / 57.8 | 153 / 39.1 | 0.245 |
| **Server mode, total** | **74** | 2,487 / 618.1 | **1,452 / 363.8** | |
| Embedded: `harness.beads.init_embedded` in the file's own fixture (`test_intake_bead_store_int.py` 44, `test_localloop_int.py` 8, `test_intake_link_int.py` 5, other `intake_*` 14, `backfill_*` 5, `work_readiness` 2, `store_target_scoping` 1) | 79 | 1,174 / 573.5 | 912 / 424.2 | 0.488 |
| Embedded: `harness.hive.make_hive` (`tests/harness/hive.py`; also sets `work.beads.route: api+cli-fallback`, no service): `work_refine` 8, `agf_modalities` 6, `work_container_refresh` 3, `plan_repair` 2 | 19 | 616 / 278.3 | 461 / 216.0 | 0.452 |
| Embedded: `harness.writer_fencing.Cluster` with `BD_EMBEDDED` frames: `open_shared_two_frame` 4, `open_shared_gates` 4, `work_local_lock` 1, `frame_merge` 1 | 10 | 395 / 188.1 | 291 / 142.2 | 0.476 |
| Embedded: the file's own helper. Plain `bd init` with no `--server` and no server start recorded: `test_daemon_live_contract.py` and `test_frame_bridge_live.py` (via `tests/harness/frame_bridge_live.py`), 2 tests, 16 / 5.6 s. An `embedded_env` fixture: `test_native_backup.py`, 2 tests, 4 / 2.0 s | 4 | 20 / 7.6 | 2 / 0.8 | 0.35 and 0.50 |
| **Embedded, total** | **112** | 2,205 / 1,047.5 | **1,666 / 783.2** | |

Rows are rounded to 0.1 s; totals are computed from the raw seconds.

Earlier rounds of this document got this split wrong twice:

- Round 1 counted only the first row as server-mode, so it filed the 15 module-shared tests as
  embedded and attributed all 127 embedded tests to `tests/harness/hive.py`. Most embedded tests
  do not use that harness: they use `init_embedded` or the writer-fencing cluster directly.
- Round 2 still attributed by the widened window (Method 6). It filed 4 embedded tests as
  server-mode, among them `test_intake_milestones_int.py`'s merge test (39 `api-ready` calls /
  19.6 s). It also filed 3 of `test_hive_forward_int.py`'s `tls_hive` tests as embedded.

| Class (jdidwg) | Sub-class | Calls / s (int. lane, product) | Strategy on 1.3.4 | Why |
|---|---|---|---|---|
| **Bead CRUD and lifecycle** | `show` (1,530 / 520.2), `list` (320 / 113.3), `ready` (57 / 20.3), `dep list` (174 / 61.1), comments read (7 / 2.4) | 2,088 / 717.3 | **Beads API** (`issues.get`, `issues.list`, `ready.list`, `dependencies.list`) | 4–9× faster. Keeps bd's projections (default filters, labels, deps, ready logic). A held read is 5–50× faster again, but it re-implements those projections against bd's internal schema, which `fleet.py`'s rule forbids ("derived in bd's own Go code … DRIFTS"). The held alternative saves only 54.1 s more in the whole lane (item 6) |
| | `update` (352 / 125.7), `update --claim` ± `--add-label` (203 / 71.8), `create` + `q` (277 / 125.2), `close` (50 / 31.4), `label` (51 / 25.4), `dep add/remove` (42 / 24.1), comment add (30 / 15.7), `assign` (23 / 9.5), `note` (2 / 1.0) | 1,030 / 429.8 | **Beads API** (`issues.update`, `issues.claim`, `issues.create`, `issues.close`, `dependencies.add/remove`, `issues.addComment`) | Writes keep bd's semantics (ids, events, CAS) and are fenced like `bd` (item 3). A held write would bypass bd. Caveat: the operation matrix records "CLI hooks omitted" for `issues.update`, `issues.create`, `issues.close` / `reopen`, `dependencies.add` / `remove`, `issues.claimNext` and `issues.release`. It has no such note for `issues.claim`, `issues.addComment`, `issues.casMetadata` or `issues.batchApply`. A hive that relies on bd CLI hooks has to check the routes it uses |
| | `gate` list/create/check/resolve | 1,132 / 311.4 | **Keep (gap)** | No gate route in 1.3.4 (item 2). Upstream draft A1 |
| | `set-state` (98 / 77.0), `state` (30 / 14.9) | 128 / 91.9 | **Keep (gap)** | No state-dimension route. Upstream draft A2. `set-state` is the slowest bead verb per call (0.444 s p50; lane mean 0.786 s) |
| | `export` (70 / 32.1), `import` (7 / 4.1), `delete` (1 / 0.5) | 78 / 36.7 | **Keep** | Administrative (export, import), or denied (delete) by the operation matrix |
| | `bd sql` on bd tables, which jdidwg files here: `backup_scratch` 147 / 48.9, `fleet` 59 / 20.3, `fence_data` 24 / 7.5, `native_backup` 6 / 1.9 | 236 / 78.7 | `fence_data`: **held** (it rides the engine). The rest: **keep** | `fence_data.claims` / `config_rows` and the reclaim writes sit inside `BdServerEngine`; these 24 / 7.5 s are the engine's CRUD-class calls in Evidence 6's reconciliation, and are priced there. `fleet` is "Shape A", one cross-database query per fleet by design. `backup_scratch` and `native_backup` read a restored scratch copy that no service serves. Item 9 |
| **Raw SQL outside the fence verbs** (`bd sql` *other* 237 / 77; `dolt sql` 546 / 73) | `fence_data` `dolt_history_bh_writer` / conflict reads (51) | 51 / 15.6 | **Held** | These are `BdServerEngine.query` calls, counted in the engine total of item 6 |
| | `backup_scratch` row counts (152), `fleet` (34); `dolt sql` on scratch copies, `corpus_fingerprint`, `native_backup`, `store_identity` | — | **Keep** | They touch unserved scratch databases or Dolt system tables, or they are Shape A fleet reads. No Beads route will ever own them |
| **Fence triggers and schema** | `BdServerEngine._bd` `bd sql` in jdidwg's fence class: writes/DDL 1,421 / 427.3; reads 307 / 89.8; `CALL DOLT_*` 3 / 1.1 | 1,731 / 518.2 | **Held connection** | bh-owned tables, DDL and triggers on bd's schema: no Beads API will own this. 90× per statement. jdidwg E8 measured −96% engine calls and −49% to −55% test wall. jdidwg's fence class is 1,746 / 523; the other 15 / 4.9 s are `backup_scratch` (14) and `fleet` (1) calls outside the engine, which stay. The engine's calls in other classes sit in this table's CRUD `bd sql`, raw SQL, health and forwarding rows; Evidence 6 reconciles them |
| **HQ SQL store** | — | — | **Retire via hq-service** (pointer only) | Not mapped to the Beads API. Cost and scope: jdidwg E4 and E10. Retirement molecule: `bh-g8n39h` item 2 |
| **Health and diagnostics** | `bd --version` (49), `bd sql` schema version (`dolt_health`, 96), `bd status`, `dolt version` | 257 / 61 | **Keep**, except 13 / 3.8 s of engine `SELECT database()` reads, which ride the held engine | A host-global fact (hoist it, as in `fleet.py`'s Shape H), or one Shape A query for the whole fleet. The per-hive `context.schema_version` exists, but it needs a running service and answers for one hive |
| **Forwarding, sync and reset** (jdidwg: product `bd` 1,485 / 517.2 = the three engine and non-engine rows below) | Engine `bd sql`: `CALL DOLT_FETCH/RESET/PUSH/MERGE/REMOTE` 134 / 50.3; Dolt system-table and forwarder-account reads 359 / 105.6 (`dolt_status`, `dolt_log`, `hashof`, `dolt_remote_branches`, `mysql.user`, grants, processlist, merge status); forwarder-account writes 318 / 95.3 (`GRANT` 306, `CREATE` / `DROP USER` 10, `KILL` 2) | 811 / 251.2 | **Held** | Same engine. Held `DOLT_PUSH` for `push_branch` is fine: it is a branch push the fence already verifies, and `bd dolt push`'s `fsck` is not on that path today either. Held `CALL DOLT_FETCH` / `MERGE` keeps its real-remote I/O (Method 6) |
| | Engine `bd dolt commit` 30 / 9.3; `bd dolt push` 20 / 36.7 | 50 / 46.0 | **Keep** | The push runs bd's `fsck` (item 4). The commit is a held candidate whose equivalence is not shown |
| | Not the engine: `bd dolt push` 60 / 48.3, `dolt remote` 179 / 43.0, `dolt commit` 77 / 23.3, `dolt pull` 41 / 19.6, `backup` 57 / 19.8, `vc` 10 / 3.8, and `bd sql` 200 / 62.3 (`backup_scratch` 124, `native_backup` 24, `onboard` 30, `fleet` 12, other 10), from `work`, `sync_remote`, `onboard`, `native_backup`, `backup_scratch` and the daemon | 624 / 220.0 | **Keep** | `fsck` (push). Pull has no API, sync is `administrative` in the matrix, and the `bd sql` reads scratch copies or are Shape A |
| | `hive_forward.DbapiSql` | 493 statements / 0.5 s | Already DB-API | — |
| **Store setup and config** | `bd init` / `bootstrap` | product 78 / 1,324 | **Keep** | Administrative. The lever is the fixture track (`bh-n3m9n8`) |
| | `bd config get/set` in `onboard` (230 int.; 350 stateful) | — | **Keep** | It runs before any service exists |
| | `bd config list/get` on runtime paths (`routes.config_list` 1.0–1.6 per work verb; `work_pairing_policy`, `github_projection`) | — | **Beads API** (`config.list`, `config.get`) | 45× faster. bh's session must add a settings method. Pin the redaction rule against bh's key names |
| **Other bd verbs** | `merge-slot`, `reclaim`, `heartbeat` | part of 201 / 79 | **Keep (gap)** | No route. Upstream draft A4 |
| | `swarm` | — | **Beads API** | `work.swarm.inspect` is already `api-ready` (`issues.list`) |
| *SQLite host state* (out of scope in jdidwg) | — | — | n/a | Not Dolt |

### 6. Projected saving per lane

The integration lane's **server-mode product total is 4,464 process-seconds** (jdidwg E2). The
projections below apply item 1's p50s to the recorded calls (Method 6):

| Lever | Calls | Measured s | Projected s | Saving | Condition |
|---|---|---|---|---|---|
| **Held connection for `BdServerEngine`** (all `bd sql`; commit and push stay) | 2,680 | 842.2 | 53.7 | **−788.5 s** | None beyond the engine change. Cross-check: jdidwg E8 saved 0.2801 s per removed engine call, and 2,630 × 0.2801 = **736.7 s**. The engine spans several jdidwg classes; see the reconciliation below |
| Batch-only `execute()` (no held connection) | 2,680 | 842.2 | — | −360 to −389 s | Scaled by jdidwg E8's `one`/`off` engine-second ratios (150.8 / 263.1 and 143.7 / 267.3). Reads do not batch |
| **Beads API for `api-ready` CRUD, server-mode tests** (74 tests, Evidence 5) | 1,452 | 363.8 | 86.6 | **−277.3 s** (−241.1 s net of 74 × 0.489 s `bd serve` starts) | Needs a `bd serve` fixture and `route: api`. The 15 module-shared tests could share their module's service, which would pay fewer starts |
| Beads API for `api-ready` CRUD, embedded tests (112 tests) | 1,666 | 783.2 | 79.4 | −703.8 s (−649.0 s net of 112 serve starts) | **Only after those stores become server-mode.** Of the 703.8 s, 362.3 s is embedded→server (783.2 → 421.0 s at server-mode subprocess p50) and 341.5 s is the API. A server-mode store per test costs about 8 s with `bd init` (jdidwg E2), so this needs a server-mode store template first (`bh-n3m9n8`'s fixture track) |
| Held reads on top of the API (`show`, `list`, `dep list`, comments) | 3,118 | 166.0 (API) | 111.9 | −54.1 s | Not recommended (item 5) |
| Keep: gates, state, export/import, `bd sql` | 1,574 | 518.6 | 518.6 | 0 | Upstream drafts A1–A2. Its `bd sql` includes the engine's 24 / 7.5 s CRUD-class calls, which the engine row prices; they are not counted twice in any saving |

The two API rows add up to jdidwg E7's 3,118 `api-ready` calls / 1,147 s. jdidwg E7 priced them at
its six `http-1` medians (about 176 s, saving about 970 s). This spike prices each sub-operation at
its own probe (claim, close, dep, label and comments from `png-1+2`): 166.0 s, saving 981.0 s
gross (277.3 + 703.8, summed from the raw seconds).

**Reconciliation: the engine lever against jdidwg's classes.** The 2,680 `BdServerEngine._bd`
calls are not one jdidwg class. jdidwg's "up to about 520 s in the fence class" is the fence row
alone. This spike's engine lever is larger because the same seam also carries forwarding SQL and a
few CRUD, *other* and health reads:

| jdidwg class (engine calls only) | Calls | Measured s | Held s | Saving (probe p50s) | Saving (E8, 0.2801 s per `bd sql`) |
|---|---|---|---|---|---|
| Fence triggers and schema (`bd sql`) | 1,731 | 518.2 | 4.2 | 513.9 | 484.9 |
| Forwarding (`bd sql`: `CALL` 134, reads 359, writes 318) | 811 | 251.2 | 3.3 | 247.9 | 227.2 |
| Forwarding (`bd dolt commit` 30, `bd dolt push` 20: stay) | 50 | 46.0 | 46.0 | 0 | 0 |
| Raw SQL *other* (`fence_data` history and conflict reads) | 51 | 15.6 | 0.1 | 15.4 | 14.3 |
| Bead CRUD (`fence_data` claims, config rows, reclaim writes) | 24 | 7.5 | 0.1 | 7.4 | 6.7 |
| Health (`SELECT database()`) | 13 | 3.8 | 0.0 | 3.8 | 3.6 |
| **Engine total** | **2,680** | **842.2** | **53.7** | **788.5** | **736.7** |

Rows are rounded to 0.1 s; totals are computed from the raw seconds. The forwarding rows'
held figure is a floor for `CALL DOLT_FETCH` / `PUSH` / `MERGE` against a real remote (Method 6).

**Integration lane.**

| Lever | Process-seconds saved | Share of 4,464 |
|---|---|---|
| Held engine | 736.7–788.5 | 17–18% |
| API on server-mode tests | 241.1 | 5% |
| **Total that needs no store conversion** | **about 978–1,030** | 22–23% |

With converted, templated server-mode stores for the 112 embedded tests, the API could save up to
649.0 s more. These are process-seconds summed over a lane that runs at `-n 4`, so wall time falls
by less.

**Stateful lane.**

| Calls | Process-seconds | Projected saving |
|---|---|---|
| 110 product bead CRUD calls, almost all in one `runtime.conformance` test (`api-ready` 69 / 17.6 s; gates 37 / 9.1 s). jdidwg E3's 111 also counts one `bd show` issued by test code, not by bh (issuer `T`: `test_bd_json_seam.py`'s `bd_json` seam test) | 27.1 | 11.9 (API) |
| 3 `BdServerEngine` calls | 0.4 | 0.4 |

About 12 s of 4,622 s summed test time, or 0.3%. **The stateful lane is not a lever for this
work** (jdidwg E3).

### 7. Projected saving per runtime hot path

These are seconds per invocation, from the mean operation mix (Method 6). The baseline prices
every operation as a server-mode subprocess at its probe p50. Each later column adds one lever:

- **API:** API-ready bead operations;
- **+held:** fence reads and the engine's own SQL over the held connection;
- **+config:** `bd config list` through `config.list`. `bd config list` was not timed as a
  subprocess, so the baseline prices every `bd config` call at `bd config get`'s 0.234 s p50.

*Net* adds the fixed cost per process: 0.31 s for a service resolve and session open, and
0.005 s for a held connect. The last column is not seconds: it is the mean number of `bd` calls
per invocation that no lever moves.

| Hot path | Invocations | Ops per invocation | Subprocess | API | +held | +config | **Net (saving)** | What still costs (`bd` calls per invocation) |
|---|---|---|---|---|---|---|---|---|
| `bh work claim` | 30 | 12.7 | 3.14 | 1.86 | 1.29 | 1.07 | **1.38 (−1.76, −56%)** | gate 1.07, `dolt pull` 1.0, `--version` 0.43, state 0.17 |
| `bh work submit` | 23 | 17.8 | 5.87 | 4.87 | 3.70 | 3.33 | **3.65 (−2.22, −38%)** | gate 2.7, `dolt commit` 1.26, set-state 1.0, `dolt push` 1.0, fence push 0.26 |
| `bh work merge` | 4 | 20.8 | 5.90 | 3.99 | 3.10 | 2.81 | **3.13 (−2.77, −47%)** | merge-slot 2.25, gate 2.0, state 1.0, `dolt commit` 0.25, fence push 0.25 |
| `bh work approve` | 3 | 19.0 | 4.45 | 3.20 | 0.97 | 0.97 | **1.29 (−3.17, −71%)** | gate 3.0 |
| `bh work bounce` | 2 | 21.0 | 5.03 | 3.67 | 1.00 | 1.00 | **1.31 (−3.71, −74%)** | gate 3.0 |
| `bh work assign` | 10 | 19.9 | 7.12 | 5.35 | 4.29 | 4.29 | **4.60 (−2.52, −35%)** | **`dolt push` 2.1** (2.9 s at 1.375 s each), `dolt commit` 2.1, gate 2.1 |
| `bh work resume` | 2 | 13.0 | 3.44 | 2.52 | 1.41 | 1.18 | **1.49 (−1.95, −57%)** | `dolt pull` 1.0, state 1.0, gate 1.0 |
| `bh work start` | 3 | 5.0 | 1.28 | 0.65 | 0.42 | 0.42 | **0.74 (−0.54, −42%)** | state 1.0 |
| `localloop.run_pass` | 11 | 13.1 | 3.02 | 1.29 | 1.17 | 1.17 | **1.48 (−1.54, −51%)** | gate 1.36, reclaim 1.27, heartbeat 0.27, set-state 0.18 |
| `frame_merge.merge_hive` | 3 | 34.3 | 7.88 | 7.88 | 0.10 | 0.10 | **0.11 (−7.77, −99%)** | none: fence SQL only |
| Host daemon `hive.sync` tick, when ahead (static, `hive_sync_loop.py:445`) | per hive per tick | 3 | 1.845 | — | 1.623 | — | **1.623 (−0.222, −12%)**; 0.003 (−0.222 of 0.225 s) when nothing is ahead. The daemon holds the connection across ticks, so no fixed cost per tick | `bd dolt commit` 1, `bd dolt push` 1 |

Notes on this table:

- **The held connection matters most where SQL is dense.** Approve and bounce do 10–12 fence reads
  per invocation, and `merge_hive` does 30. Long-lived processes such as the daemon and the local
  loop pay the connect once.
- **The API pays off on hot paths that show many beads.** One `bh` process pays 0.31 s to resolve
  the service and open a session, about 1.5 `bd show` calls. So a verb that reads one bead
  (`bh work issue`, 1 show) gains nothing. Claim (5.5 shows) gains 1.0 s gross from shows alone,
  0.7 s net of the session.
- **These measured mixes ran on the CLI route.** In production on the default `route: api`, the
  cutover cohort's `api-ready` operations already go over HTTP once the hive's service is running
  (`docs/BEADS-SERVICE.md`). What does *not* move today is the shell's own read helpers, above all
  `beadhive.bd.show`. It always shells out (`bd.py:163-168`) and is called from 45 sites in
  `src/beadhive` (`work_merge` 6, `work_group` 5, `work_submission` 4, `work_show` 4, `worktree`
  3, `work_logic` 3, …). Inside the work verbs that is 511 of the hot-path `bd show` calls
  (`beadhive_bd_cli.reads:show`).

### 8. What blocks each strategy

| Blocker | Held connection (fence engine) | Beads 1.3 API (bead CRUD) |
|---|---|---|
| **Triggers** | None. Fenced identically (item 3). Must stay `autocommit` with one statement per execute: Dolt 2.3.5 drops procedure DML inside an explicit transaction (`fence_schema` docstring), and the triggers are committed data that a 2.3.5 replica also runs | None for guarding. **A refusal surfaces as `500 internal` with no text** (item 3), so it must be pre-checked (today's `guard_capability`) and ideally typed upstream (A3) |
| **Sessions and transactions** | An advantage. `execute_session` gets a real single connection, and a per-statement execute keeps today's stop-at-first-failure semantics. Batching does not: in a `;` batch bd runs past a failure (jdidwg E9 item 2) | One transaction per request. `issues.batchApply` is the only atomic multi-operation route (`api-ready`, used by `bh plan file`). Compare-and-set comes from `expected_version`. There is no cross-request transaction, so gate+state compositions stay bd |
| **Commit and push** | `bd dolt commit` (0.245 s) and `bd dolt push` (1.375 s, of which `fsck` 0.743 s) stay bd. Held `DOLT_PUSH` skips the `fsck` (item 4) | Not exposed (`admin.sync` is administrative). Unchanged |
| **Import cycle** (`BdServerEngine._bd`'s note: the fence adapter sits below `guard` / `host_adopt`, and `beadhive.bd` imports `guard`) | Shapes the design. The held session must be built in the fence layer from modules below the guard (`store_locator`, `run`, PyMySQL). It must not use `beadhive.bd`, `host_beads` or `hq_sql_transport`, which is on the retirement list (jdidwg E9 item 5, E10) | The API cannot serve the fence layer anyway (no routes for bh tables). Moving `fence_data.claims()` to `issues.list` (item 9) therefore has to happen in `failover_reclaim` above the guard, not in the engine. A session-aware `bd.show` has to be injected through a port, because `bd.py` must not import `beads_routing` |
| **Service lifecycle** (`bh host beads start`) | None. It uses bd's own server. Endpoint resolver: the owned `.beads/dolt-server.port`, or the shared server's port under `store_locator.shared_server_dir()`, plus `BEADS_DOLT_SERVER_HOST` / `BEADS_DOLT_SERVER_PORT` / `BEADS_DOLT_SERVER_USER` and bd's login (`BdServerEngine.login()`). Adds one connection per process | **Needed.** One supervised `bd serve` per hive. Commands never start it. Route `api` fails closed without it, and the fleet default is `api+cli-fallback` (`docs/BEADS-SERVICE.md`). Each service may open up to 20 connections to the shared server. Lanes: no test runs a service except the real-service tests, and 112 of the 186 CRUD-using integration tests use embedded stores the API cannot serve: `harness.beads.init_embedded` (79), `harness.hive.make_hive` (19), `harness.writer_fencing.Cluster` with `BD_EMBEDDED` frames (10) and three files' own helpers (4). The other 74, including 15 on module-shared `bd_hive` fixtures, are server-mode (Evidence 5) |
| **Semantics** | Typed values must be converted back to `bd sql --json` strings and ints (jdidwg E9 item 5; the prototype passed) | "CLI hooks omitted" on most `api-ready` write rows of the operation matrix (update, create, close / reopen, dependency add / remove, claim-next, release), not on `issues.claim`, `addComment`, `casMetadata` or `batchApply` (Evidence 5). Settings redaction: credential-looking keys are withheld (item 2) |

### 9. bh-issued SQL against bd's schema: what can go on 1.3.4

| SQL (module) | Touches | On 1.3.4 | Replacement |
|---|---|---|---|
| `fence_data.claims()`: `issues ⋈ labels WHERE status = 'in_progress'` | `issues`, `labels` | **Removable, no API addition needed** | `GET /v0/beads/issues?status=in_progress` returns `id`, `assignee`, `labels` (item 2; 0.028 s against 0.181 s). It must be called from `failover_reclaim`, above the guard (item 8). Until then it rides the held engine |
| `fence_data.config_rows()`: `config WHERE key LIKE 'bh.%'` | `config` | **Removable, no API addition needed** | `GET /v0/beads/config` (`config.list`, 0.0045 s). Pin with a test that bh's `bh.reclaim.*` keys are not redacted (the redaction rule is by key name, item 2). Needs a bh session settings method |
| `store_identity`: `config.issue_prefix` ∪ `metadata._project_id` | `config`, `metadata` | **Removable where a service runs** | `GET /v0/beads/context` (`project_id`, `database`) + `GET /v0/beads/config/issue_prefix`. Keep the SQL on paths with no service: clone, backup, doctor |
| `onboard._bypass_gh2455_dirty_config`: `SELECT * FROM dolt_status`, then `CALL DOLT_ADD/COMMIT` | `dolt_status`, `config` | **Removable once the floor is 1.3.4** | `png-4`: `dolt_status` was `[]` after a fresh `bd init --server` and after a create. One fresh owned-store run; shared-server init not probed. 12 lane calls / 3.8 s |
| `dolt_health` `MAX(version) FROM schema_migrations`, doctor's cross-hive union, `fleet.sql` | `schema_migrations`, `config` | **Keep** | Shape A: one query for the fleet. The API is per hive and needs a service per hive |
| `hub_bulk` cross-database `INSERT … SELECT` and the ancestor-violation CTE | every bd table, `dependencies` | **Keep** | There is no cross-database API, and the docstring records a ~398× win over per-hive copies |
| `corpus_fingerprint`, `backup_scratch`, `native_backup` | Dolt system tables; restored scratch databases | **Keep** | Unserved or system data |
| Fence DDL, the 44 triggers on 14 bd tables, `bh_*` rows | bh-owned, attached to bd tables | **Keep as SQL, move to the held connection** | No API will own bh's schema |

### 10. HQ classes

**HQ SQL store: retire via hq-service.** It is not mapped to the Beads API. Its cost, hot paths
and dependency list are jdidwg E4 and E10, and the retirement is `bh-g8n39h` item 2. The
per-process HQ config load runs on `hq.route: api` too, and its lever is `bh-2l3b03`.

## Verdict — **PARTIAL-GO**

**GO, held connection for the fence engine (`BdServerEngine`).** It is the largest single lever:
−736.7 to −788.5 of the integration lane's 4,464 server-mode product process-seconds, and up to
−99% on `frame_merge.merge_hive`. That is more than jdidwg's "about 520 s in the fence class"
because the engine also carries the forwarding SQL (Evidence 6 reconciliation). It needs no
service and no bd change, and triggers do not block it.

**GO, Beads 1.3 API for every `api-ready` bead CRUD call site.** Per operation it is 2–9 times
faster, it keeps bd's semantics and fencing, and the service lifecycle already exists.
Combined with the held fence reads and the settings API, the work-verb hot paths fall by 35–74%
net, after paying 0.31 s per process for the session.

**NO-GO, held connection for bead data.** It saves only 54.1 s more in the whole lane, and it ties
bh to bd's internal schema.

**NO-GO, held `DOLT_PUSH` in place of `bd dolt push`.** It skips bd's `fsck`.

**Gap (keep `bd`).** Gates, state dimensions, merge slot and leases: 1,372 lane calls / 436.2 s
(gates 1,132 / 311.4 s, `set-state` + `state` 128 / 91.9 s, `reclaim` 63 / 17.1 s, `heartbeat`
40 / 11.2 s, `merge-slot` 9 / 4.6 s), plus 22 calls / 17.3 s misfiled as "other" (footnote). These
wait for upstream routes; the drafts are below.

The overall verdict is **partial** because:

- the remaining gaps are 1–3 gate calls in most hot verbs;
- the lane-side API saving needs a `bd serve` fixture (−241.1 s net on the 74 server-mode
  tests), and on the 112 embedded tests it needs server-mode store templates first.

## Recommendation

**Sequence for the bd 1.3.4 work.** This refines `bh-jdidwg`'s Recommendation 1. It does not
make the `bh-g8n39h` decision.

1. **Batch `BdServerEngine.execute()`** into one `bd sql` per batch, drop the stale `;` refusal,
   and add the fence-canary case (jdidwg Recommendation 1.1).
   - It is the default-path win while step 2's flag is off: −360 to −389 lane process-seconds.
   - Keep the guard-report and postflight verification, because a batch runs past a failure.
2. **Held DB-API session in `BdServerEngine`**, behind a default-off flag.
   - Build it inside the fence layer (item 8: import cycle), on `store_locator` and PyMySQL, with
     `autocommit` and one execute per statement.
   - Route every `query` / `execute` / `execute_session` / `fetch` / `reset_hard` / `push_branch`
     through it. `bd dolt commit` and `bd dolt push` stay.
   - Saves −736.7 to −788.5 lane process-seconds (about 485–514 of them in the fence class and
     227–248 in forwarding SQL on the same seam; Evidence 6 reconciliation), about 0.22 s per
     fence read on every guarded verb, and 7.8 s per `merge_hive`.
   - The host daemon's `hive.sync` read should reuse the same session (−0.22 s per hive per tick).
3. **Make the shell's bead reads route-aware.** Back `beadhive.bd.show` / `child_rows` / `children`
   (45 `bd.show` call sites alone, item 7) with the hive's Beads session when
   `work.beads.route` selects the API and a session is already open in the process. Inject it
   through a port, not by an import from `bd.py`.
   - Only switch a command whose bead reads outnumber the 0.31 s session cost (two or more shows).
   - Add `config.list` / `config.get` to `BeadsSession`, and move `routes.config_list` /
     `config_get` reads on runtime paths. This includes `fence_data.config_rows`, called from
     `failover_reclaim`.
4. **Move the remaining `api-ready` writes of non-cutover verbs to the session:**
   - `work merge`: close, label, update;
   - `git_linkage.record_commits`: update;
   - `localloop._dispatch_ready`: update / claim.

   Keep `guard_capability` before each write until upstream draft A3 lands.
5. **Lanes: a `bd serve` fixture for the server-mode test stores,** so the 1,452 / 363.8 s of
   server-mode `api-ready` CRUD takes the API route (−241.1 s net). That includes the
   module-shared `bd_hive` fixtures of `test_runtime_conformance.py` and
   `test_seat_manager_conformance.py`, which can share one service per module.
   - Converting the 112 embedded tests (−649.0 s more) belongs to `bh-n3m9n8`'s server-mode
     store-template work, and only after that lands. Do not convert them with `bd init` per test
     (about 8 s each).
   - The conversion scope is three fixture families, not one: `harness.beads.init_embedded` and
     the per-file fixtures built on it (79 tests, mostly `test_intake_*_int.py` and
     `test_localloop_int.py`), `harness.hive.make_hive` (19) and
     `harness.writer_fencing.Cluster` with `BD_EMBEDDED` frames (10). Three files build their own
     embedded store (`test_daemon_live_contract.py`, `test_frame_bridge_live.py`,
     `test_native_backup.py`'s `embedded_env`; 4 tests).
6. **Drop the GH#2455 bypass in `onboard`** when the bd floor reaches 1.3.4. First rerun `png-4`'s
   check on a shared-server init.
7. **Keep as `bd` (gap):** gates, `set-state` / `state`, merge slot, `reclaim`, `heartbeat`,
   `bd dolt push` and `bd dolt pull`. Revisit gates and state when the upstream routes exist,
   because they are the largest residual on every work verb.

Do not move bead CRUD to a held connection, and do not replace `bd dolt push` with a held
`DOLT_PUSH`.

**Upstream asks: drafts only, not filed.** These are against Beads' HTTP API (A1–A4) and CLI (A5).

- **A1, gate routes.** Look gates up by the issue they block, create a gate with `await_type`
  and `--blocks` in one atomic step, and resolve a gate with a reason. This would move 1,132 lane
  calls (311.4 s), plus 1–3 calls per work verb. bh's matrix rows that would flip:
  `work.gate.*`, `plan.gate.*`, `work.review.approve/bounce`.
- **A2, state-dimension routes.** Get and set a dimension, with the transition event `bd
  set-state` writes. `set-state` is the slowest bead verb per call (0.444 s p50, 0.786 s lane
  mean).
- **A3, typed refusal for trigger signals.** Map `SQLSTATE 45000` / MySQL error 1644 raised by a
  trigger to a typed problem, for example `409` with code `write_refused`, carrying the signal's
  `MESSAGE_TEXT`, instead of `500 internal`. Today a bh fence refusal over the API cannot be told
  apart from a server fault (item 3).
- **A4, merge-slot and lease routes.** Acquire, check and release the merge slot with holder
  fencing; lease heartbeat and expired-lease reclaim.
- **A5 (CLI), `bd sql` scripts and multi-result reads.** Accept a statement script on stdin or
  `--file`, and return every result set. This only matters if the held engine is not adopted:
  jdidwg E9 items 3–4 record that neither works on 1.3.4.

**HQ:** see Evidence 10. That is a retirement through hq-service, not a Beads API mapping.

## Footnote: actor names with a space in the jdidwg lane records

The shim logs argv unquoted. A call made with `--actor "Human Dev"` therefore parses as the verb
`Dev`, and `bh-jdidwg`'s classifier files it under "Other `bd` verbs". In the integration lane
that is 70 product calls / 37.3 s:

| Real verb | Calls / s |
|---|---|
| `set-state` | 16 / 12.9 |
| `label` | 15 / 7.3 |
| `update` | 10 / 3.7 |
| `dolt commit` / `push` | 20 / 6.7 |
| `gate create` / `resolve` | 6 / 4.4 |
| `swarm` | 3 / 2.3 |

The lane tables in this document keep jdidwg's classification, so they match its totals. The
hot-path mixes in Evidence 7 resolve the real verb. In `bh work submit`, the calls behind `Dev`
are `bd dolt commit`, `bd dolt push` and `bd set-state` (20 calls each across `hot-1` and
`lane-int-8`), and Evidence 7 prices them as such.
