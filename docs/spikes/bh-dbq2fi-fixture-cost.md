# Spike `bh-dbq2fi` — where does fixture setup time go, and which fixtures could use a fake?

**Bead:** `bh-dbq2fi` · **Seat:** `dev/d3` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-6mdg91` (DECISION: mock-provider fakes for the costliest fixtures —
go or no-go), under epic `bh-n3m9n8`

## Question

How much of the stateful lane (about 19k tests, about 430 s) and the integration lane (bound by
Dolt and `bd` server tests) is fixture setup? For the five costliest fixtures in each lane, which
tests need the real provider (`bd`, a Dolt server, `git`, a `bh` subprocess), which could run on
an in-memory fake, and what would that fake be?

What this spike does **not** do:

- It changes no product code or tests.
- It does not measure the `pants_profile` or root-composition partitions.
- It does not make the GO/NO-GO call. The operator makes that call on `bh-6mdg91`. The Verdict
  section below sets out the evidence for each answer and leaves the decision open.

## Method

1. **Instrumentation.** A throwaway pytest plugin (`-p fixture_cost`, source in the appendix)
   records, for each xdist worker:
   - the **self** setup time of every fixture. A hookwrapper on `pytest_fixture_setup` does
     this. pytest sets up a fixture's dependencies before it calls that hook, so the time
     excludes them.
   - which test triggered each setup.
   - each test's `setup` / `call` / `teardown` durations from `pytest_runtest_logreport`, which
     is the same data `--durations` reads.
   - the wall time of every child process from `Popen()` to reaping. This is grouped by
     provider (`git <sub>`, `bd <sub>`, `dolt <sub>`, `bh`, and so on) and charged to the test
     and phase that reaped the process.
2. **Lane selection, same as the gate.** Each lane ran under `scripts/test-watchdog.py` and
   `scripts/hermetic.sh` with `--dist worksteal`, `BH_TEST_WORKSTEAL_PACK=1`,
   `BH_TEST_PREFILTER=1`, `BH_DOLT_SLOTS=12` and the lane's own `-m` expression:
   - stateful: `not integration and not pants_profile`, plus the root-composition `--ignore`
     args
   - integration: `integration`
3. **Shards and the lock.** Each shard was a separate `flock` on the shared validation lock,
   with `/proc/loadavg` at or below 12 checked inside the lock. Each shard ran at `-n 4`, the
   cap for ad-hoc runs. The stateful lane was split into 3 file shards and the integration lane
   into 4. Shards were balanced with `tests/harness/test_durations.json`.

   | lane | shards | wall per shard | tests | outcome |
   |---|---|---|---|---|
   | stateful | 3 × `-n 4` | 595 / 805 / 532 s (shard 2 is contention, see note) | 19,408 | 19,310 passed, 98 skipped |
   | integration | 4 × `-n 4` | 708 / 664 / 726 / 658 s | 631 | 626 passed, 5 skipped |

   The stateful shard 2 wall time (805 s, against 532 and 595 s for the other two) is host
   contention, not a property of its tests, so do not read it as shard cost.

4. **Aggregation.** Fixture times are summed across workers and keyed by
   `argname@defining-module`. "Tests set up for" counts the tests that triggered a setup.
   For module- and session-scoped fixtures, the number of users comes from each item's fixture
   closure.
5. **Classifying need for the real provider.**
   - Sandbox fixtures that only isolate a provider: the test **spawned** that provider. This is
     a lower bound on need, because a test that only reads an environment variable is counted
     as not needing it.
   - Provider fixtures: the test's subject was read from its module docstring and assertions.
6. **From worker-seconds to lane wall time.** Each measured saving in worker-seconds is
   divided by the lane's worker count (16 stateful, 24 integration; `justfile`
   `stateful_workers` / `integration_workers`). worksteal plus LPT packing keeps the workers
   level, so wall time is roughly worker-seconds ÷ workers. A shard run at `-n 4` sees less
   contention than the lane does. Scaling to the lane's real worker-seconds gives an upper
   bound:
   - stateful: 16 × 430 s = 6,880 against 4,766 measured, ×1.44
   - integration: 24 × about 680 s = 16,300 against 10,803 measured, ×1.51

   Estimates are therefore stated as a range from the unscaled figure to the scaled one.

The raw per-worker JSON, the plugin and the aggregation scripts are kept on the host (not
committed) at `/data/bees/beadhive/scratch-builds/d3/bh-dbq2fi/fixture-cost/`.

## Evidence

### E1 — How much of each lane is setup

| lane | setup s | call s | teardown s | setup share | fixture self-setup s |
|---|---|---|---|---|---|
| stateful | 1,470 | 3,272 | 24 | **30.8 %** | 1,420 |
| integration | 1,263 | 9,526 | 15 | **11.7 %** | 1,261 |

Child-process wall time by provider and phase. Long-lived servers (`dolt sql-server`, `bd serve`,
`git cat-file --batch`, the git broker) are left out, because their time is lifetime, not work.

| lane | provider | phase | spawns | wall s | share of lane |
|---|---|---|---|---|---|
| stateful | `git` | call | 95,146 | 728 | 15 % |
| stateful | `git` | setup | 6,360 | 55 | 1 % |
| stateful | `bd` + `dolt` CLI | call | 896 | 135 | 3 % |
| stateful | `bh` / `beadhive` subprocess | call | 541 | 135 | 3 % |
| integration | `bd` | call | 8,917 | 4,699 | **43 %** |
| integration | `dolt` CLI | call | 7,552 | 1,087 | 10 % |
| integration | `bd` (mostly `bd init`) | setup | 807 | 953 | 9 % |
| integration | `git` | call | 17,973 | 447 | 4 % |

In the stateful lane, `tests/test_work.py` alone accounts for 664 s of the `git` call time
(50,050 spawns across 428 tests). In the integration lane, `bd` plus the `dolt` CLI come to
6,739 of 10,803 worker-seconds (62 %; the three rows above sum to 6,739). That time is spent
mostly in **test bodies**, not in fixtures. The heaviest modules are `test_runtime_conformance`
(610 s), `test_fence_composed_int` (439 s), `test_intake_bead_store_int` (374 s) and
`test_hive_forward_int` (359 s).

### E2 — Setup seconds per fixture, stateful lane (top 15 of 1,420 s)

| fixture | defined in | scope | setups | total s | mean s |
|---|---|---|---|---|---|
| `rendered_ledger` | `tests/unit/modules/config/test_dependency_ledger` | session | 4 | 144.7 | 36.17 |
| `_no_host_process_version_scan` | `tests/conftest` (autouse) | function | 19,391 | 128.0 | 0.007 |
| `_sandbox_bh_home` | `tests/stateful_fixtures` | function | 17,231 | 114.1 | 0.007 |
| `_sandbox_global_git_config` | `tests/stateful_fixtures` | function | 17,217 | 104.9 | 0.006 |
| `_sandbox_dolt_root` | `tests/stateful_fixtures` | function | 17,217 | 101.7 | 0.006 |
| `_sandbox_shared_server` | `tests/stateful_fixtures` | function | 17,217 | 101.3 | 0.006 |
| `_sandbox_claude_home` | `tests/stateful_fixtures` | function | 17,218 | 99.9 | 0.006 |
| `_sandbox_workspace_root` | `tests/stateful_fixtures` | function | 17,217 | 99.8 | 0.006 |
| `_sandbox_validation_host` | `tests/stateful_fixtures` | function | 17,217 | 98.8 | 0.006 |
| `_sandbox_codex_home` | `tests/stateful_fixtures` | function | 17,218 | 98.4 | 0.006 |
| `composition_evidence` | `test_transport_composition_roots` | session | 2 | 80.1 | 40.04 |
| `both_trees` | `test_cli_fastpath_work` | module | 2 | 42.8 | 21.40 |
| `tmp_path` | `_pytest.tmpdir` | function | 8,537 | 39.7 | 0.005 |
| `proof` | `test_capability_closeout` | module | 2 | 20.4 | 10.19 |
| `hive` | `test_work` | function | 555 | 17.7 | 0.032 |

### E3 — Setup seconds per fixture, integration lane (top 15 of 1,261 s)

| fixture | defined in | scope | setups | total s | mean s |
|---|---|---|---|---|---|
| `bd_hive` | `test_runtime_conformance` | module | 25 | 242.9 | 9.72 |
| `tls_hive` | `test_hive_forward_int` | function | 5 | 184.9 | 36.98 |
| `backend` | `test_hq_authority_backend` (+ 8 importing modules) | function | 92 | 176.1 | 1.91 |
| `template` | `test_intake_bead_store_int` | module | 27 | 155.0 | 5.74 |
| `operator_replica` | `test_hive_forward_int` | function | 3 | 63.4 | 21.12 |
| `bd_hive` | `test_seat_manager_conformance` | module | 6 | 58.5 | 9.74 |
| `rejoined` | `test_fence_orphan_int` | function | 7 | 43.0 | 6.14 |
| `store` | `test_runtime_loop_contract` | function | 4 | 39.4 | 9.84 |
| `open_replica` | `test_write_policy_int` | function | 2 | 29.4 | 14.68 |
| `adopted` | `test_fence_data_int` | function | 5 | 27.1 | 5.42 |
| `template` | `test_intake_link_int` | module | 4 | 24.1 | 6.03 |
| `fleet` | `test_hq_dolt_remotes_e2e` | function | 2 | 23.9 | 11.96 |
| `template` | `test_intake_hold_int` | module | 4 | 23.3 | 5.82 |
| `template` | `test_intake_milestones_int` | module | 3 | 17.4 | 5.81 |
| `template` | `test_intake_investigate_int` | module | 3 | 16.9 | 5.65 |

The `stateful_fixtures` sandboxes cost about 1 ms per test in this lane. With only about 40
tests per worker, their setup cost stays small.

### E4 — The largest stateful setup cost is a directory scan, not a provider

pytest's `TempPathFactory.mktemp(name)` defaults to `numbered=True`. That calls
`make_numbered_dir` (`_pytest/pathlib.py:224-228`), which runs `scandir` over the **whole
per-worker basetemp** on every call to find the next suffix. Each stateful test calls it nine
times:

- eight `stateful_fixtures` sandboxes at `tests/stateful_fixtures.py:375`, `466`, `477`,
  `503`, `533`, `566`, `667` and `693`
- `_no_host_process_version_scan` at `tests/conftest.py:64`

`tmp_path` (`_pytest/tmpdir.py:282-287`) adds a tenth call. Each call also leaves a new entry
behind, so the cost per test grows linearly with how many tests the worker has already run,
and the cost per worker grows quadratically.

- **Measured in the lane run.** The nine sandbox fixtures cost 9 ms per test over a worker's
  first ~170 tests and 90–106 ms per test by its ~1,400th test. This trend shows on every
  worker; two of them:
  - gw0: 9.0 → 19.5 → 30.7 → … → 91.0 ms
  - gw1: 9.0 → … → 106.4 ms
- **Reproduced in isolation.** On tmpfs, `make_numbered_dir` took 1.2 ms at 1,000 entries,
  3.3 ms at 4,000, 10.5 ms at 8,000 and 13.1 ms at 12,000. `tempfile.mkdtemp` in the same
  directory of about 13,000 entries took 0.014 ms.
- **Total.** These ten fixtures cost 987 s. The cost of the same calls at each worker's
  near-empty baseline (median of its first 50 tests) is 105 s. The scan therefore accounts for
  **882 worker-seconds**, or 18.5 % of the measured stateful lane.

The sandboxes are already fakes: they point `BH_HOME`, the Dolt root, the git global config and
similar settings at scratch directories. Almost all of their cost is the directory scan. A
different provider would not change it.

### E5 — How many tests use the provider that each sandbox isolates (stateful)

| sandbox | provider it isolates | tests | spawned that provider | did not | self-setup s of tests that did not |
|---|---|---|---|---|---|
| `_sandbox_dolt_root`, `_sandbox_shared_server` | `bd` / `dolt` | 17,217 | 537 (3.1 %) | 16,680 | 101 / 102, 101 / 101 |
| `_sandbox_global_git_config`, `_sandbox_workspace_root` | `git` | 17,217 | 2,979 (17 %) | 14,238 | 96 / 105, 91 / 100 |
| `_sandbox_claude_home`, `_sandbox_codex_home` | `claude` / `codex` homes | 17,218 | 0 | 17,218 | 100 / 100, 98 / 98 |
| `_sandbox_bh_home`, `_sandbox_validation_host`, `_no_host_process_version_scan` | in-process `bh` config and host state | 17,217–19,391 | not measurable by spawn | — | — |

`tests/stateful_fixtures.py` gives these sandboxes to every test under `tests/` except
`tests/unit/`. It does this through `legacy_stateful_test_scope`, inserted by
`pytest_collection_modifyitems` (lines 188-206). Its docstring already describes moving tests
into `tests/unit` and having them name only the concern fixtures they need. E5 measures how
much room that leaves.

### E6 — Integration setup cost repeats because module fixtures churn under LPT packing

`harness/duration_order.pack` bins tests by duration, and `_interleave_dolt_items`
(defined at `tests/stateful_fixtures.py:171`, called at `:206`) reorders them, so each worker
runs tests from different
modules interleaved. Each time a worker moves to another module, pytest tears down
that module's fixtures, so they are set up again.

| module fixture | setups | worker processes that ran it | mean s | setups beyond one per worker (s) |
|---|---|---|---|---|
| `bd_hive@test_runtime_conformance` | 25 | 4 | 9.72 | 204 |
| `template@test_intake_bead_store_int` | 27 | 4 | 5.74 | 132 |
| `bd_hive@test_seat_manager_conformance` | 6 | 4 | 9.74 | 19 |
| `template@test_intake_{hold,milestones,investigate}_int` | 10 | 7 | 5.8 | 18 |
| `_prepared_hqs@test_hq_authority_backend` (+ importers) | 63 HQ preparations | 19 (worker, module) pairs | 2.76 | 121 |

The `backend` fixture costs **0.08 s** in its steady state (restore a snapshot, start the git
broker). Its mean of 1.9 s comes from 63 of its 92 setups landing just after the module-scoped
`_prepared_hqs` cache was torn down, each paying a 2.76 s HQ preparation. Across the lane,
churn wastes about **494 worker-seconds**.

The six `intake_*_int` templates are identical: `git init` followed by
`init_embedded(root, SCOPE.operational_prefix)`. Each module builds its own, and together they
took 43 `bd init`s at about 5.8 s each, about 248 s in all.

### E7 — Top 5 fixtures per lane: tests that need the real provider and tests that could use a fake

#### Stateful lane

| # | fixture | setup s | real-provider-needed tests | fake-eligible tests | proposed fake |
|---|---|---|---|---|---|
| 1 | `rendered_ledger` | 144.7 | 4 of 4: they check that the **live** dependency ledger is current | 0 | none. The cost is one 36 s in-process render plus 3 workers waiting on it in `harness.shared_build.build_once`; no provider is involved |
| 2 | `_no_host_process_version_scan` | 128.0 | not a provider fixture: it is already a fake (scratch unit dirs and an empty `fleet_readers`) | all 19,391 already run on the fake | none needed. Avoid the numbered-dir scan: create the scratch dir lazily or with `tempfile.mkdtemp(dir=basetemp)` |
| 3 | `_sandbox_bh_home` | 114.1 | in-process config readers; the fake-eligible count is unmeasurable by spawn evidence. An alternative method is to trace which tests read `BH_HOME`-derived paths (for example an audit hook or a read-recording stub on the config loader) and count the tests with no reads | — | none needed. It is already a scratch-home fake; avoid the scan (E4) |
| 4 | `_sandbox_global_git_config` | 104.9 | 2,979 spawned `git` | 14,238 never ran `git` | not a fake. Drop the fixture from the 14,238 tests by moving them to `tests/unit` scope; avoid the scan for the rest |
| 5 | `_sandbox_dolt_root` | 101.7 | 537 spawned `bd` / `dolt` | 16,680 never ran either | not a fake. Same as #4 |

#### Integration lane

| # | fixture | setup s | real-provider-needed tests | fake-eligible tests | proposed fake |
|---|---|---|---|---|---|
| 1 | `bd_hive` (`test_runtime_conformance`) | 242.9 | 36 of 36 (+ 11 in `test_seat_manager_conformance`): the real-`bd` half of the runtime conformance suite (`TestLocalRuntimeConformanceOnBd` and its subclasses) | 0. The hermetic half already runs the same suite on the existing in-memory `FileHive` (`TestLocalRuntimeConformance`) | none. Remove the 204 s of churn (E6) instead |
| 2 | `tls_hive` | 184.9 | 5 of 5: forwarded writes over TLS to a real `dolt sql-server` (`docs/FORWARD-WRITE-PATH.md`) | 0 | none |
| 3 | `backend` | 176.1 | 92 of 92: the subject is the git-remote authority backend and its broker | 0. A fake saves at most the 0.08 s steady state | none. Remove the 121 s of churn (E6) instead |
| 4 | `template` (`test_intake_bead_store_int`) | 155.0 | 45 of 45: the real-`bd` half of the report-store contract (`run_report_store_case`) | 0. The fake half already runs in `tests/test_intake_bead_store.py` and `tests/test_intake_api_store.py` over `FakeBd` / `harness.beads_service_fake` | none. One run-wide template for all six intake modules (E6) |
| 5 | `operator_replica` | 63.4 | 3 of 3: forward-write replica against a real server | 0 | none |

For the integration top 5, every user of a costly provider fixture is a test **of** that
provider's semantics. The intake modules' docstrings, for example, say they pin "what the
design relies on from bd 1.3.0". Where a fake-backed twin of the same contract makes sense, it
already exists and already runs in the stateful lane.

### E8 — Existing seams a new fake would plug into, if one were ever wanted

- `beadhive.engine.Engine` (`src/beadhive/engine.py:572`) is the `bd` port. `get_engine()`
  (`:1854`) chooses the adapter from `beads.engine` and today implements only `bd`.
- Tests already contain about ten ad-hoc `FakeBd` classes: `test_work_queue`,
  `test_intake_bead_store`, `test_localloop`, `test_backfill_bd` and others. They also have
  `harness.beads_service_fake` (a Beads HTTP fake over a `FakeBd` world) and
  `runtime.conformance.FileHive`.
- `git` has no port. The 728 s of `git` call time in the stateful lane (E1) runs through
  `beadhive.run` directly.

### E9 — Estimated saving per lane

Method: measured worker-seconds saved, scaled to the lane's worker count, as a range from the
unscaled `-n 4` figure to the figure scaled for contention (Method, step 6).

| lane | change | basis | worker-s saved | lane wall saved |
|---|---|---|---|---|
| stateful | O(1) sandbox directories (E4) | 882 worker-s of excess, scaled by Σ(tests per worker)²: lane 16 × 1,213² = 23.5 M against measured 32.3 M → 642 | 642–925 | **≈ 40–58 s of ≈ 430 s (9–13 %)** |
| stateful | move tests that never spawn a provider out of the sandbox scope (E5) | the remaining ≈ 105 s baseline | ≈ 75–110 | ≈ 5–7 s |
| stateful | in-memory fakes for the top-5 fixtures | none of them is a provider fixture (E7) | 0 | **0 s** |
| integration | no module-fixture churn (E6): session-scoped, copy-on-acquire templates, like the existing `cluster_pool` pattern | 494 worker-s measured | 494–745 | **≈ 20–31 s of ≈ 660–700 s (3–4.5 %)** |
| integration | one shared intake `bd init` template instead of six (E6) | about 16 per-worker inits × 5.8 s beyond the churn fix. This assumes 16 workers (4 shards × `-n 4`); a lane that runs 24 workers would have 24 inits, so scale the saving by 1.5 | ≈ 90–140 | ≈ 4–6 s |
| integration | in-memory fakes for the top-5 fixtures | 0 eligible tests (E7) | 0 | **0 s** |

The two integration rows for E6 above are separate increments. The first removes module-fixture
churn. The second removes the remaining per-worker intake inits beyond that fix, so they add.

For scale: integration wall time is dominated by `bd` and `dolt` calls inside test bodies
(6,739 worker-s, 62 %). Cutting that cost means either faster providers or fewer real-provider
tests. Either way it changes what the integration lane proves, which is a coverage decision,
not a fixture fake. Lane figures: stateful wall from this bead. Integration wall from the
`bh-jpwap4` entry of 2026-12-09T03:36:57Z in the speed-run RUNLOG: 702 s measured, 660 s ideal.

## Verdict — **open; the operator decides on `bh-6mdg91`**

**Decision (added after merge).** The verdict was deferred to `bh-6mdg91` by instruction. The
operator decided **NO-GO** on 2026-12-10. The harness wins identified here (O(1) sandbox
directories, no module-fixture churn) are filed as `bh-0sixtd`.

The dispatcher's brief reserves the GO/NO-GO call for the operator. The evidence bears on each
answer as follows.

- **On fakes as `bh-6mdg91` scopes them.** Among the top 5 fixtures in each lane, no test is
  eligible for an in-memory provider fake (E7).
  - Stateful: the costly fixtures are already fakes, and what they cost is a pytest directory
    scan.
  - Integration: the costly fixtures back tests whose subject is the real provider, and their
    fake-backed twins already exist.
  - A fakes molecule as scoped in `bh-6mdg91` would save about 0 s in either lane (E9).
- **What the measurements do show.** Fixture setup time can be recovered without any fake:
  - stateful: ≈ 40–58 s from O(1) sandbox directories
  - integration: ≈ 20–31 s from ending module-fixture churn, plus ≈ 4–6 s from one shared
    intake template

  These are test-harness changes under `tests/`, not fakes for providers.

## Recommendation

These are inputs for `bh-6mdg91`, not a decision.

1. **If the decision is NO-GO on fakes:** record E7 and E9 in the close reason. The fixtures the
   decision names either are fakes already or test the real provider.
2. **Whatever the decision on fakes, these measured wins exist and none needs a new port.** A
   follow-up could file them, through the planner, as test-harness beads:
   - **Stateful, about 40–58 s:** allocate sandbox directories in O(1). Options:
     `tmp_path_factory.mktemp(<unique>, numbered=False)`, `tempfile.mkdtemp(dir=getbasetemp())`,
     or one numbered per-test parent with plain subdirectories. Apply this in the eight
     `stateful_fixtures` sandboxes and `conftest._no_host_process_version_scan`. Guard it with a
     test that setup cost per test stays flat as the basetemp grows. The guard must assert on
     the count of `scandir` calls, not on time.
   - **Integration, about 20–31 s:** make `bd_hive`, the intake `template`s and `_prepared_hqs`
     session-scoped and copy-on-acquire through `harness.shared_build` or the `cluster_pool`
     rewind pattern. That stops LPT packing from tearing them down. Fold the six intake
     templates into one run-wide template.
   - **Stateful, about 5–7 s and slower to land:** keep moving tests that never spawn `git`,
     `bd` or `dolt` into `tests/unit`, so they lose the sandbox scope (E5). This is the
     migration the module docstring already describes.
3. **If the decision is GO on fakes anyway:** the only measured place a fake could pay is
   **call** time, which this spike's question did not cover.
   - `git` in `tests/test_work.py`: 664 s, 50k spawns. Those tests exercise `bh work`'s git
     lifecycle, and `git` has no port (E8), so this would start with a port design molecule
     (see the port/adapter-first rule).
   - `bd` / `dolt` in integration test bodies: 62 % of that lane. Faking these removes what the
     lane exists to test.

   A GO would then need rescoping from "fakes for the costliest fixtures" to one of those two
   targets, with its own spike.

<details>
<summary>Appendix — the measurement plugin (not committed as code)</summary>

```python
"""Per-fixture setup self-time, per-test phase times, per-test child-process wall time.
Load with PYTHONPATH=<dir> pytest -p fixture_cost; writes $FIXTURE_COST_OUT/<worker>.json."""
import json, os, subprocess, time
from collections import defaultdict
import pytest

_fix = defaultdict(lambda: {"n": 0, "s": 0.0, "max": 0.0, "scope": ""})
_by_test, _phases, _closure = defaultdict(dict), {}, {}
_procs = defaultdict(lambda: defaultdict(dict))
_current = ["<none>", "<none>"]
_orig_init, _orig_exit = subprocess.Popen.__init__, subprocess.Popen._handle_exitstatus

def _init(self, args, *a, **k):
    self._fc_t0, self._fc_label = time.perf_counter(), _label(args)  # e.g. "bd init", "git push"
    return _orig_init(self, args, *a, **k)

def _exit(self, *a, **k):
    if getattr(self, "_fc_t0", None) is not None:
        rec = _procs[_current[0]][_current[1]].setdefault(self._fc_label, [0, 0.0])
        rec[0] += 1; rec[1] += time.perf_counter() - self._fc_t0; self._fc_t0 = None
    return _orig_exit(self, *a, **k)

subprocess.Popen.__init__, subprocess.Popen._handle_exitstatus = _init, _exit

@pytest.hookimpl(hookwrapper=True)
def pytest_fixture_setup(fixturedef, request):   # dependencies are already set up: SELF time
    t0 = time.perf_counter(); yield; dt = time.perf_counter() - t0
    k = f"{fixturedef.argname}@{getattr(fixturedef.func, '__module__', '?')}"
    r = _fix[k]; r["n"] += 1; r["s"] += dt; r["max"] = max(r["max"], dt); r["scope"] = fixturedef.scope
    node = getattr(request, "_pyfuncitem", None) or request.node
    _by_test[node.nodeid][k] = _by_test[node.nodeid].get(k, 0.0) + dt

@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(items):
    _closure.update({i.nodeid: list(i.fixturenames) for i in items})

# plus: setup/call/teardown hookwrappers that set _current = [nodeid, phase];
# pytest_runtest_logreport recording report.duration per phase; pytest_sessionfinish dumping
# {fixtures, by_test, phases, closure, procs} as JSON.
```

</details>
