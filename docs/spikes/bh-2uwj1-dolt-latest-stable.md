# Spike `bh-2uwj1` — Dolt 2.7.7 against bh: supported 2.3.5, recommended what?

**Bead:** `bh-2uwj1` · **Seat:** `dev/dolt277` · **Type:** research-only (no product code)
**Feeds decision on:** the Dolt support statement, the Dolt pin in `flake.nix`, the fence canary
range (`BH_FENCE_CANARY_DOLT_RANGE`), and the bd 1.4 move (`bh-7xae3`, which needs Dolt 2.6.0+)

Run on 2026-11-27 on the x86_64 Linux factory, branch based on main `0b25ff6c`. No pin, range,
support statement or product file changed.

## Question

Can bh truthfully publish "supported: Dolt 2.3.5; recommended: Dolt >= 2.4.x"? Concretely: with
the latest stable Dolt (2.7.7) as both `sql-server` and CLI, under bd 1.3.4 and the 1.3.0 floor,
which deployment shapes work, which refuse, and which were never exercised? Where a test stops at
an exact-version check, what is behind it? Not asked: moving the pin, widening a range, or
changing any product code.

## Method

### Versions and digests

| Binary | Version | Archive SHA-256 (matches the GitHub asset digest) | Binary SHA-256 |
|---|---|---|---|
| Dolt (host, nix) | 2.3.5 | (nix store `3gsing0y…-dolt-2.3.5`) | `e80cfb6e5952d67751c70bb15f1f0bf4d028767326aca9fce2fc15a1501b3e53` |
| Dolt, latest stable | **2.7.7** (2026-11-25) | `087d3bca4f8cde61281bee451f6018bf52f567454f578a149339ef91f466bd92` | `1a2860c712b6f82ec631a3fa3a6d4f50d630e99ee4399b5862d8ba466acb2a36` |
| Dolt, intermediate | 2.6.2 (2026-10-31, newest 2.6) | `e27a7957b8626946a5022fe0ad6ce4bfb3c8f51544c7f1372b0e6db14c1549cf` | `3432987c3f5f213dd19d5fb1f475d896fb787eba108ccadeff9e5d5db70d5fd2` |
| Dolt, intermediate | 2.4.2 (2026-10-06, newest 2.4) | `5d95a271149dc6ea97f47157af7ba9a0df5e8d4e9bbac4d79c169f2faa3cfb9e` | `59d0ba205afe711e99fa6fe802820205216de218f4b71838d3f9e7772680396e` |
| bd (host, nix) | 1.3.0 | — | `fb387d28410390eb9f0ef81f242a0c789c632f0024f58fe6a8b02d3f06ea20ef` |
| bd | 1.3.4 | verified in `bh-tc117` | `9185e9798ba044b288e781f7d57f28a48f558654e94572473e49991826e69930` |

2.7.7 was still the newest release on the run date (`gh release list -R dolthub/dolt`).
Each archive went into its own new empty folder under `~/scratch/dolt-latest/`, was checked with
`sha256sum -c` against the digest GitHub publishes for the asset, and only then extracted (into a
second new folder) and copied read-only to `/var/tmp/bh-2uwj1-tools/dolt-<v>/`. Dolt publishes
no build attestation (`gh attestation verify`: HTTP 404), so the digest is the only check. The
Dolt binaries are static ELF executables. 2.5.x was not downloaded.

### How the chosen Dolt reached every caller

On this host `dolt` resolves as `~/.local/bin/dolt` -> `~/.nix-profile/bin/dolt` ->
`/nix/store/3gsing0y…-dolt-2.3.5/bin/dolt`. Two older store paths also exist (`dolt-2.2.3`,
`dolt-2.3.1`). A `PATH` override would miss callers that use an absolute path, and bd starts its
own `sql-server` from whatever `dolt` it resolves, so no lane selected Dolt by `PATH`.

Each lane ran as: scrubbed environment (`env -i`, no credentials) -> the repo's own
`scripts/hermetic.sh` (read-only host, empty `HOME`, private network with loopback only, own
PID namespace) -> a nested `bwrap` mount namespace that:

- binds the chosen Dolt over **every** `/nix/store/*-dolt-*/bin/dolt` (all three paths), so `PATH`,
  the profile symlinks and any absolute store path all execute the chosen binary;
- binds the chosen bd over the host bd's store path (`bh-tc117`'s method);
- puts a tmpfs over `/data` (where the live shared server's and the hives' stores live) and
  re-exposes only the checkout and its git common dir (read-only), and covers the checkout's
  `.beads` with a tmpfs (only the tracked `.gitignore` re-exposed).

Unedited `just` recipes or plain `pytest` ran inside. The live shared server and every real store
were unreachable: different network namespace, no unix socket, and `/data` was empty.

Three kinds of proof, per lane:

1. **Shell preflight** prints, for `dolt` and `bd`, `command -v`, the real path, the SHA-256 of
   what that path now holds, the hash of each of the three Dolt store paths, `dolt version`,
   `bd version`, the network interfaces (`lo` only) and the contents of `/data`, and refuses to
   start unless both hashes and versions are the wanted ones.
2. **Process sampler**: a background poller in the fence's PID namespace hashes
   `/proc/<pid>/exe` (the image really executing) of every live `dolt` and `bd` process and
   records its subcommand. This is what proves which **`sql-server`** ran, including servers bd
   starts for itself and the `sql-server`s tests start by absolute path. Short-lived processes can
   be missed, so counts are samples.
3. **pytest plugin** (every pytest lane): records `which`, hash and version of `dolt` and `bd` in
   each pytest process, and an audit hook hashes every `dolt`/`bd` the test process spawns.

Across the 42 fenced runs the sampler recorded 37,597 `dolt`/`bd` processes. In every run each
one carried that run's wanted hash (both wanted hashes in the two downgrade runs), except four,
each a process caught while exiting (three with an empty command line) whose exe path was still
the wanted store path; that is the sampler's read racing the exit, not another binary. Per-lane
`sql-server` counts are in the tables. Gas City has its own sandbox and sampler (section 6). The
harness, run logs and evidence stay outside the repo in `/var/tmp/bh-2uwj1-tools/` and
`~/scratch/dolt-latest/` (non-durable).

xdist was capped at 2, `BH_DOLT_SLOTS=4`, and every heavy lane ran under the shared validation
lock. The lock was released after about six minutes of use, except that the two writer-fence
batches each held it for 8 to 11.5 minutes.

### The throwaway relaxed copy

`git archive HEAD` into `/var/tmp/bh-2uwj1-tools/relaxed` (its own throwaway git repo, never
pushed or merged), with only these edits:

- the 16 `version != "2.3.5"` checks in `hq_sql_runtime.py` (10), `hq_sql_receiver.py` (4),
  `hq_sql_config.py` (1) and `hq_sql_operator.py` (1) accept 2.3.5, 2.4.2, 2.6.2 or 2.7.7;
- the same for the three `== "2.3.5"` assertions in `test_hq_sql_config_int.py` (2) and
  `test_dolt_semantics_int.py` (fixture pin and one assert);
- the canary's `expect()` (`tests/harness/trigger_canary.py`) records a broken assumption to a
  file and **continues** instead of raising, so one run lists every broken assumption rather than
  the first per test;
- the canary range set through its own environment variable, `BH_FENCE_CANARY_DOLT_RANGE=>=2.3.5,<2.8`.

## Evidence

### 1. Required lanes, unmodified tree

bd 1.3.0 unless stated. "sql-servers" is the sampler's count of `dolt sql-server` processes,
every one with the wanted hash.

| Check | Dolt 2.3.5 | Dolt 2.7.7 | sql-servers (2.3.5 / 2.7.7) |
|---|---|---|---|
| `just fence-canary` | PASS, 24 passed | **FAIL**, 8 failed, 16 passed (bd 1.3.4); 7 failed with the range widened (bd 1.3.0) | 3 / 3 |
| `just attest-bd-cli` | PASS, 82 passed | PASS, 82 passed (bd 1.3.0 and 1.3.4) | 11 / 11 |
| `just attest-hq-storage` | PASS, 268 passed, 5 skipped | **FAIL**, 9 failed, 259 passed, 5 skipped (both bd) | 11 / 11 |
| HQ SQL integration (8 files, 73 tests) | PASS, 73 passed | **FAIL**, 14 failed, 59 passed | 78 / 75 |
| Writer-fence integration A (3 files, 43 tests) | PASS, 43 passed | PASS, 43 passed | 64 / 62 |
| Writer-fence integration B (7 files, 41 tests) | PASS, 41 passed | **FAIL**, 1 failed, 40 passed | 23 / 23 |
| Runtime conformance kit, static | GO 6/6, `BdHive` | GO 6/6, `BdHive` (bd 1.3.0 and 1.3.4) | 1 / 1 |
| Runtime conformance kit, `--loop` | GO 7/7, `BdHive` | GO 7/7, `BdHive` (bd 1.3.0 and 1.3.4) | 1 / 1 |
| Gas City 1.5.1 split storage | PASS | PASS (bd 1.3.0 and 1.3.4) | 1-2 per step / 1-2 per step |

- HQ SQL files: `test_hq_sql_{config,liveness_floor,placement,privileges,provision_history,runtime,session}_int.py`
  and `test_dolt_globals_watchdog_int.py`.
- Writer-fence A: `test_epoch_fencing_int.py`, `test_writer_fencing_fixture_int.py`,
  `test_cluster_rewind_int.py`. B: `test_fence_composed_int.py`, `test_fence_orphan_int.py`,
  `test_fence_data_int.py`, `test_fence_cutover_int.py`, `test_writer_adopt_int.py`,
  `test_guard_writer_gate_int.py`, `test_host_fence_int.py`. The canary also covers
  `test_fence_trigger_canary_int.py`.
- bd-cli at 2.4.2 and 2.6.2 (bd 1.3.4): 82 passed each.
- The conformance kit drove the shipped `LocalRuntime` against a real `BdHive` (the factory
  printed the hive class), whose bd-managed `sql-server` was the chosen Dolt.

### 2. What the unmodified tree does against the newer server

**HQ over SQL refuses.** All 14 HQ SQL failures stop at the identity check:
`SqlConfigError: HQ SQL principal, schema, branch or version mismatch` (6),
`SqlRuntimeError: HQ runtime principal, database, branch or version mismatch`, a heartbeat
refused as `transport`, and assertions downstream of those refusals. This is fail-closed: nothing
is written to HQ. `hq-service` refuses the same way by reading: `store/dolt.go` pins
`const doltVersion = "2.3.5"` and `Head()` returns `observer_mismatch` for any other version. That
repository is read-only here and its tests were not run.

**A hive's own bd server works.** bd-cli, writer-fence A, the conformance kit and Gas City (bd
manages its own `sql-server`, which was 2.7.7) pass, with one exception: the write-guard
mark-count assertion below (writer-fence B, canary).

**Test-only pins fail.** `hq-storage`'s 9 failures are all `spike evidence is pinned to Dolt
2.3.5` (the `test_dolt_semantics_int.py` fixture) or one `== "2.3.5"` assert. The canary's range
test fails as designed (`dolt '2.7.7' is outside '<2.4,>=2.3.5'`).

### 3. Behind the version checks (relaxed copy)

| Lane, relaxed | Dolt 2.7.7 | Dolt 2.6.2 |
|---|---|---|
| HQ SQL integration | **PASS, 73 passed** | **PASS, 73 passed** |
| `attest-hq-storage` | 2 failed, 266 passed, 5 skipped | the same 2 failed, 266 passed, 5 skipped |
| Writer-fence A | PASS, 43 passed | not run |
| `fence-canary`, every broken assumption | listed below | listed below |

With the 16 literals relaxed, **every HQ SQL integration test passes on 2.7.7**. The version
literal is the only HQ-over-SQL blocker these tests find.

The remaining failures, sorted:

| Finding | 2.3.5 | 2.4.2 | 2.6.2 | 2.7.7 | Kind |
|---|---|---|---|---|---|
| Any login can `SET GLOBAL` / `SET PERSIST` (bh-wtsrc E4) | yes | yes | **no** (needs `SUPER`) | **no** (needs `SUPER`) | real, security, better |
| R5.2 statements after a `CALL` in a trigger are skipped | yes | yes | yes | **no** | real |
| R5.3 procedure DML dropped inside an explicit transaction | yes | yes | yes | **no** | real |
| R5.4 only the first row's trigger body runs after a `CALL` | yes | yes | yes | **no** | real |
| Guard leaves one mark per statement (multi-row) | yes | yes | yes | **no**: one per row | real, follows R5.4 |
| R5.7 `dolt_commit_ancestors` `WHERE` on a merge head fails `max1Row` | yes | yes | **no** | **no** | real, bug fixed |
| `DATETIME(6) - INTERVAL` drops the fraction | yes | yes | yes | **no** | real, bug fixed |
| `active_branch() IS NULL` on a detached revision | yes | yes | yes | yes | unchanged; only the CSV rendering changed (`true` -> `1`), so the canary's string compare breaks |
| R5.1 `@`-variable `IF` fails open in a trigger | yes | yes | yes | yes | unchanged |
| R5.5, R5.6, R5.8 (`information_schema` in a procedure, multi-table `DELETE`, scalar subquery in `VALUES`) | yes | yes | yes | yes | unchanged |
| `ALTER USER … REQUIRE SSL`, `SHOW CREATE USER` | syntax error | syntax error | syntax error | syntax error | unchanged |
| A db-wide `ALL` login's own `SHOW GRANTS` | denied | denied | denied | denied | unchanged |

The two hq-storage failures on 2.7.7 are the first row:
`test_any_frame_principal_can_set_server_globals_and_persist_config` asserts the old weakness,
and `test_operator_trigger_stamps_server_utc_over_frame_literals_and_time_zone` uses a frame's
`SET GLOBAL time_zone` as its setup. Both get `1227 … you need … SUPER`. The UTC stamping itself
was therefore **not** re-measured on 2.7.7.

**The write guard on 2.7.7.** The product guard (`fence_data`) and the canary's guard still
refuse a non-writer's write with the guard's `SIGNAL`, the product guard rolls the refused
statement's marks back, `labels`/`config`/`provenance_events` stay guarded, and
`child_counters`/`metadata` stay unguarded. What changed: every row of a multi-row write now runs
the whole trigger body, so a two-row `INSERT` leaves two marks, and DML in a `CALL`ed procedure is
kept inside an explicit transaction. Marks are UUID rows at the live epoch, and `fence_audit`
counts only marks at a stale epoch, so extra marks do not change its verdict; the cost is more
mark rows per write. The guard's design text (`fence_schema.py`, `write_guard.py`, the bh-sieai
spike) describes 2.3.5 behaviour that 2.7.7 no longer has and needs re-evaluating before a move,
as the canary says. 2.6.2 and 2.4.2 match 2.3.5 here.

On 2.6.2 and 2.4.2 the canary's `test_a_flipped_guard_fails_the_canary_naming_condition_9` also
"fails"; that test asserts that the canary raises, which the soft mode turns off. It is a harness
artefact and appears for 2.7.7 too.

### 4. Security-relevant behaviours measured on 2.3.5

Re-measured on 2.7.7 (relaxed `hq-storage`, the probes, the canary and the HQ SQL lanes):

- **`SET GLOBAL` / `SET PERSIST` by any login:** refused on 2.7.7 and 2.6.2 for a `SELECT`-only
  login and for a login with `ALL` on the database (`1227`, `SUPER` required); allowed on 2.3.5
  and 2.4.2. A session-level `SET dolt_force_transaction_commit = 1` is still allowed on every
  version. `docs/DOLT-SERVER-HARDENING.md` is still accurate for 2.3.5 and 2.4.x but not for
  2.6.2 or later. The watchdog integration tests (which use root) pass on 2.7.7.
- **Still true on 2.7.7, as on 2.3.5:** trigger bodies run with the invoking frame's privileges;
  a host-pinned principal refuses a leaked password from another address; a frame grant confines
  writes to its own session and evidence; session rows leave no history; forced globals do not
  let a commit land an FK-violating merge; a database-wide `ALL` grant can restamp and commit a
  stale write; merge, cherry-pick and revert do not fire the guard (the documented bypass). These
  are the `test_dolt_semantics_int.py` tests that pass once the version pin is relaxed.
- **Write guard:** refusal and refusal rollback hold; marks per row (section 3).
- **HQ privilege floor:** `test_hq_sql_privileges_int.py` (the documented grants verify the floor
  across provisioning) passes relaxed on 2.7.7, and a login with `ALL` on the database is still
  denied its own `SHOW GRANTS` (probe, all four versions).

**Not re-measured:** the operator trigger's server-UTC stamping against a frame-set global time
zone (its setup is now refused); `SET PERSIST` against a read-only `DOLT_ROOT_PATH` was run only
by root in the watchdog tests; anything in `hq-service`; TLS (`REQUIRE SSL` placement) over a real
TLS listener; S3/`aws://` remotes (`dolt_remote.py`, `TWO-STORES.md`); bd's linked engine
(embedded mode does not use the `dolt` binary at all); `bh-cg0h0` (2.3.5 caching a failed
`SET PERSIST`).

### 5. Downgrade: can 2.3.5 open what 2.7.7 wrote?

On disposable stores made during the run, both binaries called by absolute path in one fence
(sampler: 2.7.7 and 2.3.5 hashes only):

| Scenario | 2.3.5 result |
|---|---|
| Plain Dolt store created and written by 2.7.7 (tables, JSON, FK, trigger, branch, merge, staged and working changes), copy opened by 2.3.5 | `status`, `log`, `select`, `branch`, a new commit, `fsck` and a `sql-server` query all succeed; staged and working changes preserved |
| Store created by 2.3.5, a copy written by 2.7.7 (CLI and `sql-server`), then `dolt gc` by 2.7.7, then a copy of that opened by 2.3.5 | same, all succeed |
| 2.7.7-created store after 2.7.7 `dolt gc`, opened by 2.3.5 | same, all succeed |
| bd 1.3.4 server-mode store on an external 2.7.7 `sql-server` (create, dependency, label, comment, close, history), then a copy served by 2.3.5 to the same bd | `list`, `show`, `ready`, `create`, `reopen`, `history` succeed; `fsck` clean (85 commits) |
| Gas City split city built from empty on 2.7.7 (bd 1.3.0), then the same city reopened in place on 2.3.5 | every store-report step returns 0, 0 beads stranded, the 2.7.7-era bead is listed and a new one is created |

The manifest stayed at storage version `5:__DOLT__`; 2.7.7's `gc` adds the generational fields,
which 2.3.5 reads. Not covered: archive (`dolt archive`) chunk files, a journal 2.7.7 left
mid-write after a crash, remotes and backups pushed by 2.7.7, and stores older than this run.

### 6. Gas City 1.5.1 split storage

A copy of `bh-tc117`'s sandbox in this spike's own folder (`~/scratch/dolt-latest/gc/`; the
shared `~/scratch/gc-sandbox` was only read): `bwrap` with no host home, no `/data`, a private
loopback-only network and a cleared environment, now also mounting the chosen Dolt over every
`/nix/store` Dolt path. Each run rebuilt the city from empty: `init.sh`, `split-setup.sh`
(add `[storage]` classes, `gc storage migrate --from-work --fleet-stopped`, restart), then
`store-report.sh` (create, list, ready, `bd_version` and `dolt_version()` markers,
`recompute-blocked`, storage status). A sampler hashed every live `bd` and `dolt` process.

| | bd 1.3.0 + Dolt 2.3.5 | bd 1.3.0 + Dolt 2.7.7 | bd 1.3.4 + Dolt 2.7.7 |
|---|---|---|---|
| Steps with non-zero rc | 0 | 0 | 0 |
| Migration | 11 beads copied, converged, 0 stranded | 9 copied, converged, 0 stranded | 9 copied, converged, 0 stranded |
| `select dolt_version()` through bd | 2.3.5 | 2.7.7 | 2.7.7 |
| Sampled `dolt sql-server` (init, split, report) | 1, 2, 1, all `e80cfb6e…` | 1, 2, 1, all `1a2860c7…` | 1, 2, 1, all `1a2860c7…` |
| Sampled `bd` processes | 224, 462, 126, all `fb387d28…` | 200, 421, 120, all `fb387d28…` | 198, 420, 120, all `9185e979…` |

The 11-versus-9 difference is timing, not Dolt: the two extra beads are order runs
(`beads-health`, `cross-rig-deps`) that the city's own event log shows firing about a minute
after the migration on 2.7.7, while on 2.3.5 the first start was slower (a "dolt version probe
slow, retrying" line) and they fired before it. A third 2.7.7 build (bd 1.3.0) matched the
other two. No agent ran in the sandbox.

### 7. dolthub/dolt#12093 and the query shapes bh runs

The issue (closed 2026-10-15): an ungrouped `MAX`/`MIN` over a primary-key column returns **no row**
instead of one `NULL` row when nothing matches, which since 2.4.0 includes a filter fixing the key
prefix (bd's next-sequence read). The issue's timeline links the fix to the 2.5.0 release; 2.5.x
itself was not measured.
A related analyzer bug, go-mysql-server #4037, panics on an ungrouped `MIN`/`MAX` of a non-key
column when `WHERE` pins the whole key. Measured on fresh servers:

| Query | 2.3.5 | 2.4.2 | 2.6.2 | 2.7.7 |
|---|---|---|---|---|
| `MAX(ordinal) … WHERE a='none' AND b='key'` (PK prefix, no match) | 1 row `NULL` | **no row** | 1 row | 1 row |
| same wrapped in `COALESCE(…, 0)` | 1 row `0` | **no row** | 1 row | 1 row |
| `MAX(id)` over an empty table | **no row** | **no row** | 1 row | 1 row |
| `MAX(v) FROM t WHERE id = 1` (#4037) | 1 row | **connection dropped** (server panic) | 1 row | 1 row |

So 2.7.7 is fixed, 2.4.x is broken, and 2.3.5 has the empty-table half of the bug. `COALESCE`
does not protect against a missing row.

The `MAX`/`MIN` queries bh itself runs:

- `SELECT COALESCE(MAX(epoch), 0) FROM dolt_history_bh_writer WHERE id = 1`
  (`beadhive_hq_storage_dolt/_fence.py:254`, `_capabilities.py:626`): one row on all four
  versions, matching or not (a system table, not the PK-prefix plan).
- `SELECT MAX(version) AS max_version FROM schema_migrations` (`dolt_health.py:232`,
  `backup_scratch.py:545`) and the per-database variant (`dolt_health.py:1194`): ungrouped over
  the key with no filter, so only an empty table is affected (no row on 2.3.5 and 2.4.2, a `NULL`
  row on 2.6.2 and 2.7.7). `_parse_max_version` and `_first` already treat both as "no version".
- `SELECT MIN(date) FROM dolt_log` (`beadlog_sources/bd_timeline.py:84`): one row everywhere.

bh runs no query of the broken PK-prefix shape that I found (a text search of `src`, `packages`
and `scripts`); bd does, which is why bd's changelog warns against 2.4.0 to 2.4.2.

## Verdict — **NO-GO** for the operator's wording as written

"Supported: 2.3.5" is true. "Recommend >= 2.4.x" is not: 2.4.x has #12093 (bd's next-sequence
read) and the #4037 panic, and bh's HQ SQL code and `hq-service` refuse every Dolt other than
2.3.5. The latest stable, 2.7.7, works for **a hive's own bd server** (bd-cli, writer fencing,
conformance kit, Gas City) apart from the write guard's per-row marks, and HQ over SQL works on
2.7.7 once the version literal is relaxed; but nothing ships that accepts it.

Per deployment shape, for 2.7.7 as shipped today:

| Shape | 2.7.7 | Notes |
|---|---|---|
| A hive's own bd-managed `sql-server` | **works, not supported** | all tests pass except the guard's one-mark-per-statement invariant; the canary refuses it by range and by that invariant |
| The shared server (`dolt.shared-server`) | **untested** as such | bd starts it from the same `dolt`; the bd-cli and integration lanes use the same bd server code path, but no lane ran a shared server serving several hives |
| HQ over SQL (`hq_sql_*`) | **refused** (fail-closed `version mismatch`) | passes all 73 HQ SQL tests with the literal relaxed |
| `hq-service` | **refused** by reading (`doltVersion = "2.3.5"`) | not run |
| bd embedded mode | not applicable | uses bd's linked engine, not the `dolt` binary |

2.6.2, measured only where it could change a conclusion: same `SET GLOBAL` fix and #12093 fix as
2.7.7, same write-guard behaviour as 2.3.5 (one mark per statement), R5.7 fixed, bd-cli passes;
HQ SQL relaxed: 73 passed. 2.4.2: bd-cli passes, but #12093 and #4037 reproduce.

## Recommendation

**What bh can publish today:** "bh supports Dolt 2.3.5, the version its toolchain pins. Other
Dolt versions are not supported: HQ over SQL and `hq-service` refuse any other server version, and
the fence canary is only qualified on 2.3.5. Do not use Dolt 2.4.0 to 2.4.2 (dolthub/dolt#12093)."
If a forward-looking line is wanted, this much is also true: "Dolt 2.7.7 has been tested for a
hive's own bd server and passes bh's tests apart from one write-guard invariant; it is not yet
supported."

**Recommendation target: X = 2.6.x or later, not 2.4.x.** 2.6.0 is also bd 1.4's floor
(`bh-7xae3`). Whether X should be 2.6 or 2.7 depends on the guard: 2.6.2 keeps 2.3.5's trigger
behaviour (the guard unchanged), 2.7.7 changes it (per-row marks). Before "recommend >= X" is true:

1. `bh-bwo53`: replace the 16 `version != "2.3.5"` checks with one named, tested supported-range
   check, and the same in `hq-service` `store/dolt.go` (separate repository). Keep refusing
   outside the range.
2. `bh-rvznw`: re-evaluate the write guard against Dolt >= 2.7 (R5.2 to R5.4 fixed, per-row marks, procedure
   DML kept in transactions), then re-pin the canary assertions, which today encode 2.3.5 bugs as
   assumptions (R5.7, the `DATETIME(6)` rounding, and the CSV rendering of booleans).
3. `bh-9adc1`: make the Dolt-semantics tests version-aware rather than pinned to 2.3.5, and update
   `docs/DOLT-SERVER-HARDENING.md` and `test_any_frame_principal_can_set_server_globals_and_persist_config`:
   on >= 2.6.2 the `SET GLOBAL` exposure is closed for non-`SUPER` logins (the session-level
   exposure is not). Re-measure the operator trigger's UTC stamping with a root-set time zone.
4. Run the shared-server shape, `hq-service`'s tests, TLS and S3 remotes on the candidate, and the
   full integration lane, none of which this spike ran.
5. Then: move the pin in `flake.nix` (and `docker/toolchain-metadata.json`, `nix/dolt-*-probe.nix`,
   `tests/test_flake_toolchain.py`), widen `BH_FENCE_CANARY_DOLT_RANGE`'s default, and run
   `just fence-canary` on the installed binary. Downgrade to 2.3.5 was clean for everything
   measured here, which lowers the risk of trying a candidate on one host first.

**Not verified:** 2.5.x; the shared-server shape; `hq-service`; the full integration lane and any
test file not listed above; non-x86_64 platforms; building a Dolt flake package; stores older than
this run.
