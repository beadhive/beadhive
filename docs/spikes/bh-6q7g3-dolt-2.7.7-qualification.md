# `bh-6q7g3`: Dolt 2.7.7 on the setups `bh-2uwj1` did not run

**Bead:** `bh-6q7g3` · **Seat:** `dev/doltqual` · **Type:** qualification, plus one committed
test (`tests/test_dolt_tls_placement_int.py`)
**Follows:** [`bh-2uwj1`](bh-2uwj1-dolt-latest-stable.md), [`bh-rvznw`](bh-rvznw-write-guard-dolt-2.7.md)
(and its `bh-i9pfdm` addendum) · **Feeds:** `bh-e11pm` (the pin move)

Run on 2026-11-29 on the x86_64 Linux factory, branch based on main `ba1a6894`. The operator's
2026-11-28 decision applies: move to the latest stable Dolt 2.7.x, and keep 2.3.5 as best effort.
No pin, accepted-version list, canary range or published support wording was changed on this
branch.

## Candidate and binaries

The candidate is **Dolt 2.7.7**. The dispatcher checked the public GitHub release list on
2026-11-29 and found v2.7.7 to be the newest release, marked Latest. I did not check it again:
the runs here had no network access.

| Binary | Version string | SHA-256 | How it was proven |
|---|---|---|---|
| Dolt candidate (`/data/bees/beadhive/scratch/dolt277-eval/bin/dolt`) | `dolt version 2.7.7` | `1a2860c712b6f82ec631a3fa3a6d4f50d630e99ee4399b5862d8ba466acb2a36` | same hash as the binary `bh-2uwj1` extracted from the archive it checked against GitHub's asset digest |
| Dolt pin (nix `3gsing0y…-dolt-2.3.5`) | `dolt version 2.3.5` | `e80cfb6e5952d67751c70bb15f1f0bf4d028767326aca9fce2fc15a1501b3e53` | nix store path, hashed in every run |
| Dolt, older (nix `bpldh49d…-dolt-2.3.1`) | `dolt version 2.3.1` | `c0a1fac98c6316f3e6ced89ace7cde0342e18f32510bbdf26bd2444ce47b5ecf` | only used to make old stores |
| Dolt, older (nix `bk091l5y…-dolt-2.2.3`) | `dolt version 2.2.3` | `7eb8a16790ab8cc18b004510aa6288ccd103a34d5ee356d90ada5304ac3630b4` | only used to make old stores |
| bd (nix `ks17wgh7…-beads-1.3.4`) | `bd version 1.3.4 (7ef2fd05e: HEAD@7ef2fd05eb0c)` | `23ffd26ec89991408337e15501073a525778412fd39b0a8f27904309d9a65c75` | hashed in every run |

**bd:** every result here used **bd 1.3.4**. That is the repo's pinned bd: `flake.nix`
`beadsReleaseCommit = 7ef2fd05e…`, the same commit as the version string. The 1.3.0 floor was not
run against 2.7.7 here; `bh-2uwj1` covered it for several lanes. The `bh-2uwj1` table gives a
different hash for bd 1.3.4 (`9185e979…`). That was another build of the same release: the flake
relocates the ELF interpreter, so the binary bytes differ.

**Dolt:** the repo pins 2.3.5. Every 2.7.7 result therefore comes from a fence that puts the
candidate in place of the pinned binary, as described next.

## Fences and proof

Two fences, both built on the repo's `scripts/hermetic.sh` (read-only host, private empty `HOME`,
loopback-only network, own PID namespace) and entered from a scrubbed environment (`env -i`):

- **2.7.7 only:** the dispatcher's
  `/data/bees/beadhive/scratch/dolt277-eval/harness/fenced277.sh`, unchanged. It hides `/data` except
  the checkout and its git data, mounts 2.7.7 over every nix-store `dolt` (`PATH`, profile links
  and absolute store paths all run 2.7.7), refuses to start if any reachable `dolt` has another
  hash, if `127.0.0.1:3308` answers or if the live bead store is visible, and samples every live
  `dolt` process by hashing `/proc/<pid>/exe`.
- **Several binaries in one run:** my own
  `/data/bees/beadhive/scratch/doltqual-6q7g3/harness/fencedmulti.sh` → `inner.sh` → `prove.sh`.
  It applies the same protections (tmpfs over `/data`, `/run`, `/var/tmp`, `/etc/beadhive` and
  the nix daemon sockets; only my scratch directory is re-exposed) and stages 2.7.7 at
  `/tmp/bins/277/dolt` next to the untouched nix 2.3.5, 2.3.1 and 2.2.3. Before running anything,
  `prove.sh` checks the hash of all five binaries and refuses to start unless the network has
  interfaces `lo` only, `:3308` is unreachable, and `/data/bees/beadhive/repos`, the dispatcher's
  scratch and `/data/bees/beads` are invisible. Every run printed a line like the one below
  (wrapped here):

  ```text
  proof: interfaces: lo ; /data shows only: ./bees ./bees/beadhive ./bees/beadhive/scratch
         ./bees/beadhive/scratch/doltqual-6q7g3 ; :3308 unreachable
  ```

  Its sampler hashes every live `dolt` and `bd` process and labels it by hash. A hash it does
  not know would show up as `OTHER:` and would mean an unexpected binary ran; none did.

Each scenario created its stores from empty, inside the fence. No real store was copied, and no
real hive, shared server, HQ or installed binary was touched.

| Run | Fence | Sampled processes (pids) | Unexpected binaries |
|---|---|---|---|
| Full integration lane | fenced277 | 6,970 `dolt`, all 2.7.7 | 0 |
| hq-storage packages (extra) | fenced277 | 37, all 2.7.7 | 0 |
| `fence_canary` scope (extra) | fenced277 | 766, all 2.7.7 | 0 |
| Shared server, 2.7.7 | fenced277 | 6, all 2.7.7; the server's own `/proc/<pid>/exe` hash `1a2860c712b6f82e` | 0 |
| Shared server, 2.3.5 baseline | fencedmulti | 9 `dolt` (2 `sql-server`) 2.3.5; 80 `bd` 1.3.4 | 0 |
| Shared server, 2.7.7 then 2.3.5 | fencedmulti | 9 `dolt` 2.7.7 (2 `sql-server`), 8 `dolt` 2.3.5 (1 `sql-server`), 114 `bd` 1.3.4 | 0 |
| TLS placement probe | fencedmulti | 2 / 1 (2.3.5 / 2.7.7); each server also answered its own `dolt_version()` | 0 |
| Downgrade: archives | fencedmulti | 67 2.7.7, 22 2.3.5 (2 `sql-server`) | 0 |
| Downgrade: journal (`dg-journal-5`) | fencedmulti | 18 2.7.7 (1 `sql-server`), 31 2.3.5 (3 `sql-server`) | 0 |
| Downgrade: remotes and backups | fencedmulti | 56 2.7.7, 38 2.3.5 (1 `sql-server`) | 0 |
| Downgrade: older stores | fencedmulti | 20 2.2.3, 20 2.3.1, 34 2.7.7 (2 `sql-server`), 16 2.3.5 (2 `sql-server`) | 0 |

The sampler polls, so it misses short-lived processes; the counts are samples, not totals. Logs,
results and harness are under `/data/bees/beadhive/scratch/doltqual-6q7g3/` and are not kept
long term.

## Results per item

| # | Item | Result | Dolt / bd | Notes |
|---|---|---|---|---|
| 1 | One shared server serving several hives (real bd `--shared-server` mode) | **passed** | 2.7.7, 2.3.5 baseline / bd 1.3.4 | four hives on one bd-started server, concurrent writes, isolation, restart |
| 2 | hq-service's own tests | **not run** | — | another repository, read-only from this hive; its owner runs its tests. What must change is below |
| 3 | TLS connections, including where `REQUIRE SSL` is accepted | **passed** | 2.7.7 vs 2.3.5 / bd 1.3.4 | 11 statement and listener cases behave the same on both versions; bh's TLS integration tests pass on 2.7.7 |
| 4a | S3 remotes (`s3://` against the moto server-mode stand-in) | **passed** | 2.7.7, 2.3.5 / bd 1.3.4 | **local stand-in, not a real object store** |
| 4b | `aws://` remotes (DynamoDB manifest + S3, local moto stand-in) | **passed** for push, clone and backup sync | 2.7.7, 2.3.5 / — | local stand-in reached through `AWS_ENDPOINT_URL`; dummy credentials only |
| 4c | S3 / `aws://` against real AWS | **not run** | — | not allowed: no real AWS, no real credentials |
| 5 | Full integration lane (`tests -m integration`, `-n 16`), one run with 2.7.7 accepted | **passed**: 586 passed, 5 skipped, 0 failed | 2.7.7 / bd 1.3.4 | the 5 skips do not involve Dolt (Herdr, observaloop, XTDB) |
| 6a | Downgrade to 2.3.5: archive chunk files | **passed** | 2.7.7 → 2.3.5 | archives proven present and written by 2.7.7 |
| 6b | Downgrade to 2.3.5: a journal left mid-write | **passed** | 2.7.7 → 2.3.5 | the SIGKILL during writes left a clean record boundary followed by zeros; a cut-short record and a partial record were made by hand. Each was shown by a full CRC32C walk before any Dolt binary opened the file, and no acknowledged write was lost (asserted) |
| 6c | Downgrade to 2.3.5: remotes and backups pushed by 2.7.7 | **passed**: `file://` for real; `s3://` and `aws://` only against the moto stand-in | 2.7.7 → 2.3.5 | not run: 2.3.5 restoring an `aws://` backup |
| 6d | Downgrade to 2.3.5: stores older than the `bh-2uwj1` run | **passed** | 2.2.3 / 2.3.1 → 2.7.7 → 2.3.5 | stores made by Dolt older than 2.2.3 were not available |

Extra lanes on 2.7.7 with 2.7.7 accepted (not asked for, run because they bear on the pin move):
hq-storage packages (`-m "not dolt_machine_full"`), **268 passed, 5 skipped** (store-clock and
atomic-record contract skips that do not depend on the Dolt version). The `just fence-canary`
scope (`tests` + `packages/beadhive-hq-storage-dolt/tests`, `-m fence_canary`, range
`>=2.7.7,<2.8`): **37 passed**.

### 1. One shared server, several hives

`harness/shared.py`. bd 1.3.4 in real shared-server mode (`bd init --shared-server`, bd's default
`~/.beads/shared-server` and port 3308). Inside the fence `HOME` is a private tmpfs and the network
namespace is private, so that server belonged to this run alone. Four git repositories
(`alpha`, `bravo`, `charlie`, `delta`), each `bd init --shared-server`:

- bd started **one** `dolt sql-server` (hash `1a2860c712b6f82e`, cwd
  `~/.beads/shared-server/dolt`), and it hosted all four databases plus `beads_global`.
  `dolt_version()` returned 2.7.7, and every hive's `metadata.json` has `dolt_mode: server` with
  its own database;
- per hive: 5 creates, a dependency, a label, a comment and a close; then **32 concurrent
  creates** across the four hives (8 per hive) with no error;
- isolation: each hive listed exactly its own 13 issues (1 closed) and only its own prefix;
  `bd ready` worked; bh's `dolt_health.probe_shared_server()` reported the server reachable;
- after a SIGTERM to the server and `bd dolt start`, nothing was lost and the server was 2.7.7
  again.

The same script on 2.3.5 (baseline) passed all 14 checks. **Observation, the same on both
versions (a bd behaviour):** bd 1.3.4 does not restart a stopped shared server by itself. The next
command fails with `Dolt server unreachable … connection refused`, and `bd dolt start` is needed.

Downgrade of the shared server (`--downgrade`): phase A on 2.7.7 as above. Then the server was
stopped and `bd dolt start` run with 2.3.5 on `PATH`. The server came up as 2.3.5 (hash
`e80cfb6e5952d677`) on the data 2.7.7 had written. All four hives' issues were intact, each hive
wrote two more issues, and `dolt fsck` by 2.3.5 found no problems in any of the four databases
(20/20 checks).

Full-lane tests that also use bd's shared server passed on 2.7.7: `test_hub_bulk_int` (several hive
databases on one isolated server), `test_onboard_server_mode_int` (8), `test_storage_migrate_int`
(7), `test_host_fence_int[shared-server]`, `test_dolt_health_real_server_int`,
`test_two_store_e2e_int` (6) and `test_onboard_tracked_store_int`.

### 2. hq-service (not run; what its owner must change)

`/data/bees/beadhive/repos/github/beadhive/hq-service` at `0b95216` was only read. Nothing was
changed or run there. Before a Dolt server that hq-service uses can move to 2.7.7:

1. **`store/dolt.go:69`** `const doltVersion = "2.3.5" // the version beadhive's receiver pins`,
   and **`store/dolt.go:138`**: `Head()` returns `observer_mismatch` for any other
   `DOLT_VERSION()`. If the server moves first, every request is refused with `observer_mismatch`
   (409, `api/errors_test.go:53`). That fails closed, but it is an HQ outage. This check must
   accept the new version as an exact string, the same way bh's
   `SUPPORTED_DOLT_SERVER_VERSIONS` does, and keep refusing everything else. bh's set and this
   constant must change together.
2. **`.github/workflows/ci.yml:15`** `DOLT_VERSION: 2.3.5`: CI runs the store tests on 2.3.5 only.
   **`e2e/compose.yaml:24`** `image: dolthub/dolt:2.3.5` (also `e2e/README.md:17`) and
   **`e2e/systemd/run.sh:15`** `dolt=$(docker create dolthub/dolt:2.3.5)` (the binary the systemd
   e2e copies out). All of them need the new version, and while 2.3.5 stays best effort, both
   versions.
3. **`internal/dolttest/server.go:33`** starts `dolt sql-server` from `PATH`. On a host whose `dolt`
   is 2.7.7 the store tests run against 2.7.7, and every test that reaches `Head()` gets
   `observer_mismatch` until item 1 is done.
4. **Re-verify** what `docs/DESIGN.md` states for 2.3.5 only: `:136` (the observer check names Dolt
   2.3.5) and `:318` (`store/store_test.go`: racing distinct writes fail at COMMIT with 1213, and
   identical racing writes commit silently). `Decide` depends on that concurrency behaviour.
5. **Check on 2.7.7:** `cutover/cutover_test.go:426` runs `SET GLOBAL time_zone`. On 2.6.2 and
   later that needs `SUPER` (`bh-9adc1`). Root has it, so the test should still pass, but a
   non-root test login would get error 1227. The `BEFORE UPDATE … FOR EACH ROW SET NEW.… =
   UTC_TIMESTAMP(6)` stamp triggers (`store/incarnation_ddl.go:35`,
   `internal/dolttest/admission.go:194,199`) contain no `CALL`, so 2.7.7's per-row trigger fix
   (R5.2–R5.4) should not change them. The owner's tests are what confirm that.

### 3. TLS and where `REQUIRE SSL` is accepted

`harness/tls.py` ran the same cases on 2.3.5 and on 2.7.7. Each version had its own
openssl-made CA and localhost certificate, plus two servers: one that offers TLS
(`require_secure_transport: false`) and one that requires it (`true`). **0 differences between
the versions.** On both:

| Case | Statement result | `mysql.user.ssl_type` | Login: plaintext / TLS |
|---|---|---|---|
| `CREATE USER … IDENTIFIED BY … REQUIRE SSL` | ok | `ANY` | refused (1045) / accepted |
| `CREATE USER … IDENTIFIED WITH mysql_native_password AS <hash> REQUIRE SSL` (bh `_capabilities`) | ok | `ANY` | refused / accepted |
| `CREATE USER … REQUIRE SSL IDENTIFIED BY …` (clauses swapped) | syntax error | no row | — |
| `CREATE USER … REQUIRE SSL` (no password) | ok | `ANY` | — |
| `ALTER USER … REQUIRE SSL` (adding it in place) | syntax error | `''` | accepted / accepted |
| `GRANT … TO … REQUIRE SSL` (MySQL 5.7 form) | syntax error | `''` | accepted / accepted |
| `CREATE USER … REQUIRE X509` | ok | `X509` | refused / refused |
| `CREATE USER … REQUIRE NONE` | ok | `''` | accepted / accepted |
| drop, then create with `REQUIRE SSL`, one batch (bh `replace=True`) | ok | `ANY` | refused / accepted |
| `ALTER USER … IDENTIFIED WITH mysql_native_password AS <hash>` on a `REQUIRE SSL` account (bh `set_password`) | ok | `ANY` (kept) | refused / accepted |
| `SHOW CREATE USER` | error 1105 | — | — |
| Listener with `require_secure_transport: true` | — | — | root and an account without `REQUIRE SSL`: plaintext refused, TLS accepted; a client verifying against an unrelated CA is refused |
| `@@require_secure_transport` on that listener | reads `0` | — | — |
| `SHOW STATUS LIKE 'Ssl_cipher'` over TLS | empty | — | — |

So bh's placement choices still hold on 2.7.7: create with `REQUIRE SSL` after `IDENTIFIED`, and
since nothing can add it in place, recreate the account instead. One fact matters for bh's checks:
`@@require_secure_transport` reads `0` even on a listener that refuses plaintext (both versions).
`hq_sql_session_provision.check_provisioning` (`src/beadhive/hq_sql_session_provision.py:381`)
therefore always demands `REQUIRE SSL` on each account. That is stricter, so it fails closed, and
it is the same on both versions.

The committed `tests/test_dolt_tls_placement_int.py` (`integration`, `dolt_server`) keeps part
of this table as a deterministic test, checking every listed case and listing every mismatch.
**It covers:**

- 7 statement cases with their outcome and `mysql.user.ssl_type`: create with password +
  `REQUIRE SSL`, create with native hash + `REQUIRE SSL`, clauses swapped, `ALTER USER … REQUIRE
  SSL`, `GRANT … REQUIRE SSL`, drop and recreate in one batch, and a password change by native hash;
- logins in plaintext and over TLS for five of those accounts. A refusal must carry the measured
  code (1045 for a `REQUIRE SSL` account in plaintext), and a TCP control checks that the endpoint
  is reachable;
- on the TLS-only listener: root and an account without `REQUIRE SSL` refused in plaintext with
  the measured code 1105, both accepted over TLS, the endpoint control, and
  `@@require_secure_transport` reading 0.

**It does not cover:** the no-password create, `REQUIRE X509`, `REQUIRE NONE`, `SHOW CREATE USER`,
`Ssl_cipher`, and the refusal of a client verifying against an unrelated CA. Those are in the probe
(`harness/tls.py`) only.

Only the version check never skips: a Dolt not in `MEASURED_TLS_PLACEMENT = {"2.3.5", "2.7.7"}`
fails the test. A host without `dolt` or `openssl` **does** skip it, like the other real-server
tests. The refusal codes (1045 and 1105) were checked on both versions: the test passed on 2.3.5
(`scripts/hermetic.sh`) and on 2.7.7 (fenced277) after the change. In a scratch copy only, these
mutations were run against both versions:

| Mutation | 2.3.5 | 2.7.7 |
|---|---|---|
| `MEASURED_TLS_PLACEMENT` = `{"2.3.5"}` | passes | both tests red |
| `MEASURED_TLS_PLACEMENT` = `{"2.7.7"}` | both tests red | passes |
| `REQUIRE SSL` account expected to accept plaintext | red | red |
| `ALTER USER … REQUIRE SSL` expected to succeed | red | red |
| plaintext logins sent to a dead port (the reviewer's case, which the first version of the test passed) | both tests red (code 2003 instead of 1045 / 1105) | both tests red |

So the test discriminates, a refusal for the wrong reason no longer counts, and the hermetic run
really was on 2.3.5. The first four mutations ran against the first version of the test; the
dead-port mutation ran against the current one, and its unmutated twin passed in the same runs.

bh's own TLS paths passed in the full lane on 2.7.7: `test_hive_forward_int`
(`test_tls_forwarders_*`, a `require_secure_transport` hive server and the "cannot add in place"
refusal), `test_hq_sql_session_int` (8, including the provisioning check's refusal of plaintext
accounts), `test_hq_sql_config_int` (7) and `test_hq_sql_runtime_int`.

### 4. S3 and `aws://` remotes

**These are local stand-ins, not real object stores.** Everything below used moto in server mode
on loopback (`tests/harness/s3.py`, `start_moto_s3`) with moto's dummy `testing` credentials.
Real AWS was neither reachable nor used.

- **`s3://` (S3-compatible URL, `?endpoint=…&path-style=true`):** 2.7.7 pushed `main`. The bucket
  then held `db277/manifest`, a table file and a `.darc` archive. 2.3.5 cloned it and `main` was
  identical to the writer's. 2.7.7 `backup sync-url` to S3 (4 objects), then 2.3.5 `backup
  restore`: every branch, the tag, the staged and working changes and `dolt_status` matched, and
  fsck and a new commit by 2.3.5 succeeded.
- **`aws://[table:bucket]/db` (DynamoDB manifest + S3 chunks):** both Dolt versions use the AWS
  SDK v2, which reads `AWS_ENDPOINT_URL`. With that set to the moto endpoint and a moto DynamoDB
  table (`db` hash key), both 2.7.7 and 2.3.5 could push to an `aws://` remote. 2.7.7 pushed `main`,
  and the DynamoDB table and bucket held the database's records. 2.3.5 cloned it and `main` was
  identical. 2.7.7 `backup sync-url` to an `aws://` URL succeeded. **Not run:** 2.3.5 restoring
  that `aws://` backup.
- The full lane ran bh's S3 proofs on 2.7.7: `test_hq_dolt_remotes_e2e::test_s3_leg_round_trip`,
  `test_s3_round_trip_with_credentials_only_from_fnox`,
  `test_epoch_fencing_int::test_s3_partitioned_writer_is_fenced_and_its_unpublished_work_survives_on_an_orphan`,
  and the S3 legs of `test_two_store_e2e_int`. All passed.
- **Not run:** a real S3 bucket, real DynamoDB, IAM role or profile credentials, `gs://`, and
  latency or eventual-consistency behaviour that moto does not model.

### 5. Full integration lane, one run with 2.7.7 accepted

`just test-integration-land`'s selection, run directly as one command: `pytest_with_report.py -n 16
tests --dist worksteal -m integration` with `BH_TEST_WORKSTEAL_PACK=1 BH_TEST_PREFILTER=1
BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400`, under the shared validation lock, in fenced277.
Lock acquired 11:25:02 UTC, wall 909 s. **586 passed, 5 skipped, 0 failed (591)**, with 6,970
sampled `dolt` processes, all 2.7.7.

The throwaway clone was `/data/bees/beadhive/scratch/doltqual-6q7g3/tree`: `git clone` of the
local main at `ba1a6894` with its remote removed, plus one local commit `a49c0b9d`. It was never
pushed. **Every change made there, all of them version acceptance:**

1. `src/beadhive/dolt_server_version.py`: `SUPPORTED_DOLT_SERVER_VERSIONS = frozenset({"2.3.5",
   "2.7.7"})`.
2. `tests/test_hq_sql_config_int.py:195`: `assert version == "2.7.7"` (was `"2.3.5"`).
3. `tests/test_hq_sql_config_int.py:821`: `("beadhive_hq_config", "2.7.7")` (was `"2.3.5"`).
4. The canary range, through its environment variable rather than a file edit:
   `BH_FENCE_CANARY_DOLT_RANGE='>=2.7.7,<2.8'`.

No measured-version entries were needed. Main already lists 2.7.7 in
`tests/harness/trigger_canary.py` (`measured=("2.7.7",)`) and in `MEASURED_DOLT_SEMANTICS`
(`packages/beadhive-hq-storage-dolt/tests/test_dolt_semantics_int.py:79`). With those edits nothing
in the lane failed, so there was no other finding to report. Compared with the dispatcher's earlier
evaluation of 0.42.0 (31 failures unmodified, a combination of reruns once widened), this is one
complete run on current main. The `bh-9adc1` and `bh-i9pfdm` changes are why no failure was left.

The lane printed a `SyntaxWarning: invalid escape sequence '\ '` from
`src/beadhive/hq_sql_session.py:35`. It does not depend on the Dolt version (main's code); see the
follow-ups.

### 6. Downgrade to 2.3.5

`harness/downgrade.py` in fencedmulti. Each store starts empty and is populated by the writer
binary, using its own CLI:

- tables with a foreign key, JSON, `DATETIME(6)` and an `AFTER INSERT` trigger;
- 20,000 rows, a `feature` branch, a merge and a tag;
- for most scenarios, a staged change and a working-set-only change left uncommitted.

A digest compares the writer's view with 2.3.5's view: row count and `BIT_XOR(CRC32(row))` per
branch and tag, the working set, `dolt_status`, and the branch heads. "2.3.5 opens" means:
`status`, the digest, `fsck`, a new write and commit, and a query through a 2.3.5 `sql-server`.
After that, 2.7.7 reads the result again (fsck plus 2.3.5's row).

**6a. Archive chunk files: passed (16/16; one probe-setup error, below).**

- *Proof the condition existed:* after `dolt gc` (the default archive level 1) and `dolt gc
  --full` by 2.7.7, the only chunk storage left in `.dolt/noms` was `.darc` files: 2 per store,
  for example `oldgen/0rp1nhv1….darc` (1,881,151 B). There was no journal and no other table file.
  `dolt admin archive-inspect` showed format version 3 and the archive metadata
  `{"dolt_version": "2.7.7"}`. `dolt admin storage` counted **2,667 ZStd (dictionary-compressed)
  chunks** in the old-generation archive. Every byte 2.3.5 then read came from 2.7.7 archives.
- *2.3.5:* the digest was identical, including staged and working changes. fsck and a commit
  succeeded, and the `sql-server` returned 18,443 rows. Then 2.3.5's own `gc` over the 2.7.7
  archives succeeded, and 2.7.7 read the result (fsck clean, 2.3.5's row present).
- `--archive-level 2` was refused by 2.7.7 (`invalid value`: only 0 and 1 exist), so that probe
  case did not run. It was a probe-setup error, not a finding.

**6b. A journal left mid-write: passed (31/31, run `dg-journal-5`; it replaces the earlier
29/29 run, which compared the two versions only with each other).**

- *Setup:* a 2.7.7 `sql-server` took continuous single-row inserts, with a `dolt_commit` every 25,
  and was SIGKILLed after 6 s. The client had 1,428 inserts acknowledged and saw one error (the
  kill). Eight copies were taken **before any Dolt binary opened the killed store**. That ordering
  matters: Dolt repairs a torn tail on open, and so does `dolt admin journal-inspect` (side
  finding below), so an earlier run that inspected first was discarded as vacuous.
- *What the SIGKILL left:* **no torn record.** `harness/journal_walk.py` reads the journal
  without Dolt as `[length][fields][CRC32C]` records and, in this run, verifies the checksum of
  **every** record in the file. All 28,734 records were CRC-valid, ending at a clean record
  boundary (21,583,483). After that came 3,241,339 B of zeros (`record at 21583483 has length 0`),
  a pre-extended tail Dolt had not written yet, plus a stale `sql-server.info`. *(Correction: the
  earlier run's walk checked checksums only in the last 64 KB of the file, and on the SIGKILLed
  copy that window was all zeros, so it checked no checksum there.)*
- *The two torn states were made by hand* from copies of that store:
  - **Torn record:** the file cut 9 B short of its last valid record (`record at 21583443 claims 40
    bytes, only 31 remain`).
  - **Partial record:** the zero tail replaced by a length header promising 256 B and 509 B of
    junk (`fails its CRC32C`).

  For each, the walk ran over the whole file, and a byte-identical twin was kept for 2.7.7 (sha256
  compared).
- *2.3.5 opened each copy first.* The harness now asserts that no acknowledged write was lost: rows
  must equal the pre-load rows (18,442) plus the acknowledged inserts (1,428), plus at most the one
  insert in flight when the kill landed (its acknowledgement never arrived). It also asserts that
  2.3.5 and 2.7.7 recover the same state from twin copies.

  | Copy | 2.3.5 recovered | Same as 2.7.7 on the twin? | Rows | No-loss assertion |
  |---|---|---|---|---|
  | SIGKILLed | the same `main` hash and working-set hash | yes | 19,871 (18,442 + 1,428 + the in-flight insert) | passed, range [19,870, 19,871] |
  | Torn record (made by hand) | one row fewer: the cut root update was dropped | yes | 19,870 | not asserted: cutting a record discards a write by construction |
  | Partial record (made by hand) | the state before the junk | yes | 19,871 | passed, range [19,870, 19,871] |

  The same harness without the no-loss assertion would pass if both versions lost the same rows
  (the reviewer showed this by cutting 16 acknowledged rows from both copies). With the assertion,
  such a loss falls below the lower bound. I did not rerun the reviewer's mutation against the new
  assertion.

  On every copy 2.3.5 trimmed the tail (0 trailing bytes afterwards). fsck, a commit and a
  `sql-server` query succeeded, the journal was whole after 2.3.5's write, and 2.7.7 read it again
  cleanly.
- *Side finding (both versions):* `dolt admin journal-inspect` is not read-only. On a torn journal
  it truncated the file (21,583,474 → 21,583,443 B in `dg-journal-5`) and then reported
  `Healthy End State: true`.
  Nothing in this repository or hq-service uses it. Anyone using it to examine a crashed store
  should run it on a copy.

**6c. Remotes and backups pushed by 2.7.7: passed (26/26). Only `file://` is a real remote here;
the `s3://` and `aws://` parts ran against the moto stand-in.**

- *Proof:* 2.7.7 (after its own gc) pushed `main`, `feature` and tag `v1` to a `file://` remote.
  The remote held 8 files, including 2 `.darc` archives with metadata `{"dolt_version": "2.7.7"}`.
  So 2.7.7 pushes archives, and 2.3.5 had to read them.
- 2.3.5 `clone`: all 2,674 chunks fetched, and every branch and the tag matched the writer's.
  fsck was clean. 2.3.5 pulled an incremental 2.7.7 push (made after another 2.7.7 gc). The other
  way also worked: 2.3.5 pushed to the same remote and 2.7.7 pulled it.
- `backup sync` to `file://` by 2.7.7 (5 files, both archives written by 2.7.7). 2.3.5 `backup
  restore`: identical, including the staged and working changes; fsck, a commit and a `sql-server`
  query succeeded.
- `s3://` and `aws://`, both against the moto stand-in: see item 4.

**6d. Stores older than the `bh-2uwj1` run: passed (20/20).**

- *Proof:* stores created, written and garbage-collected by Dolt **2.2.3** and by **2.3.1** (nix
  store binaries, hashes above, sampler-confirmed). Their archives carry `{"dolt_version":
  "2.2.3"}` and `{"dolt_version": "2.3.1"}`, and the `.darc` metadata was read from a copy, so
  the original never met 2.7.7.
- 2.7.7 read each store identically, wrote through its CLI and through its `sql-server`, and ran
  gc. The old-generation archive kept its 2.2.3 or 2.3.1 writer, and a new 2.7.7 archive was
  added.
- 2.3.5 then opened the result: identical, fsck clean, a commit, a `sql-server` query. 2.7.7 read
  it again.
- Stores made by Dolt older than 2.2.3, for example real hives first created on 1.x, were **not**
  available and were not tested.

**For information only, not reproducible:** the dispatcher reported that before this host's
shared server was moved to 2.7.7, 2.7.7 wrote to and garbage-collected a private copy of that
store, and 2.3.5 then read it with fsck passing on all 39 databases. That copy has been deleted.
The observation could not be repeated and is not evidence in this report.

## Recommendation per setup (2.7.7, x86_64 Linux, bd 1.3.4)

"Recommend" here means 2.7.7 can be named as the version `bh-e11pm` moves the pin to. 2.7.7 is not
supported as shipped until that move: on main, HQ over SQL refuses it and the canary range
excludes it.

| Setup | Can 2.7.7 be recommended? | Basis |
|---|---|---|
| A hive's own bd-managed `sql-server` | **Yes** | full lane (writer fencing, guard, canary with the range set), extra canary scope, `bh-rvznw` |
| One shared server serving several hives | **Yes** | item 1 (4 hives, concurrency, isolation, restart, downgrade), full-lane shared-server tests |
| HQ over SQL (bh `hq_sql_*`) | **Yes for bh's side, once `bh-e11pm` adds it to the supported set; not yet for an HQ server** | every HQ SQL test and the hq-storage packages pass with 2.7.7 accepted. The same HQ server is read by hq-service, which refuses 2.7.7 |
| hq-service | **No (not run)** | its tests were not run here; `store/dolt.go:69,138` refuses 2.7.7 |
| TLS listeners and `REQUIRE SSL` accounts | **Yes** | item 3: identical to 2.3.5 in every case; bh's TLS tests pass |
| `s3://` remotes | **Only as far as an S3-compatible stand-in shows; no for real S3** | item 4: moto only; real S3 not run |
| `aws://` remotes | **No** | moto only: push, clone and backup sync work, but real DynamoDB and S3, real credentials and a 2.3.5 restore of an `aws://` backup were not run |
| Falling back from 2.7.7 to 2.3.5 | **Yes, for the cases measured** | item 6: archives, crashed and hand-torn journals, stores from 2.2.3 and 2.3.1, and remotes and backups, which were measured for real on `file://` only (the `s3://` and `aws://` parts ran against the moto stand-in) |
| A mixed fleet (2.3.5 and 2.7.7 replicas of one hive) | **No (not run)** | only plain Dolt push and pull in both directions was run (item 6c), not bh's composed fence across versions |
| bd embedded mode | not applicable | uses bd's linked engine, not the `dolt` binary |
| bd 1.3.0 (the floor) with 2.7.7 | **No (not run here)** | `bh-2uwj1` ran several 1.3.0 lanes; nothing here |

## What should block moving the pin

- **hq-service** refuses every Dolt other than 2.3.5 (`store/dolt.go:69,138`). Moving bh's pin does
  not move any server, but an HQ server must not move to 2.7.7 until hq-service accepts it and its
  owner has run its tests on it. Until then the support statement must not say HQ runs on 2.7.7.
  Nothing in bh's own lanes blocks the move.
- What `bh-e11pm` has to change is exactly the version acceptance used in the throwaway clone:
  - the supported set;
  - the two live-version assertions in `test_hq_sql_config_int.py`;
  - the canary's default range, `DEFAULT_RANGES["dolt"]`. If 2.3.5 stays accepted as best effort,
    the range needs the union `bh-rvznw` describes (`>=2.3.5,<2.4` or `>=2.7.7,<2.8`).

## Not verified

- hq-service's tests (owner), real S3 or AWS, `gs://`, a 2.3.5 restore of an `aws://` backup.
- Dolt 2.7.0 to 2.7.6, or any 2.7.x after 2.7.7 (the canary refuses those). I did not re-check the
  release list myself; the dispatcher did, on 2026-11-29.
- bd 1.3.0 with 2.7.7; bd's linked engine; non-x86_64 platforms.
- Stores created by Dolt older than 2.2.3; a long-lived real store; the host's real shared server
  (only the dispatcher's unreproducible observation).
- A mixed-version fleet; more than four hives on one server; remote clients reaching a shared
  server over the network; long soak; the unit and stateful suites on 2.7.7.

## Proposed follow-ups (not filed)

1. hq-service (its owner): accept the qualified version in `store/dolt.go`, run CI and e2e on it
   (`ci.yml:15`, `e2e/compose.yaml:24`, `e2e/systemd/run.sh:15`), and re-verify the `DESIGN.md:318`
   concurrency claims on 2.7.7.
2. `bh-e11pm`: add `tests/test_dolt_tls_placement_int.py` to whatever list of measured-version
   files the pin move updates, alongside `trigger_canary` and `MEASURED_DOLT_SEMANTICS`.
3. Run bh's composed fence with one 2.3.5 and one 2.7.7 replica of the same hive (the mixed fleet
   `bh-rvznw` reasoned about).
4. Before relying on `s3://` or `aws://` with 2.7.7 in the fleet: one run against a real bucket,
   and a 2.3.5 restore of an `aws://` backup.
5. Fix the `SyntaxWarning` at `src/beadhive/hq_sql_session.py:35` (unrelated to Dolt).
6. Optional, a bd matter: bd 1.3.4 does not restart a stopped shared server on next use (the same
   on both Dolt versions). Operators need `bd dolt start`.
