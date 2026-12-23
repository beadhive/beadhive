# Test process and hang policy

> **Pants retired.** Measurements below that deselect `not pants_profile` were taken when Pants
> existed; the marker is retired (see the [Retire Pants ADR](design/retire-pants-adr.md)), no test
> carries it, and the native lanes still pass the deselection harmlessly.

The test harness uses `spawn` for ordinary multiprocessing on macOS and Linux. Python 3.13
warns when a multithreaded process calls `fork`, and pytest-xdist workers contain threads; a fork
from one can inherit locks whose owning threads no longer exist and deadlock nondeterministically.
Linux is not exempt from that failure mode even though its interpreter default remains `fork`.

## Adding a process test

Import `process_context` from `harness.processes`, keep the process target at module scope, and
pass only serializable inputs and synchronization objects created from that context. Test modules
must not import `multiprocessing` directly: that also excludes ambient-context spawners such as
`Manager`, `Pool`, and `Process`. Do not use `concurrent.futures.ProcessPoolExecutor` or `os.fork`.
`tests/test_process_harness_policy.py` follows simple aliases and fails if a process-capable import
or call bypasses the reviewed helper; thread executors remain allowed.

The test must continue to assert the real cross-process behavior. Replacing a process with a
thread does not prove flock, append, admission, owner-death, or ledger behavior.

`isolated_fork_context` exists only for a reviewed test of fork semantics that cannot be expressed
with spawn. It refuses to run in an xdist worker or any multithreaded parent. Test programs that
exercise process-group behavior may fork inside a fresh, standalone subprocess; those literal
programs do not fork the xdist worker itself. A helper-based fork test must have a separately
documented serial gate phase; it must never be silently admitted to the parallel selection.

## Hub, HQ, and onboarding test boundary

Fast unit selection keeps branch-facing behavior on deterministic seams. Durable store behavior
that needs `bd` stays in the integration selection and is bounded by the `dolt_server` marker.
These named cases are classified as follows:

| Tests | Selection | Contract retained |
| --- | --- | --- |
| `tests/test_hub_rebuild.py::test_rm_rf_the_hub_then_rehydrate_yields_the_identical_aggregate` | `integration`, `dolt_server` | Real-store rebuild fidelity, source prefixes, and stable aggregate identity. |
| `tests/test_hub_rebuild.py::test_hq_publishes_no_hive_derived_beads_and_prune_makes_it_so` | `integration`, `dolt_server` | Real HQ prune scope and durable native-bead preservation. |
| `tests/test_bd_repo_sync_additive.py::test_bd_repo_sync_is_additive` | `integration`, `dolt_server` | Real `bd repo sync` preserves native beads and imports source IDs with their prefix. |
| `tests/test_hq.py::test_ensure_store_stands_up_git_bd_repo_prefix_hq` | `integration`, `dolt_server` | `hub.ensure_store` creates and reuses the durable Git + bd HQ store. |
| `tests/test_hive_opencode.py::test_onboard_opencode_writes_config_agents_and_agf_hint`, `test_onboard_opencode_is_idempotent`, `test_onboard_opencode_force_refreshes` | unit | OpenCode installer routing, generated files, local-edit preservation, and explicit refresh. Their fixture stubs auto-export, host bd config, and hub synchronization, which are separate durable-store concerns. |
| `tests/test_hub_bulk_int.py::test_bulk_copy_matches_a_real_bd_produced_aggregate` | `integration`, `dolt_server` | Real `bd` aggregate parity, event/wisp fidelity, copy exclusions, target identity, and ancestor validation. One multi-database query snapshots the same explicit content surfaces. |
| `tests/test_hub_bulk_int.py::test_hub_sync_row_counts_are_non_decreasing_per_prefix_across_a_sync` | `integration`, `dolt_server` | Real `hub.sync()` with per-prefix non-decreasing counts across steady and growth passes. Fixture writes are batched; the bulk path reads co-located source databases directly, so source `bd export` setup is unnecessary. |
| `tests/test_localloop_int.py::test_restart_mid_molecule_neither_double_claims_nor_leaves_a_seat_spending` | `integration` | Real `bd` claims, orphan process-group reap, cancellation label, and completed molecule after restart. The test waits for actual replacement-seat exits instead of running fixed-delay polling passes. |
| `tests/test_plan_repair.py::test_repair_and_approve_converge_hand_assembled_epic_real_bd` | `integration` | Real hand-assembled `bd` graph, repair/approval refusal routing, generated swarm and root gates, origin/dependent exclusions, real-storage repair replay, real gate approval, verify, and dispatcher start. Dependency setup is one transaction; the fast `test_repair_then_approve_twice_each_converges` retains direct command idempotence coverage for both commands. |

The fast hub/HQ contracts remain covered by fake-based tests in `tests/test_hub.py`,
`tests/test_hub_bulk.py`, and `tests/test_hq.py`, including repository routing, source-prefix
handling, sync failure behavior, and HQ initialization ordering. The named integration proofs are
selected by `just test-integration-land`; they are not skipped or hidden behind a quarantine.
The branch-facing fast counterparts for the four `.6` scenarios are:

| Integration proof | Fast contract |
| --- | --- |
| Hub bulk aggregate parity | `tests/test_hub_bulk.py::test_copy_hive_success_touches_every_content_table_and_nothing_else` and `test_run_bulk_pass_never_queries_a_denied_or_undecided_table` |
| Hub sync per-prefix preservation | `tests/test_hub.py::test_sync_bulk_enabled_calls_run_bulk_pass_with_resolved_entries` and `test_sync_bulk_pass_receives_changed_flag_from_the_existing_watermark` |
| Local-loop restart | `tests/test_localloop.py::test_the_loop_never_spawns_two_processes_for_one_bead`, `test_a_finished_run_is_harvested_and_its_group_reaped`, and `test_shutdown_terminates_children_through_the_group_and_unclaims` |
| Plan repair convergence | `tests/test_plan_repair.py::test_repair_backfills_swarm_gates_state_and_labels`, `test_repair_excludes_origin_report_children_from_roots`, and `test_repair_then_approve_twice_each_converges` |

Scenario setup is consolidated without replacing the real-store or real-process assertions.

## Where `server_store` runs its Dolt servers (bh-ry0i0n)

`tests/harness/server_store.py` (and the server-mode hives `tests/harness/hive.py` builds on it)
picks one backend per run, explicitly, never as a silent fallback
([isolation-fence retirement ADR](design/isolation-fence-retirement-adr.md), section 1):

| Run | Backend | What serves a store |
| --- | --- | --- |
| Inside the fence marker (`scripts/isolate`, the gate's fenced keys) | `host` | Today's per-store host `dolt sql-server`, started by bd under the copy's `.beads`. |
| Unfenced, Docker answering | `container` | `tests/harness/dolt_containers.py`: one `dolt sql-server` container per xdist worker, one database per store, restored from the template's Dolt backup (moved with `get_archive`/`put_archive`, no bind mount). No host `dolt sql-server`. |
| Unfenced, no Docker or no `testcontainers` | `container` | None: every store request skips with a reason that names Docker. |

`BH_TEST_DOLT_BACKEND=host|container` overrides the choice (`auto`, the default, is the rule
above). Container stores fail closed: their `.beads/config.yaml` carries `dolt.auto-start: false`
and the harness and the test's pinned environment add `BEADS_DOLT_AUTO_START=0`, so a call that
misses the container errors instead of starting a host server. Published ports, Ryuk's control
port included, are bound to `127.0.0.1`. A worker killed with `SIGKILL` leaves its container (and
its anonymous volume) to Ryuk; there is no sweep behind Ryuk (ADR operator decision 6). `bd serve`
and its `bd db-proxy-child` remain host processes on both backends; the next section covers what
stops them when the worker is killed.

## `bd serve` containment (bh-pi6b33)

Every `bd serve` a test starts through `tests/harness/bd_serve.py` (`BdServe`, so every
`server_store` `serve()`, `server_hives` hive and conformance `ApiBdHive`) runs on Linux under
the supervisor in `tests/harness/bd_contain.py`. The endpoint record's pid is the supervisor's;
its one child is `bd serve`. A worker killed with `SIGKILL` leaves neither the service nor its
proxy:

| Event | What the supervisor does |
| --- | --- |
| The process that started it exits, however (watched through a pidfd on that process, not a parent-death signal on its thread) | `SIGTERM` to `bd serve`, `SIGKILL` after 10 s; then every orphan |
| `SIGTERM`, `SIGINT` or `SIGHUP` (what `service.stop` sends the recorded pid) | passes it to `bd serve`, then the same |
| `bd serve` exits on its own | stops the orphans and exits with `bd serve`'s status |
| The supervisor itself is `SIGKILL`-ed | `bd serve` dies too (`PR_SET_PDEATHSIG`); its proxy is orphaned to init: the residual |

The detached `bd db-proxy-child` (its own session) is reparented to the supervisor, a child
subreaper, when `bd serve` exits, and so is a host-backend `dolt sql-server` that `bd serve`
auto-started; the orphans it stops are therefore its own children (`SIGTERM`, then `SIGKILL`
after 5 s): signalled by pid, with no pid-file sweep and no chance of a recycled pid. At a normal
close that server is gone before `stop_server` looks for it, which is idempotent.
`tests/test_bd_contain.py` proves each row on a stand-in service, and
`tests/test_bd_serve_containment_int.py` kills a real API-route run (a process from
`harness.processes`) after its readiness handshake and waits on pidfds for the service and the
proxy to be gone. It needs only Linux 5.3+ (`pidfd_open`) and no privileges, so it holds on the
factory, on GHA `ubuntu-24.04` runners and inside the bwrap fence alike.

macOS has neither pidfds nor subreapers: there `BdServe` starts `bd` directly, as before, and a
`SIGKILL`-ed worker still leaves the pair until it is stopped by pid (the endpoint record, and
`.beads/dolt/proxy.pid`). A proxy that exits with its service, which would close both the macOS
case and the supervisor residual, is an upstream Beads change (drafted on bh-pi6b33).

### Stores a test initialises itself (bh-nivsty)

A module that runs `bd init --server` itself is on the same backend choice when it goes through
`harness.server_store.init_server` and stops the store with `server_store.stop_server`. The
conformance kit's `BdHive` creates its store in `BdHive._init_store`; the harness's `ApiBdHive`
(the shared `shared_bd_hive`) overrides only that step and its release
(`tests/harness/conformance_store.py`), and a test of the kit's own `default_hive` wraps it in
`conformance_store.default_hive_on_backend`. The kit itself is unchanged on host servers. On the
container backend each such store gets a database of its own (`bd init --database`), not bd's
prefix-named default, so two live stores with one prefix never share (and drop) one database.

| Module | Backend |
| --- | --- |
| `test_runtime_conformance`, `test_seat_manager_conformance` (`shared_bd_hive`, `default_hive`) | backend |
| `test_runtime_loop_contract`, `test_bd_session_reads_real_service`, `test_intake_api_store_real_service`, `test_work_queue` (its `real_service` case) | backend |
| `test_localloop_int`, `test_integration_templates_int` (`harness.integration_templates`) | backend since bh-ry0i0n |
| `test_hq_backup_server_mode_int` | host: the HQ backup writes a Dolt native backup to a host `file://` path the server itself must reach; a container server writes inside the container |
| `test_bd_floor_real_store_int` | host: each store must be created by a specific bd binary (a 1.3.x and the 1.4.0 test bd), which is the subject |
| `test_hive_forward_int` | host: an external-mode store against the test's own TLS-only `dolt sql-server` (the TLS server is the subject) |
| `packages/beadhive-bd-cli` (`test_coordination_int`, `test_ports_real_bd`), `packages/beadhive-core` (`test_core_*_real_service`) | host: package tests never import the root harness |
| `scripts/test_bd_next.py` | host: refuses to run its suites outside the fence |

## Hang watchdog

The parallel `just test` and `just test-integration-land` recipes run under
`scripts/test-watchdog.py`. The default deadline is 900 seconds and can be changed explicitly with
`BH_TEST_TIMEOUT_SECONDS`. A timeout:

1. prints the descendant PID, parent PID, state, elapsed time, and executable without dumping
   potentially secret command arguments;
2. prints each pytest process's active test with parameter values removed, then asks only pytest
   processes that registered the private diagnostics contract for all-thread stacks through
   `SIGUSR1` (helpers such as multiprocessing's `resource_tracker` are never signaled);
3. stops the run's whole process tree (bh-k02fo2): `SIGTERM` to the command's process group and to
   every live descendant, then `SIGKILL` to whatever survives the grace period. On Linux the
   watchdog is a child subreaper, so a daemon a test started in its own session (`setsid`) or that
   lost its parent (`bd serve`, `dolt sql-server`, `bh-git-broker.py`, `scripts/isolate` and its
   `bwrap` children) is still a descendant;
4. then sweeps the run's scratch roots: any process of this user whose working directory,
   executable, a path argument or `TMPDIR` lies under the watchdog's own run directory, a
   `--scratch-root`, or a `bh-hermetic-*` fence scratch that a tree member had as `TMPDIR` is
   stopped the same way (Linux; it reads `/proc`); and
5. exits 124, never zero.

`SIGTERM`, `SIGINT` or `SIGHUP` to the watchdog itself stops the tree and sweeps the same way, then
exits `128 + signal`. Every signal goes to one pid (on Linux through a pidfd after the pid's start
time is re-checked) or to the command's process group: never to a name pattern, never to the
watchdog's own ancestors, and never to a process outside the tree that no scratch root places.

A worker-scoped daemon a fixture owns (the conformance `ApiBdHive`, the signed-HQ Git broker) is
also registered with `tests/harness/worker_exit.py`, which stops it at worker exit — on an
uncaught failure and on `SIGTERM`/`SIGHUP`, not only at a teardown the dying worker never reaches.

Pytest controllers and xdist workers register `SIGUSR1` with `faulthandler` to private per-process
files, so the stack request is actionable on macOS and Linux even when xdist captures worker
stderr. Stack dumps contain file/function locations but no locals or arguments. On a future hang,
retain the timeout output, identify the worker and child that stopped progressing, rerun the
focused selection with `-n 2` and `-n 6`, then use `-n 0` only as a comparison. A serial pass does
not waive a parallel failure. A live multiprocessing `resource_tracker` is expected until its
worker exits; it is not evidence of a deadlock by itself.

## Time in tests

A test never waits on real time to make time pass, and a timeout is never the fix for a slow or
hung test. Pick the clock by where the time is read:

| The code under test... | Use | Why |
|---|---|---|
| takes a clock through a seam (`StateClock.now()`, a `stop=` / sleep callable such as `SessionRenewer.run`) | `tests/harness/clock.py` `FakeClock` | Explicit, deterministic, no global patching; `sleep()` advances instead of blocking and `monotonic()` never decreases. |
| waits through `asyncio` (`asyncio.timeout`, `asyncio.wait(timeout=...)`, `httpx` timeouts) | `ClockedEventLoop(FakeClock())` from `tests/harness/clock.py` as the `loop_factory` | Deadlines come due only when the test advances the clock, at their production values; I/O stays real. |
| reads `time.time()`, `time.monotonic()`, or `datetime.now()` directly and cannot take a seam | `time-machine` (`time_machine.travel`) | Patches the process clocks in-test; prefer adding a seam when you own the code. |
| expires on the Dolt server clock (`UTC_TIMESTAMP()` in SQL) | Data-driven expiry: write rows whose timestamps are already past or far future | Neither fake clock reaches the server; do not sleep to let a row expire. |
| waits for another process (server, worker, subprocess) | A readiness handshake (poll a socket, file, or status with a bounded deadline) | Sleeping a guessed interval races under `-n auto`; see the contention note in the hang watchdog. |
| hangs or is slow | Fix the cause; never `@pytest.mark.timeout` | `pytest-timeout` is installed only as a backstop (`timeout = 600`, `timeout_method = "thread"`, below the 900 s `BH_TEST_TIMEOUT_SECONDS` watchdog) so one hung test is named before the run is killed. |

### Guard against new wall-clock waits (bh-zbn8a)

`scripts/check_test_wall_clock.py` (run by `architecture-check` and the concurrent
`architecture-structural-check` pool, so inside the gate) parses `tests/**` with the stdlib AST and
fails on any `time.sleep` / `asyncio.sleep` with a non-zero wait, and on an `assert` comparing a
measured `time.monotonic()` / `time.time()` duration to a bound, including one bound by tuple
unpacking or returned by a function defined earlier in the file. It also fails on a
`subprocess.run` / `call` / `check_call` / `check_output` with a literal `timeout=` of 5 s or less
(`child-deadline`): interpreter start and imports cost whatever the host charges, so remove the
bound (pytest-timeout names a real hang) rather than raise it. Child programs inside string
literals are not parsed, and an `asyncio.wait_for` timeout used as a latency bound is not flagged.
An accepted wait needs a reasoned `[[allow]]` entry (path + function anchor + kind + reason) in
`tests/wall_clock_allowlist.toml`; stale entries fail, so the list only shrinks. Latency or overlap
budgets go under `@pytest.mark.perf`: exempt from the check and deselected from every gate lane
(`tests/harness/perf_marker.py`); run them on a quiet host with `-m perf` or `BH_PERF_TESTS=1`.

Watch item: `tests/test_hq_authority_backend.py::test_real_foreign_holder_takeover_requires_authenticated_incumbent_evidence`
failed once under 3-way concurrency during bh-p4bbw. Host contention is unconfirmed; if it recurs,
diagnose contention before reaching for retries or longer sleeps.

## Tests that read the checkout as data (bh-063kta)

A test whose outcome depends on the content of checkout files or git state declares it with
`@pytest.mark.reads_repo(paths=[...])` (globs relative to the repository root, `git:HEAD` or
`git:index` for git state, `**` for a whole-tree scanner). Host reads are disclosed with
`@pytest.mark.reads_host(kinds=[...])`, which never selects anything. A shared fixture declares
its reads with `@reads_repo_fixture(paths=[...])` from `tests/harness/data_read_guard.py`, and
every test that uses it gets the marker. A module that reads the checkout at import time uses a
module `pytestmark`. The design and the false-positive classes are in
[the S2 spike](spikes/bh-i6gua.8-repo-host-data-readers.md).

Two checks cover the declarations. Both fail: the static backstop in the structural gate, and
the data-read guard, which `just stateful-native` (the recipe behind the `stateful` key, so
`check`, `submit` and every other run of that lane) runs in `enforce` mode (bh-i9pldi):

- **The data-read guard** (`tests/harness/data_read_guard.py`, registered by the root conftest).
  `BH_DATA_READ_GUARD=off` (the default) installs nothing. `report` installs one audit hook per
  worker, never fails, and writes a merged JSON report (schema
  `bh.data-read-guard.report/v1`) to `$BH_DATA_READ_GUARD_REPORT`, or to
  `$BH_TEST_REPORT_DIR/data-read-guard.json` when only that is set, plus a terminal summary.
  `enforce` fails an unmarked reader or an out-of-glob read at teardown, and an unmarked
  import-time read at collection. Only `stateful-native` defaults to `enforce` (an explicit
  `BH_DATA_READ_GUARD` in the caller's env wins); every other lane keeps `off`. A `git`, `just`, `bh`,
  `python -m beadhive` or repo-script child started in the checkout counts as a read; the
  exempt git calls are `--global`/`--system`, `config --file` outside the checkout,
  `--version`, `check-ref-format` and `git workspace`. A child's own reads are invisible
  in-process, so the rule is fail-closed: git counts as `git:<subcommand>` (any `git:` glob
  covers it), while a `bh` or `python -m beadhive` child, any repo script (its own location
  makes the checkout its target, whatever its cwd) and a `just` that runs a recipe or
  evaluates the justfile (`--dry-run` included) count as `**`. Only a `just` introspection
  flag (`--list`, `--summary`, `--dump`, `--show`, `--variables`, `--groups`) counts as
  `justfile`. A test that starts such a child declares `paths=["**"]`, or stops spawning.
- **The static backstop** (`scripts/check_data_read_anchors.py`, in
  `architecture-structural-check`). A test module that anchors on the repository root and
  declares no `reads_repo` marker fails with the anchor's line. The modules that predate the
  guard are listed under `[pending]` in `tests/data_read_anchor_allowlist.toml`; declaring a
  marker in one makes its entry stale, and a stale entry fails, so the list only shrinks.

**Fixing an enforce failure.** The message names the test, the file read and the declared globs.
Either the read is genuine and the test declares it, or the read is a leak and the test stops
doing it:

- *Unmarked reader or out-of-glob read that the test really needs*: add or widen
  `@pytest.mark.reads_repo(paths=[...])` with the narrowest honest glob (a module `pytestmark`
  for import-time reads), or `reads_repo_fixture` on the shared fixture. A spawned repo script,
  `bh`, `python -m beadhive` or recipe-running `just` needs `paths=["**"]`.
- *A read the test does not need* (cwd still the checkout, a bare `git` with no `-C`, a helper
  that anchors on the repo root): pin the cwd to `tmp_path`, pass `-C`/`cwd=`, or inject the
  data, so the read disappears. Do not declare a leak to silence it.
- Never declare `reads_host` to cover a checkout read; it is disclosure only.
- Reproduce one failure with `BH_DATA_READ_GUARD=enforce uv run pytest <test>`; use `report`
  (below) to list every read of the whole lane.

To produce a report for the stateful lane, run its pytest command inside the fence with the
report path in a directory the fence binds writable:

```sh
mkdir -p /path/to/reports
BH_TEST_REPORT_DIR=/path/to/reports BH_DATA_READ_GUARD=report \
  BH_DATA_READ_GUARD_REPORT=/path/to/reports/data-read-guard.json just stateful-native
```

## Staged hq-service session test (bh-zephr)

`tests/test_hq_session_staged_e2e.py` drives session renew then evidence through the HQ port (the
real sender, report module, hq-service adapter and client-owned renew seq) and asserts the cutover
ordering from the bh-a3369 review: evidence accepted straight after the process's own renew; a cold
incarnation posts nothing before its renew is accepted; a forced `no_current_beat` is exactly one
renew-and-retry; the renew timer and the conformance job interleaved produce no
`evidence_digest_unmatched` / `seq_not_advanced`; an `api` host with no SQL frame runtime renews
and posts evidence (bh-65s71: the grant reads are stubbed here and driven against the fake in
`tests/test_hq_api_route_liveness.py`).

One test body, two backends behind the `make_stack` fixture (`tests/harness/hq_session_stack.py`):

- **fake** (every lane): `tests/harness/fake_hq_service.py`, an in-process fake of hq-service's
  session routes built from the hq-service conformance corpus (205fd5b) and its
  `store/session.go` rules, on a mocked clock. No network, no sleeping. Its rules are pinned by
  `tests/test_fake_hq_service.py`; its file docstring lists the rules it does not enforce.
- **staged** (opt-in, otherwise a clean skip): marker `staged_hq_service`. No gate lane reaches a
  staged stack.

Operator step (a real staged run; record the result on bh-zephr, not in the test):

```sh
BH_STAGED_HQ_SERVICE=1 \
BH_STAGED_HQ_URL=<staged base url> BH_STAGED_HQ_SIGNING_KEY=<abs path of the frame key> \
BH_STAGED_HQ_PRINCIPAL=<principal> BH_STAGED_HQ_FRAME=<frame id> BH_STAGED_HQ_HOLDER=<holder> \
BH_STAGED_HQ_INSTANCE=<instance_ref> BH_STAGED_HQ_EPOCH=<committed epoch> \
[BH_STAGED_HQ_CLIENT_CERT=<path> BH_STAGED_HQ_CLIENT_KEY=<path> BH_STAGED_HQ_CA_CERT=<path>] \
[BH_STAGED_HQ_AUDIENCE=<audience> BH_STAGED_HQ_CONFIG_REVISION=<revision>] \
uv run pytest tests/test_hq_session_staged_e2e.py -m staged_hq_service
```

The variables are read by NAME; values (key and certificate paths included) are never printed. The
principal must be a provisioned, granted incarnation whose grant names the public half of the
signing key. The run posts real renews and evidence for that principal: use a staged incarnation,
never a production one. The faults it needs (the outage, the refusals, `no_current_beat`) are
answered by a client-side transport before the request reaches the service; the renew and evidence
that follow are real. The interleaving runs one fixed sequential ordering on the real service; the
exhaustive orderings and the overlap inside one renew (no cross-process lock, bh-ktd2x) run
against the fake only. Re-run no sooner than the next wall-clock second: a fresh seq state rebases
above `int(now)`, which must exceed the floor an earlier run left.

## Selective validation

Closure certification and the selective-CI policy are retired. Selective validation is defined
solely by the attest-key gate model: see
[the attest-keys single gate model ADR](design/attest-keys-single-gate-model-adr.md).

Policy: plain selective `bh work submit` and `bh work merge` is the default path for every bead.
`--override-validation` and `work.validation_bypass` are audited exceptions for a broken gate or
an incident, never a routine way past a slow or red key. Fix the key, narrow the profile, or
carry. The gate settings, the approved profile example and the rollback table are in
[ATTEST-KEYS.md](ATTEST-KEYS.md#gate-model-and-phase-profiles).

## Fence spike-merge saving on integration runs (bh-y4c4z)

Measures the effect of retiring the four fence spikes (bh-n0zj5 jbb6r, bh-3nfbn wtsrc and the
fixture shrink, bh-rdcjw sieai, bh-mclbc uhx2r) on the `-m "integration"` selection.

**Status of the evidence.** The "before" numbers are history-derived medians over 70 fence-touching
integration runs. The "after" numbers come from a **single targeted run** of the permanent
replacement files (2026-10-11, `-n 4`, `BH_DOLT_SLOTS=12`), not from five or more post-merge gate
runs. Confirmation will accrue from normal gates once the epic lands; re-run the aggregation below
then and replace the "after" column.

### Aggregation method

- Runs: every `.bh/validation/runs/run-*` whose `gate.log` header contains
  `pytest_with_report.py ... -m "integration"` and whose JUnit `<testsuite tests=...>` is at least
  200 (71 runs; 70 still contained the jbb6r spike). Unreadable or truncated XML is skipped.
- Per file, per run: the sum of `<testcase time>` over non-skipped cases whose `classname` maps to
  the file (JUnit case time includes setup and teardown, so expensive module fixtures are
  attributed to the first test that builds them). Per-file figure: the median across runs.
- Segment wall is the `<testsuite time>` attribute; total test-seconds is the sum over all
  non-skipped cases. Both are medians across runs. Parsing follows
  `scripts/refresh_test_durations.py` (bh-bpc9b).
- After: `NO_COLOR=1 BH_DOLT_SLOTS=12 ./scripts/hermetic.sh uv run --no-sync python -m pytest -q
  -p no:cacheprovider -n 4 --durations=0 tests/test_hq_sql_dolt_semantics_int.py
  tests/test_bd_branch_merge_int.py tests/test_writer_fencing_fixture_int.py
  tests/test_fence_composed_int.py tests/test_fence_trigger_canary_int.py` (29 passed, 244 s
  wall). Per-file seconds are the sum of the printed setup/call/teardown durations (cases under
  1 s are hidden by pytest, adding at most a few seconds).

### Before and after

| File | Before (s, median of 70) | After (s, one run) | Delta (s) |
| --- | ---: | ---: | ---: |
| `tests/spikes/test_bh_jbb6r_writer_partitioning_e2e_int.py` | 1,200 | 0 (retired) | -1,200 |
| `tests/spikes/test_bh_uhx2r_forward_rpc_int.py` | 668 | 0 (retired) | -668 |
| `tests/spikes/test_bh_sieai_write_guard_int.py` | 447 | 0 (retired) | -447 |
| `tests/spikes/test_bh_wtsrc_receiver_removal_liveness*.py` | 173 | 0 (retired) | -173 |
| `tests/test_writer_fencing_fixture_int.py` | 181 | 76 | -105 |
| `tests/test_fence_composed_int.py` | 504 | 559 | +54 |
| `tests/test_fence_trigger_canary_int.py` | 33 | 26 | -7 |
| `tests/test_bd_branch_merge_int.py` (new) | 0 | 30 | +30 |
| `tests/test_hq_sql_dolt_semantics_int.py` (new) | 0 | 5 | +5 |
| **Total** | **3,206** | **695** | **-2,511** |

Whole-selection baseline (71 runs): median segment wall 777 s and median 9,402 test-seconds (the
earlier 54-run baseline was 763 s and 8,487). Net saving about 2,500 test-seconds, which at the
roughly 11-way Dolt-slot-bound parallelism is an estimated 230 s (about 3.8 min) of segment wall,
an upper bound because the segment tail is set by the longest remaining files rather than by
total work. This exceeds the 1,000 test-second threshold, so no follow-up beads are needed.

Why it exceeds the ~1,100-1,300 test-second estimate: the estimate was made before
per-file medians were available, and the jbb6r and uhx2r spikes each carried 400 s-class
module-scoped fixtures that the permanent suites no longer pay. The replacement tests moved
rather than vanished (composed +54 s, bd branch merge +30 s), which is the only added cost. The
single targeted run used `-n 4` and may show contention differences versus the 16-worker gate.

## Scheduling and rewind savings on integration and stateful lanes (bh-05dza)

Measures the combined effect of longest-first ordering with work stealing (bh-bpc9b), the
rewindable cluster fixture (bh-i970d) and the fence suites moved onto it (bh-jvgj6) on the two
16-worker native lanes, against the post-bh-exqka/vcx4i main baseline.

**Status of the evidence.** Measured 2026-10-11 on a shared 32-core host. The baseline runs are
whole-gate runs and ran while other heavy work was active; the after runs were taken one at a time
with `BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400`. Integration has five after-runs and two
baseline runs. Stateful has two after-runs and two baseline runs, fewer than the five asked for,
so its figures are indicative only. The after tree is the epic container (779cb194), which
predates main's latest commits; three stateful tests fail on it for that reason (see below).

### Method

- Baseline: post-bh-exqka main gate runs under `.bh/validation/runs` whose `gate.log` shows the
  lane's `pytest_with_report.py` selection and whose rootdir is a `verify-main-*` checkout.
  Integration (`-m "integration"`, `-n 16 --dist worksteal`): `run-530250ed...` (750 s) and
  `run-7bf8e234...` (817 s, main cbac6d09). Stateful (`-m "not integration and not pants_profile"`,
  `-n 16`): `run-6dd1dd8f...` (691 s, main 25d8d223) and `run-28bbb788...` (752 s).
- After: `just test-integration-land` (five runs) and `just stateful-native` (two runs) from the
  bh-05dza worktree.
- Aggregation is the one in the bh-y4c4z section: `<testsuite time>` is wall, the sum of
  non-skipped `<testcase time>` is test-seconds, per-file figures are summed case times, and each
  figure is the median across runs. Parsing follows `scripts/refresh_test_durations.py`.
- Ideal is test-seconds divided by 16 workers. Tail is wall minus ideal, so it is the time lost to
  imperfect packing, startup and Dolt-slot waiting.

### Lane totals

| Selection class | Runs | Wall (s) | Test-seconds | Ideal (s) | Tail (s) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Integration, before | 2 | 783 (750-817) | 8,228 | 514 | 269 |
| Integration, after | 5 | 555 (551-584) | 6,503 | 406 | 149 |
| Integration delta | | -228 | -1,725 | -108 | -120 |
| Stateful, before | 2 | 722 (691-752) | 8,728 | 545 | 176 |
| Stateful, after | 2 | 622 (613-631) | 8,164 | 510 | 112 |
| Stateful delta | | -100 | -564 | -35 | -64 |

### Integration, per file (median test-seconds)

| File | Before | After | Delta |
| --- | ---: | ---: | ---: |
| `tests/test_epoch_fencing_int.py` | 1,433 | 1,249 | -183 |
| `tests/test_fence_composed_int.py` | 774 | 592 | -181 |
| `tests/test_fence_orphan_int.py` | 475 | 358 | -118 |
| `tests/test_agf_modalities.py` | 392 | 307 | -85 |
| `tests/test_storage_migrate_int.py` | 376 | 386 | +10 |
| `tests/test_onboard_server_mode_int.py` | 369 | 306 | -64 |
| `tests/test_hq_sql_provision_history_int.py` | 346 | 41 | -305 |
| `tests/test_placement_authority_int.py` | 314 | 50 | -264 |
| `tests/test_fence_cutover_int.py` | 301 | 250 | -51 |
| `tests/test_hive_forward_int.py` | 271 | 222 | -49 |
| `tests/test_failover_reclaim_int.py` | 240 | 247 | +7 |
| `tests/test_frame_release_upgrade_cli_int.py` | 231 | 195 | -37 |
| `tests/test_localloop_int.py` | 208 | 161 | -48 |
| `tests/test_cluster_rewind_int.py` (new) | 0 | 199 | +199 |

### Stateful, per file (median test-seconds)

| File | Before | After | Delta |
| --- | ---: | ---: | ---: |
| `tests/test_hq_authority_backend.py` | 1,505 | 1,687 | +182 |
| `tests/test_work.py` | 909 | 871 | -38 |
| `tests/test_contract_release.py` | 522 | 529 | +7 |
| `tests/test_wire_schemas.py` | 351 | 312 | -40 |
| `tests/test_test_closures.py` | 281 | 265 | -16 |
| `tests/test_wire_release_publish.py` | 278 | 259 | -18 |
| `tests/test_cli.py` | 217 | 205 | -12 |
| `tests/test_test_closure_certification_process.py` | 193 | 115 | -78 |

### Reading the numbers

- **Fence-touching integration: wall 12.5-13.6 min to 9.2 min** (about 3.8 min saved), and the
  tail fell from about 270 s to about 150 s (about 45%). That is most of the roughly 230 s tail
  the scheduling work targeted. The rewind fixture removed about 1,725 test-seconds, mostly from
  the provision-history, placement-authority and dolt-health suites, and the composed and orphan
  suites. The 2-3 min rewind estimate is met (the wall saving is larger, 3.8 min, because
  scheduling and rewind stack).
- **The 5-6 min target is not met.** After-wall is 9.2 min. Ideal alone is 406 s (6.8 min), so
  even perfect packing of the current work misses 6 min. Two limits remain: total work
  (`tests/test_epoch_fencing_int.py` alone is 1,249 test-seconds and was not moved onto the
  rewindable cluster) and indivisible long tests (the longest single case is about 213 s,
  `test_s5_stale_writer_is_refused_on_every_default_bd_path`, which bounds the tail from below).
- **Stateful** improved by about 100 s wall (about 14%), nearly all from scheduling (tail
  176 s to 112 s) since stateful runs no fence-heavy real-Dolt suites. It is dominated by
  `tests/test_hq_authority_backend.py` (1,687 test-seconds, with a single case near 168 s).
  Only two after-runs, so treat the 100 s as approximate.
- **Noise.** Wall differs by 67 s between the two baseline integration runs of similar trees, so
  the baseline is noisier than the after-runs; per-file medians over two runs are rough.
- **Reliability.** One of five integration after-runs failed:
  `tests/test_cluster_rewind_int.py::test_a_fencing_footprint_rewinds_to_the_bootstrap_fingerprint`
  saw a stray `/processes` entry after rewind. The failure is in the new fixture's leak guard, not
  the savings. Both stateful after-runs fail the same three tests,
  `test_xdist_worker_cap.py::test_live_integration_recipe_redistributes_unstarted_tests_with_fixed_worker_bound`,
  `test_test_closure_operational_report.py` and `test_test_closure_certification_process.py`,
  because the container tree lacks main's later changes (the generated report and the justfile
  recipe text differ from main). They are expected to clear when the container is refreshed from
  main.

### Follow-ups

- bh-t8hr4: move `tests/test_epoch_fencing_int.py` onto the rewindable cluster (the biggest
  remaining file, 1,249 test-seconds).
- bh-56wtv: shorten or split the longest integration cases, which set the tail floor.
- bh-u5mag: fix the rewind guard's intermittent stray-process failure.
- bh-88f8w: cut `tests/test_hq_authority_backend.py` on the stateful lane.

## Epoch-fencing suite on the rewindable cluster (bh-t8hr4)

**Correction to the bh-05dza reading.** `tests/test_epoch_fencing_int.py` was already on the pool:
bh-jvgj6 (2072633f) moved every cluster test to `rewound_cluster`, so the 1,249 test-seconds above
are post-migration. What stayed per test was the fence install: each test acquired a bare cluster
and ran `install_fence(cluster, "c")` itself. bh-t8hr4 pools that too. The module-level
`fenced_cluster` factory builds the cluster and installs the fence, and tests take it through
`rewound_custom`, so the fenced state is the template.

**Measured cost (probe on the shared host, two runs).** 3-frame composition: build 24-27 s, fence
install 4.0-4.5 s, restore 6.4 s. 2-frame composition: build 8-9 s, install 2.4-2.6 s, restore
0.2 s. The change saves one install per reused acquisition, about 4 s (3-frame) or 2.5 s
(2-frame).

**Why the file barely moves.** A rewind only pays off when one worker runs two tests of the same
composition. At `-n 4` the 10 cluster tests gave 5 reuses (about 18 test-seconds saved by this
change, on top of the build the pool already saved). On the 16-worker gate most tests land on
their own worker, so neither the pool nor this change saves much there. Builds are about 220 of
the file's roughly 1,050-1,250 test-seconds. The rest is the test bodies: real bd and Dolt
pushes, pulls and syncs. The levers that remain are splitting the longest cases (bh-56wtv) and
moving the pure protocol scenarios onto the in-memory fake (bh-utvyj).

**Runs** (`NO_COLOR=1 BH_DOLT_SLOTS=12 ./scripts/hermetic.sh uv run --no-sync python -m pytest -q
-p no:cacheprovider -n 4 --durations=0 tests/test_epoch_fencing_int.py`, 11 passed every time;
test-seconds are the summed setup/call/teardown durations). Load average ranged from 9 to 35
because a full gate was running, which is larger than the effect measured:

| Run | Wall (s) | Test-seconds |
| --- | ---: | ---: |
| Before (main 600596fc), unguarded, run 1 | 357 | 1,053 |
| Before (main 600596fc), unguarded, run 2 | 371 | 1,078 |
| After, `BH_CLUSTER_REWIND_GUARD=1`, run 1 | 409 | 1,211 |
| After, `BH_CLUSTER_REWIND_GUARD=1`, run 2 | 392 | 1,195 |
| After, `BH_CLUSTER_REWIND_GUARD=1`, run 3 | 351 | 1,033 |
| After, unguarded, run 1 | 399 | 1,173 |
| After, unguarded, run 2 | 416 | 1,245 |

The leak guard passed on all three guarded runs, so no test needs `cluster_destructive`.

## Protocol tests on the HQ storage port's fakes (bh-utvyj)

bh-utvyj moved the protocol scenarios that need no Dolt-only behaviour onto the HQ storage
port's in-memory fakes. Those scenarios are epoch-fencing s1, s2 and s4, the failover reclaim's
adopt-kind matrix, the sender-stall soak check and the cutover's legacy-carrier refusals. The
tests now drive the product modules. The scenario table, and what stays on real Dolt and why,
are in `docs/design/hq-storage-port-adr.md` ("Settled by `bh-utvyj`"). The new tests run in the
stateful lane, not the integration lane, and passed 50 of 50 runs at `-n 8` under load.

**Runs.** Each run used `NO_COLOR=1 BH_DOLT_SLOTS=12 ./scripts/hermetic.sh uv run --no-sync python
-m pytest -q -p no:cacheprovider -n 4 --durations=0` with JUnit on the four touched integration
files: `tests/test_epoch_fencing_int.py`, `tests/test_failover_reclaim_int.py`,
`tests/test_fence_composed_int.py` and `tests/test_fence_cutover_int.py`. Test-seconds are the
summed JUnit case times. "Before" is the container base (755d8dd7) and "after" is this branch.
The two runs went back to back on the shared host, with other developers' work running (load
15-28):

| File | Cases before / after | Test-seconds before | Test-seconds after |
| --- | ---: | ---: | ---: |
| `test_epoch_fencing_int.py` | 41 / 38 | 1,265.5 | 1,111.3 |
| `test_failover_reclaim_int.py` | 6 / 1 | 161.5 | 40.4 |
| `test_fence_composed_int.py` | 8 / 7 | 525.5 | 524.0 |
| `test_fence_cutover_int.py` | 5 / 5 | 238.0 | 238.6 |
| **Total** | 60 / 51 | **2,190.5** | **1,914.2** |
| Wall (s) | | 562 | 485 |

**Reading the numbers.**

- The removed cases cost 343-354 test-seconds over two before-runs. The touched files fell by
  276 test-seconds (-13%) and 78 s of wall at `-n 4`.
- The kept cases absorbed the difference, about 77 test-seconds. A cluster build is charged
  to the first case that acquires its composition on a worker. With fewer cases per
  composition, more of the kept cases pay a build.
- The cutover file barely moves. Its C1 case keeps the unpublished-work refusal on the same
  cluster: 6.2 s before and 4.5 s after.
- The replacement tests cost about 6 test-seconds in total, mostly the reclaim cases' real git
  backup remote.
- An earlier pair of runs had this branch's own `-n 8` fake loop running alongside the "after"
  run, and is not used. Without that run's slowdown, its removed cases summed to 343
  test-seconds.
- This is well short of the ~2,375 test-seconds the survey estimated. Most of that estimate
  needs Dolt-only capabilities or the guard triggers: the fixed-seed product interleavings,
  `fence_orphan`, the rest of `fence_cutover`, `hive_forward`, and onboarding's busy-port
  refusals. The ADR section above lists why each one stays on real Dolt. bh-l2m59 measures
  the lane-level effect.

## Storage-port migration saving and isolation outcomes (bh-l2m59)

Measures the lane-level effect of the HQ storage port epic (bh-xxkf7) and records which protocol
families the in-memory fake now covers.

**Headline.** The migration moved test-seconds off real Dolt but did **not** shorten either
16-worker lane beyond run-to-run noise. The integration lane lost about 80 test-seconds (1%)
and about 5 s of wall. The stateful lane lost about 80 test-seconds and about 7 s of wall. The
3 to 3.5 minute saving on fence-touching integration runs is **not confirmed**. The measured
saving is smaller than the noise, and the lane is bound by something the migration did not move
(see "Reading the numbers"). `just hq-storage-check` improved as claimed.

**Status of the evidence.** Measured 2026-10-12 on the shared 32-core host with other
developers' lane runs taking turns (load average 6 to 18 at start). Two runs per cell. Baseline
is main at the merge-base, 97e0ca68, in a scratch checkout. After is the epic container
(99c97705, which equals the baseline plus every storage-port child). Settings:
`BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400 BH_TEST_SCHEDULE_TELEMETRY=1`, `-n 16 --dist
worksteal`, JUnit through `BH_TEST_REPORT_DIR`. Aggregation is the one in the bh-y4c4z section.
Two further container integration runs without JUnit finished in 472 s and 442 s wall, so they
agree. Operator-supplied reference from the latest green main gates (b284705a): stateful 597 s,
integration 492 s wall, which sit inside the baseline range below.

### Lane totals

| Selection class | Runs | Wall (s) | Test-seconds | Cases | Failed |
| --- | ---: | ---: | ---: | ---: | ---: |
| Integration, main 97e0ca68 | 2 | 460 (451-468) | 6,422 (6,405-6,438) | 275 | 0, 1 |
| Integration, container | 2 | 455 (450-459) | 6,340 (6,262-6,417) | 258 | 1, 0 |
| Integration delta | | -5 | -82 | -17 | |
| Stateful, main 97e0ca68 | 2 | 588 (584-593) | 7,795 (7,771-7,819) | 10,744 | 3, 3 |
| Stateful, container | 2 | 581 (564-599) | 7,712 (7,707-7,716) | 11,634 | 66, 66 |
| Stateful delta | | -7 | -83 | +890 | |

A third container stateful run (1,097 s wall, 74 failed) overlapped another developer's heavy
work and is excluded.

- **Integration failures are flakes.** The baseline's one failure and the container's one
  failure were each a single case that passed in the other run; the container's was
  `tests/test_writer_fencing_fixture_int.py::test_fixture_starts_partitions_kills_and_orders_barriers_on_one_cluster`.
- **Stateful failures differ by tree.** Main fails 3 cases in both runs. The container fails 66
  in both, 44 of them in `tests/test_test_closure_certification.py`. The closure and registry
  tests (`test_root_composition_tests.py`, `test_test_closure_*`, `test_test_impact_selector.py`)
  see the new packages' tests without a `PACKAGE_TESTS` entry. Escalated as hq-ahjz.
  `just root-composition-validate` fails on the container for the same reason, so
  `just stateful-native` cannot start there until the registry is fixed; the stateful runs
  above invoked the recipe's pytest command directly. The 890 extra stateful cases are the
  storage-port children's tests, including the fake-backed protocol tests.

### Reading the numbers

- **The saving is real in test-seconds and invisible in wall.** The four files bh-utvyj
  touched fell 276 test-seconds in the targeted run (see the bh-utvyj section). In the full
  lane the net is only -82, because the kept cases pay builds the removed cases used to
  share (composed +66, orphan +36, cutover +27) and other suites moved a little either way.
- **The lane is not work-bound.** Integration wall is 450 to 470 s while ideal
  (test-seconds / 16) is about 400 s, and the schedule telemetry reports 300 to 380 s of
  Dolt-slot wait and a tail dominated by a few long files. Removing 80 test-seconds of 6,400
  moves ideal by 5 s, which is what the wall shows.
- **The main baseline already contains the earlier wins.** The 9.2 to 13 minute integration
  figures in the bh-y4c4z and bh-05dza sections predate the rewind pool and the quick-win beads.
  Main's integration wall is now about 7.7 minutes, so the "3 to 3.5 minutes on fence-touching
  runs" had little left to take.
- **Largest remaining integration files (container, test-seconds).**
  `tests/test_epoch_fencing_int.py` 1,327, `tests/test_fence_composed_int.py` 643,
  `tests/test_fence_orphan_int.py` 384, `tests/test_fence_cutover_int.py` 251. These are the
  files whose cases need real Dolt (below), so further lane time needs either a faster Dolt
  path or a fake extension.
- **Per-file movement (mean of two runs, test-seconds, main to container).** Failover reclaim
  152 to 45 (-107), epoch fencing 1,406 to 1,327 (-79), HQ SQL config 68 to 11 (-57),
  placement authority 123 to 89 (-33), composed 577 to 643 (+66), orphan 348 to 384 (+36).
- **`just hq-storage-check`** (bh-xxkf7.3): the fake-against-Dolt state machine fell from about
  130 s at four workers to about 4 s (the derandomized smoke). The whole pytest run now takes
  6.8 s (270 passed, 2 skipped) and the recipe 17 s including ruff and the package sync.

### Isolation outcomes

Fake-backed in the unit and stateful lane (the port's in-memory fake, driving product modules):

| Protocol family | Fake-backed coverage | Source |
| --- | --- | --- |
| Placement CAS and director placement | `hq_sql_placement` over `PlacementStore` | bh-sqfvq, bh-xxkf7.4 |
| Config publication and ambiguous-commit recovery | `hq_sql_config` publish and recovery | bh-x7xtc |
| Runtime, session staleness, receiver and operator reads | `hq_sql_runtime`, `hq_sql_session` over an injected clock | bh-xnn5p |
| Typed fence bump and adopt | `fence_data`, `writer_adopt` | bh-jhgum, bh-xxkf7.4 |
| Epoch fencing s1 (planned handoff), s2 (handoff mid-push), s4 (placement race) | `tests/test_epoch_fencing_protocol.py` | bh-utvyj |
| Failover reclaim: planned handoff, director-placed cause matrix | `tests/test_failover_reclaim_protocol.py` | bh-utvyj |
| Sender stall (Φ3, O4) | `tests/test_sender_stall_protocol.py` | bh-utvyj |
| Cutover C1 legacy-carrier refusals | `tests/test_fence_cutover.py` | bh-utvyj |
| Port contract itself, fake against fake | `just hq-storage-check` state machine, 25 x 20 | bh-xxkf7.3 |

Staying on real Dolt, with the reason (all in `docs/design/hq-storage-port-adr.md`, "Settled by
`bh-utvyj`"):

| Family | Reason |
| --- | --- |
| Epoch fencing s3, s5, s6, the force paths, marks growth, the `file://` push CAS | Guard-trigger refusals, bd's settle gate and sync refusals, bd server-mode staging |
| `fence_orphan` divert and orphan merge | Needs `DoltHistory` and `DoltMerge`; reimplementing Dolt's merge semantics is rejected |
| `fence_composed` fixed-seed interleavings | Trigger refusals, cutover status, unprovisioned-replica DDL |
| `fence_cutover` C3 to C6 and R1 to R5 | `FenceNode` fence DDL and identity (`install`, `provision_ident`, `uninstall`, `guard_report`) |
| `hive_forward` claim races and refused forwards | Real MySQL logins and grants on a TLS server (`DoltAccounts`) |
| Onboarding busy-port refusals | What a real `bd` leaves behind; no storage port in the path |
| Dolt-only capabilities (`DoltHistory`, `DoltMerge`, `DoltAccounts`) in general | By design the fake does not implement them |

### Remaining raw SQL outside `beadhive-hq-storage-dolt`

The target of zero in the `hq_sql_*` and `fence_*` consumers is **not met**. A grep of
`.execute(` under `src/beadhive` (2026-10-12) finds, for the storage consumers:

| Module | `.execute(` sites | What it is |
| --- | ---: | --- |
| `hq_sql_config.py` | 34 | Initial seeding, inspection, publication preflight (ADR: "Not done here") |
| `hq_sql_session_provision.py` | 8 | Frame session provisioning on the operator's own cursor and transaction |
| `fence_data.py` | 6 | `BdServerEngine`, including its own `DOLT_RESET` (keeps the forwarder quiesce first) |
| `hive_forward.py` | 2 | Account and grant statements |
| `hq_placement_ops.py` | 2 | Account and principal-registry listing |
| `hq_sql_runtime.py`, `hq_storage_composition.py` | 1 each | A cursor wrapper and the adapter passthrough |

`hq_sql_runtime_schema.py` (operator DDL) and `fence_schema.py` still hold DDL strings.
`fence_audit` and `fence_orphan` hold none. The adapter package holds about 110 sites. The
string-level `FakeConnection` and `FakeCursor` classes (the ADR's second complaint) remain in
eight test files: `test_hq_config_head_tolerance.py`, `test_hq_authority_fleet_mode.py`,
`test_hq_sql_signed_liveness.py`, `test_hq_signed_hive_lease.py`,
`test_hq_authority_trusted.py`, `test_hq_sql_inbox_retention.py`, `test_hq_sql_session.py` and
`tests/harness/config_tolerance.py`. Follow-up: bh-oueud.

### What's left: capabilities a future fake extension would need

A decision for the operator, not work to start. None of it is justified by lane time alone,
given the measurement above.

1. **Guard-trigger refusals** (`GUARD_REFUSAL`, `bh_local_ident`): the fake admits writes
   through a test control instead of refusing them. This unlocks epoch fencing s3, s5, s6 and
   the fixed-seed composed interleavings, the largest remaining files (about 2,000 test-seconds).
2. **A merge and branch model** (`DoltHistory`, `DoltMerge`): branch refs, `publish_branch`,
   `preview_conflicts`, `merge_restamping`, `reset_hard`. Unlocks `fence_orphan` (384). The ADR
   rejects reimplementing Dolt's merge semantics, so this is a decision to reverse, not an
   addition.
3. **Fence DDL and identity** (`install`, `provision_ident`, `uninstall`, `guard_report`) on
   `FenceNode`. Unlocks `fence_cutover` C3 to C6 and R1 to R5 (251).
4. **Accounts and grants** (`DoltAccounts`): MySQL logins on a TLS server. Unlocks
   `hive_forward` claim races. Faking a login mostly tests the fake.
5. **A bd engine model**: settle gate, sync refusals, server-mode staging. Out of scope for an
   HQ storage fake; these are bd behaviours.
6. **Retire the string-level cursor fakes** in the eight test files above once the remaining
   raw SQL moves behind the port (bh-oueud).

Cheaper levers for the integration wall, found by this measurement: the lane is Dolt-slot and
tail bound, so splitting the longest cases (bh-56wtv) or pooling cluster builds across more of
the kept cases is likely to pay more than moving a further 80 test-seconds to the fake.

## Dolt slot throttle and worksteal packing on the integration lane (bh-xqtp8)

**Question.** bh-56wtv's longest-first simulation predicted an integration-lane wall of total
work / 16, about 415-435 s. Green gates took 513-593 s. The hypothesis was that
`BH_DOLT_SLOTS=12` with 16 xdist workers makes workers queue for Dolt servers, or that slots are
held longer than needed.

**Answer.** The slots are not the main cause. Most of the gap is a scheduling defect: the xdist
`worksteal` scheduler defeats longest-first ordering, so long tests start late and most workers sit
idle for the last ~100 s. Two smaller costs are outside JUnit entirely: per-worker collection and
the Dolt-slot capacity bound. Packing worksteal's initial chunks fixes the tail. Measured wall:
**575-580 s before, 503-504 s after**.

### Instrumentation

`BH_TEST_SCHEDULE_TELEMETRY=1` (off by default, `tests/harness/schedule_telemetry.py`) records:

- each test's worker, start, end and setup/call/teardown time;
- each `dolt_server_slot` acquisition: queue wait, hold, and where in the test it was taken and
  released;
- each worker's collection time, idle gaps and idle tail;
- a host sample every 5 s: load average, MemAvailable, and live `dolt` processes in the fence.

The summary is written next to the JUnit report as `<report>.schedule.json`, and a one-line digest
is printed in the terminal summary. `scripts/benchmark_xdist.py` already reads the same slot events
via `BH_DOLT_SLOT_EVENTS`. Those events now also carry the worker id.

**Historical JUnit data.** This covers 18 green `-n 16 --dist worksteal -m "integration"` runs in
`.bh/validation/runs` (2026-10-10 to 2026-10-11). The gap between wall and JUnit test-seconds / 16
was 188 s median (range 122-274 s). JUnit cannot explain the gap, for three reasons:

- The slot wait is inside the test time, because the slot fixture runs in setup.
- Worker collection is outside every test.
- Idle workers record nothing.

### What the telemetry showed (baseline, main dff07a5a)

| Component | Per worker | Lane cost | Note |
| --- | ---: | ---: | --- |
| Collection before the first test | 21-44 s | 21-44 s of wall | Each worker imports all 581 test modules (11,851 items) to keep 279. Serial collection is 15 s; the rest is contention. |
| Idle tail after a worker's last test | 100-126 s mean | ~110-125 s of wall | Long tests start at 340-460 s on a few workers while the rest are done. |
| Dolt slot wait | 8-9 s median, 115-117 s max | 400-550 test-seconds | Concentrated on workers that reach a slot test while 12 long holders run. Saturated (all 12 held, someone queued) for only 176-201 s. |
| Slot released before test end | — | 1.7 s total | Slots are taken at test start and released at teardown end. Teardown of all holders sums to 39 s. |

**Why the tail happens.** On its first `schedule()`, worksteal hands worker *i* a contiguous chunk
of `len(pending) // (workers - i)` items. With longest-first order, one worker gets the 17 longest
tests. Others steal the tail half of its queue by count, not by duration. The long tests they steal
then start late on another worker. A discrete-event simulation of that scheduler with measured
durations reproduces the baseline wall: 536 s of test phase + 44 s of collection = 580 s.

**Why the cap does not explain the gap.** 202 of 279 tests hold a slot (the `dolt_server` marker
or a `rewound_*` fixture). That accounts for 75% of the work. Slot-holding work divided by 12 slots
is 431-438 s, close to total / 16 (396-403 s without slot wait). So with perfect packing the cap
costs at most ~35 s. The 150 s gap was mostly the tail.

### Candidates, one at a time

| Candidate | Result |
| --- | --- |
| Release slots earlier on teardown | **No-op.** Slots are released 1.7 s before test end in total. Nothing to move. |
| Pool-aware accounting for rewindable clusters | **Already true.** `ClusterPool.release` parks (stops) the cluster under the slot, so an idle pooled cluster holds no slot. Hold time equals test duration, with no hold outside a test. |
| Server sharing or pre-warming | **Not pursued.** Hold time is the test body (real bd and Dolt operations). Builds are a minor share (bh-t8hr4), and the pool already reuses them per worker. |
| Worksteal packing (`BH_TEST_WORKSTEAL_PACK=1`) | **Adopted for the integration land lane.** See below. Tail drops from 100-126 s to 29-34 s per worker. Wall drops by 72-77 s. |
| A different cap | **Not changed.** CPU has no headroom (see below). After packing, the slot bound (hold / 12 = 453-460 s) is only 7-40 s above the CPU ideal. |

**Packing** (`tests/harness/duration_order.py::pack` and `tests/harness/worksteal_pack.py`) lays out
the selected items as worksteal's exact initial chunks:

- Each chunk is a longest-processing-time bin of predicted work, from `test_durations.json`, which
  was refreshed from the 269 recent 16-worker lane reports.
- Within a chunk, tests run longest first, so a steal takes only short tests.
- With `BH_DOLT_SLOTS` < workers, slot-holding tests are binned onto `slots` chunks and slot-free
  tests onto the rest.

It runs `trylast` so that it orders the post-`-m` selection. xdist resets `config.option.dist` to
`"no"` on workers, so the controller exports its `--dist` as `BH_TEST_XDIST_DIST`. The first
"packed" run (`pack1` below) was silently a plain longest-first run because of this. It is opt-in
everywhere, and `test-integration-land` turns it on (`BH_TEST_WORKSTEAL_PACK=0 just
test-integration-land` turns it off). The stateful lane was measured and packed later; see the
bh-ey9wj section below.

### Runs

Every run: `NO_COLOR=1 BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400 BH_TEST_SCHEDULE_TELEMETRY=1
BH_TEST_REPORT_DIR=<dir> uv run python scripts/test-watchdog.py --timeout 2400 --
./scripts/hermetic.sh uv run python scripts/pytest_with_report.py -n 16 tests --dist worksteal -m
"integration"`, one lane at a time, on a shared 32-core / 47 GB host. Two other developers were
running `-n 4` Dolt tests. The runs differ as follows:

- Baselines set `BH_TEST_DURATIONS_FILE` to main's durations file. `base1` used main's file
  in-tree.
- `pack2` set `BH_TEST_WORKSTEAL_PACK=1`.
- `pack3` ran `just test-integration-land` itself.

All runs: 275 passed, 4 skipped, no failures.

| Run | Order | Load at start | Wall (s) | Busy / 16 (s) | Collection (s) | Tail per worker (s) | Slot wait total (s) | Slot wait per worker, median / max (s) | Slot hold total (s) | Slot hold per worker, median (min-max) (s) | Mean slots held | Load median / max | Min MemAvailable (GB) | Max `dolt` procs |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| base1 | main | 8.3 | 580 | 436 | 44 | 100 | 547 | 8 / 115 | 5,257 | 371 (94-534) | 9.8 | 27 / 36 | 15.1 | 21 |
| base2 | main | 26.2 | 575 | 428 | 21 | 126 | 401 | 9 / 117 | 5,234 | 355 (97-487) | 9.5 | 30 / 40 | 15.3 | 18 |
| pack1 | longest-first, refreshed durations (packing inert, see above) | 8.5 | 548 | 420 | 21 | 107 | 381 | 7 / 120 | 5,168 | 320 (102-497) | 9.9 | 27 / 35 | 15.5 | 21 |
| pack2 | packed | 14.7 | **504** | 453 | 22 | 29 | 507 | 17 / 126 | 5,521 | 408 (1-469) | 11.5 | 30 / 44 | 14.4 | 23 |
| pack3 | packed, via `just` | 20.0 | **503** | 447 | 22 | 34 | 541 | 34 / 101 | 5,440 | 389 (60-464) | 11.4 | 26 / 37 | 15.5 | 22 |

### Reading the numbers

- **Before and after.** Wall goes from 575-580 s to 503-504 s (-13%). The gap to busy / 16 falls
  from 144-147 s to 51-56 s, which closes about 63% of it.
  - Refreshing the durations alone (`pack1`) is worth about 30 s.
  - Packing is worth the rest.
- **What remains.** About 22 s of collection, ~30 s of tail, and the slot bound. Packed runs keep
  11.4-11.5 of 12 slots busy, so the lane is now slot-bound. Hold / 12 (453-460 s) + collection
  (22 s) ≈ 475-482 s, against 503 s measured.
  - Busy time rose 3-5%: more concurrent Dolt work is slightly slower per test.
- **Cap headroom.** Memory has room: at least 14.4 GB available, and at most 23 `dolt` processes
  in the fence. CPU does not: load median is 26-30 and peak is 36-44 on 32 cores, and that
  includes the other developers' work. A higher cap would add Dolt servers to an oversubscribed
  CPU. That is the condition behind load-induced timeouts like bh-u5b0e. It would also buy at most
  the 7-40 s between the slot bound and the CPU ideal. So `BH_DOLT_SLOTS=12` stays.
- **Flakes.** All five lanes were green, including both packed runs at the higher slot occupancy.
  bh-u5b0e is a stateful-lane test and is untouched by this change.
- **Next lever.** Collection, at 21-44 s per run. Each worker imports the whole suite to select
  ~2% of it. A safe pre-filter for marker-selected lanes would recover most of that.

## Worksteal packing on the stateful lane (bh-ey9wj)

**Question.** Does bh-xqtp8's packing also pay on the stateful lane (`just stateful-native`:
`-n 16 --dist worksteal -m "not integration and not pants_profile"`, about 10,760 tests)?

**Answer.** Yes, once packing stops confining slot-free work. Measured wall: **596-622 s before,
526-531 s after** (-12 to -15%). The idle tail falls from ~90 s to ~12 s per worker. No new
failures. `stateful-native` now packs by default, like `test-integration-land`.

### The stateful lane holds almost no Dolt slots

Baseline telemetry shows a different shape from the integration lane:

- Slot holds total 2 s per run, and at most 4 of 12 slots are ever held. They come from
  `tests/test_dolt_server_slots.py`, which exercises the slot primitive itself. No stateful test
  carries the `dolt_server` marker or requests a `rewound_*` fixture.
- The tail is the plain worksteal defect. Longest-first order handed one worker (gw1) the five
  longest tests: 143, 132, 128, 103 and 71 s. That worker ran until 620 s, while 14 of
  the other 15 finished between 493 and 568 s.

**The bh-xqtp8 packing could not be enabled as it was.** Its slot split applied whenever
`BH_DOLT_SLOTS` < workers, even if nothing in the selection held a slot. Every slot-free test
preferred the `workers - slots` slot-free chunks, so those 4 chunks took the ~2,700 longest of
the 10,760 tests. Measured on the stateful selection with the refreshed durations, that gives
predicted chunk loads of **1,749 s on four workers and 32 s on twelve**.

`duration_order.pack` now bins in two phases:

1. Slot-holding tests go first, onto the first `slots` chunks only.
2. Slot-free tests then go to whichever chunk is least loaded, which fills the slot-free chunks
   first.

With no slot-holding test in the selection there is no split. On the stateful lane, every chunk
is predicted at 461 s. On the integration selection, the new order is identical to the bh-xqtp8
order with the checked-in durations: all 279 positions match, and the loads are still 366 s on
the 12 slot chunks and 296 s on the 4 others.

### Durations refresh

The stateful predictions were stale. For example, bh-1ikc0 cut the pooled fence-cluster rewind
from ~6.9 s to ~0.8 s per test. `tests/harness/test_durations.json` was regenerated with
`scripts/refresh_test_durations.py` in two parts:

- **Stateful keys** (1,638 at least 0.5 s): from the two baseline lanes below, at 97e0ca68.
- **Every other key** (375): from the 234 non-stateful validation reports in
  `.bh/validation/runs` since 2026-10-10. A test that also ran in the stateful lane takes its
  stateful value.

### Runs

Every run used the gate's settings: `NO_COLOR=1 BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400
BH_TEST_SCHEDULE_TELEMETRY=1 BH_TEST_REPORT_DIR=<dir> just stateful-native`. Runs were one lane at
a time on the shared 32-core / 47 GB host, taking turns with another developer's lanes. The runs
differ as follows:

- `base1` and `base2` ran on main 97e0ca68 with `BH_TEST_WORKSTEAL_PACK=0`.
- `pack2` ran with the two-phase packing and refreshed durations, with `BH_TEST_WORKSTEAL_PACK=1`.
- `pack3` ran the final recipe with packing on by default (no override).

Wall is the pytest session from the telemetry. The recipe's prerequisites add ~30 s on top.

| Run | Order | Load at start | Wall (s) | Busy / 16 (s) | Collection (s) | Tail per worker, mean (s) | Worker busy, min-max (s) | Last test ends, min-max (s) | Slot wait total (s) | Peak slots held | Load median / max | Min MemAvailable (GB) | Result |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| base1 | main, longest-first | 4.1 | 622 | 489 | 43 | 90 | 449-576 | 493-620 | 0 | 4 | 18 / 21 | 9.8 | 10,744 passed, 15 skipped |
| base2 | main, longest-first | 14.9 | 596 | 486 | 19 | 91 | 447-575 | 466-594 | 0 | 4 | 19 / 20 | 9.6 | 10,745 passed, 15 skipped |
| pack2 | packed, refreshed durations | 5.5 | **531** | 499 | 19 | 12 | 498-508 | 518-527 | 4 | 5 | 20 / 23 | 12.8 | 10,745 passed, 15 skipped |
| pack3 | packed, via `just` default | 6.4 | **526** | 495 | 19 | 12 | 494-504 | 514-523 | 4 | 4 | 19 / 21 | 12.4 | 10,745 passed, 15 skipped |

A further packed run (`pack1`) is excluded. It started in the same minute as another developer's
stateful lane, so 32 workers shared the host. Load peaked at 305 and MemAvailable fell to 1.5 GB.
It took 1,102 s, with 12 failures and 3 errors, all timeouts and subprocess deadlines under that
load. Among them was
`test_hq_authority_backend.py::test_real_frame_signed_hive_lease_adopt_renew_and_cordoned_release`,
the bh-u5b0e load-timeout family. Even so, its tail was 16 s per worker.

### Reading the numbers

- **Before and after.** Wall goes from 596-622 s to 526-531 s. The gap to busy / 16 falls from
  110-133 s to 31-32 s. Worker busy time now spans 10 s, where it spanned 127-128 s before.
- **What remains.** Collection takes ~19 s, and base1's 43 s was a cold first run. The tail is
  ~12 s. Busy time rose about 2% (busy / 16 from 486-489 s to 495-499 s), the same effect as on
  the integration lane: more tests run concurrently from the start.
- **Load.** Packed runs show the same load (median 19-20, max 21-23) as the baselines, and more
  memory headroom. The slot cap is not involved: peak 4-5 of 12.
- **Flakes.** The four clean runs had no failure. bh-u5b0e recurred only in the overloaded
  `pack1`, and it stays open.
- **Next lever.** The longest single test (143 s) is now well under the 495 s per-worker share.
  The floor is busy / 16 plus collection, so the remaining wins are shorter tests and faster
  collection, not scheduling.

## Worksteal packing on the root-composition lane (bh-ju8vk)

**Question.** bh-xxkf7.7 registered the `beadhive-hq-storage` and `beadhive-hq-storage-dolt` root
dependents in `PACKAGE_TESTS`, as `just root-composition-validate` requires. On main 9e35ee77,
`just root-composition-native` went from about 815 tests and 55-60 s to 1,217 tests and 793 s.
Why, and which lanes run those files now?

**Answer.** The recipe ran `pytest -n 16` with xdist's default `--dist load`. The collection is
sorted longest-first (`tests/harness/duration_order.py`). `load` then hands each worker a
contiguous slice of that order, so worker 1 got the ~19 slowest tests, the Dolt `_int` files,
and ran them back to back. Their durations add up to roughly 770 s, which is the 793 s wall. The
recipe now packs like `stateful-native` and `test-integration-land`
(`BH_TEST_WORKSTEAL_PACK={{worksteal_pack}}`, `--dist {{test_dist}}`). The collection is unchanged
and only the schedule differs. Measured wall: **793 s before, 160 s after**.

### Lane membership, before and after

Node ids came from `pytest --collect-only -q` with each lane's exact selection, on 9e35ee77 and
on this branch. The four sets are byte-identical before and after.

| Lane | Selection | Items |
| --- | --- | ---: |
| `stateful-native` | `tests -m "not integration and not pants_profile"` minus every root-composition file (`--ignore`) | 10,468 |
| `root-composition-native` | the registered root-composition files, `-m "not integration"` (bh-s6yhj; was no filter, 1,217) | 1,185 |
| `test-integration-land` | `tests -m integration` | 262 |
| whole tree | `tests` | 11,914 |

- `stateful-native` and `root-composition-native` are disjoint. A file in `PACKAGE_TESTS` leaves
  the stateful lane entirely.
- `test-integration-land` takes no `--ignore`. Before bh-s6yhj the 34 integration-marked
  root-composition tests ran in both `root-composition-native` and `test-integration-land` under
  `check-all`. Since bh-s6yhj (decision bh-2znxs, option 3) `root-composition-native` filters
  `-m "not integration"`, so they run once, in `test-integration-land`. The integration attest
  key's selectors add `packages/beadhive-hq-storage/*` and `packages/beadhive-hq-storage-dolt/*`
  (HQ catalog publish) so an hq-storage-only change still selects them. They are:
  `test_fence_composed_int` (7), `test_fence_data_int` (12), `test_fence_orphan_int` (11),
  `test_writer_adopt_int` (3) and one `tests/contracts/test_hq_storage_composition.py` test.
- The union of the three lanes is the whole tree. The Pants-engine test that once sat outside it
  is gone with Pants (bh-4aol6w, bh-58c0wv).
- `check-native` (`just check`) runs `root-composition-native` but not the integration lane, so
  since bh-s6yhj it no longer runs these 34 Dolt integration tests; `check-all-native` does.

### Runs

Both runs used `NO_COLOR=1 BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400`, one lane at a time on
the shared host. Wall is the pytest session time.

| Lane | Before (main 9e35ee77, `check-all` log) | After (packed) | Result after |
| --- | ---: | ---: | --- |
| `root-composition-native` | 793 s (1,215 passed, 1 skipped, 1 failed: bh-fdrnq) | **160 s** (176 s with the recipe's prerequisites) | 1,216 passed, 1 skipped |
| `test-integration-land` | not reached: the gate stopped at root composition | **543 s** (547 s with the recipe's prerequisites) | 258 passed, 4 skipped |

`test-integration-land` has no recipe change. Its row confirms the shared Dolt files still pass
there.

### Reading the numbers

- **Floor.** The longest single test, `test_multi_executor_forwarding_survives_primary_failover_with_backup_reclaim`
  (127-146 s), sets the lane's floor. Scheduling cannot bring the lane back to ~60 s while the
  `_int` files run in it.
- **The remaining cost is duplication.** It is a policy question and stays open. Each option
  changes a contract:
  1. Filter `root-composition-native` to `-m "not integration"` and keep the 34 in a
     root-composition-only leaf. That leaf would be in `attest-root-composition` but not in
     `check-all-native`, which breaks `check-attest-catalog`'s rule that the attest keys
     partition the native gate.
  2. Leave them only in root composition, and pass `--ignore` for those files to
     `test-integration-land`. That breaks the complete-integration-collection rule
     (`tests/test_workspace_native_gate.py`). It also stops the `integration` key from running
     them on changes that do not select `root-composition`.
  3. Filter `root-composition-native` to `-m "not integration"` and drop nothing else. A
     package-only hq-storage change would then no longer run the Dolt root dependents, which
     is the selective coverage bh-xxkf7.7 added.

## Collection pre-filter on marker-selected lanes (bh-l1jje)

**Question.** Every xdist worker imports and collects the whole suite before its first test.
That takes 21-44 s per worker per lane (bh-xqtp8), and JUnit does not show it. Can a safe
pre-filter skip the test files that a lane's `-m` expression fully deselects?

**Answer.** Yes on the integration lane: per-worker collection drops from **18.6-19.5 s to
7.1-7.2 s**, about 12 s off the start of every worker. The stateful lane keeps 530 of 581 files,
so the gain there is within noise (17.8-25.0 s before, 18.3-18.6 s after). The selected node ids
are identical with and without the pre-filter on both lanes.

### Design

`tests/harness/collection_prefilter.py` is a pytest plugin that is off unless
`BH_TEST_PREFILTER=1`. `test-integration-land` and `stateful-native` turn it on, and
`BH_TEST_PREFILTER=0` turns it off for one run.

- **Index.** The checked-in `tests/harness/collection_index.json` lists, for each test file, the
  distinct marker-name sets of its items. These are read after every
  `pytest_collection_modifyitems` hook has run. `just collection-index-refresh` rewrites it from
  one full, serial, fenced collection.
- **Skip set.** The xdist controller evaluates the `-m` expression with pytest's own expression
  parser against each file's marker sets. It hands the files with no matching item to every
  worker (`pytest_configure_node`). Workers skip them in `pytest_ignore_collect`. Everything else
  about collection stays the same: the `tests` argument, the directory walk, conftests, hooks and
  `--ignore`. An early prototype that passed explicit file paths instead was *slower*: 10 s on
  the integration lane and 42 s on the stateful lane, against 15 s for a full serial collection.
  With explicit paths, pytest re-walks the parent directory and re-checks every `--ignore` for
  each argument.
- **Safety.** A file is skipped only if all of these hold:
  - The global digest matches. It covers every tests-local pytest plugin module and conftest,
    with their tests-local import closures, plus the collection ini values, the pytest and
    Python versions, and the installed `pytest11` plugins.
  - The file's own digest matches. It covers the file and its tests-local import closure, so a
    marker imported from a harness module is covered.
  - The file had at least one item when it was indexed.
  - No recorded marker set matches the expression.

  When something does not match, the plugin falls back:
  - A global mismatch, or an unreadable or wrong-version index, falls back to full collection
    for the whole run. The pytest header says `FALLBACK to full collection: <reason>`.
  - A changed or new test file is simply collected.
  - An expression with marker keyword arguments falls back, because the index records names
    only.
  - `-k`, `--deselect` and the perf filter only remove more items, so they cannot make a skipped
    file necessary.
- **Proof.** `tests/test_collection_prefilter.py` runs real pytest subprocesses over a small
  project. Each module logs its import. The tests show:
  - files are skipped, and xdist workers receive the same skip set;
  - a changed conftest or ini, a corrupt, missing or old-version index, and a keyword-argument
    expression each fall back to full collection;
  - a changed file, or a file whose imported helper changed its marker, is collected and its
    new test is selected;
  - a file with no items at index time is always collected.
- **Staleness costs time, never a test.** Since 2026-10-01, 19 of 85 merges to main (about one
  in five) touched a module in the global closure. That closure is `conftest.py`, `stateful_fixtures.py`
  and the harness modules they import, such as `world`, `composed_fence` and `writer_fencing`.
  After such a merge, lanes collect everything until someone runs `just
  collection-index-refresh`. There is deliberately no freshness test: two fresh branches can
  merge into a stale combination, and such a test would then turn main red. The index is not
  cached on the host either. A writable cache inside the fence could be poisoned into skipping
  a selected test, while the checked-in index is reviewed.
- **Interpreter pin.** The global digest includes the Python minor version, because a test file
  could pick its markers by version (`sys.version_info`) without its content changing. The index
  therefore matches only the interpreter it was recorded under. That is the gate's: the main
  clone's `just check-all` runs Python 3.12 (`./scripts/hermetic.sh uv run --no-sync python -V`),
  so the index is recorded under 3.12. `.python-version` (3.12, agreeing with `.mise.toml` and
  `requires-python`) makes `uv` pick 3.12 for every checkout, so bead worktrees and the gate
  resolve the same minor under `./scripts/hermetic.sh uv run`; `tests/test_python_pin.py` fails
  if they drift. A worktree whose `.venv` predates the pin: run `uv sync` once to rebuild it.
  When the gate's interpreter changes minor version, every lane falls back until someone runs
  `just collection-index-refresh` under the new interpreter and commits the index. bh-tmrmr
  changes the pin in `.python-version`, `.mise.toml` and this index together.
- **Order.** The selected *set* is identical. Without worksteal packing, the relative order
  can differ, because `stateful_fixtures`' Dolt interleave slices the whole collection. With
  packing, the default on both lanes, the order is rebuilt from the selection either way.

### Runs

Every run: `NO_COLOR=1 BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400 BH_TEST_SCHEDULE_TELEMETRY=1
BH_TEST_REPORT_DIR=<dir> BH_TEST_PREFILTER=<0|1> just <recipe>`, one lane at a time, on the
shared 32-core host, at 5c2312db. Collection is each worker's `worker_collected` time from the
telemetry (median, then max). Node ids are the JUnit `classname::name` sets.

| Run | Lane | Pre-filter | Load at start | Wall (s) | Busy / 16 (s) | Collection, median / max (s) | First test, median (s) | Load median / max | Result |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| int-off1 | integration | off | 3.4 | 467 | 413 | 19.5 / 20.5 | 20.5 | 26 / 32 | 275 passed, 4 skipped |
| int-off2 | integration | off | 3.5 | 460 | 409 | 18.6 / 20.0 | 20.0 | 25 / 29 | 275 passed, 4 skipped |
| int-on1 | integration | on (525 of 582 files skipped) | 16.6 | **440** | 407 | **7.1 / 8.4** | 8.4 | 25 / 28 | 275 passed, 4 skipped |
| int-on2 | integration | on | 14.3 | **459** | 416 | **7.2 / 8.1** | 8.1 | 30 / 38 | 275 passed, 4 skipped |
| st-off1 | stateful | off | 5.1 | 647 | 611 | 25.0 / 26.5 | 26.6 | 51 / 59 | 1 failed (bh-u5b0e), 10,759 passed, 15 skipped |
| st-off2 | stateful | off | 12.0 | 523 | 489 | 17.8 / 20.6 | 20.7 | 19 / 21 | 10,760 passed, 15 skipped |
| st-on1 | stateful | on (51 of 582 files skipped) | 2.9 | 522 | 491 | 18.6 / 19.6 | 19.6 | 19 / 21 | 10,760 passed, 15 skipped |
| st-on2 | stateful | on | 10.8 | 520 | 490 | 18.3 / 19.2 | 19.2 | 19 / 20 | 10,760 passed, 15 skipped |

The JUnit node-id sets are identical across all four runs of each lane: 279 on the integration
lane and 10,775 on the stateful lane. Serial `--collect-only` lists agree too: 279 and 10,760
selected, with and without the pre-filter.

### Re-run after rebasing onto main d1b9918a

bh-xxkf7, bh-fdrnq and bh-ju8vk moved and added test files, so the index was refreshed with
`just collection-index-refresh` under Python 3.12 (the gate's interpreter, see the interpreter pin
above). The header shows no fallback on either lane. Serial `--collect-only` selections, with the
lane's exact arguments, are identical with the pre-filter off and on: 262 integration ids, and
10,483 stateful ids (with the root-composition `--ignore` arguments). One timed run per lane,
pre-filter on, same settings as above:

| Run | Lane | Files skipped | Load at start | Wall (s) | Busy / 16 (s) | Collection, median / max (s) | Load median / max | Result |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| r-int-on | integration | 529 of 586 | 3.5 | 434 | 386 | 6.7 / 7.2 | 24 / 29 | 258 passed, 4 skipped |
| r-st-on | stateful | 50 of 586 | 10.5 | 508 | 482 | 20.1 / 21.0 | 19 / 20 | 1 failed, 10,467 passed, 15 skipped |

The one stateful failure is not caused by the pre-filter.
`tests/test_xdist_worker_cap.py::test_stateful_recipe_uses_its_measured_fixed_worker_bound`
asserts a `root-composition-native` recipe line that bh-ju8vk changed on main. The justfile text
it checks is identical on main d1b9918a.

### Reading the numbers

- **Integration.** Collection falls by ~12 s per worker (-62%), and every worker starts its first
  test ~12 s earlier. Wall fell by 20 s in `int-on1` and was flat in `int-on2`. `int-on2` ran
  under heavier outside load (median 30, max 38) and its busy time rose by 3-7 s, which used up
  the gain. Serially, `--collect-only -m integration` drops from 15-18 s to 4-6 s.
- **Stateful.** No measurable change. The lane imports 530 of 581 files either way. `st-off1`
  is an outlier: something outside the lanes held the load at 51-59, and its one failure is the
  known bh-u5b0e load-timeout test with the pre-filter *off*. The plugin stays on for the lane
  because it costs nothing measurable and keeps both lanes on one code path.
- **What remains.** About 7 s of integration collection is now the 57 kept modules and their
  imports. The rest of the lane is slot-bound (bh-xqtp8).

## Gate times after the 2026-10-12 overnight batch (bh-5xf0l)

**Question.** The overnight batch of lane-packing and collection changes landed on main. What do
the gate lanes cost now, against the morning baseline?

**Answer.** `just check-all` is green on main 4e20e4bd at **1529 s (25.5 min)**, against about
26 min at the morning baseline. The wall barely moved because the lanes run one after another and
a fixed overhead dominates. The per-lane numbers moved more.

All final numbers come from one `NO_COLOR=1 BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400 just
check-all` run on main 4e20e4bd.

| Lane | Baseline (d0931612, morning) | Intermediate | Final (4e20e4bd) |
| --- | ---: | --- | --- |
| `stateful-native` | 579 s | 597 s (b284705a) | **502.85 s**, 10,468 passed; pre-filter skipped 50/586 files |
| `root-composition-native` | not separately recorded | 796 s regression (b5c8f9a3, bh-ju8vk) | **159.85 s**, 1,216 passed |
| `test-integration-land` | 513 s | 492 s (b284705a) | **425.83 s**, 258 passed; pre-filter skipped 529/586 files |
| demos | not recorded | not recorded | 32 s |
| other suites | not recorded | not recorded | under 7 s each |
| `check-all` wall | about 26 min | not recorded | **1529 s (25.5 min)** |

### What moved each lane

- **bh-1ikc0** (rewind) and **bh-ey9wj** (stateful worksteal packing) cut the stateful and
  integration lanes.
- **bh-ju8vk** removed the root-composition regression that bh-xxkf7 introduced: 796 s back to
  160 s.
- **bh-l1jje** (collection pre-filter) skips importing files a `-m` selection fully deselects,
  which mostly helps the integration lane.
- **bh-xxkf7** (storage port) saved close to nothing at the gate (bh-l2m59).

### What remains

- About 385 s of the wall is fixed non-test overhead.
- The stateful lane is CPU-bound, with about 482 s busy per worker.
- The integration lane is bound by long single Dolt tests and slot wait (bh-xqtp8).
- bh-2znxs holds the decision on the duplicated integration-marked root-composition tests.

## Validation broker v1 and the stateful triage: full-gate times (2026-10-13)

These are the all-keys gate times measured overnight. Every key was green unless noted.

### Engine slots (the default): keys run one after another, total is the sum

The baseline is main 2c256557. The triage beads (bh-fiy4a, bh-c2gnl, bh-um0rg, bh-qxg5c,
bh-svvnj, bh-gf36w, bh-o6f8s) then landed; the second column is the merge gate for bh-o6f8s on
main c1dfbefe. The merge gate for bh-gf36w on 2c1b437e totalled 1,341.5 s (stateful 434.5 s,
integration 452.6 s).

| Key | Baseline (s) | After triage (s) |
| --- | ---: | ---: |
| `unit` | 10.7 | 10.3 |
| `docs` | 17.2 | 18.2 |
| `hq-storage` | 26.7 | 27.5 |
| `architecture-contracts` | 46.0 | 38.0 |
| `packages` | 44.6 | 47.3 |
| `bd-cli` | 43.4 | 49.7 |
| `root-composition` | 90.3 | 89.6 |
| `demos` | 181.8 | 159.2 |
| `integration` | 446.7 | 454.5 |
| `stateful` | 526.5 | **431.1** |
| **Total** | **1,448** | **1,340.3** |

### Engine local (`BH_VALIDATION_BROKER_ENGINE=local`): all ten keys side by side

The host has 32 CPUs and 47 GiB, with `BH_DOLT_SLOTS=12`. Times are key wall seconds.

| Key | 2d7c991e | c1dfbefe |
| --- | ---: | ---: |
| `unit` | 4.1 | 2.4 |
| `docs` | 10.3 | 11.1 |
| `architecture-contracts` | 51.3 | 48.1 |
| `root-composition` | 147.0 | 145.0 |
| `demos` | 228.5 | 221.8 |
| `stateful` | 499.9 | 491.4 |
| `hq-storage` | 20.6 | 19.9 |
| `packages` | 46.4 | 48.3 |
| `integration` | 773.8 | 772.0 |
| `bd-cli` | 37.9 | 31.2 |
| **Group wall** | **812.8** (840 with checkout and setup) | **804.4** (831 with setup) |
| Sum of key walls | 1,819.7 | 1,791.0 |

Peak host memory rose by 8.7 GiB over a 25.8 GiB baseline on 2d7c991e, and by 8.9 GiB (25.7 to
34.6 GiB) on c1dfbefe. Peak shmem was 7.5 GiB and 7.4 GiB. An earlier run on main 0a954541 had a
group wall of 825.6 s (integration 790.6 s, stateful 500.7 s, demos 224.4 s). It was red only on
the bh-7sxp6 environment leak, which turned `root-composition` red at 107.3 s.

### Reading

Running the keys side by side cuts the all-keys gate from 1,448 s (1,340 s under slots today)
to about 805-813 s, a 44% drop. That misses the target of 12 minutes or less. Integration slows
from about 450 s alone to about 775 s when it shares the host with stateful, and
`root-composition` (90 to 145 s) and `demos` (159 to 222 s) slow too. Memory was not the binding
limit. Engine slots stays the default, because no key may be slower; the follow-up is bh-itn9m.
The triage beads cut the stateful lane under slots from 526.5 s to 431 s (-18%).

The durations file behind worksteal packing is regenerated from these lanes' reports with
`just refresh-test-durations` (bh-0br25). Re-run it after a change that moves test durations.

## Integration lane at 24 workers (bh-rhedjj)

**Question.** By 2026-12 the integration key held 631 tests and took about 1,000 s of every attest
and full gate (936-1,042 s over the seven newest gate runs at a 14-CPU grant). Can it be halved,
to 520 s, without timing-dependent tests?

**Answer.** Not on this host, and the reason is CPU. Three changes cut the lane measured alone from
**919 s to 650 s** (-29%) with the same 631 node ids: a fresh collection index, a fresh durations
file, and 24 workers instead of 16. The lane spends about 15,700 CPU-seconds of real `bd` and
Dolt work. At 520 s that is 30 of the host's 32 cores for the whole run, with no startup and no
tail. Halving it needs less `bd` and Dolt work per test, or fewer tests (bh-aps2a), not more
scheduling.

The 650 s run used 24 workers outside the broker, and 24 workers apply to the slots path only.
The gates on this factory run under the broker, where integration keeps 16 CPUs (see "Where 24
workers apply"). There the refreshed index and durations file are the part that helps.

### Method

Both runs: `BH_DOLT_SLOTS=12 BH_TEST_TIMEOUT_SECONDS=2400 BH_TEST_SCHEDULE_TELEMETRY=1
BH_TEST_REPORT_DIR=<dir> just test-integration-land`, with no broker grant, so `-n` is
`integration_workers`. Each ran inside a `systemd-run --user --scope` for cgroup CPU and memory
accounting, under the shared validation lock, started at load5 at most 12, on the shared 32-core
host. A `/proc/stat` sampler logged host CPU every 5 s. The before run used a scratch checkout of
main `f74aeff2` and started at load5 11.3. The after run used the bead branch and started at load5
7.6. Both had about 3 cores of other developers' work beside them.

### Results

| | Before (16 workers) | After (24 workers) |
| --- | ---: | ---: |
| Wall, pytest / recipe (s) | 919 / 929 | **650** / 668 |
| Result | 626 passed, 5 skipped | 626 passed, 5 skipped |
| Busy test-seconds (busy / workers) | 12,547 (784 s) | 14,920 (622 s) |
| Collection per worker, median (s) | 62.6 (pre-filter in FALLBACK) | 10.3 |
| Idle tail per worker, median / max (s) | 85 / 113 | 16 / 26 |
| Busy share of worker time | 85% | 96% |
| Slot hold total / mean slots held | 6,384 s / 7.7 of 12 | 7,241 s / 11.6 of 12 |
| Slot wait total (s) | 0 | 150 |
| Lane CPU (cgroup), CPU-s / mean cores | 16,038 / 17.3 | 15,689 / 23.5 |
| Host busy cores (`/proc/stat`), iowait | 20.2 of 32, 0.1% | 25.9 of 32, 0.0% |
| Load1 median | 25.8 | 42.9 |
| Cgroup `memory.peak` | not recorded | 9.25 GiB |

The slowest tests and per-file totals of both runs are in the bead's notes. The slowest single
test is `test_two_store_bootstrap_int.py::test_managed_bootstrap_selects_private_data_and_never_reads_origin`
(182-185 s), so the tail floor is far below the wall.

### What each change bought

- **Collection index.** Every gate since at least 2026-12-04 printed `collection prefilter:
  FALLBACK to full collection: global digest mismatch`. Each worker imported the whole suite
  (22,258 items) to keep 631: 62.6 s before its first test. `just collection-index-refresh` brings
  that to 10.3 s at 24 workers. About 50 s of wall. The index goes stale whenever a conftest or
  its harness imports change, by design (see the bh-l1jje section); refresh it after such a merge.
- **Durations file.** `tests/harness/test_durations.json` dated from 2026-10-14 and lacked 258 of
  the 631 tests, so packing guessed their weight. Regenerated from the newest full-lane reports.
  The idle tail fell from 85 s to 16 s per worker (median).
- **24 workers.** At 16 workers the lane used 17.3 cores and the host 20.2, with 37% idle and no
  iowait. Load average (26 at 16 workers) overstated CPU pressure: it counts the many short-lived
  `bd`, `git` and `dolt` processes. At 24 workers the host ran 26-28 cores busy, and each test ran
  slower: busy test-seconds rose 19%, from 12,547 to 14,920. The test runtime conformance kit
  (+47%) and the fence suites (+18-19%) slowed most.

### Where 24 workers apply

- **Slots engine.** `integration_workers` is the recipe's `-n` when no broker grant is set. A
  gate's keys run one at a time, and at the default single host slot nothing else validates
  beside the lane, which is the measured case. A host that raises `work.validation_slots` to 2
  can run 24 + 16 = 40 workers on 32 cores.
- **Local engine (the broker).** The grant replaces `-n`, and the integration reservation keeps
  `cpu_max` 16. This factory's broker budget is 24 CPUs. integration is submitted first, so at
  `cpu_max` 24 it would take the whole budget, and stateful and every short key would wait out
  its run. At 16, integration and stateful's `cpu_min` 8 fill the budget at t0 and the short keys
  follow when a lane frees its CPUs.
- **Expected gate effect.** Under the broker the lane keeps 16 workers, so only the index and
  durations refresh help: collection per worker fell from 62.6 s to about 10 s, and the median
  idle tail from 85 s to 16 s (before at 16 workers, after at 24). The refreshed lane was not
  measured at 16 workers. Taking those two savings off 919 s gives an estimate of about 800 s.

### Why 520 s is out of reach here

- **CPU.** A `-n 4` profile of 87 integration tests with `bd` and `git` shims on `PATH` spent
  1,593 of their 1,757 test-seconds inside `bd` subprocesses, and those calls were CPU-bound
  (1,330 CPU-seconds). One embedded `bd init` costs about 8 CPU-seconds, and a `bd list` about
  0.55. Dolt `sql-server` CPU comes on top. The lane is about 15,700 CPU-seconds at either worker
  count. That is 490 s on all 32 cores with nothing else running, and 520 s needs 94% of the
  host for the whole run. More workers only add contention: at 24 workers the busy test-seconds
  rose 19%.
- **Dolt slots.** At `BH_DOLT_SLOTS=12` the 259 slot-holding tests are a second floor. They held
  6,384 s at 16 workers, which is 532 s over 12 slots. At 24 workers they held 7,241 s, which is
  603 s. The after run kept 11.6 of 12 slots busy on average, so it is slot-bound. A broker grant
  sets the slots from `dolt-servers` (16), which lowers that floor to about 450 s. It does not lower
  the CPU floor.
- **Beyond 24 workers.** A greedy longest-first simulation over the before-run durations gives
  541 s at 24 workers and 541 s at 28 or 32 workers at 12 slots. At 16 slots it gives 534 s at 24
  workers and 403 s at 32 workers. Both figures assume test durations do not grow with
  contention, and the after run shows they do.

### Follow-ups

- Less `bd` work per test. Most of the remaining cost is repeated `bd init` per store (7-11 s each)
  and real `bd` calls in contract suites. Candidates are per-worker templates where a test does
  not depend on a store's history, and moving pure-protocol cases onto the fakes. The second
  continues bh-utvyj.
- bh-aps2a: retire integration tests that duplicate coverage elsewhere.

## Real-`bh` spawn cap for the oracle family (bh-19uiwt)

The replay oracle (`tests/test_oracle_*.py`) spawns a real `bh` for every recorded case it
replays, through `harness.oracle_cases.subprocess_runner`. A drift check replays with several
threads per test. In the full stateful lane the family has no entries in
`tests/harness/test_durations.json`, so it sorts to the tail, where the workers reach it together.
Under host load those spawns hit the runner's 180 s hang guard, and an xdist worker crashed in the
family (epic bh-l0iwi8).

**The cap.** `subprocess_runner` holds one of `BH_ORACLE_SPAWN_SLOTS` permits (default 4) for the
life of each spawn (`tests/harness/oracle_spawn_slots.py`). The permits are `flock`-ed files under
the run's TMPDIR, as for the Dolt slots above: they bound every invocation (`-n 0`, any `--dist`,
one file run by hand), and the kernel releases a permit when its holder dies. The xdist schedule
is unchanged, so `stateful-native` keeps worksteal packing.

**Hang guard only.** The runner's `timeout` starts once the permit is held, so queueing is never
charged to it. The cap is not a retry, a rerun or a longer timeout: a child that never exits
still fails at the guard (`test_a_child_that_never_exits_still_fails_at_the_hang_guard`).

**Fails closed.** A bad `BH_ORACLE_SPAWN_SLOTS` or a permit directory that cannot be made refuses
the spawn instead of running it unbounded. `BH_ORACLE_SPAWN_SLOTS=0` is the explicit unbounded
arm, for measuring the cap against no cap.

**New spawn sites.** `test_every_spawn_site_in_the_oracle_family_is_classified` lists every
process spawn in the family. A new one fails it until it is classified; a new real-`bh` spawn
goes through `subprocess_runner` instead.

Measurements (before and after, under load) are in the bead notes of bh-19uiwt.
