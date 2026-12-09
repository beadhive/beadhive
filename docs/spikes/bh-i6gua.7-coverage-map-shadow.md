# Spike `bh-i6gua.7`: coverage-map selection in shadow, test-only and Python-only changes

**Bead:** `bh-i6gua.7` · **Seat:** `dev/sel7` · **Type:** research only (no product code)
**Epic:** `bh-i6gua` (S1 of three spikes) · **Feeds:** `bh-i6gua.10` (DECISION). This spike
makes no GO/NO-GO decision; the Verdict below is the spike's recommendation to that bead.
**Siblings:** `bh-i6gua.8` (S2, tests that read the repo or host as data) and `bh-i6gua.9`
(S3, change-class policy).

## Question

Can per-test coverage select the stateful-lane tests a change needs, for test-only changes and
for Python-only changes outside the kernel, without missing a failure the full lane catches?
What does it save, and what does the map cost to build and keep fresh?

The NO-GO ADR (`docs/design/selective-stateful-runs-no-go-adr.md`) rejected import-closure
selection because the closure missed every failing test that reads the source tree, the git
index or the host as data, and could not see lazy imports, computed `importlib` targets or
subprocess `bh`. Coverage measured at run time sees lazy imports and `importlib` targets
directly, and subprocess `bh` when subprocess coverage is on. It cannot see a test that reads a
file as data. This spike measures how much of the gap that closes.

## Method

### Selectors compared

- **C (own coverage contexts).** coverage.py 7.15.3 dynamic contexts through pytest-cov 7.1.0
  (`--cov-context=test`, one context per test phase), plus **subprocess coverage**: a scratch
  pytest plugin sets `COVERAGE_PROCESS_START` in each xdist worker and labels every Python child
  with the running test's node id (the rcfile's static `context` is `${SEL7_CTX}`). coverage.py
  ships its own `.pth`, so any child that inherits the environment is measured. Measured roots:
  `src/`, `tests/`, `scripts/`, `packages/`. The map is reduced to **file level**: test T
  depends on file F if any of T's contexts (setup, call, teardown or a subprocess) executed a
  line of F. Selection for a change = every test that executed a changed `.py` file, plus every
  test in a changed test module.
- **C+floor.** C plus the bh-7uaoi regular-expression floor (test modules whose source contains
  a tree-scanner pattern), computed at the change's own commit. This stands in for the enforced
  data-reader marker that S2 (`bh-i6gua.8`) is assessing; the floor itself is a heuristic.
- **TM (pytest-testmon 2.4.2).** Installed only into a scratch clone's venv. It records its own
  coverage per test and selects at block granularity (a changed function body selects only the
  tests that ran that function). Its database was built by the same lane command with
  `--testmon` added.

### The lane, the clones and the load rule

All runs are the `stateful-native` recipe's own pytest command
(`-n 4 tests --dist worksteal -m "not integration and not pants_profile"` plus the
root-composition `--ignore` arguments, `BH_TEST_WORKSTEAL_PACK=1`, `BH_TEST_PREFILTER=1`,
`BH_DOLT_SLOTS=12`, inside `scripts/hermetic.sh`), in disposable `git clone --shared` clones of
`main` at `c8a3c162` under `/data/bees/beadhive/scratch-builds/disp-select/sel7/`. Each heavy run
started only after field 2 of `/proc/loadavg` read at most 12 immediately before the start, inside
the shared validation flock. The load at start and end of each run is given with its timing.
Nothing in the scratch tree is committed.

### Sample

The window of bh-7uaoi, extended to today:

- **197 landed changes:** every `chore(merge): bead|batch` merge reachable from `c8a3c162` and
  committed on or after 2026-11-20 (bh-7uaoi had 172 up to `f74aeff2`). The change is
  `merge-base(P1, P2)..P2`.
- **516 stateful-lane run records** (`just attest-stateful`, started 2026-11-20T00:00Z to
  2026-12-09T11:26Z) with their JUnit reports. 90 cannot be mapped to a landed change; 426 are
  mapped. A run is judged on the diff it ran against, `merge-base(run sha, P1)..run sha`.

### Change classes

Stateful inputs are the paths the stateful key selects (bh-7uaoi's list). A change or run is in
class:

- **T (test-only):** every stateful input is under `tests/`;
- **P (Python-only outside the kernel):** every stateful input is a `.py` file and at least one
  is outside `tests/`.

It is **eligible** when, in addition, no input is deleted, renamed or copied, every test input
is Python, and no Python input is in the **kernel** or unknown to the import graph. The kernel is
bh-7uaoi's: everything the root `tests/conftest.py` and its `pytest_plugins` can import, counting
function-body imports, computed at the change's own commit (456 of 666 `src/beadhive` files at
`c8a3c162`). Everything else falls back to the full lane.

### Replay

The map is built once, at `c8a3c162`, and applied to every historical change by file path. A
failing test of a historical run is a **miss** when it is not in the selection. A failing test
that no longer exists at `c8a3c162` would be reported separately; none occurred. Cost is the
per-test JUnit time of the newest green full stateful run, `run-5b7a13e5ad46…` (19,638 tests,
5,323 s summed, 441 s wall at 16 workers, 2026-12-09T11:26Z). "Ideal wall saving" is
`441 s × (1 − selected summed time / 5,323 s)`: perfect packing, no fixed cost. Two real selected
runs below show the fixed cost.

### Faults

Seven faults in a third disposable clone at `c8a3c162`, each in its own function or file: the
five bh-7uaoi faults F1-F5 (its patch applies unchanged), and two that break a test which reads
the repository as data:

- **D1 (test-only):** an unused helper in `tests/test_seat_manager.py` that imports
  `concurrent.futures.ProcessPoolExecutor`. `test_process_harness_policy.py` parses every test
  module and forbids that import.
- **D2 (Python-only, outside the kernel):** a frozen dataclass in
  `src/beadhive/runtime/conformance/state.py` with `field(default=MappingProxyType({}))`. It
  imports and runs on the host's Python 3.12; `test_py311_dataclass_defaults.py` parses every
  source file and forbids it because Python 3.11 rejects it.

Each fault is selected on its own (one patch per fault) and as the combined change. C's
selections were computed and saved before the fault run (SHA-256 of the saved selection
`ec7abfe4ad59…`). TM's selections come from `pytest --testmon-forceselect --collect-only` on
the lane with one fault applied at a time, also saved before the fault run (`b47b1fbb41b7…`),
with the one test TM re-selects on a clean tree (the test that failed in its build run)
subtracted. The ground truth is one full-lane run with all
seven faults.

### Definitions

- **Recall** (safety) = failing tests that the selection contains / failing tests in the full
  lane, over real red runs and faults. A selector with recall below 1 has a miss.
- **Precision** = failing tests in the selection / selected tests, on red cases only. It is
  reported because it was asked for. It is small by construction, because a selection must run
  every test a change can affect, not only the ones that fail.
- **Selected fraction** = selected summed seconds / full summed seconds.

## Evidence

### 1. Building the map with subprocess coverage on

| Measure | C (own contexts) |
| --- | --- |
| Run | full stateful lane at `c8a3c162`, `-n 4`, 2026-12-09T13:20:07Z to 14:14:36Z |
| Load (5-minute field) | 5.63 at start, about 5-6 during, 4.92 at end |
| Items | 19,423: 19,324 passed, 1 failed, 98 skipped |
| pytest wall | **3,252.6 s** (54 min 13 s); 3,269 s including the wrapper and the end-of-run combine |
| Combined map (SQLite) | **64.2 MB**: 58,821 contexts, 2,002 measured files, 555,197 line rows |
| File-level map (JSON) | 42.3 MB: 1,634 files, 424,840 (file, test) pairs; derived in 1.4 s |
| Transient scratch | at least 929 MB of per-process data files mid-run (2,737 files at the peak count; both observed during the run, not saved), removed by the combine |
| Tests with a measured subprocess | 592 tests in 62 test modules |
| Pairs reachable only through a subprocess | **34,931 of 424,840 (8.2%)**; 45 `src/` files are reached by tests only through a child process |
| Code that runs only at import | 14,812 of 177,780 covered lines in `src/`, `scripts/` and `packages/` ran only outside any test (collection and import); 145 of those files ran only at import |

The one failure is
`test_daemon_factory.py::test_factory_reads_hq_dependency_without_fetching_legacy_status`: it
saw `hq_status_timeout` instead of `hq_not_initialized`, a short deadline that coverage's slowdown
crossed. Its contexts are still in the map. Without subprocess coverage the map would lose 8.2%
of its dependency pairs: for example, the only test context that reaches
`runtime/conformance/hive.py` from `test_cli_entry_point_reports_pass` and
`test_kit_runs_without_pytest` is the child process.

Subprocess coverage only reaches a child that inherits the environment. A test that passes
its own `env=` without the coverage variable starts a child the map does not see (section 5).

### 2. Replay over landed changes (C and C+floor)

Of the 197 changes, 10 are class T (7 eligible) and 65 are class P (18 eligible); 47 P changes
fall back because they touch the kernel. Of the 426 mapped runs, 21 are T (12 eligible) and 151
are P (42 eligible); 109 P runs fall back on the kernel. 54 runs are eligible: 47 submit and 7
merge runs.

Per eligible change (every one of the 25; the full lane is 19,638 tests, 5,323 summed seconds):

| Change | Class | Stateful inputs | C selected | C summed s | C+floor selected | Ideal wall saving, C / C+floor (s of 441) |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| `bh-045jx` | P | 2 | 305 | 69.2 | 2,603 | 435 / 341 |
| `bh-3k9l8` | P | 3 | 130 | 70.4 | 2,727 | 435 / 340 |
| `bh-9adc1` | P | 1 | 10 | 0.7 | 3,215 | 441 / 322 |
| `bh-ecmmo.1` | P | 3 | 420 | 1,430.6 | 4,421 | 322 / 211 |
| `bh-fxmuta` | P | 4 | 511 | 578.5 | 3,776 | 393 / 294 |
| `bh-fz6ee` | P | 3 | 123 | 109.6 | 2,618 | 432 / 335 |
| `bh-gdvy8` | P | 2 | 84 | 93.4 | 2,579 | 433 / 337 |
| `bh-i6qhl1` | P | 2 | 39 | 3.0 | 4,050 | 441 / 305 |
| `bh-nel6w` | P | 3 | 76 | 69.7 | 2,570 | 435 / 339 |
| `bh-o5yfb` | P | 10 | 89 | 102.4 | 2,813 | 433 / 318 |
| `bh-qivt4` | P | 2 | 45 | 4.4 | 2,540 | 441 / 344 |
| `bh-qj1f5j` | P | 2 | 96 | 144.1 | 4,050 | 429 / 305 |
| `bh-u7ywc3` | P | 2 | 58 | 49.5 | 3,263 | 437 / 318 |
| `bh-vyklw` | P | 3 | 452 | 497.6 | 4,306 | 400 / 290 |
| `bh-w2zi5` | P | 7 | 126 | 35.7 | 2,629 | 438 / 343 |
| `bh-wq2a5` | P | 2 | 522 | 108.5 | 3,017 | 432 / 335 |
| `bh-wyofx` | P | 2 | 316 | 478.2 | 2,804 | 401 / 307 |
| `bh-y65wd` | P | 6 | 812 | 447.1 | 3,355 | 404 / 309 |
| `bh-5exm4` | T | 1 | 33 | 11.6 | 2,528 | 440 / 343 |
| `bh-bj5yy` | T | 1 | 5 | 2.1 | 2,495 | 441 / 344 |
| `bh-gh7nqp` | T | 1 | 0 | 0 | 4,050 | 441 / 305 |
| `bh-k9tx85` | T | 1 | 6 | 0.4 | 3,388 | 441 / 312 |
| `bh-kisic` | T | 1 | 71 | 5.0 | 2,607 | 441 / 344 |
| `bh-kld1x3` | T | 1 | 0 | 0 | 4,050 | 441 / 305 |
| `bh-rhg5t` | T | 3 | 23 | 274.2 | 2,607 | 418 / 344 |

`bh-gh7nqp` and `bh-kld1x3` changed only `*_int.py` modules whose tests are all
`integration`-marked, so no stateful-lane test depends on them; today the path selector still
runs the whole lane for them.

Per eligible run (54, including the pytest-internal-only run described below): C selects a
median of 14.5 tests for T (0-71) and 126 for P (10-812). The median selected fraction is 0.067%
(T) and 1.75% (P) of the lane's summed time with C, and 27.6% (T) and 28% (P) with C+floor: the
floor alone is 2,495-4,050 tests. Without the pytest-internal-only run, the 11 T runs give a
median of 6 tests, 0.039% with C and 29.2% with C+floor; the P figures do not change.

**Misses.** Five of the 54 eligible runs were red, with seven failing test instances:

| Run | Bead | Class | Failing test(s) | Reads as data | C | C+floor |
| --- | --- | --- | --- | --- | --- | --- |
| `run-02546f3371dd` | `bh-y65wd` | P | `test_dependency_ledger.py` (2) | the source tree (checked ledger) | missed (812 selected) | caught |
| `run-f2839de2c944` | `bh-z2526a` | P | `test_dependency_ledger.py` (2) | the source tree | missed (455) | caught |
| `run-fdfc4503e9a7` | `bh-mxlw8` | P | `test_dependency_ledger.py` (1) | the source tree | missed (169) | caught |
| `run-9d91b21f4410` | `bh-o5yfb` | P | `test_bd_invocation_seam.py` (1) | the source tree (raw `bd` scan) | missed (85) | caught |
| `run-b85e83a840fb` | `bh-w2zi5` | P | `test_storage_migrate.py` (1) | the host (git maintenance lock) | missed (126) | caught |

A sixth eligible run (`run-8977295ed0ff`, `bh-kisic`) has only `pytest::internal` and no verdict,
as in bh-7uaoi; it is not counted. Every failing test exists at `c8a3c162` and is in the map, so
none of the misses comes from map age. **C's recall on real failures is 0 of 7; C+floor's is 7
of 7.** Precision on the red runs is 0 of 1,647 selected tests for C and 7 of 16,777 for C+floor.

The same misses appear outside the two classes. As a side check, C was applied to the 108 T and
P runs whose only fallback reason is the kernel. It would select a median of 34% of the lane and
miss 24 of 43 failing test instances in 18 red runs. Eleven of the 24 are in modules the floor
matches (dependency ledger, module inventory, a Dolt version-read scanner, release flow, submission
boundaries). The other 13 were not triaged for cause; some look like host or timing failures. The
kernel fallback stays.

**Window saving.** Over the 426 mapped runs, the 54 eligible runs would have saved **12.2%** of
stateful-lane test time with C (about 426 s of ideal wall per eligible run) and **9.1%** with
C+floor (about 316 s per run). Two selections were run for real at `-n 4` without coverage, at a
5-minute load of 8.0-8.1: `bh-w2zi5`'s 126 tests took 15 s end to end, and `bh-y65wd`'s 812
tests took 96 s (pytest reports 10.2 s and 90.6 s; log: `data/logs/selected-runs.log` in the
scratch directory). The full lane takes 441 s at 16 workers and 1,861.8 s at `-n 4` (section 4's
fault run).

### 3. Own contexts against pytest-testmon

| | C (own contexts) | TM (pytest-testmon 2.4.2) |
| --- | --- | --- |
| License | coverage.py Apache-2.0, pytest-cov MIT (both already dev dependencies) | MIT; depends only on pytest and coverage |
| Setup | an rcfile, a 30-line pytest plugin that labels child processes, the run flags, and a map reducer | `uv pip install pytest-testmon`, one flag. The lane's `-m` expression switches selection off ("selection automatically deactivated because -m was used"), so the lane needs `--testmon-forceselect` |
| Build run (full lane, `-n 4`) | 3,252.6 s, load about 5.6 | 2,809.8 s (46 min 50 s), 14:58:35Z to 15:45:42Z, load 5.1-5.6 |
| Store | 64.2 MB SQLite, reduced to a 42 MB file map | 6.95 MB `.testmondata` (1,564 files, 27,716 block fingerprints, 19,924 test rows) |
| Granularity | file | block (function body, module level) |
| Subprocesses | measured when the child inherits the environment | **not measured.** In 2.4.2 the only call is `setup_coverage()` with its default `subprocess=False`, so `setup_subprocess` never runs; `--testmon-singleprocess` only changes a label |
| Query cost | a dictionary lookup | 9-12 s per `--collect-only` query (it skips unchanged test files) |
| Build-run failures | 1 (`test_daemon_factory`, a deadline under coverage; passed in the fault run) | 1 (`test_role_execution.py::test_explain_report_discloses_complete_redacted_baml_plan`, `TypeError` on a `None` descriptor; passed in the C run and the fault run, not triaged) |
| Selected on 18 replayed changes | 3,372 summed s | 1,975 summed s (59% of C) |
| Misses on the 5 red runs | 7 of 7 | 7 of 7 (inferred, see below) |
| Fit with the per-key evaluator | a pure function of (map digest, changed paths): it can emit a receipt-like record (map digest, changed paths, selected ids) | its decision lives inside pytest and depends on `.testmondata`, which every run rewrites |

TM replay. Only 18 of the 25 eligible changes, and none of the five red runs, apply in reverse to
`c8a3c162` (later changes moved their lines), so TM was queried with each of those 18 changes
reversed onto `c8a3c162`: reversing a diff changes the same blocks the change touched. On all
18, TM's selection is a subset of C's (0 tests outside C), and TM selects 59% of C's summed time
(per change: from 11% for `bh-fz6ee` to 100% for `bh-9adc1` and `bh-bj5yy`; `bh-kld1x3`
selects nothing under either). For the five red runs, TM's recall is inferred, not run: TM
selects a test only if the test executed a changed block, and every such test is in C. C
missed all seven failing tests, so TM misses them too.

TM does not fit the evaluator as it stands. The evaluator's fail-closed rule 6
(`docs/ATTEST-KEYS.md`, "Fail-closed rules") says a command that reads state outside the graph
never carries, and `.testmondata` is such state: it is rewritten by
every run, including runs of unmerged branches, so a shared database would let one branch's run
change another's selection. C's map can be an immutable artifact keyed by the tree it was built
at. Neither selector produces a whole-key verdict: a selected run proves only the selected tests,
so it cannot be recorded as a green `stateful` key. How a selected run is recorded is S3's
question (`bh-i6gua.9`).

### 4. Injected faults: F1-F5, D1 and D2

The full lane ran once with all seven faults, at `-n 4`, 2026-12-09T16:40:58Z to 17:12:15Z (load
11.30 at start, falling to about 5-6; 5.56 at end): 19,318 passed, **7 failed**, 98 skipped,
1,861.8 s of pytest wall. Every failure traces to a fault; F1, F2 and F4 share `manager.py`, so
the three `test_seat_manager.py` failures were re-run with one fault applied at a time to confirm
which fault each belongs to. The two tests that failed in the build runs passed here. This run
also loaded the scratch `subprocess.Popen` logging plugin used in section 5; it records and does
not change the call.

| Fault | Where | Failing test(s) in the full lane | C | TM | C+floor |
| --- | --- | --- | --- | --- | --- |
| F1 a decision's `kind` inverted | `runtime/manager.py` | `test_seat_manager.py::test_the_command_passes_the_schedule_inputs_through`, `::test_a_blocked_decision_survives_the_process_boundary` | caught (29 selected) | caught (19) | caught (4,079) |
| F2 `or` becomes `and` | `runtime/manager.py` | `test_seat_manager.py::test_manager_left_records_reads_the_result_and_the_started_marker` | caught (29) | caught (1) | caught |
| F3 an unjustified raw `bd` call | `runtime/conformance/hive.py` | `test_bd_invocation_seam.py::test_source_has_no_unjustified_raw_bd_invocations` | **missed** (71) | **missed** (69) | caught (floor) |
| F4 the parser renames `--hive-dir` | `runtime/manager.py` `_parser` | none | (29 selected) | (0 selected) | — |
| F5 the stale-session check stops checking | `runtime/conformance/checks.py` | `test_runtime_conformance.py::test_stale_answering_runtime_is_not_yet_not_no_go` | caught (70) | caught (16) | caught |
| D1 an unreviewed process pool import (test-only) | `tests/test_seat_manager.py` | `test_process_harness_policy.py::test_tests_select_processes_only_through_the_reviewed_policy` | **missed** (44) | **missed** (44) | caught (floor) |
| D2 a 3.11-incompatible dataclass default | `runtime/conformance/state.py` | `test_py311_dataclass_defaults.py::test_no_mappingproxy_dataclass_field_default` | **missed** (12) | **missed** (0) | caught (floor) |
| All seven together | | 7 failing tests | 4 of 7 (122 selected) | 4 of 7 (113) | 7 of 7 (4,172) |

Recall on the six faults the full lane detects: **C 4 of 7 failing tests (3 of 6 faults), TM 4 of
7 (3 of 6), C+floor 7 of 7.** Precision over the seven single-fault selections: C 4 of 284
selected, TM 4 of 149, C+floor 7 of 28,634. Each miss is a test that reads the repository as
data; neither coverage-based selector can see that read.

F4 shows the subprocess difference. The line F4 changes (`manager.py:313`, in `_parser`) was
executed only inside child processes: 16 tests reach it, all through a child-process context.
TM selects 0 tests for F4 because it does not measure children; C selects them. The full lane
does not catch F4 either (bh-7uaoi's coverage gap), so this is not a recall difference here, but
any fault in `_parser` that did break those 16 tests would be invisible to TM.

### 5. The subprocess question (ADR prerequisite 3)

The fault run also logged, without values, every Python-like child each test started from the
xdist worker process (a scratch plugin wrapping `subprocess.Popen`), and whether the child
inherited the environment:

- 716 tests in 77 test modules started 1,146 such children.
- **20 tests in 4 modules started only children with an explicit environment that drops the
  parent's variables** (`test_cli_plugin_mounts.py` 7, `test_py311_dataclass_defaults.py` 7,
  `test_seat_program.py` 5, `test_hq_sql_transport.py` 1). Subprocess coverage cannot reach
  those children; seven of them run a separate `python3.11` interpreter outside the venv, where
  the venv's coverage `.pth` does not apply.
- 55 of the 77 modules have a measured child context in the map; 22 do not (children that run
  code outside the measured roots, inline `-c` programs, children killed before they write
  data, or the scrubbed ones above). Seven modules have child contexts without a direct launch
  (grandchildren or session-scoped servers).

So subprocess coverage answers most of prerequisite 3, not all of it: it needs every test that
starts a child to pass the coverage variable through, or a marker that sends the module to the
full lane.

### 6. Map refresh: triggers and cost

What makes the map wrong, and what it costs to fix:

| Trigger | Why | Refresh | Landed changes in the window that hit it |
| --- | --- | --- | --- |
| A kernel file changes (root `conftest.py`, its plugins, or anything they import) | every test's setup runs kernel code, so any test's dependencies can change | full rebuild | 109 of 197 |
| `uv.lock` or `pyproject.toml` changes | third-party code is not measured; a bump can change which of our lines a test reaches | full rebuild | 8 of 197 |
| the lane recipe changes (`justfile`), or the Python or coverage.py version | the lane or the measurement changes | full rebuild | 21 of 197 touched the `justfile` |
| any other change with a stateful input (a test module, Python outside the kernel, a data file) | a changed file's tests, and the tests that reached it, may now reach other files | re-measure the tests the change selects; a data file is outside the classes and runs the full lane | the other 37 of 197 |
| a test is added | not in the map | always run changed test modules whole (part of the rule) | (any) |

Together, **120 of the 197 landed changes (61%) would force a full rebuild**, about six a day over
the 19 days. A change whose base is not the map's tree cannot use the map until the map has
caught up with everything between them.

Measured costs:

- **Full rebuild:** C 3,252.6 s and TM 2,809.8 s at `-n 4` (load about 5-6), against 1,861.8 s for
  the same lane without coverage at `-n 4` (the fault run, which started at a load of 11.3).
  Coverage with subprocess measurement costs 1.75× the lane, TM 1.51×; the busier baseline makes
  both ratios likely understatements. A 16-worker rebuild was not measured.
- **Incremental, C:** the 122 tests of the combined fault selection, re-measured with coverage
  and subprocess coverage at `-n 2` on the clean tree: 137.6 s of pytest (143 s end to end;
  5-minute load 5.1 at start and 7.3 at the end, when other work had started; log:
  `data/logs/refresh-c.log`). Folding the new contexts into the file map is a 1.4 s rebuild of
  the JSON.
- **Incremental, TM:** automatic: every `--testmon-forceselect` run updates the database. TM's
  refresh ran on the **fault-applied tree** (all seven faults; its selection `tm/ALL.json` is
  114 tests: the 113 it selected for the combined faults plus
  `test_role_execution.py::test_explain_report_discloses_complete_redacted_baml_plan`, which it
  re-runs because it failed in the build run). It ran at `-n 2` in 48.5 s of pytest (61 s end
  to end, 5-minute load 8.4 at start and 9.3 at the end; log: `data/logs/refresh-tm.log`) with
  **5 failed**, 106 passed and 3 skipped. Four of the failures are expected: the fault tests in
  TM's selection (F1's two, F2's one and F5's
  `test_runtime_conformance.py::test_stale_answering_runtime_is_not_yet_not_no_go`, the one
  failure the saved log names). The fifth is not named in the saved log; every other selected
  test passed in the full-lane fault run, so it is most likely the re-run `test_role_execution`
  test failing again under testmon (inferred, not confirmed).
- **The two refreshes are not like for like.** C's ran on the clean tree with no failures and
  under lower load; TM's ran on the fault-applied tree with five failures. The wall times
  (137.6 s against 48.5 s) should not be compared directly. The fairer comparison is the
  selections' summed seconds in the 16-worker reference run: **TM's 114 tests are 77 s, C's 122
  are 118 s** (TM about 65% of C), roughly in line with the 59% TM selected on the replayed changes.

### 7. Recall, precision and saving against the full lane

| | C | TM | C+floor |
| --- | --- | --- | --- |
| Recall, real red runs (5 runs, 7 failing tests) | 0 of 7 | 0 of 7 (inferred: TM ⊆ C) | 7 of 7 |
| Recall, faults the full lane detects (6 faults, 7 failing tests) | 4 of 7 | 4 of 7 | 7 of 7 |
| Recall, all | **4 of 14** | **4 of 14** | **14 of 14** |
| Precision, real red runs | 0 of 1,647 | not run | 7 of 16,777 |
| Precision, single-fault selections | 4 of 284 | 4 of 149 | 7 of 28,634 |
| Selected share of lane time, median eligible run | 0.067% (T), 1.75% (P) | about 59% of C's (18 changes) | 27.6% (T), 28% (P) |
| Window saving of stateful-lane test time (426 mapped runs) | 12.2% | not computed for the window | 9.1% |
| Ideal wall saved per eligible run, 16 workers | about 426 s of 441 s | not computed | about 316 s |

Every miss of every selector is a test that reads the source tree, the test tree or the host as
data. No miss came from a lazy import, an `importlib` target or a subprocess, which is what
coverage was expected to fix, and no miss came from map age.

## Verdict

**NO-GO** for coverage-map selection as the stateful lane's selector, with either own contexts or
pytest-testmon. The evidence:

- **Coverage closes the gaps it was meant to close, and they were not where the failures were.**
  With subprocess coverage on, the map sees lazy imports and `importlib` targets, and 8.2% of
  its (file, test) dependencies exist only through child processes. But in both classes,
  coverage missed all seven real failing tests in the window and three of the six detected
  faults. All ten missed tests read repository or host data, which an execution trace does not
  record.
- **The safe variant depends wholly on S2.** With the bh-7uaoi floor added, recall is 14 of 14.
  The floor is the regular expression the NO-GO ADR rejected as a heuristic, and it is 2,495-4,050
  tests, about 28% of lane time. Coverage contributes nothing toward prerequisite 1.
- **The saving is real but bounded.** 54 of 426 mapped runs (12.7%) were eligible. They would
  have saved 12.2% of stateful-lane test time with coverage alone (unsafe) and 9.1% with the floor
  (about 316 s of ideal wall per eligible run, at 16 workers). bh-7uaoi measured 1.8% for one area
  and 6.4% for every area.
- **The upkeep is large.** 120 of the 197 landed changes (61%) invalidate the whole map. A
  rebuild costs 1.75× an uncovered full lane (C, `-n 4`), and the map is only usable for a change
  whose base it has caught up with. Without a rebuild after about six landings a day, most
  eligible changes would fall back anyway.
- **Net of upkeep, the window loses lane time.** Counted in 16-worker lane wall seconds on both
  sides, the 120 full rebuilds would cost at least 120 × 0.75 × 441 s ≈ **39,700 s** extra,
  against about **17,000 s** saved with C+floor (54 eligible runs × about 316 s) or about
  **23,000 s** with C alone (54 × about 426 s, unsafe). That lower bound assumes every rebuild
  rides on a full-lane run that happens anyway, so it adds only coverage's 0.75 lane-equivalent
  overhead. Such a run exists for about three in four triggers: a rebuild is valid only when the
  run's tree equals the tree that lands, and 91 of the 120 triggers had a green mapped run on
  exactly the landed tree (78 a submit run, because `main` had not moved, and 13 only a merge
  run; for 86 the submit tip's tree is the landed tree). The other 29 had none, 8 of them no
  mapped run at all. None of the 11 `postland` runs on `main` is on a change's landed tree; both
  `full-gate-key` runs are, but each change already had a green mapped run there. With the 29 as
  standalone jobs at 1.75 lanes, the realistic upkeep is 91 × 0.75 × 441 s + 29 × 1.75 × 441 s ≈
  **52,500 s**, still above both savings; if all 120 were standalone it would be about
  **92,600 s**. That a submit run was on the landed tree is known only after the change lands;
  instrumenting every mapped run of a trigger change in advance (301 runs) would cost about
  301 × 0.75 × 441 s ≈ 99,600 s, and the same 29 triggers would still need standalone builds,
  because none of their runs is on the landed tree (8 have no mapped run, 21 only have runs on
  other trees): 29 × 1.75 × 441 s ≈ 22,400 s, about **122,000 s** in all (121,900 s). (The review
  approximated the kernel with the HEAD-tree kernel, giving 123 triggers, 94 green on the landed
  tree, 88 with the submit tree landed, 29 without (8 unmapped, 21 with runs only on other
  trees), ≈ 53,500 s, and in advance 310 runs ≈ 102,500 s plus the same 29 standalone builds
  ≈ 22,400 s, about 124,900 s; the figures above use section 6's per-tip kernel.) Further
  assumptions, all favouring selection: the `-n 4` overhead ratio holds at 16 workers (not
  measured); the 1.75× ratio divides a build started at a 5-minute load of about 5.6 by an
  uncovered lane started at 11.3, so the true ratio is likely higher; incremental refreshes are
  excluded; and the saving is the ideal one (perfect packing, no fixed cost). The real net is
  worse.
- **pytest-testmon is not a shortcut.** It needs no code, is MIT-licensed and selects about 41%
  less than C, but it does not measure child processes in 2.4.2, turns selection off under the
  lane's `-m` unless forced, and keeps its decision in a mutable database the carry rules forbid.
  It missed exactly what C missed.

The full stateful lane stays required before submit and before main.

**What it would ship with, if `bh-i6gua.10` decides GO on S2's evidence.** The mechanism would be
C, not TM:

- **Classes:** T and P as defined above, eligible only. Everything else runs the full lane.
- **Selection:** every test whose recorded contexts (setup, call, teardown or a child process)
  executed a changed `.py` file; every changed test module run whole (this covers new tests);
  and the enforced data-reader set from S2.
- **Fall back to the full lane when:** an input is in the kernel; `uv.lock`, `pyproject.toml`,
  the `justfile`, the Python version or the coverage.py version changed; an input is not Python,
  or is deleted, renamed or copied; a changed non-test file has no entry in the map; the map was
  not built at the change's base or brought up to it by incremental refreshes with no full
  rebuild trigger in between; a selected or changed module starts children with a scrubbed
  environment (the four modules in section 5) and is not marked; or the selector errors.
- **Before main:** the full lane stays required; a selected run records its own result and
  never a green `stateful` key (S3).

## Recommendation

For `bh-i6gua.10`; this spike decides nothing.

1. **Do not build coverage-map selection on its own.** Record that coverage fixes lazy imports,
   `importlib` and most subprocesses, but every measured miss was a data read, so coverage does
   not remove prerequisite 1.
2. **Do not adopt pytest-testmon** for this lane: subprocess-blind in 2.4.2, `-m` turns its
   selection off, and its state is outside the tree.
3. **Let S2 decide whether a GO is possible.** The arithmetic for C plus a data-reader set
   whose tests cost a share m of lane time: the window saving is at most about
   12.7% × (0.965 − m) of stateful-lane time (12.7% of runs eligible; C alone selects 3.5% of
   the lane on average). With the regular-expression floor (m ≈ 0.28, partly overlapping C) the
   measured figure is 9.1%; an enforced set costing 5% of the lane would give about 11.6%.
4. **If it is built, build the map from a full-lane run that happens anyway** where one exists
   (coverage on, about 1.75× its cost): the submit or merge run of a rebuild-triggering change,
   which is ineligible, or a post-land run on `main`. That run's map is valid only when its tree
   equals the tree that lands. About three in four triggers in the window (91 of 120) had a
   green run on the landed tree, usually the submit run because `main` had not moved; the other
   29 would be standalone jobs at 1.75 lanes, for a realistic upkeep of about 52,500 s. Which
   submit run was on the landed tree is known only after landing, so instrumenting every trigger
   run in advance would cost about 122,000 s instead: 301 runs at 0.75 lanes (≈ 99,600 s) plus
   the same 29 standalone builds (≈ 22,400 s). Refresh incrementally in between, and gate
   eligibility on the map having caught up with the change's base. Even with every rebuild
   riding on an existing run, the Verdict's netting shows the upkeep exceeding the window's
   saving.
5. **Two small findings outside selection:**
   - `test_daemon_factory.py::test_factory_reads_hq_dependency_without_fetching_legacy_status`
     failed under coverage's slowdown with `hq_status_timeout` and passed without coverage. It
     depends on a short real deadline, a candidate for the timing-flake sweep (`bh-91j1j`).
   - `test_cli_plugin_mounts.py`, `test_seat_program.py`, `test_hq_sql_transport.py` and
     `test_py311_dataclass_defaults.py` start children with an environment that drops the
     parent's variables, so no subprocess measurement reaches them.

## What this spike did not measure

- **Per-change maps.** The map was built once, at `c8a3c162`, and applied to changes from up to
  19 days earlier, to stay inside the host budget. No failing test was missing from the map, but
  the selected sets of old changes are approximations of what a map at their base would give.
- **Line-level own contexts.** C was evaluated at file level only. TM stands in for a finer
  granularity.
- **TM on the red runs and on 7 of the 25 eligible changes.** Their diffs do not apply in
  reverse to `c8a3c162`; TM's misses on the red runs are inferred from TM ⊆ C, which held on all
  18 changes it was run on, and on all seven faults.
- **TM's window saving**, and TM on the kernel side check.
- **16-worker costs.** Builds, refreshes and the fault run were at `-n 4` (`-n 2` for the
  incremental refreshes) at a 5-minute load of about 5-11. Ideal wall savings are computed from
  a 16-worker reference run's per-test times, assume perfect packing and ignore fixed costs; only
  two selections were run for real (15 s and 96 s at `-n 4`, load 8).
- **Repeatability.** Each lane configuration ran once. The two build-run failures passed in the
  fault run and were not re-run on their own. TM's incremental refresh re-ran its build-run
  failure (`test_role_execution`) on the fault-applied tree; that run had one failure beyond the
  four expected fault tests, most likely this test failing again under testmon, but the saved
  log does not name it.
- **The peak transient disk use** of the build (at least 929 MB was seen mid-run), and memory.
- **The 13 kernel-side misses** that the floor does not match were not triaged for cause.
- **Children not started through `subprocess.Popen`** in the worker (`os.posix_spawn`,
  `os.exec*`, grandchildren) are not in the section 5 census.
- **The integration lane.** Only the stateful lane was mapped.
- **S2 and S3 questions:** which tests read data (beyond the regular-expression floor), and how a
  selected run is recorded and carried.
