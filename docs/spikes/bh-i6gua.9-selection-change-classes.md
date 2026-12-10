# Spike `bh-i6gua.9`: change-class policy for a selected stateful lane

**Bead:** `bh-i6gua.9` · **Seat:** `dev/sel9` · **Type:** research only (no product code, no test,
gate-profile, key-catalog or selector change)
**Epic:** `bh-i6gua` (S3 of three spikes) · **Feeds:** `bh-i6gua.10` (DECISION). This spike makes
no GO/NO-GO decision for the molecule; the Verdict below is its recommendation to that bead.
**Builds on:** `bh-i6gua.7` (S1, coverage-map shadow, read at its merge commit `1163ec01` in
`wt/bead/epic/bh-i6gua`: `git show 1163ec01:docs/spikes/bh-i6gua.7-coverage-map-shadow.md`) and
`bh-i6gua.8` (S2, finding tests that read repo or host data, read at its merge commit `0de3be28`:
`git show 0de3be28:docs/spikes/bh-i6gua.8-repo-host-data-readers.md`; every S1 and S2 figure and
line citation below is from those two merged texts), plus `bh-7uaoi` and the ADRs named under
Method. The deliverable path is the bead Design's `docs/spikes/<bead-id>-selection-change-classes.md`.

## Question

Which change classes may run a *selected* stateful lane (a subset of `just attest-stateful`),
what forces the full lane, and how does a selected run sit with Attested Green
(`attested-green-adr.md` plus Amendment 1) and the single gate model
(`attest-keys-single-gate-model-adr.md`, the per-key evaluator)?

## Method

1. **Window.** The 197 landed changes and 516 stateful-lane run records of `bh-i6gua.7` (every
   `chore(merge): bead|batch` merge reachable from `c8a3c162`, committed 2026-11-20 or later;
   runs started 2026-11-20T00:00Z to 2026-12-09T11:26Z, `just attest-stateful`). A change is
   `merge-base(P1, P2)..P2`; a run is judged on `merge-base(run sha, P1)..run sha`. 426 runs map
   to a change, 90 do not. I reused S1's saved inputs (`changes.json`, `stateful_runs.json`,
   `classified.json`, kernel list) from its scratch directory and added two things: a wider
   class scheme (below) and per-run wall time.
2. **Run time.** A run's time is `finished_at - started_at` from its `manifest.json` under
   `.git/bh/validation/runs/`, in seconds of wall time (not summed per-test time from the JUnit
   reports, which I did not recompute per run). "Share of stateful-lane time" is the class's runs' wall
   over the 426 mapped runs' wall (169,473 s). S1 and S2 weight by summed per-test time from one
   reference run. Like for like, option A's window saving is 12.8% of wall here (53 eligible
   runs) against S1's 12.2% of summed test time with coverage alone (54 eligible runs; the extra
   one is the conftest-only change S1 called T, class 3 here): the weightings differ by 0.6
   points. (S1's 12.7% is the eligible share of runs by count, 54 of 426, not a time figure.)
3. **Classes.** Each change or run falls in exactly one class, taken from its stateful inputs
   (the paths the stateful key selects: `src/*`, `tests/*`, `scripts/*`,
   `docs/{design,proof,schemas}/*.json`, `docs/schemas/*.jsonl`, `pyproject.toml`, `uv.lock`,
   `justfile`), the **most forcing** class winning. Order, strongest first:
   1. **dependency or lockfile**: `pyproject.toml`, `uv.lock`;
   2. **build file**: `justfile` (the lane recipe itself; no other build file is a stateful input);
   3. **conftest or shared fixture**: any `conftest.py`, `tests/stateful_fixtures.py`,
      `tests/harness/**`, `tests/fixtures/**`;
   4. **config, schema or generated**: any non-`.py` stateful input (`docs/schemas/**`,
      `docs/design/*.json`, `docs/proof/*.json`, data files under `tests/` or `src/`);
   5. **kernel**: a `.py` file everything's setup can reach. Whether a `.py` file is in the
      kernel comes from S1's per-change flag, computed at the change's own commit; where S1 did
      not compute one (the change already fell in a higher class), the head kernel list at
      `c8a3c162` is used;
   6. **Python-only outside the kernel (P)**: `.py` outside the kernel, with or without test
      modules;
   7. **test-only (T)**: every input is a `tests/**/*.py` module (the narrower `tests/**/test_*.py`
      definition used for the policy is in trigger 10);
   8. **docs-only**: no stateful input, and every path is `docs/` or `*.md`;
   9. **no stateful input, other**: no stateful input and not docs (`crates/`, `packages/`,
      workflows).
   S1's T and P are my classes 7 and 6, with two differences: S1 made a conftest- or
   harness-only `tests/` change class T (one eligible change), and counted kernel changes inside
   P. Both are split out here. My counts reproduce S1's: 18 P and 6 T eligible changes plus one
   conftest change S1 called T (25 eligible), 54 eligible runs.
4. **Projection.** Per-class saving uses S1's and S2's measured fractions and S1's reference
   lane (441 s wall at 16 workers, 19,638 tests, 5,323 s summed), with S1's "ideal wall" rule
   (`441 s × (1 − selected share)`, perfect packing, no fixed cost). Section "Assumptions"
   lists which number comes from which doc.
5. **ADR check.** `docs/design/attested-green-adr.md` (decisions 1-6, the trust model, the
   "Keys stay opaque commands" section at lines 434-445, Amendment 1's three properties and five
   fail-closed rules, the per-key states), `docs/design/attested-green-provider-adr.md` (NO-GO on
   Option A, a registered test-runner shim),
   `docs/design/attest-keys-single-gate-model-adr.md` (the evaluator in 3.3, the predicate in 3.4,
   carries in 3.5, the drift check in 3.6, the safety argument in section 7) and
   `docs/design/selective-stateful-runs-no-go-adr.md` (the NO-GO line and its three prerequisites)
   were read line by line; the table under "Lifecycle boundaries" walks them.

Scratch scripts (never committed) are in `/data/bees/beadhive/scratch-builds/disp-select/sel9/`
(`classes.py`, `run1.py`, `proj.py`).

## Evidence

### 1. Change classes in the landed window

Changes counted over all changed paths; runs and time over the 426 mapped runs (169,473 s of
wall; the 90 unmappable runs are another 37,481 s, 18.1% of all lane time, and are not
classified).

| Class | Changes (of 197) | Runs (of 426) | Lane wall, s | Share of lane time | Mean run, s | Non-green runs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| config, schema or generated | 41 | 110 | 42,847 | **25.3%** | 390 | 16 |
| kernel (`.py` in the test kernel) | 40 | 96 | 40,741 | **24.0%** | 424 | 22 |
| conftest or shared fixture | 29 | 64 | 24,692 | **14.6%** | 386 | 10 |
| Python-only outside the kernel (P) | 18 | 42 | 17,537 | **10.3%** | 418 | 5 |
| docs-only (no stateful input) | 37 | 35 | 14,035 | 8.3% | 401 | 1 |
| build file (`justfile`) | 15 | 38 | 13,988 | 8.3% | 368 | 9 |
| dependency or lockfile | 8 | 23 | 8,837 | 5.2% | 384 | 4 |
| test-only (T) | 6 | 11 | 4,437 | 2.6% | 403 | 1 |
| no stateful input, other | 3 | 7 | 2,358 | 1.4% | 337 | 2 |
| **Total** | **197** | **426** | **169,473** | 100% | 398 | 70 (62 red, 8 no verdict) |

Readings:

- **The classes a selected lane could serve (T and P) are 24 of 197 changes (12.2%), 53 of 426
  runs and 12.97% of lane time** (T 2.6%, P 10.3%). Of those, 53 runs, 46 were submit runs and 7
  were merge runs. One more run, from a conftest-only change that S1 called class T, is not
  eligible here (class 3).
- **The three always-full classes plus kernel are 63.9% of lane time** (config 25.3, kernel 24.0,
  conftest 14.6) and a further 13.5% is build and dependency files. They would stay on the full
  lane under any rule written here.
- **Docs-only is not a selection problem.** 35 submit runs (8.3% of lane time, 14,035 s) ran the
  full stateful lane for a diff with no stateful input. Their dates run from 2026-11-25 to
  2026-12-09. The trivial-change policy landed in `bh-xg1r9` (2026-09-22) but the ADR table in
  `attest-keys-single-gate-model-adr.md` section 1 lists it as opt-in and disabled on bh. I did
  not establish why these runs executed (a trivial policy that is off, or a missing carry source
  at the base tree are both consistent with the data). It is outside this spike's scope and is
  cheaper to fix than any selection: it is a candidate follow-up bead, not a class for this policy.
- **Non-green runs by class** (S1's 7 failing tests in 5 red P runs are all in class P): P has 5 red
  runs of 42 (11.9%); T has 1 of 11, a `pytest::internal` run with no verdict. The red rate of the
  eligible classes (6 of 53, 11.3%) is not lower than the window's overall rate (70 of 426, 16.4%
  counting no-verdict runs), so these classes are not "safe by being quiet".
- **Why the P reds matter.** The five red P runs split into four that read the checkout as data
  and one that did not. Four failed in tests reading the source tree (`test_dependency_ledger.py`
  three times, `test_bd_invocation_seam.py`; 6 failing tests). The fifth, `test_storage_migrate.py`
  (`bh-w2zi5`), failed from host behaviour: git background maintenance left a lock in the test's
  own temp repo (`bh-kisic` fixed it; S2 FN6). S1's coverage map missed all five. The S1 floor
  caught all five (S1's 14 of 14 is **coverage plus the regex floor**, not the marker; the floor
  caught `test_storage_migrate.py` only by luck, on an `rglob(` pattern). By S2's per-test table an
  enforced marker selects the four data-reading runs (6 of the 7 failing tests) and **by design
  not the fifth**: no marker or selected run can cover host behaviour. I did not replay the marker;
  that count is S2's table applied to S1's runs. So under marker-based P selection 1 of the 5 red
  P runs would have passed its submit and been found only by the full lane before main. The class
  is eligible only if the data-reader set is enforced, and even then host-behaviour failures
  escape every selected run, which is one reason the full lane stays required before main.

### 2. Projected stateful-lane saving per change class

Saving per eligible run, using S1's 441 s reference lane. "Selected share" is the share of the
lane's test time the selector would still run. Three selector options, with where each number
comes from:

| Selector for the class | T selected share | P selected share | T saving per run | P saving per run | Source |
| --- | ---: | ---: | --- | --- | --- |
| A. Coverage map alone (unsafe, reference only) | 0.067% | 1.75% | 441 s (99.9%) | 433 s (98.2%) | S1 section 2, medians |
| **B. Coverage map plus an enforced marker set** (S2) | ≤ 10.4% | ≤ 12.1% | ≥ 395 s (≥ 89.6%) | ≥ 388 s (≥ 87.9%) | S1 medians plus S2's 853 code-as-data readers (759.2 s, 10.3% of summed time) added on top with no overlap credit, so selected share is an upper bound. S2's 452 docs-only readers (153.6 s) are not added: neither class changes `docs/` |
| C. Coverage map plus the bh-7uaoi regex floor | 27.6% | 28% | 319 s (72.4%) | 318 s (72.0%) | S1 section 2, measured medians |

Every other class (conftest, kernel, config, build, dependency, docs-only, other) saves 0 s
under this policy: it runs the full lane.

Window totals for the 53 eligible runs (T 11 runs, 4,437 s; P 42 runs, 17,537 s), each run's
own wall scaled by `1 − selected share`:

| Option | Window saving, s | Share of lane time | Lane equivalents saved (÷ 392 s median green run) |
| --- | ---: | ---: | ---: |
| A (unsafe) | 21,664 | 12.8% | 55.3 |
| B | 19,400 | **11.4%** | 49.5 |
| C | 15,839 | 9.35% | 40.4 |

Two costs against these gross figures, both from S1 and S2 and neither re-measured here:

- **The data-read guard's overhead** (S2 section 3): about +5% wall on a paired subset when the
  hook is on. If the guard must run in every stateful run, option B's gross 11.4% falls to 6.4%
  (10,927 s) net of 5% on all 426 runs; option C to 4.3% (7,365 s). If the guard can run only in selected
  runs and a periodic full-lane report, the penalty is on the selected runs only (about 5% of
  22,000 s, small against the saving). S2 says the guard "runs in every stateful-lane worker on
  every run"; I used that for the 6.4% figure.
- **Map upkeep** (S1 section 6): 120 of 197 changes (61%) force a full map rebuild, which costs
  1.75× an uncovered lane (S1 measured it at `-n 4`; a 16-worker rebuild was not measured).
  Built as an extra pass beside a lane that is already running, that is 0.75 lane-equivalents each,
  or **at least about 90 lane-equivalents over the window against 49.5 saved by option B** (a lower
  bound: it holds only if every rebuild rides on a full-lane run that happens anyway). A build folded
  into a full-lane run on the landing tree, where one exists, moves the cost off the developer's wait
  but still spends the host's time. S1's Verdict nets it (S1 Verdict, "Net of upkeep", merged lines
  397-423): the 120 rebuilds cost **at least 39,700 s** of extra lane time (120 × 0.75 × 441 s),
  against about 17,000 s saved with C+floor (about 23,000 s with C alone, unsafe). That lower bound
  needs a full-lane run on exactly the landed tree. Only 91 of the 120 triggers had one (78 a submit
  run, 13 only a merge run); the other 29 would be standalone builds at 1.75 lanes, so the realistic
  upkeep is about **52,500 s**. If all 120 were standalone it would be about 92,600 s, and
  instrumenting every trigger run in advance (because which submit run is on the landed tree is
  known only after landing) about 122,000 s. All of these exceed the saving, so the map loses lane
  time over the window on S1's assumptions. Class T (no map; see Verdict) pays none of it.

Per-class findings that follow:

- **T gains the most per run (≥ 395 s) but is only 2.6% of lane time**: about 6 changes in 19
  days, or one every three days. Its window saving under option B is at most 3,976 s (66 minutes).
- **P gains a similar amount per run but is 4× the volume** (10.3% of lane time, 15,424 s saved
  under B), and it is the class that needs the coverage map and the guard to be safe.
- **Fixed cost.** S1's two real selected runs were 15 s for 126 selected tests (S1's ideal: about
  9 s at `-n 4`) and 96 s for 812 tests (ideal about 112 s): fixed start-up cost was under about
  6 s at `-n 4`, small against the ~390 s saved. S1 did not measure it at 16 workers.

### 3. Full-lane triggers

Any one of these forces the full stateful lane. Each is a **fail-closed** rule: it can only add
work, never remove it (Attested Green Amendment 1, "each rule can only invalidate").

| # | Trigger | Reason | Evidence in the window |
| --- | --- | --- | --- |
| 1 | A `conftest.py`, `tests/stateful_fixtures.py`, `tests/harness/**` or `tests/fixtures/**` file changed | The root conftest and its plugins run in every test's setup, so a map or an unchanged-test argument says nothing about which tests it affects. This is S1's kernel rule extended to non-import fixtures | 29 changes, 64 runs, 14.6% of lane time |
| 2 | A `.py` file in the test kernel changed (everything the root conftest, its `pytest_plugins` and their function-body imports can reach) | Same reason; S1 found 47 of 65 P changes fall back here, and the 108 kernel-only runs lost 24 of 43 failing tests to a coverage selector | 40 changes, 96 runs, 24.0% |
| 3 | `pyproject.toml`, `uv.lock` (and `packages/*/pyproject.toml`) changed | Third-party code is not measured by any map, and Amendment 1 rule 2 lists lockfiles as global inputs that invalidate everything | 8 changes, 23 runs, 5.2% |
| 4 | `justfile`, `pants.toml`, `BUILD`, `.mise.toml`, `scripts/hermetic.sh`, or the Python or coverage.py version changed | The lane recipe or the measurement changed; Amendment 1 rule 2 | 21 changes touched the `justfile`: 15 fall in the build class (38 runs, 8.3%) and the other 6 also changed a dependency file, the one class that outranks it |
| 5 | Any non-`.py` stateful input changed (`docs/schemas/**`, `docs/design/*.json`, `docs/proof/*.json`, data under `src/`, `scripts/` or `tests/`) | Read by path; neither an import graph nor a coverage trace sees a data read. S2 counts 449 tests reading `docs/` and 369 reading `src/`. The generated-evidence tests alone were 26 of the 71 red runs in `bh-7uaoi`'s window | 41 changes, 110 runs, 25.3% |
| 6 | A changed or new test carries, or should carry, a `reads_repo` or `reads_host` marker; or a change touches the marker declaration, the guard plugin or the `markers` table | A reader's declared globs define what other changes select it; changing the reader or its declaration changes the selection rules themselves, and a new unmarked reader must fail on its first run. S2 fails an unmarked reader at teardown | none yet (the marker does not exist) |
| 7 | Map staleness (S1): the map was not built at the change's base, or not brought to it by incremental refreshes with no rebuild trigger between; the selector, map schema or coverage.py version differs from the base run's; or a changed non-test `.py` file has no entry in the map | A map is only a proof for the tree it measured. S1: 61% of landings force a full rebuild | S1 section 6 |
| 8 | No base verdict: no current green full-lane `stateful` record (or valid carry root inside TTL) at the base tree the selected run's remainder relies on | The unselected tests' proof comes from that run; without it the remainder is unproven, which Amendment 1 rule 4 treats as "depends on everything" | not measured; see "What this spike did not measure" |
| 9 | Structural change: a deleted, renamed or copied input; a non-Python test input; a `.py` input unknown to the import graph | The change cannot be attributed to a file the map knows (Amendment 1 rule 1: unowned or deleted paths invalidate everything, deleted ones attributed through the base tree) | S1 section 2 |
| 10 | A changed test module is imported by another test module (checked by a text search for its module name under `tests/`), or a changed `tests/**/*.py` file is not a `test_*.py` module (a helper, a shared base) | A changed shared test module or helper changes the tests that import it. 57 of 813 `tests/test_*.py` modules are imported by another test module (`test_work` is named by import statements in 19 files); 1 of the 6 T changes, `bh-kld1x3`, would fall back. The replay classifier admits any `tests/**/*.py` as T; all six window T changes were `test_*.py` modules, so T is defined as `tests/**/test_*.py` only and helpers go to the full lane | 1 of 6 T changes (counted at head) |
| 11 | A selected or changed module starts children with a scrubbed environment and is unmarked (S1 section 5: `test_cli_plugin_mounts.py`, `test_seat_program.py`, `test_hq_sql_transport.py`, `test_py311_dataclass_defaults.py`) | The subprocess coverage hook never reaches them | S1 section 5 |
| 12 | The selector or guard errors, times out, or is not in `enforce` mode in the lane that produced the base verdict | Uncertainty costs work, never proof (single gate ADR section 7.6); Amendment 1 rule 3 | n/a |
| 13 | A test that reads git metadata (history, tags, commit counts) is in the lane | Amendment 1 rule 5: the git-metadata class never carries. Under a marker these are `git:` readers and are always selected, never skipped | S2 Recommendation (the `git:` pseudo-path), line 427 |
| 14 | Any **main-reaching phase**: `merge-main`, `molecule` (finish pre-land), `postland`, `push-main`, `release` | See the lifecycle table: these require the full lane or an exact-tree current or carried verdict. `union` is not in this list: the single gate ADR (line 31) shows live bh running `just check-native` there, so it is not main-reaching, and this spike proposes no selection for it either way | n/a |
| 15 | A selected run's red verdict, a retry-to-green, or an operator `--override-validation` | A red is a real red and blocks; a retry never converts to proof (Decision 1); override never creates green key proof | n/a |
| 16 | A changed or new test module could change state other tests see under xdist: import-time or module-level `os.environ`, `os.chdir`, `sys.modules` or `sys.path` edits outside a fixture, an `autouse` or session-scoped fixture, writes under the checkout, new module-level singletons or caches (a cheap AST check over the changed module) | Skipped tests passed in the base tree's full lane under one xdist order and one process state. A changed test that pollutes shared worker state can break an unchanged test the selected run does not execute. The audit hook records reads, not writes or state; S2 also saw one order-dependent test (`test_hq_release_artifact.py::test_a_rate_limit_is_transient_and_uses_no_attempt`) | not measured; a limit, see below |

**Class T and prerequisite 3 of the NO-GO ADR (tests that start `bh` or `python -m beadhive`).**
S1 section 5 counts 716 tests in 77 modules that start 1,146 Python-like children, and 20 tests in
4 modules (`test_cli_plugin_mounts.py`, `test_py311_dataclass_defaults.py`, `test_seat_program.py`,
`test_hq_sql_transport.py`) start children with a scrubbed environment that coverage cannot reach.
T does not depend on subprocess coverage, because T uses no map. In a test-only change no `src/`
file differs, so a child started by an unchanged test runs unchanged product code. The child's
behaviour can still change only if it reads a changed test file, and that is a checkout read: S2's
fail-closed spawn rule (condition 1) counts any `git`, `just`, `bh`, `python -m beadhive` or
repo-script spawn whose cwd or target is the checkout as a read, so such a test is marked and
selected when its globs match the changed path (whole-tree children carry `**`). Children that
S2 will pin to a temp tree (the 357-test cwd group) read no checkout data and are unaffected by a
test-module edit. The answer is therefore: for T, subprocess tests are handled by the marker's
spawn rule, not by coverage, and the four scrubbed-env modules need no special case. This holds
only with the spawn rule enforced; it is the one place T leans on the marker beyond file reads. For
P, where a changed `src/` file reaches the child, S1's answer applies unchanged: coverage that
passes the variable through, or a marker sending the module to the full lane, and S1's
verdict on coverage selection is NO-GO.

### 4. Lifecycle boundaries where a selected verdict is allowed, against the ADRs

The proposal in one sentence: a **selected run proves nothing by itself**; it only says "the base
tree's current full-lane green, plus these tests re-run on the delta, show no failure". That is a
new **fourth verdict state** for the stateful key, `selected`, beside the existing `current`,
`carried` and `absent`. It is not green for the key: it never writes the `(tree, cmd_hash)` slot of
the full key, and it never satisfies `attested_green`. This follows the precedent already in the
evaluator: the trivial and semantic selection seams "keep their existing opt-in seams inside step 4.
Keys they skip remain unproven, so they can never satisfy the aggregate predicate" (single gate ADR
3.3). A selected run is that seam with strictly more evidence (it ran tests).

**Allowed (produced and read):** `check`, `submit`, `review`, `merge` (bead into its container
branch), in the inner loop where the result is re-checked later. **Not allowed (full lane, or an
exact-tree current or carried full verdict, required):** `merge-main`, `molecule` (`bh work
finish` onto the integration base), `postland`, `push-main` and `release`. (`union` is not
main-reaching: live bh runs `just check-native` there, single gate ADR line 31. This spike takes
no position on selection at `union`.) This is the single gate ADR's own line: "Main-reaching
phases are validator-locked to every active key. Subsets are allowed only for inner-loop phases,
whose results are re-checked at land" (7.5), and the hard limit that `push-main`, `release` and
`postland` profiles must equal every active key (3.4).

**Departure from the existing text, stated plainly.** S1's verdict (merged line 429: "The full
stateful lane stays required before submit and before main.") and the NO-GO ADR
(`selective-stateful-runs-no-go-adr.md`, Decision) both say the full stateful lane stays required
**before submit and before main**. Allowing a selected verdict at `check`, `submit` and a bead-
into-container `merge` supersedes the "before submit" half of that line; only "before main" is
kept. That is a change to an accepted ADR, not an implementation detail, and it belongs to
`bh-i6gua.10` together with the proposed Attested Green Amendment 3 (the `selected` state). S1's
own verdict is NO-GO for coverage-map selection; nothing here relies on coverage for T, and P,
which would, is not recommended.

Invariant by invariant:

| ADR | Invariant | A selected run | Holds? |
| --- | --- | --- | --- |
| Attested Green | **Key on the tree, not the commit** (load-bearing choice) | A selected record is keyed `(tree, selector-and-map identity)` in its own namespace, never `(tree, cmd_hash)` of the full key. A rebase or near-miss tree still misses | Yes, if the slot is separate |
| Attested Green | **Decision 1: the confirming run is mandatory; only one clean full run writes an attestation; retries are flaky, not green** | A selected run is not a full run, so it writes no attestation. A selected-red then selected-green is recorded as flaky and still not an attestation | Yes, by never writing a key attestation |
| Attested Green | **Decision 2: tree equality is sufficient evidence** | The selected claim is not tree equality; it is "same base tree plus a proven-unaffected remainder". It uses the carry equality level (Amendment 1), not Decision 2 | Not used; the claim is a carry-shaped claim |
| Attested Green | **Decision 3: TTL, default P1D, from when the key last ran** | The remainder's age is the base full run's age. A selected run never refreshes it. A selected record expires with the earliest of its constituents (base run, map build) | Yes, if age comes from the base run |
| Attested Green | **Decision 4: landing boundaries reuse a verdict on exact tree match only** | A selected verdict is for the tree it ran on (submit tree, or the merge tree if re-run). Finish, postland and push read `current` or `carried` only; a `selected` record is invisible to them | Yes: `selected` is never a landing-boundary input |
| Attested Green | **Decision 5: "same subtree hash" and "same patch, new base" stay Never** | For P a coverage map is measured, not asserted, so it is not a subtree claim. For T the claim is "only test modules changed, so only they and the declared readers can differ", a path-scoped claim that sits close to the rejected "same subtree hash" row. What separates it is Amendment 1's three properties (derived delta, complete and enforced reader set), judged below. If a reviewer finds property 2 or 3 unmet for T, T is the rejected row and fails | Borderline: holds only if the properties below are met |
| Attested Green | **Decision 6: cross-host is out of scope; the trust model: the ledger is a cache, not an authorisation** | The selected record is host-local like all ledger records and carries the same integrity check. Nothing in this policy adds a trust claim | Yes |
| Attested Green | **Amendment 1, property 1: derived, not asserted** | For P, the "unaffected" claim comes from a measured map (S1). For T it comes from the changed-path list (no non-test file differs) plus the reader set, which the audit hook derives mechanically; the further step that an unmarked test is unaffected by an edit to another test module is an isolation inference, not a measurement (trigger 16) | Partly; T's isolation inference is unmeasured |
| Attested Green | **Amendment 1, property 2: complete, or it does not apply** | A coverage map is incomplete for data reads (S1: 0 of 7 real failures caught). The marker is complete only for checkout data reads (tree, git directory, git metadata). It is not complete for host behaviour (S2 FN6; the `test_storage_migrate.py` red) or for cross-test state (trigger 16). A changed path the map cannot attribute is trigger 7 or 9 | **Bounded**: complete for checkout reads if the marker is enforced; host behaviour and test-state pollution are outside it and caught only at finish |
| Attested Green | **Amendment 1, property 3: enforced, or it does not apply** | The literal standard is a sandbox that exposes only declared inputs (rule 4). Nothing here provides one. The S2 guard is an audit hook that fails an undeclared read when the test runs; it has blind spots (child processes, `stat`, in-process caches, C or Rust I/O), so it approximates the property on the run where it runs. S2's guard also has a closure exemption (merged S2 lines 447-460): an open made by `linecache` of the `.py` source of a module in the test module's static import closure (AST imports, function-level ones included) is not counted as a read, because the import closure already selects that test when the file changes; that is the same reverse-import check trigger 10 asks for, so T depends on it. Any other `.py` read, including whole-tree source scanners, still counts. A selected run does not run unselected tests, so an undetected reader is silently skipped | **Not met literally.** Approximated by the guard in `enforce`, the spawn rule, the static AST backstop and the full lane before main in `enforce`; a reviewer may judge that below the ADR's bar |
| Attested Green | **Rule 1: unowned or deleted paths invalidate everything** | Triggers 7, 9 | Yes |
| Attested Green | **Rule 2: global inputs invalidate everything** | Triggers 1, 3, 4 (lockfiles, the `justfile`, conftest). Extends rule 2 for conftest and for the Python and coverage.py versions as global inputs, which the rule does not name | Yes, with the extension |
| Attested Green | **Rule 3: resolver failure falls back to full** | Trigger 12; `on_unresolved: fallback` stays normative | Yes |
| Attested Green | **Rule 4: unproven keys depend on everything** | A test not in the map is unproven and is selected, never skipped. A reader without a marker is caught only when it runs under the guard (a changed or new test always runs; an old unmarked reader is found by the full lane in `enforce`, not by a selected run). Rule 4 as written asks for a sandbox with declared inputs, which the guard only approximates (property 3 above) | Approximately, see property 3 |
| Attested Green | **Rule 5: the git-metadata class never carries** | Trigger 13: readers of git metadata are never in the skipped remainder | Yes |
| Attested Green | **A carried verdict never chains; a carried record is never a source; red never carries; age comes from the root** | A `selected` record is never a carry source and never an input to another selected run's remainder: every selected run's remainder is anchored on a **current** full green (`stateful` at the base tree). A selected-red is a real red | Yes, if the source is always a current full run |
| Attested Green | **Per-key states: current, carried, absent** | A fourth state, `selected`, is added (with its scope). Keys with a `required` policy treat `selected` like `absent` at main-reaching boundaries | Extends the table; `required` blocks, as for absent |
| Attested Green | **`push-main` is one-directional: exit 0 only if every required key is green for the exact tree** | The hook reads the predicate only; `selected` cannot satisfy it; any exception runs the full gate | Yes |
| Attested Green | **Keys stay opaque commands; bh never parses a command or injects a flag; the runner never reads the selector; Options A and C stay rejected** (`attested-green-adr.md:434-445`) | A runtime mode or flag on `attest-stateful` (an earlier draft of this table offered one) is exactly the rejected Option A/C shape and is withdrawn. The selected lane must be a **separate recipe outside the `attest-*` namespace** (for example `just stateful-selected`) that computes its own selection inside the recipe from the git delta and the marker set, and emits its `selection.*` fields as an ordinary artifact next to its reports. bh runs it verbatim as an opaque command and reads its exit code | **Only as that separate recipe.** bh learning that a phase profile may name this command in place of the full key, and storing its result as its own ledger kind, goes beyond today's text: it needs an ADR amendment |
| Attested Green | **`attested-green-provider-adr.md`: NO-GO on Option A (a registered test-runner shim / plugin registry)** | A pytest plugin the runner loads to apply selection is a test-runner shim. The recipe-internal selector above is not: bh registers nothing and runs one more opaque command. The marker guard is a pytest plugin that lives in the repo's own test configuration and is called by the recipe, not registered with bh | Yes, if kept recipe-internal; no bh-side runner hook |
| NO-GO ADR | **Decision: full stateful lane stays required before submit and before main** | A selected verdict at check, submit and bead-into-container merge supersedes the "before submit" half; "before main" is kept | **Departure**; needs a superseding ADR note (see the paragraph above) |
| NO-GO ADR | **Prerequisite 1: declared, enforced marker replacing the regex floor** | Supplied by S2 (GO with three conditions), once enforced in `enforce` mode after the leak and cwd fixes | Open: marker not built |
| NO-GO ADR | **Prerequisite 2: a graph with no unowned or ambiguous modules, or measured per-test coverage** | T needs no graph: no `src/` file changes. P would need S1's map, and S1's verdict is NO-GO for coverage selection | Met for T by construction; not met for P |
| NO-GO ADR | **Prerequisite 3: an answer for tests that start `bh` or `python -m beadhive`** | See "Class T and prerequisite 3" above: the marker's spawn rule, not coverage. S1 counted 716 tests in 77 modules that start children | Answered for T, conditional on the spawn rule |
| NO-GO ADR | **"It should start with the change classes the spike saw most (test-only, and Python-only changes outside the kernel)"** | T first, shadow only; P not recommended for a first release | Consistent |
| Single gate | **3.1 / 3.2: profile per phase; phases are a closed set** | Selection is a per-phase profile option naming the phases above; `bh config validate` must reject it for `push-main`, `release`, `postland` and (here) `merge-main`, `molecule` | Config-level, off by default |
| Single gate | **3.3: one evaluator at every boundary; steps 4.1 exact-tree reuse, 4.2 carry, 4.3 pending; the trivial and semantic seams skip keys that stay unproven** | The selector is a third seam inside step 4: after reuse and carry both miss, a selected run replaces the full run for a key whose profile allows it, and records `selected` | Yes |
| Single gate | **3.4: `attested_green` needs every profile key current-green or valid-carried at the exact tree; push, release and postland must equal every key** | `selected` is neither state. `bh config validate` already rejects a subset profile for the three locked phases | Yes |
| Single gate | **3.5: high-water carry roots; a carried record is never a source** | The selected run's base is a current green root (or a root found by high-water discovery); a candidate root whose commit is unresolvable is skipped | Yes |
| Single gate | **3.6: the catalog drift check; `check-all-native` = every `attest-*` recipe** | A selected recipe named `attest-*` would be an uncatalogued key and trip the drift check, and a runtime mode of `attest-stateful` is ruled out by the opaque-key row above. So the selected recipe must not use the `attest-*` prefix. Its identity must go into the catalog digest the drift cache is keyed on | Yes, with a naming constraint |
| Single gate | **7.1: proof follows project policy; narrowing is an explicit choice; omitted keys acquire no proof** | A selected run acquires no proof for the full key | Yes |
| Single gate | **7.2: exact tree** | A selected verdict belongs to one tree | Yes |
| Single gate | **7.5: profiles cannot shrink what reaches main** | Main-reaching phases remain locked | Yes |
| Single gate | **7.6: uncertainty costs work, never proof** | Triggers 7-12 | Yes |
| Single gate | **7.7 and 7.8: trust model unchanged; escape hatches audited, never create green key proof** | The override and bypass never write a `selected` record that a full phase would read | Yes |

Summary of the table: this policy is **not** a no-ADR-change proposal. It needs (1) a superseding
note on the NO-GO ADR line that the full lane is required before submit, (2) an Attested Green
Amendment 3 that adds the `selected` verdict state, stored as its own ledger kind and satisfying
only inner-loop profiles that name the separate recipe, and (3) a statement of how the selected
recipe stays an opaque command (above), since a flag or runtime mode would re-open the rejected
Options A and C. The properties the selector can fail are Amendment 1's property 2 (complete,
bounded to checkout reads) and property 3 (enforced, only approximated by the guard); the marker
supplies part of both, not all. Without S2's marker enforced the proposal fails property 2, which
is consistent with `bh-7uaoi`'s NO-GO. Whether the approximation of property 3 is acceptable is a
judgement for the decision bead.

**What a selected verdict buys.** In a molecule, each bead's `check`, `submit` and bead-into-
container `merge` could run the selected lane; the container's `finish` (which is `molecule`
phase, main-reaching) would run the full stateful lane once for the assembled tree. A defect that a
selected run missed, if any, would be found at finish, not at submit. In the window S1's replay
found no miss for coverage plus the regex floor (14 of 14); the marker itself was not replayed, and
by S2's per-test table it would miss the one host-behaviour red (`test_storage_migrate.py`), which
only the finish run would catch. Either way that is 54 runs in 19 days, not a production record.

### 5. Evaluator and run-record fields needed

**Run record** (the manifest under `.git/bh/validation/runs/<run>/`, additions to the existing
`command`, `command_hash`, `tree`, `phase`, `verdict` fields):

| Field | Why |
| --- | --- |
| `selection.mode` = `full` or `selected` | Distinguishes the two lanes in a recorded run; today's records have no way to say it |
| `selection.selector` = name and version or code digest | Selector identity: which code computed the set (S1 option C, a future one) |
| `selection.policy_version` and `selection.change_class` (`T`, `P`) | Which class rule version admitted the run, for later audit |
| `selection.inputs` = changed paths with statuses (A/M/D/R/C), or a digest of them | The delta the remainder claim covers |
| `selection.map.{id, built_at, base_tree, coverage_version, python_version, lock_digest, refresh_chain}` | Map version and how far it was brought forward (S1 trigger 7) |
| `selection.marker.{version, guard_mode, declared_count, violations}` | The S2 declared set it relied on; `guard_mode` must be `enforce` or the run is full |
| `selection.selected_count`, `selection.selected_ids_digest`, `selection.skipped_count` | What ran and what was skipped |
| `selection.base.{run_id, tree, at, cmd_hash}` | The current full green the remainder rests on; TTL runs from `at` |
| `selection.fallback_reason` (enum: `conftest`, `kernel`, `dependency`, `build`, `schema`, `marker`, `map-stale`, `no-base`, `structural`, `imported-test`, `scrubbed-env`, `selector-error`, `test-state`, `phase`) | Why a run that could have been selected was full. Needed to measure how often each trigger fires in production |
| `selection.scope` = the list of phases the record is valid for | Lets a reader refuse it outside them |
| `verdict_state` = `selected` (new) | The fourth state; never written to the `(tree, cmd_hash)` slot of the full key |

**Evaluator** (`selective_validation.run`):

- a per-phase profile entry that names the separate recipe's command in place of the full key's
  command (off by default, no flag and no mode passed to the key's command: keys stay opaque),
  which the validator rejects for `push-main`, `release`, `postland`, `merge-main`, `molecule`.
  This is the part that needs the ADR amendment;
- the selection computed inside the recipe (git delta, marker set, reverse-import check), with the
  `selection.*` fields written by the recipe as an artifact and stored verbatim by bh, never
  interpreted by it. The runner does not read a selector;
- the lookup as a new seam inside step 4 of 3.3, after exact-tree reuse and high-water carry fail;
- a distinct command identity for the selected command (it must not equal `just attest-stateful`'s
  `cmd_hash`, and must not be an `attest-*` recipe: see the drift row above);
- the aggregate predicate keeps its definition; `all_keys_green` and `attested_green` treat
  `selected` as `absent`;
- the drift check input includes the selector config, so a selector change is a catalog change
  and invalidates earlier selected records;
- logging that prints the selector, the class, the fallback reason and the saved estimate at the
  phase, so a developer sees why the full lane ran (`bh work check` already prints skipped keys).

### Assumptions, and where each number comes from

| Assumption | Source |
| --- | --- |
| Eligible runs and per-change selected shares (T median 0.067%, P 1.75% with coverage; 27.6% and 28% with the regex floor) | `bh-i6gua.7`, section 2 |
| Reference lane 441 s wall at 16 workers, 19,638 tests, 5,323 s summed; "ideal wall" rule | `bh-i6gua.7`, Replay |
| Coverage map misses all 7 real failures and 3 of 6 faults; coverage plus the bh-7uaoi regex floor (not the marker) has 14 of 14 recall; the marker was not replayed | `bh-i6gua.7`, section 7; marker coverage of the five red P runs from `bh-i6gua.8`, section 2 table (four runs, 6 of 7 failing tests; `test_storage_migrate.py` is host behaviour, FN6) |
| 61% of landed changes force a map rebuild; rebuild costs 1.75× an uncovered lane; upkeep at least 39,700 s, realistic about 52,500 s (91 of 120 triggers had a green run on the landed tree), all-standalone about 92,600 s, in-advance about 122,000 s | `bh-i6gua.7`, section 6 and Verdict, "Net of upkeep" |
| The set of tests that read the checkout as data (genuine readers): 1,433 tests in 177 modules (952.0 s, 12.9% of summed time), of which 853 tests (759.2 s, 10.3%) read code, config or git as data, 452 tests (153.6 s) read only `docs/`, 127 tests (36.7 s) only start a repo script or tool, 1 test reads fixtures. Merged text at `0de3be28` | `bh-i6gua.8`, Evidence section 1 |
| Guard cost about 5% of lane wall; blind spots (children, `stat`, caches); static AST backstop; marker enforced in the recipe; `linecache` closure exemption for the `.py` source of a module in the test's static import closure, with `linecache` cleared per test | `bh-i6gua.8`, sections 3 and Verdict |
| Window, run wall, class counts, red counts, the 35 docs-only full runs | **this spike**, from `manifest.json` timestamps and S1's saved change list |
| The classes' mean run time (337-424 s) differs from the 441 s reference because reference is one idle 16-worker run | this spike; per-run savings above use the 441 s reference, window totals use each run's own wall |

## Verdict

**Recommended first-release class list: test-only (T) only, shadow first, and only once S2's
marker is enforced. Everything else runs the full lane. T is **shadow-only** in this spike's
recommendation: no phase accepts a selected verdict until a shadow period shows it matches the
full lane. If the decision bead is not willing to build the marker, a superseding note on the
NO-GO ADR and a selected-state amendment for a class worth 2.6% of lane time, the verdict is NO-GO
and nothing here changes. This is consistent with S1's NO-GO for coverage-map selection: T uses no
coverage map at all.**

Reasons:

1. **T needs no coverage map.** If a change touches only `tests/**/test_*.py` modules, no `src/`
   file differs from the base tree, so every test outside the changed modules and outside the
   "reads `tests/` as data" set has the same inputs it had in the base tree's full green. The
   selected set is (a) the changed modules, run whole, (b) S2's `reads_repo` tests whose globs
   match a changed test path (the 131 tests that read `tests/`, plus the whole-tree scanners with
   `paths=["**"]`, bounded above by the 10.3% of summed time that S2's 853 code-as-data readers
   take), and (c) a reverse-import check. That is option B's selected share without the map: ≤
   10.4% of the lane, a saving of **at least about 395 s per eligible run (about 90%)**, no
   rebuild cost and no map-staleness trigger. T avoids S1's weak instrument (coverage), but it does
   not meet Amendment 1's properties without caveat: the marker is complete only for checkout reads
   and the guard only approximates the sandbox standard (table above), and cross-test state
   pollution (trigger 16) is an unmeasured limit.
2. **P is not recommended for a first release.** It is 4× the volume (10.3% of lane time, up to
   15,424 s saved, 388 s per run) but it needs the map (the one S1 voted NO-GO on) plus a map rebuild
   on 61% of landings: at least about 90 lane-equivalents of host time against 49.5 saved (a lower
   bound; the realistic upkeep is about 52,500 s, see section 2). Four of the five
   red P runs were checkout data readers, which an enforced marker selects; the fifth was host
   behaviour (`test_storage_migrate.py`, git maintenance lock), which no marker or selection
   covers, so under a marker 1 of 5 red P runs would pass at submit and surface only at the full
   lane before main. P is safe only when the marker is complete and enforced and that residual is
   accepted, a larger bet than T, and it relies on a guard costing about 5% of wall. P can be
   revisited after T has run in shadow, using the same state and fields.
3. **Everything else is full**, per section 3. That is 87% of lane time.
4. **The whole prize is small.** Even option B gross is 11.4% of lane time for T plus P, and 2.6%
   for T alone (at most 66 minutes over 19 days). This spike's honest reading: T-only is cheap to be
   right about and worth little by itself. Its value is as the first consumer of S2's marker and
   the `selected` state, which P and later classes would reuse.

The full lane stays required before main (`merge-main`, `molecule`, `postland`,
`push-main`, `release`) whatever the decision bead picks.

## Recommendation

For `bh-i6gua.10`; this spike decides nothing.

1. **Treat T (`tests/**/test_*.py` only) as the only candidate class for a first release**, and
   make it conditional on: S2's marker enforced (guard `enforce`, spawn rule, static AST backstop),
   the `selected` verdict state with the scope above (an Attested Green Amendment 3, with the
   validator refusal for main-reaching phases), a note superseding the NO-GO ADR's "full lane
   before submit" line, the selected lane built as a separate non-`attest-*` recipe so keys stay
   opaque, a reverse-import check and the state-pollution AST check for changed test modules, the
   S2 fixture-closure propagation (FN3: a shared-scope fixture reads once per worker, so a per-test
   hook alone misses those readers, and the 4-of-5 red-run catch depends on it), and
   a shadow period that compares each selected run against the full lane before any phase accepts
   one.
2. **Do not include P, kernel, conftest, config, build or dependency changes in a first release.**
   Revisit P only if T's shadow shows no miss and the map rebuild can ride on a full-lane run on the
   landing tree where one exists (91 of 120 triggers in S1's window; the realistic upkeep is still
   about 52,500 s, above P's saving), without extra host cost.
3. **Fix the docs-only runs separately.** 35 full stateful runs (8.3% of lane time, 14,035 s) in
   the window had no stateful input. A selection feature would be redundant with whatever makes
   them run today. Establish why (a disabled trivial policy, a missing carry root, or something
   else) and file it as its own bead; its saving is larger than T's.
4. **Reuse the fields in section 5 for any later class**, so one run-record schema serves every
   class and the fallback-reason enum measures how often each trigger fires in production.
5. **Keep the full-lane triggers in section 3 as configuration with fail-closed defaults.** Every
   default is configurable; the main-reaching lock is the only hard limit, matching the single gate
   ADR's correctness-only hard limits.

## What this spike did not measure

- **Production miss rate of a selected verdict.** The only miss data are S1's replay and fault
  runs; no selected run was executed under this policy. A 54-run window cannot show a rare miss.
- **Why 35 docs-only runs executed the full lane.** Section 1 states the possible causes without
  testing them.
- **Run wall under different loads.** Run wall is host wall time at whatever load the run met;
  per-class means (337-424 s) mix loads. The saving fractions use S1's idle 441 s reference.
- **S2's per-test time for the tests that read `tests/`.** The 10.3% bound for T's marker readers is
  the whole code-as-data set; the true value for a test-only change should be smaller. It was not
  split out.
- **Marker recall on S1's runs and faults.** The marker was not built, so its recall is S2's per-test
  table applied to S1's five red P runs (4 caught, 1 host behaviour not caught), not a replay. The
  three faults that coverage missed (F3, D1, D2) are checkout data reads; I did not check them
  against S2's reader list.
- **Cross-test state pollution under xdist (trigger 16).** No window data separate a skipped test
  failing from a changed test's pollution; the AST check is a proposal, not a measured filter. The
  full lane at finish is the only backstop.
- **The reverse-import check at each change's own commit.** It was counted at head, for the six T
  changes, not replayed.
- **The cost of a late finding.** If a selected run misses a failure that finish then finds, the
  cost is a molecule-level bisect. It is unmeasured (zero misses were observed with the marker).
- **Integration lane.** Only the stateful lane was examined, as in S1.
- **Eligibility under `batch:` groups.** A batch submit's change is the group's combined diff; the
  classes apply to it unchanged, but no group-specific counts were made.
