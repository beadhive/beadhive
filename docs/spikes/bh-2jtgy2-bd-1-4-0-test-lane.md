# Spike `bh-2jtgy2`: does beadhive's real-bd test surface pass on bd 1.4.0?

**Bead:** `bh-2jtgy2` · **Seat:** `dev/testbd` · **Molecule:** `bh-h4a82k` (bd 1.4.0 on the
/v0 HTTP API)
**Feeds decision on:** `bh-sdm68x` (GO/NO-GO on migrating the real bd to 1.4.0), and the
migration preparation `bh-wu4iq3`, which reuses this lane.

Run on 2026-12-14 on the x86_64 Linux factory, base commit `e1848f04` (local main). This
branch adds the lane (an installer entry, a harness seam, a driver and a `just` recipe) and
this report. No product code changed.

## Question

Does the test surface that drives a real `bd` pass when that `bd` is 1.4.0? That surface is
the `real_service` tests, the beads-client real-service tests, the integration tests whose
subject is `bd`, and the Dolt/bd fence canary. For each failure, is the cause bd 1.4.0 or
the test?

Not asked: whether to migrate. Production stays on bd 1.3.4: `flake.nix`, the `[tools.bd]`
toolchain entry, `BH_FENCE_CANARY_BD_RANGE` and `RELEASED_BD_ADVICE` do not move. No store was
migrated, and no live store, live server or running `bd serve` was touched (see
[No live store touched](#no-live-store-touched)).

## Method

### The test binary, and how to install it (for `bh-wu4iq3` too)

bd 1.4.0 is a **test binary only**. It is a separate manifest entry, `[tools.bd-test]` in
`scripts/toolchain.toml`. Its digests come from the v1.4.0 release's `checksums.txt`:

| Platform | Archive | sha256 |
|---|---|---|
| linux-x86_64 | `beads_1.4.0_linux_amd64.tar.gz` | `aa15ed0645ad56ccccfb152d636c88877a3b8715c5c0c4a517da72dab0b81c5d` |
| linux-aarch64 | `beads_1.4.0_linux_arm64.tar.gz` | `aeeb3adf3bec5d6d85a682d6e45db42f674d0f874e4dd17b8cc75047dd233ad0` |

The entry carries `own_prefix = "bd-test-1.4.0"`. The installer therefore puts it in
`PREFIX/bd-test-1.4.0/bd`, a directory that nothing puts on `PATH`. It installs only when named
(`--all` skips it). The drift check (`scripts/check_toolchain_manifest.py`) now refuses any two
tools that would install the same name onto `PATH`, so this entry cannot shadow the pinned `bd`.
The recipe:

```sh
python3 scripts/install_toolchain.py --tool bd-test --prefix ~/.local/lib/beadhive
# -> ~/.local/lib/beadhive/bd-test-1.4.0/bd
#    the archive is verified against the manifest sha256 before extraction; then
#    `bd version` must print 1.4.0 (run from the install dir, never a hive checkout)
```

`~/.local/lib` was chosen on purpose. The isolation fence puts a tmpfs over `$HOME` and binds
`~/.local/lib` back read-only, so the binary is visible inside the fence and still off
`PATH`. `BH_TEST_BD_PREFIX` moves the parent directory, and `BH_TEST_BD=/abs/path/bd` names
the binary directly. `just test-bd-next` installs it when it is missing.

Installed here: `/home/bees/.local/lib/beadhive/bd-test-1.4.0/bd`, binary sha256
`f4c1bb234927f58cb591fe581f27187999fad378a7dca11f114cb27ded5c6d06`, `bd version 1.4.0
(98652e20e)`. It is left installed for `bh-wu4iq3`. Remove it with
`rm -r ~/.local/lib/beadhive/bd-test-1.4.0`.

### The lane: `just test-bd-next [suite] [scope] [workers] [against]`

`scripts/test_bd_next.py` runs in two halves.

1. **Host half.** It resolves the binary and runs `bd --version` from an empty temp directory.
   The run fails unless the output names the pinned test version. It records the binary's
   sha256 and refuses if the test binary *is* the `bd` on `PATH`. It also refuses if
   `BD_ALLOW_MIGRATE` or `BD_ALLOW_REMOTE_MIGRATE` is set, because either one lets bd 1.4
   migrate a store without asking. It then runs each suite in the fence
   (`scripts/isolate --profile gate`) with `BH_TEST_BD` exported, and tees everything to
   `build/test-bd-next/<UTC stamp>/run.log`, with one JUnit file per pytest group.
2. **Inside half** (`--inside`). It refuses to run unless all of these hold:
   - `BH_HERMETIC_FENCE=1`;
   - `127.0.0.1:3308`, the shared Dolt server's port, refuses connections;
   - `/data/bees/beads/shared-server` is not writable;
   - no migration-consent variable is set.

   It then puts a one-entry shim (`bd` -> the test binary) first on `PATH`, removes the
   shared-server variables, and runs `bd --version` again. The run fails unless that prints
   the expected version. The suites:

| Suite | What runs |
|---|---|
| `real-service` | `-m real_service` in `packages/beadhive-beads-client/tests`, `packages/beadhive-core/tests` and `tests`, with every `BEADS_*_SCRATCH` opt-in on. They run against a **fresh** `bd init --server` store in the fence's private `TMPDIR`. Two servers run on that store: a supervised `bd serve` (`beadhive_beads_client.service.start`, which mints its own token; gives `BEADS_SERVICE_DIR` and `BEADS_V13_AUTH_*`) and a plain loopback `bd serve` (gives `BEADS_V13_URL`). Every process is stopped by its pid. |
| `integration` | The `-m integration` tests in the 15 root files whose subject is `bd` (`INTEGRATION_CORE`: runtime and seat-manager conformance, branch merge, local lock, readiness, container refresh, intake store, backfill, dolt health, server-mode onboard, replica bootstrap, GitHub pull, shared gates, repo sync, bd floor real store), plus the whole `packages/beadhive-bd-cli/tests`. `scope=all` runs the complete `-m integration` lane instead. |
| `fence-canary` | `-m fence_canary` over `tests` and `packages/beadhive-hq-storage-dolt/tests`, the same selection as `just fence-canary`. For this run only, `BH_FENCE_CANARY_BD_RANGE` is set to `>=1.3.0,<1.4 \|\| ===1.4.0`; the default range in `tests/harness/trigger_canary.py` is unchanged. |

`against=production` is the **control run**: the same suites on the pinned bd on `PATH`.
Every 1.4.0 failure below was checked against it.

Every test store is fresh. The fixtures create their stores under pytest's `tmp_path`, inside
the fence's private scratch directory (`TMPDIR=/home/bees/scratch-builds/bdnext-tmp`, which
is on disk, not RAM). Pytest ran with `-n 4 --dist worksteal`. Every run went through the
shared light-lane slot.

The harness seam is `tests/harness/bd_binary.py`. `BH_TEST_BD` names the binary.
`bd_executable()` is what `harness.bd_serve.BdServe` and `harness.beads.skip_if_no_bd` now use.
The root `conftest` calls `activate()`, which puts the shim first on `PATH` for the test
process and everything it spawns. If `BH_TEST_BD` is unset, nothing changes. If it is set but
unusable, the run stops (`pytest.UsageError`); it never falls back to the production bd.

### Pitfalls (bh-qnsuoj)

- The test `bd` is first on `PATH`, so a test that also needs the production 1.3.x bd must not use
  `shutil.which("bd")`: use `harness.bd_binary.production_bd()` (PATH minus the test binary).
  `tests/test_bd_floor_real_store_int.py` does, and so runs (is not skipped) in this lane.
- The oracle-drift PATH shim: a stand-in `bd` placed under `/tmp` or `~/.cache` is invisible inside
  the isolate fence, so a drift or oracle check that relies on such a shim silently runs the real
  `bd` (or none). Put any shim on a path the fence mounts (the run's `build/test-bd-next/<stamp>/`
  directory or the fence's private `TMPDIR`), and print `bd --version` from inside to prove it.
- Each claim under a tagged 1.3.x bd makes one `bd sql` schema probe (15 s timeout) to learn the
  store's schema (`bd_floor.require_atomic_claim`); a 1.4+ or untagged bd makes none. It is
  documented, not cached, because a cached schema goes stale across `bd migrate schema`.

### Commands run

```sh
# install (once)
python3 scripts/install_toolchain.py --tool bd-test --prefix /home/bees/.local/lib/beadhive
# the 1.4.0 lane, all three suites                    -> build/test-bd-next/20261214T021045Z
TMPDIR=/home/bees/scratch-builds/bdnext-tmp light-lane just test-bd-next all core 4 test
# the control run on bd 1.3.4                         -> build/test-bd-next/20261214T022331Z
TMPDIR=/home/bees/scratch-builds/bdnext-tmp light-lane uv run --no-sync python \
    scripts/test_bd_next.py --against production --suite real-service --suite integration
# the behaviour probe, 1.3.4 vs 1.4.0, each on a fresh store (fenced)
TMPDIR=/home/bees/scratch-builds/bdnext-tmp light-lane ./scripts/isolate --profile gate -- \
    uv run --no-sync python docs/spikes/scripts/bh-2jtgy2/behaviour_probe.py \
    /home/bees/.local/bin/bd /home/bees/.local/lib/beadhive/bd-test-1.4.0/bd
# diagnostic: the 6 root real_service tests on 1.4.0 with the sandbox's
# BEADS_DOLT_SERVER_PORT / BEADS_SHARED_SERVER_DIR removed by a throwaway
# pytest plugin (fenced, not committed)
```

An earlier run of the real-service suite alone (`20261214T015948Z`) gave the same result as
the first suite of the full run.

## Evidence

### 1. Which `bd` ran

The run log asserts the version on both sides of the fence:

```text
test-bd-next: against test: binary /home/bees/.local/lib/beadhive/bd-test-1.4.0/bd -> ...
test-bd-next: bd --version: bd version 1.4.0 (98652e20e)
test-bd-next: binary sha256 f4c1bb234927f58cb591fe581f27187999fad378a7dca11f114cb27ded5c6d06
test-bd-next: fence OK: BH_HERMETIC_FENCE=1; 127.0.0.1:3308 refuses; /data/bees/beads/shared-server not writable
test-bd-next: inside: bd on PATH .../bd-next-*/bin/bd -> /home/bees/.local/lib/beadhive/bd-test-1.4.0/bd
test-bd-next: inside: bd --version: bd version 1.4.0 (98652e20e)
```

The inside lines appear once per suite. The control run prints `bd version 1.3.4
(7ef2fd05e)` with sha256 `23ffd26e…`, the same `beads-1.3.4` Nix build that the `bh-1s45i`
lane proved. The fence canary's own range test also passed:
`test_installed_dolt_and_bd_satisfy_the_configured_ranges` reads the installed `bd`, and the
run accepted only because 1.4.0 had been added to that run's range.

### 2. Results, bd 1.4.0 vs the 1.3.4 control

| Group | bd 1.4.0 | bd 1.3.4 (control) |
|---|---|---|
| real-service, beads-client (`test_real_service.py`) | 3 passed | 3 passed |
| real-service, beadhive-core (7 files) | 16 passed | 16 passed |
| real-service, root (3 files) | **1 failed, 5 errors** | 6 passed |
| integration, root core subset (14 files) | 134 passed, **1 failed**, **1 skipped** | 136 passed |
| integration, `beadhive-bd-cli` | 86 passed | 86 passed |
| fence canary (4 files) | **39 passed** | not rerun: the land gate runs it on 1.3.4 |
| **Total** | **278 passed, 2 failed, 5 errors, 1 skipped** | 247 passed, 0 failed |

On bd 1.4.0, the current Python client (generated from the 1.3.0 spec) negotiated with the
1.4.0 `bd serve` and passed every beads-client and beadhive-core real-service test. The 1.4.0
context adds `wire_revision` and `min_client_wire_revision`, and the 1.3.0 client ignores
them. The 1.4.0 server's 70 capabilities are a superset of the 40 that 1.3.4 advertises.

### 3. Every failing test on bd 1.4.0, with its cause

| Test | Result | Cause | Passes on 1.3.4 |
|---|---|---|---|
| `tests/test_bd_session_reads_real_service.py::test_a_bound_read_sees_the_bd_write_made_before_it` | error (setup) | A (port env) | yes |
| `tests/test_bd_session_reads_real_service.py::test_bound_reads_equal_the_bd_subprocess_reads` | error (setup) | A (port env) | yes |
| `tests/test_intake_api_store_real_service.py::test_a_lookup_finds_a_bead_bound_by_external_ref_alone_through_the_cli_confirm` | error (setup) | A (port env) | yes |
| `tests/test_intake_api_store_real_service.py::test_every_moved_write_leaves_the_same_bead_as_the_cli_route` | error (setup) | A (port env) | yes |
| `tests/test_intake_api_store_real_service.py::test_a_document_that_moved_after_the_read_is_refused_not_overwritten` | error (setup) | A (port env) | yes |
| `tests/test_work_queue.py::test_next_releases_and_refuses_a_seat_mismatch_against_a_real_service` | failed | A (port env) | yes |
| `tests/test_github_checkpoint_repro_int.py::test_bd_incremental_pull_skips_an_issue_edited_during_a_sync` | failed | B (upstream fix) | yes |
| `tests/test_replica_bootstrap_refusal_contract.py::test_supported_bd_binary_still_emits_the_refusal_wording` | skipped | C (range) | yes (ran) |

**Cause A: an ambient `BEADS_DOLT_SERVER_PORT` now means "an external server, do not start
one".** Each of the six runs `bd init --server` in its own `tmp_path` and passes no `env=`. The
root suite's autouse sandbox fixture (`tests/stateful_fixtures.py::_sandbox_shared_server`)
sets `BEADS_SHARED_SERVER_DIR` and a free `BEADS_DOLT_SERVER_PORT` for every test. bd 1.3.4
ignores the port and starts the store's own server. bd 1.4.0 refuses:

```text
Error: failed to open Dolt store: Dolt server unreachable at 127.0.0.1:47815: dial tcp 127.0.0.1:47815: connect: connection refused
BEADS_DOLT_SERVER_PORT declares the Dolt server at 127.0.0.1:47815 externally managed, so bd did not start one.
```

The behaviour probe reproduced this outside pytest: the same `bd init --server` with that env
gave 1.3.4 rc=0 and 1.4.0 rc=1. It is documented in the 1.4.0 CHANGELOG under "Server,
proxied and remote setups": *"An ambient `BEADS_DOLT_SERVER_PORT` or `BEADS_DOLT_PORT` marks a
non-proxied workspace externally managed, so bd does not auto-start a server for it."* With the
two variables removed by a throwaway plugin, **all six passed on 1.4.0** (6 passed in 65.7 s).
The fault is test hygiene that 1.4.0 exposes. bd 1.4.0 is not broken here.

Beadhive's own fixtures already pass `own_store_env()`, which drops those variables, and that
is why the 134 integration tests pass. The six real_service helpers that create stores
(`_init_owned_scratch_hive` and its copies) do not.

**Cause B: bd 1.4.0 fixed the bug this test reproduces.** The test is a strict reproduction of
`bh-clqa5`: bd's incremental GitHub pull skips an issue edited during a sync. It asserts that
the fourth pull's `since` is newer than the edit. On 1.4.0 it is about five minutes older
(`since` 02:08:09Z, edit 02:13:08Z). The CHANGELOG entry: *"Incremental tracker syncs (`bd
github sync` …) now fetch remote issues updated up to five minutes before the stored
`last_sync`, so an issue written on the tracker just before a sync finished is imported on the
next sync"* (beads #6806). The test failing is the good outcome: beadhive's overlap re-pull
(`github_repull_argv`) may be redundant on 1.4.0.

**Cause C: the test is limited to the default bd range.** It skips when the installed bd is
outside `DEFAULT_RANGES["bd"]` (`>=1.3.0,<1.4`), and that range is deliberately not widened.
I checked its assertion by hand: the 1.4.0 binary still contains the refusal wording
`bd bootstrap refuses to run over live bd activity on this workspace` (3 matches; 2 in
1.3.4). So `replica_bootstrap.GATE_BUSY_MARKER` still matches.

### 4. Fence canary on bd 1.4.0 + Dolt 2.7.7: pass/fail per trigger check

All **39 passed** (133.8 s). The engine is Dolt 2.7.7 (the pin). bd is 1.4.0 through the
shim, used for every `bd sql` / `bd dolt commit` / `bd init` that the canary drives.

| File | Checks | Result |
|---|---|---|
| `test_fence_trigger_canary_int.py` | ranges satisfied; installed Dolt has a measured profile; guard marks every writer statement once and a refusal rolls it back; composed install on bd holds every fence-trigger assumption; R5 Dolt trigger bugs behave as the guard assumes; R5 `commit_ancestors` WHERE on a merge head (sql-server); `dolt_diff` drops commits on merged histories; `DATETIME(6) - INTERVAL` drops fractional seconds; guard DDL inserts the mark inline before a final CALL; a flipped guard fails naming condition 9 (`_mark_dropped`, `_mark_after_call`, `_mark_in_procedure`) | 12 pass |
| `test_fence_guard_shapes_int.py` | every guarded table refuses a non-writer and the split holds; CLI non-writer refused on every shape; CLI writer marks every shape per the installed profile; session matrix on a sql-server; each engine check fails under the contrary profile (6 cases) | 11 pass |
| `test_fence_data_int.py` | ident provisioning; server-mode batched install equals per-statement install; held session equals `bd sql` and keeps commit/push on bd; install goes through `bd sql` + `bd dolt commit`; split history equals SQL inner join; stale marks / placement ahead; legacy ref not cut over; product guard marks and refuses a non-writer; node short of 44 refuses; idempotent install leaves exactly 44; E2 restamped late write; deliberate orphan merge; embedded store switched on by data; audit clean after adopt | 14 pass |
| `packages/beadhive-hq-storage-dolt/.../test_dolt_semantics_int.py` | trigger bodies run with the invoking frame's privileges; merge / cherry-pick / revert do not fire the guard on the Dolt CLI | 2 pass |

This is evidence for 1.4.0 only. The range is **not** widened in this molecule; that belongs
to the pin move after a GO on `bh-sdm68x`.

### 5. Behaviour changes, 1.3.4 vs 1.4.0 (behaviour probe, fresh stores)

| Area | bd 1.3.4 | bd 1.4.0 |
|---|---|---|
| `GET /v0/beads/context` | no `wire_revision` | `wire_revision = 2`, `min_client_wire_revision = 0` |
| Capabilities | 40 | 70, a superset: adds `blocked.list`, `issues.batchGet`, `issues.heartbeat`, `issues.reclaim`, `issues.advanceMolecule`, `issues.update.claim`, `issues.update.gates`, `issues.create.gates`, `policy.external_dependencies`, the `issues.list.*` / `issues.sweep.*` refinements and others |
| Claim / close with an unsatisfied `external:` capability dep | `update --claim` rc=0, `close` rc=0 | **both refused** (rc=1). Close: `cannot close blocked issue: … blocked by [external:other:cap] (use --force …)`. The **claim** refusal also says "cannot close blocked issue" (misleading wording; product code must not match on it) |
| `update --metadata null` / `'[1]'` | rc=1, `validation failed: metadata merge must be a JSON object` | rc=1, `invalid --metadata: must be a JSON object such as {"key":"value"}, got JSON null` (or `got a JSON array`): same exit, new text |
| `gate check --limit -1` | rc=0 | rc=1, `invalid limit -1` (also exits non-zero now when a gate cannot be checked) |
| `heartbeat` by a non-holder | rc=1, `issue not claimable: … status open` | rc=1, `lease not held: issue not claimable: …` (text changed; JSON and exit codes unchanged per CHANGELOG) |
| `heartbeat` by the holder, `gate create`, `gate check`, a valid metadata merge, closing another actor's claim | same on both | same on both |
| `bd init --server` with `BEADS_DOLT_SERVER_PORT` set | starts its own server | treats the port as external and refuses if nothing listens (Cause A) |
| Incremental `bd github sync` | `since` = last mark | `since` = last mark − 5 min (Cause B) |

From the 1.4.0 CHANGELOG, not probed here but relevant to the migration: the store upgrade is
one-way (schema v66 -> v74, `bd migrate schema`); `BD_ALLOW_MIGRATE` / `BD_ALLOW_REMOTE_MIGRATE`
let the first 1.4.0 command migrate without asking; bd 1.3.4 can still write a migrated
proxied-server store ("never use an older bd on a migrated store"); a proxy started by 1.4
accepts only bd on its data port; and `bd serve` closes of another actor's or a pinned bead now
need `force`.

### 6. Gas City compatibility

The factory runs **gc 1.5.1** (`gc version` -> `1.5.1`). Read from the v1.5.2 release notes
(2026-12-10) and bd 1.4.0's CHANGELOG; nothing was run against a city:

- **gc 1.5.1 does not support bd 1.4.0.** It links the beads 1.3.2 library, has no upper bound
  on bd, cannot open a schema-v74 store, and never consents to the migration. With bd 1.4.0 on
  `PATH` it cannot use an existing city or rig.
- **gc 1.5.2 is the bridge release.** It works with bd `>= 1.3.0, < 1.5.0`, uses the bd CLI for
  every store under bd 1.4, refuses `gc start` on unmigrated stores (printing the per-store
  `bd migrate schema` command), never migrates by itself, and refuses migrated stores when
  bd 1.3.x is installed.
- **Order:** upgrade gc to 1.5.2 first, stop the city and its supervisor, cold-back-up every
  store, then install bd 1.4 (needs Dolt >= 2.6; the 2.7.7 pin qualifies) and migrate every
  store of the city in one sitting. Builds of gc `main` from 2026-10-07 to 2026-11-18 run
  `bd migrate schema` at every `gc start`/`gc reload`; none may run where bd 1.4.0 is on `PATH`.

The Gas City sandbox (`~/scratch/gc-sandbox`, gc 1.5.1) was not touched.

### No live store touched

- **Every 1.4.0 command that opened a store ran inside the fence**: `bd init`, `bd serve`, every
  test, the canary and the probe. The fence has its own network namespace (loopback only), so
  the host's `127.0.0.1:3308` and every per-hive `bd serve` port are unreachable. Each run
  asserted that 3308 refused before starting. `/` is bound read-only, so the shared server's
  data dir `/data/bees/beads/shared-server` is not writable (also asserted each run). `$HOME`
  is a tmpfs, so `~/.beadhive`, `~/.beads` and every endpoint record are hidden. The checkout's
  `.git` and `.beads` are bound read-only.
- **Outside the fence, bd 1.4.0 ran only as `bd version` / `bd --version` / `<cmd> --help`**:
  the installer's check, the lane's host preflight (from an empty temp dir), and two `--help`
  reads. bd 1.4.0's `cmd/bd/main.go` lists `version` in `noDbCommands` and skips store init
  for `--version`, and cobra's `--help` does not run the store hook. **One exception:** the
  first install ran its `bd version` check with the bead worktree as cwd (a server-mode
  `.beads` pointing at database `bh`). By the source above that command opens no store. The
  installer now runs the check from the install directory (`cwd=prefix`).
- **Not run anywhere:** `bd migrate`, `bd compact`, `bd flatten`, `dolt gc`, `bd dolt push/pull`
  against any remote, `bh` commands against a hive with the test binary, or any write to
  `/data`. Every scratch directory was under `/home/bees/scratch-builds/` and was deleted after
  the runs. The live server's data dir was never opened.

## Verdict: **GO** (for building on 1.4.0 in the test lane; not a migration verdict)

On fresh stores bd 1.4.0 passes everything beadhive drives it with, except for three explained
causes:

- A: six real_service tests leak a sandbox port variable. They pass once it is removed.
- B: a repro test for a bd bug that 1.4.0 fixed.
- C: a range-gated test whose assertion holds by hand.

The fence canary is green on bd 1.4.0 + Dolt 2.7.7, and the existing 1.3-generated client
negotiates with a 1.4.0 server. The real migration still waits on `bh-wu4iq3` (runbook and
rehearsal) and the operator's GO on `bh-sdm68x`.

## Recommendation

- **Fix cause A in the tests** (a small follow-up, not done here to keep this bead to the lane):
  pass an env without `BEADS_DOLT_SERVER_PORT` / `BEADS_SHARED_SERVER_DIR` /
  `BEADS_DOLT_SHARED_SERVER` to `bd init --server` in the six store-creating helpers. Use
  `harness.beads.own_store_env()`, or the package-local equivalent in
  `test_work_queue._init_owned_scratch_hive`, `test_intake_api_store_real_service.py` and
  `test_bd_session_reads_real_service.py`. **Migration impact:** any host or seat that exports
  `BEADS_DOLT_SERVER_PORT` while expecting bd to start an owned server will stop working on
  1.4. `bh-wu4iq3` must check every host's environment and unit files for it.
- **Cause B:** at the pin move, change `test_bd_incremental_pull_skips_an_issue_edited_during_a_sync`
  into a test that a 1.4 pull sees the edit, and decide whether the overlap re-pull
  (`github_repull_argv`) stays.
- **Cause C:** at the pin move, widen `DEFAULT_RANGES["bd"]` together with the `flake.nix` bump,
  after `just test-bd-next fence-canary` is green on the final binary.
- **Product code must not depend on bd's refusal wording**, which changed for metadata,
  heartbeat and the external-dependency claim. Match on exit codes or JSON.
- **Gas City:** upgrade every gc to 1.5.2 *before* any host gets bd 1.4.0, and add that to the
  `bh-wu4iq3` pin checklist.
- **For `bh-wu4iq3`:** reuse this lane as is (`just test-bd-next`), with `scope=all` for the
  full integration lane on the final candidate. That run was not done here (about 545 tests,
  roughly an hour at `-n 4`). `against=production` gives the control. Keep `TMPDIR` on disk.
