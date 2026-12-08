# Spike `bh-7uaoi` — can one bounded area run a selected subset of the stateful lane safely

**Bead:** `bh-7uaoi` · **Seat:** `dev/speed-4` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-d4px1` (operator go/no-go on selective stateful runs for one bounded
area), under epic `bh-ej102`. `bh-i6gua` and `bh-s9qgm` stay deferred; this spike does not
un-defer them.

## Question

For one bounded area of `src/`, is there a dependency closure and a fail-closed fallback such
that a change confined to that area could run only a selected part of the stateful lane
(`just attest-stateful`) without missing a failure that the full lane catches? And is the saving
large enough to be worth building?

This spike does not change any gate profile, key catalog or selector. It does not ask whether
the full lane can be dropped before main: the full lane stays required before main whatever the
verdict.

## Method

### Sample, fixed before any comparison was run

What was pre-registered, and what was not. Only the sample size N (172 changes, 446 runs) was
fixed and committed in `fb5a6c0f`, before any selection was compared with a full-lane result.
The eligibility rule v1, the kernel and the floor regex were designed afterwards, in the
results commit `4deaa1df`, and the floor was designed after reading the red-run list. Rule v1
is therefore not pre-registered: its 4-of-4 catch of the real failures is a fit to known
failures, not an out-of-sample result. Two pre-registered Method sentences were also reworded
in the results commit: "every run" became "every mappable run", and "detached worktree" became
"disposable clone". The sample:

- **172 real changes.** Every `chore(merge): bead <id>` or `chore(merge): batch <group>`
  merge reachable from `main` at `f74aeff2` (2026-12-08T04:18Z) and committed on or after
  2026-11-20. For each, the change is `merge-base(P1, P2)..P2`, where `P1` is the merge's first
  parent and `P2` is the landed bead tip.
- **446 stateful-lane run records.** Every run manifest under `.git/bh/validation/runs/` with
  command `just attest-stateful` that started between 2026-11-20T00:00Z and 2026-12-08T07:00Z.
  Each is a complete run of the lane against one tree, with its JUnit report. A run is mapped to
  one of the 172 changes through its `bead` field. Its change is
  `merge-base(run sha, P1)..run sha`, so an earlier red submit is judged on the diff it actually
  ran against. A run that cannot be mapped is counted and reported as unmappable, not dropped.

Every change and every mappable run gets a decision (selected or full lane). Only changes the
rule finds eligible are compared with the full-lane result. The comparison counts a **miss**
when a test failed in the full lane and was not in the selected set. A miss without a fixed
cause means NO-GO.

Disclosure: the list of red runs (bead, failing test ids) was read during the survey that chose
the area, before the sample above was written down. No selection was compared with a result
before this section was committed.

### Shadow procedure

Shadow means: compute what the selection would skip, still run everything, and compare. For the
historical runs, "everything" is the recorded full-lane run. Injected faults (below) get a fresh
full-lane run. Faults live only in a disposable clone (`git clone --shared`, detached, no
remote) under `/data/bees/beadhive/scratch-builds/disp-speed/bh-7uaoi/` and are never committed.

Runs are made at `-n 4` under the shared validation flock, with `BH_DOLT_SLOTS=12` and
`BH_TEST_TIMEOUT_SECONDS=2400`. The fault run is `BH_GRANT_CPUS=4 just stateful-native`, which
is the lane's own recipe with its worker count replaced by the grant variable.

### Choosing the area

Two candidates were examined before choosing.

- **Contract/wire** (the bead's suggestion). Its real inputs are broad. The operation catalog
  (`src/beadhive/operation_catalog.py`) is an alias of `src/beadhive/kernel/operations/`, which
  embeds the CLI's parameter rows as a string table and is checked against the live Typer CLI.
  `kernel/operations/__init__.py` is inside the test kernel defined below, so any catalog change
  already needs the full lane. Most of the rest of the area is data: `docs/schemas/**/*.json`,
  `src/beadhive/schemas/contracts/**`, and checked artifacts that tests read by path. An import
  closure cannot see a read by path, so every data change falls back to the full lane. In the
  sample, one change (`bh-3k9l8`) touched the wire area without touching the kernel or data.
- **`src/beadhive/runtime/`** (chosen). This is the role-runtime package: `RoleHandle`, the seat
  manager entry point `runtime/manager.py`, and the conformance kit `runtime/conformance/`. It is
  13 Python files in its own subpackage. Two of them, `runtime/__init__.py` and
  `runtime/protocol.py`, are inside the kernel and fall back to the full lane. It already has the
  shared contract test that the design asks for when callers use fakes: the kit's `CHECKS` run
  against a fake runtime in `tests/test_runtime_conformance.py` and against the real seat manager
  in `tests/test_seat_manager_conformance.py`. Three of the 172 changes were confined to it.

### Closure and fallback (rule v1, designed after the sample was fixed; not pre-registered)

Inputs are the change's paths that match the stateful key's existing path selectors
(`src/*`, `tests/*`, `scripts/*`, `docs/{design,proof,schemas}/*.json`,
`docs/schemas/*.jsonl`, `pyproject.toml`, `uv.lock`, `justfile`). Paths that do not select
stateful today (for example `docs/*.md`) stay out of scope, as they are now.

A change is **eligible** only when all of these hold:

1. every input is a file under `src/beadhive/runtime/` or a test module
   `tests/**/test_*.py` outside `tests/harness/` and `tests/fixtures/`;
2. at least one input is under `src/beadhive/runtime/`;
3. no input is deleted, renamed or copied;
4. no runtime input is in the **kernel**, and every one is a module the graph knows.

The **kernel** is everything the root `tests/conftest.py` and its `pytest_plugins`
(`stateful_fixtures`, five `harness.*` plugins) can import, counting imports inside function
bodies. The root conftest's autouse fixtures import `path_duplicates`, `fleet_reader_guard`,
`process_versions` and `outbox_pacing` for every test (and `testing.intake.pacing` when a pacer
is built), so every test depends on the kernel.

Anything else is **fallback: run the full lane**. That includes unknown paths, data files,
`pyproject.toml`, `uv.lock`, `justfile`, harness and conftest changes.

The **selected set** of an eligible change is the union of:

- the **closure**: every test module whose transitive imports, counting function-body imports,
  dotted module names in string literals, and the implicit conftest edges, reach a changed
  runtime file or a changed test module;
- the changed test modules themselves;
- the **floor**: every test module whose source matches a tree-scanner pattern (`rglob(`,
  `ls-files`, `ast.parse(`, `os.walk(`, `.glob("**`, a `src/beadhive` path literal, a
  `/ "src"` path join, or `inspect.getsource`). These tests read the repository as data, so no
  import graph reaches them.

Rule v0, reported alongside for contrast, is v1 without the floor.

### Tools

The bead asks to reuse existing selection tooling. What exists today:

- the native `paths` impact backend (`src/beadhive/adapters/impact_paths.py`), which selects
  whole attest keys by fnmatch and has no test-level closure;
- the `PACKAGE_TESTS` registry in the same module, a hand-registered root-test list per
  workspace package, used by the root-composition key;
- the Pants graph (`pants.toml`, the `BUILD` files, `packages/beadhive-pants`);
- `scripts/test_impact_selector.py`, which always answers "full" because its closure verifier
  was retired.

The Pants graph could not answer for this area (Evidence 2). The closure was therefore computed
with a throwaway static import scan, used only as the audit tool for this spike: Python `ast`
over `src/`, `tests/`, `scripts/` and `packages/*/{src,tests}`. It is not committed and is not a
proposed mechanism. The scripts, every intermediate JSON file and the logs are in
`/data/bees/beadhive/scratch-builds/disp-speed/bh-7uaoi/`.

Per-file test cost comes from the JUnit report of the green stateful run
`run-96b37238ea000c0fdd0fe251770a2320` (tree `dd527dac`): 671 test files, 15,653 cases, and
5,763 s summed per-test time under 16 workers. Summed time is not wall time. This reference run
is smaller than the current lane (about 19.2k cases), and files added since count as zero cost,
so the cost figures describe that reference run, not the current lane.

## Evidence

1. **The stateful lane is selected by most changes, and many of its reds come from generated
   evidence, not from changed behaviour.** 139 of the 172 changes have a stateful input. In the
   window, 71 of the 446 stateful runs were red. Twenty-six
   failed only in the three config evidence tests (`test_dependency_ledger`,
   `test_module_evidence`, `test_structural_metrics` under `tests/unit/modules/config/`), and 33
   failed in at least one of them. Those tests rebuild checked generated evidence by scanning the
   whole source tree, and `just generated-evidence-check` runs them in 20-45 s. The fleet's hive
   entry does not set `work.validate.precheck`, so that check does not run before the keys today.

2. **The existing Pants graph cannot answer for this area.**
   `pants dependents --transitive src/beadhive/runtime/manager.py` fails closed with
   `UnownedDependencyError`: `src/beadhive/runtime/` has no `BUILD` owner, and
   `packages/beadhive-gascity/src/beadhive_gascity/runtime.py` imports it. With
   `--python-infer-unowned-dependency-behavior=warning` on the command line (no config change),
   `pants peek ::` completes, but 84 targets have unowned imports. 98 of the unresolved import
   names are `beadhive.runtime.*` (53 unique; 10 of the 98 are under
   `packages/`) and most of the rest are test-to-test imports. Three edges are
   dropped with only a warning because two targets own the same module: the
   `harness.collection_prefilter`, `harness.worksteal_pack` and `harness.schedule_telemetry`
   imports of `test_collection_prefilter.py`, `test_duration_order.py` and
   `test_schedule_telemetry.py`. A dropped edge under-selects without failing. The `paths`
   backend selects whole keys, not tests, and `test_impact_selector.py` always answers "full".

3. **The kernel covers most of `src/`.** With function-body imports counted, the root conftest
   and its plugins reach 456 of the 664 files under `src/beadhive/` (69%). With module-level
   imports only, they reach almost nothing. The difference is lazy imports: `src/beadhive/` has
   1,832 indented `import` / `from` statements against 5,355 at module level. Counting only
   module-level imports would be unsound, because a fixture that calls into a module runs its
   lazy imports. Separately, 137 test modules start `bh` or `python -m beadhive...` as a
   subprocess, and `src/beadhive/` has `importlib.import_module` calls with computed names. The
   earlier figure of 10 came from a hand classification that no kept script reproduces, and a
   rough grep gave about 16. An AST recount (`ast.Call` named `import_module` whose first
   argument is not a string literal) finds 21 of 149 calls: 9 names, 9 f-strings, 2 attributes
   and 1 subscript. Many of those names are module constants, so the true dynamic-target count
   is between 10 and 21; either way the graph cannot resolve them.
   An import graph sees neither kind of edge.

4. **Decisions over the sample (rule v1).** Of the 172 changes, 33 have no stateful input, 136
   fall back to the full lane and 3 are eligible: `bh-u7ywc3` (seat manager), `bh-o5yfb`
   (conformance kit) and `bh-gdvy8` (conformance checks). `bh-nel6w` touched
   `runtime/conformance/__init__.py` too, but also `scripts/release-extras-smoke.py`, so it falls
   back. Of the 446 runs, 75 cannot be mapped to a landed change (37 carry no bead, 38 belong to
   beads not landed in the window), 30 have no stateful input, 331 fall back and 10 are eligible.

5. **Comparison on the eligible runs: 0 misses under v1, 1 miss under v0.**

   | Run | Bead | Phase | Full lane | Selected files | Failed outside the closure | Missed by v1 |
   | --- | --- | --- | --- | ---: | --- | --- |
   | `run-9d91b21f4410` | `bh-o5yfb` | submit | red | 104 | `test_bd_invocation_seam.py` | no (floor) |
   | 9 other runs | `bh-u7ywc3`, `bh-o5yfb`, `bh-gdvy8` | submit/merge | green | 100-109 | none | none |

   The one red run failed `test_source_has_no_unjustified_raw_bd_invocations`, a test that
   parses every source file for raw `bd` calls. Rule v0's closure for that change is the two
   changed test modules. Nothing in `tests/test_bd_invocation_seam.py` imports the conformance
   kit, so v0 misses the failure. The floor matches the test's `ast.parse(` and catches it.

6. **The same rules applied to every area give the same pattern.** As a method check, the v1
   rules were applied with every changed Python file as its own area (kernel and unknown inputs
   fall back, no area restriction). Of 371 mappable runs, 44 are eligible. Four of the 44 did
   not pass:

   | Run | Bead | Failing test | Cause | In the import closure | In the floor |
   | --- | --- | --- | --- | --- | --- |
   | `run-9d91b21f4410` | `bh-o5yfb` | `test_bd_invocation_seam.py` | change: raw `bd` call | no | yes |
   | `run-02546f3371dd` | `bh-y65wd` | `test_dependency_ledger.py` (2) | change: stale checked ledger | no | yes |
   | `run-f2839de2c944` | `bh-z2526a` | `test_dependency_ledger.py` (2) | change: stale checked ledger | no | yes |
   | `run-b85e83a840fb` | `bh-w2zi5` | `test_storage_migrate.py` (1) | host: git background maintenance left `maintenance.lock` in the snapshot; fixed by `bh-kisic` | no | yes |

   A fifth eligible run (`run-8977295ed0ff`, `bh-kisic`) has no verdict. Its owner died, its
   only JUnit entry is `pytest::internal`, and it is not counted. Every failure the full lane
   found in an eligible change was outside the import closure, so v0 misses 4 of 4. The floor
   caught all four, but the floor is a regular expression over test source. It catches a
   scanner test only when that test happens to contain one of its patterns. For example,
   `test_dependency_ledger.py` loads `scripts/config_dependency_ledger.py` by file path, and the
   floor matches it on `ast.parse(`, not on that load.

7. **Savings are small because eligibility is rare and the floor is expensive.** The floor alone
   is 80-84 lane files and about 1,830 of the 5,763 summed seconds (32%). A runtime-eligible
   change selects 1,831-1,889 s, so it saves about 3,900 summed seconds, or about 245 s of ideal
   wall time at 16 workers (the lane's measured wall is 422-620 s). Over the window, the
   runtime area would have saved 39,149 summed seconds on 10 of 371 mappable runs: **1.8%** of
   stateful-lane test time. The method check (every area) would have saved 136,029 s on 44
   runs: **6.4%**. These estimates use the reference run's per-file costs.

8. **Injected faults: 0 misses under v1, 1 under v0.** Five faults went into the runtime area
   of a disposable clone of `main` at `f74aeff2`. Each was in a separate function, so one fault
   could not hide another. The v1 selection for the combined change was computed and saved
   before the run (131 files; SHA-256 of the saved selection `57b104ce…`). Its closure part is
   four files: `test_runtime_conformance.py`, `test_seat_manager.py`,
   `test_seat_manager_conformance.py` and `test_seat_program.py`. The whole lane then ran once at
   `-n 4`: 19,065 passed, 5 failed, 98 skipped, 1,767.6 s of pytest wall time (log
   `/data/bees/beadhive/scratch-builds/disp-speed/bh-7uaoi-shadow-faults-1.log`, red by design).
   Every failure traces to its fault, and no failure came from the host.

   | Fault | Where | Failing test(s) in the full lane | Closure | v1 |
   | --- | --- | --- | --- | --- |
   | F1 a routing decision's `kind` inverted | `manager.decision_document` | `test_seat_manager.py::test_a_blocked_decision_survives_the_process_boundary`, `::test_the_command_passes_the_schedule_inputs_through` | yes | yes |
   | F2 `or` becomes `and` | `manager.manager_left_records` | `test_seat_manager.py::test_manager_left_records_reads_the_result_and_the_started_marker` | yes | yes |
   | F3 an unjustified raw `bd` call on a path no test runs | `conformance/hive.py` | `test_bd_invocation_seam.py::test_source_has_no_unjustified_raw_bd_invocations` | **no** | yes (floor) |
   | F4 the parser renames `--hive-dir`, but `command()` still emits it | `manager._parser` | none | — | — |
   | F5 the stale-session check stops checking | `conformance/checks.py` | `test_runtime_conformance.py::test_stale_answering_runtime_is_not_yet_not_no_go` | yes | yes |

   F4 is not a selection miss, because the full lane does not catch it either. The tests found
   that start the real manager process with a hive directory are the two `integration`-marked
   tests in `test_seat_manager_conformance.py` (they pass `hive_dir` only on a real bd store).
   They are outside this lane and were not run here. It is a coverage gap in the stateful lane,
   not something selection can fix.

9. **The shared contract test exists for this area.** The conformance kit's `CHECKS` run against
   a fake runtime (`tests/test_runtime_conformance.py`) and against the real seat manager
   (`tests/test_seat_manager_conformance.py`). Both are in every runtime closure. F5, a weakened
   check, was caught by the kit's own negative test (`test_stale_answering_runtime_...`), not by
   the real-manager run, which passes a weaker check just as well.

## Verdict — **NO-GO**

No eligible change was missed by rule v1: not in 10 real runs, and not by any of the 4
injected faults the full lane detected. But the evidence does not support building it:

- **The derivable part of the rule is not what made it safe.** The import closure alone (v0)
  missed the only real red run in the area, one of the four detected faults, and all four
  change- or host-caused failures in the every-area method check. Each was caught by the floor.
  The cause is known: those tests read the source tree, the git index or the host as data. The
  floor is not a fix for that cause. It is a regular expression over test source, and it covers
  a scanner test only if that test contains one of its patterns. Nothing proves that every such
  test does, or that a new one will.
- **The saving is too small to pay for that risk.** 3 of 172 changes and 10 of 371 mappable
  runs were eligible. They would have saved 1.8% of stateful-lane test time, about 245 s of
  ideal wall time per eligible run. Even with every area eligible, the saving is 6.4%.
- **The existing graph tooling cannot compute the closure without repair.** Pants fails closed
  on `src/beadhive/runtime/` and drops three edges with only a warning. The `paths` backend has
  no test-level closure. A working selection would need a new mechanism or a repaired graph,
  which is the territory of the deferred `bh-i6gua`.

The full stateful lane stays required before main, and before submit as it is today.

## Recommendation

For the operator, through `bh-d4px1`; this spike decides nothing.

1. **Close `bh-d4px1` as NO-GO** with an ADR in `docs/design/`. Record that the import closure
   misses tree-scanning tests, that the regex floor is a heuristic, and the measured ceiling
   (1.8% for this area, 6.4% for every area).
2. **A cheaper lever is in the evidence.** 26 of the 71 red stateful runs in the window failed
   only in the config evidence tests, which `just generated-evidence-check` runs in 20-45 s
   (`docs/ATTEST-KEYS.md`, "Key order, the evidence precheck, and fail-fast"). The hive's
   `work.validate.precheck` is not set in the fleet config. Setting it is a fleet-config
   decision for the operator. This spike changes no config and recommends no gate profile
   change.
3. **If selection is revisited** (inside `bh-i6gua`, if and when the operator un-defers it), it
   needs three things first:
   - a declared, enforced marker on every test that reads the repository or host as data,
     replacing the regex floor;
   - a graph with no unowned or ambiguously owned modules (or measured per-test coverage);
   - an answer for the 137 test modules that start `bh` or `python -m beadhive` in a subprocess.

   It should start with the classes of change this spike saw most often (test-only and
   Python-only changes outside the kernel), not with one `src/` area.
4. **Possible follow-up bead (not filed here):** the stateful lane never starts the real seat
   manager with `--hive-dir` (F4). One non-integration test that round-trips `command()` through
   `manager.main()` would close the gap.
