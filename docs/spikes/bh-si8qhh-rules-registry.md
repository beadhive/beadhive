# Spike `bh-si8qhh` — a rules registry and a repo-policy key in the fast profile

**Bead:** `bh-si8qhh` · **Seat:** `dev/regis` · **Type:** research-only (no product code)
**Feeds decision on:** `bh-6x6h2x` (rules registry, repo-policy key, review attestation gate and
convention-check port), under spike molecule `bh-n2i3i5`. Sibling spikes: `bh-qiehr2` (review
attestation gate) and `bh-mt5boi` (convention-check port, Actual AI adapter).

All paths are relative to this tree at `37ae810a7` (`main`). Prototypes and raw outputs are in
[`artifacts/bh-si8qhh/`](artifacts/bh-si8qhh/). Every claim carries its evidence level:
**[measured]** (run on the factory for this spike), **[read in code]**, **[read in docs]** (a doc,
an ADR or a bead), or **[inferred]**.

## Question

Two questions, both GO/NO-GO:

1. **Schema.** Is there one registry schema in which an org layer (HQ / fleet) and a repo layer
   declare rules keyed by path globs and change types (new config key, new test, validator or
   trust file, deleted or moved file, wire or contract change), each pointing at a deterministic
   test, a judgment item or a governing ADR?
2. **Key.** Can the whole-repo invariant tests that only the `stateful` key enforces today (the
   data-read guard, the private-path policy, the fleet reader floor, generated evidence) run as
   their own **repo-policy** attest key in the fast profile, so that `bh work check` and `submit`
   enforce them, at an affordable cost?

GO on both if a schema draft expresses every change type above with worked rules, and if a key
measured on the factory would have failed each of the four 2026-12-21 finish failures at check or
submit instead of at finish.

Not asked: the review UI or approve-time refusal (`bh-qiehr2`), and the port or vendor
(`bh-mt5boi`). This spike does not change product code, config or any gate.

## Method

- **M1 Read.** The two policy ADRs, read only from their bead worktrees because neither is on
  `main`: `docs/design/repo-invariants-policies-adr.md` (INV, container `bh-5og32i` at
  `a6d614829`) and `docs/design/config-change-policies-adr.md` (CFG, bead `bh-uq32l4`; it changed
  while this spike ran and was merged into the same container at `468f4b692`, which the final
  result files read; they record the sha256 prefix of each ADR). Also the generated-artifacts
  ADR on `main`, and its Amendment 1, which says "Accepted: 2026-12-22 (operator)" but is only
  in the `bh-vlre2x` container, not on `main`. The trust, integration and review ADRs
  (`bh-s6la5f`, `bh-4c60i8`, `bh-riiyoo`) are not written yet, so their rules below are
  `*-draft-*` placeholders. Code:
  `tests/stateful_probe.toml`, `src/beadhive/modules/work/application/stateful_probe.py`,
  `src/beadhive/adapters/impact_git.py`, `src/beadhive/selective_validation.py`,
  `src/beadhive/modules/work/domain/validator_digest.py`, `scripts/check_attest_catalog.py`,
  `scripts/validate_runner.py`, the `justfile`. Docs: `docs/CONFIGURATION.md` (`work.gate`,
  `work.gate.stateful_probe`), `docs/ATTEST-KEYS.md`.
- **M2 Live config, read only.** `config.load()` on the factory for hive `bh`: gate model,
  subsets, profiles, attest catalog, routing, `work.validation_trust`.
- **M3 Beads.** The four incident beads and `bh-0c2k1i.5`, `bh-pshboe`, `bh-v8umvw`, `bh-n7wvrn`.
  For the inventory, `bh bd list --all --created-after 2026-12-01` (2,537 beads), filtered by a
  description regex (finish or land, red, a lane name; `FILTER_1` in
  [`inventory.py`](artifacts/bh-si8qhh/inventory.py)) to 35 rows, then read by hand: 27 are
  finish-only reds and 8 are not. Two finish-only reds the filter misses (`bh-jur4jg.4`,
  `bh-00n4zk.4`, both E1 incidents) were added by hand, for 29. A second, broader filter
  (`FILTER_2`) is a recall check: it finds 6 more probable finish-only reds, classified
  provisionally and left out of the counts, so the counts are a lower bound. Every row and its
  disposition: [`results/inventory.md`](artifacts/bh-si8qhh/results/inventory.md).
- **M4 Introducing commits.** For each incident, the commit that introduced the failing test or
  literal, found with `git log -S` or `--diff-filter=A` (listed in `registry_proto.py`,
  `INCIDENTS`).
- **M5 Measurements** on the factory (32 cores, 47 GB, no swap; load average 5 to 16 during the
  runs; `free -g` showed 29 to 31 GB available). Every run used at most 4 pytest workers, and no
  validation-slot override was set. Candidate key sets ran through the repo's own recipe,
  `just stateful-probe <modules>` (fence, enforcing data-read guard, 4 workers; one run at 2
  workers through the recipe's `BH_STATEFUL_PROBE_WORKERS`). The guard inventories ran
  `scripts/pytest_with_report.py` directly with `BH_DATA_READ_GUARD` set. Raw numbers:
  [`results/timings.md`](artifacts/bh-si8qhh/results/timings.md).
- **M6 Prototype.** [`registry_proto.py`](artifacts/bh-si8qhh/registry_proto.py) loads the two
  draft layers ([`registry.org.md`](artifacts/bh-si8qhh/registry.org.md),
  [`registry.repo.md`](artifacts/bh-si8qhh/registry.repo.md)) and the ADR `## Policies`
  sections, merges them, classifies a change from the impact resolver's own diff, and replays
  the incidents and one deletion (`rules`, `dialects`, `replay`, `classify`; `selftest` covers
  move pairing).
  [`path_adr_map.py`](artifacts/bh-si8qhh/path_adr_map.py) maps paths to the ADRs that cite them.
  Outputs: [`results/`](artifacts/bh-si8qhh/results/).

## Evidence

### E1 Outcome table: the 2026-12-21 finish failures

All four reds predate the stateful probe (`bh-k4g7z0`, shipped in 0.54.5 on 2026-12-22). The two
replay columns are [measured] by `registry_proto.py replay`: for each introducing commit, whether
today's probe (bh's own `select()` over `tests/stateful_probe.toml` at that commit) and the
proposed plan select the failing module
([`results/replay.md`](artifacts/bh-si8qhh/results/replay.md)). That a selected module goes red
is from the fix bead's own reproduction under the enforcing guard [read in beads].

| Incident (fix bead) | Failing test | Introduced by | Rule | Enforcement (proposed) | Phase it fails at (proposed) | Seen at | Today's probe selects it | Proposed plan selects it |
|---|---|---|---|---|---|---|---|---|
| `bh-jur4jg.4` | 8 errors in `tests/test_doctor_run_store_index.py` (guard misread a sqlite `file:` URI under pytest tmp: a guard bug), 1 in `tests/unit/modules/work/test_run_store_index.py` (Hypothesis read `.hypothesis/constants` and `src/`) | `bd1b8be4b` (new module), `f550b9826` (new module) | none: not an INV-1 violation. The INV ADR's INV-1 note says the 8 errors were a guard false positive (fixed in the guard) and the Hypothesis error was fixed in the test [read in docs] | probe: running the new modules under the enforcing guard surfaces the guard bug | `check` / `submit` of each leaf | `stateful-native` on the container tree, at finish (`bh-n2i3i5`) | yes, both modules | yes, both modules (probe) |
| `bh-00n4zk.4` | `tests/test_validate_leg_seed.py::test_the_cli_runs_gh_by_name_and_never_prints_the_token` (spawns `scripts/validate_leg_seed.py`, a `**` read) | `f9d43339a` (new module) | INV-1; also TRU-draft-1 and TRU-draft-2, because the same change edits a validator file | probe; TRU-draft-2 is a review-attestation item | `check` / `submit`; review for the release-ordering item | GHA stateful shard of the container's merge-result probe | yes | yes (probe) |
| `bh-ecvn5w.5` | `tests/test_release_lane.py::test_recover_apply_ends_the_lane` (reads `src/beadhive/release.py` unmarked) | `6b52049c3` (new module) | INV-1 | probe | `check` / `submit` | GHA stateful shard 4 of 6, finish-exact candidate | yes | yes (probe) |
| `bh-qxzifj.4` | `tests/test_fleet_reader_guard.py::test_every_widened_value_and_new_key_has_a_floor` (no floor for `work.gate.stateful_probe`) | `991d43078` (new config keys) | CFG-1; CFG-3, CFG-7 (attest), CFG-8 (reminder) fire too | **repo-policy key** | `check` (fast profile), again at `submit` and `merge` | GHA stateful shard 4 of 6, finish | yes (its `repo-policy` policy group) | yes (key) |

A fifth one landed on 2026-12-22, after the probe shipped: `bh-0c2k1i.5`, two unmarked reads in
`tests/test_attest_rust_key.py` (modified by `6a5284b8f`) and `tests/test_rust_check_subset.py`
(new in `4bce2f647`). Today's probe selects both modules [measured, replay] but did not run: the
container predated `tests/stateful_probe.toml`, and a tree without the manifest skips the probe
silently (`bh-pshboe`, `bh-v8umvw` L1) [read in beads]. Also, `6a5284b8f` was committed at 05:56
UTC and 0.54.5 became current on the factory at 07:14 UTC (`~/.beadhive/current`), so its own
submit could not have run the probe [measured from timestamps].

So 3 of the 4 are **change-dependent**: the failing test is one the change itself added, and the
red comes from running it under the enforcing guard. A fixed, tree-keyed key cannot catch those;
only the probe's "changed test modules" half can. One of the 4 (`bh-qxzifj.4`) is a
**whole-repo invariant** that a fixed key catches at check.

**Today's probe already selects the failing module of all 4** [measured, replay]. They reached
finish because they predate the probe, not because the probe misses them. On these four the
proposed design adds no catch over today's probe; what the key adds is structural (E5, Verdict).

### E2 Inventory: finish-only reds since 2026-12-01

29 fix beads, classified by hand from their descriptions [read in beads]; every candidate row,
kept or excluded, is in [`results/inventory.md`](artifacts/bh-si8qhh/results/inventory.md). The
replay column is [measured] for the 15 beads (20 failing-module rows) the prototype replays. A
bead counts as caught when at least one of its failing modules is selected, since one red module
fails the phase.

| Class | Fix beads | Count | Rule | Placement that catches it | Replay |
|---|---|---|---|---|---|
| P1 Data-read guard on a test the change added or modified | `bh-55z75u.3`, `bh-6l46wa.6` (its 10 errors), `bh-3rag90.6`, `bh-923n9y.3`, `bh-or9z8t.5`, `bh-7qo3ir.3`, `bh-jur4jg.4`, `bh-00n4zk.4`, `bh-ecvn5w.5`, `bh-0c2k1i.5` | 10 | INV-1 for 9; `bh-jur4jg.4` is a guard false positive, no rule (E1) | probe at check/submit | 9 replayed beads (12 rows): all 12 rows selected by the proposed probe, and by today's probe; `bh-6l46wa.6` not replayed |
| P2 Whole-repo invariant test | `bh-rcpr76.5` (INV-2), `bh-zs258m.3` (INV-2), `bh-4xir9s.3` (INV-2, CFG-5, CFG-1), `bh-qxzifj.4` (CFG-1), `bh-glo8e3.6` (raw bd argv, `tests/test_bd_cli_boundary.py`), plus the 1 FAILED test of `bh-6l46wa.6` (an import invariant) | 5 (+1) | INV-2, CFG-1, CFG-5; two ratchet candidates | repo-policy key at check | 5 replayed beads (7 rows): the proposed key selects 4 of 5 beads (6 of 7 rows); `bh-glo8e3.6`'s `test_bd_cli_boundary.py` is not in it (a root-composition test; ratchet candidate). Today's probe selects the same 4 beads (5 of 7 rows: not `tests/test_config_partition.py` of `bh-4xir9s.3`, whose other two modules it selects) |
| P3 Generated evidence or a pinned value | `bh-pzzydz.3` (ledger line shift, INV-3), `bh-lzr6j6.3` (help digest), `bh-h8ysky.4` (recipe text pin), `bh-p7xc2c.3` (case count pin), `bh-55z75u.4` (generated config fixture), `bh-eetg8k.4` (wire release pin) | 6 | INV-3; INT-draft-3 | precheck (INV-3, already), else ratchet into the key within budget | `bh-eetg8k.4`: not selected by either (candidate) |
| P4 Root-composition registration (`PACKAGE_TESTS`) | `bh-bky7w9.3`, `bh-h4a82k.12` | 2 | (unnamed) | not the key or the probe: `root-composition-validate`, already in every check since `bh-n7wvrn` / `bh-8e0thu` | not replayed |
| P5 Timing, ordering or runner-speed flake | `bh-5mmuvi.3`, `bh-pzzydz`, `bh-35ncov`, `bh-zy8cwr` | 4 | INV-5 | not a gate; the timing sweep | not replayed |
| P6 Ordinary behaviour break | `bh-lo4cy0.4`, `bh-p7xc2c` | 2 | none | the stateful or integration lane | not replayed |

Under the proposed design, **the key plus the probe catch 14 of the 29 at check or submit**: the
10 P1 beads (9 replayed; `bh-6l46wa.6` inferred from its description) and 4 of the 5 P2 beads
(replayed). Of the rest, 2 (P4) are already caught at check by `root-composition-validate`, 1
(`bh-glo8e3.6`) is caught after a ratchet, 6 (P3) are ratchet candidates (the precheck already
blocks INV-3 evidence), and 6 (P5, P6) are not policy failures: 14 + 2 + 1 + 6 + 6 = 29.
`bh-n7wvrn` is the precedent for the ratchet: a check that ran only inside `stateful` and
`root-composition` was moved into every check after two finish reds [read in beads].

**Today's probe already selects the same 13 of the 15 replayed beads** as the proposed key plus
probe [measured, replay summary: 13 of 15 for each]. The two that both miss are `bh-eetg8k.4`
and `bh-glo8e3.6`, both root-composition tests that the probe's `--stateful-only` can never run
(E3). On this inventory the key adds no new catches; its value is structural (E5, Verdict).

Recall check [read in beads; provisional, not replayed]: the second filter finds 6 probable
finish-only reds outside the 35, which are not in the counts above: `bh-2f0ww3.3` (P1),
`bh-semkfu.3` (P2: the same `tests/test_bd_cli_boundary.py` as `bh-glo8e3.6`, at a merge-result
probe), `bh-h8ysky.3` and `bh-xgwbkw.3` (P3, generated evidence), `bh-df0ni0.4` and
`bh-rlgnua.3` (P5). They do not change the shape of the result. That
`test_bd_cli_boundary.py` reached a late phase twice strengthens the case for ratcheting it.

### E3 The fast profile runs no pytest today, except the probe

- The live `bh` profiles: `check` = `[docs, unit, architecture-contracts, packages, bd-cli,
  hq-storage]`; `submit`, `review` and `merge` = `fast` (the same plus `rust`); `union`,
  `merge-main`, `molecule` and `postland` = `inner` (adds `root-composition`, `stateful`);
  `release` and `push-main` = `all` [read in config].
- `attest-unit` is `lint`, `license-check` and `check_toolchain_manifest.py`; `attest-docs` is
  `lint-md`; `attest-architecture-contracts` runs 20 scripts, none of them pytest (`justfile`,
  `architecture-structural-check`) [read in code]. `packages`, `bd-cli` and `hq-storage` test
  only their packages.
- So every root `tests/` module, including every whole-repo invariant test, runs only in
  `stateful` (about 10.5k tests) or `root-composition` (2,780 tests), both in `inner` and `all`,
  that is at finish [read in code and config]. The probe is the only root pytest at check and
  submit.
- The probe (`stateful_probe.py`) adds, when the change invalidates `stateful`: the change's own
  test modules, plus every `[[policy]]` group whose `when` globs match, run through
  `just stateful-probe` [read in code]. Its known holes: a missing manifest skips silently (the
  `bh-0c2k1i.5` miss), unsafe paths are dropped with a warning, exit 5 is green (`bh-v8umvw`, in
  progress as `bh-i3nqe5`); `--stateful-only` drops root-composition modules, so the probe can
  never run `test_bd_cli_boundary.py` or `test_plugin_process_host.py`; it runs only at the phases
  in `work.gate.stateful_probe.phases` (default `check`, `submit`), not at `merge` [read in code].

### E4 Change-type detection can reuse the impact resolver's diff

- The impact resolver's diff is `GitTreeDiff.changed_paths`: `git diff-tree -r -z --no-renames
  --name-status`, giving one `ChangedPath(path, status)` with status `A`, `M`, `D` or `T`
  (`src/beadhive/adapters/impact_git.py:37-47`) [read in code]. The probe already consumes it
  through the gate's `invalidated` callback (`selective_validation.py`, `_stateful_probe_plan`)
  [read in code].
- `--no-renames` makes a move a `D` plus an `A`. The prototype adds `--raw` and pairs a `D` and an
  `A` with the same blob id into a derived `R` (an exact move; deterministic, no similarity
  threshold). A blob pairs only if it names one file: never the null or the empty blob, and never
  a blob deleted or added more than once; anything else stays a plain `D` and `A`, so ambiguity
  can only make a change look less like a move, never hide a deletion [measured: `selftest`, 5
  cases].
- **Deletion replay** [measured, [`results/deletion-replay.md`](artifacts/bh-si8qhh/results/deletion-replay.md)]:
  `a0beed435` deletes 12 files, two of them exact moves. The plan reports 2 `R` and 10 `D`, hits
  `deleted-or-moved` on all 12, and fires INT-draft-1 (attest) and INT-draft-2 (precheck). The
  previous revision of the prototype reported this change as 2 `R` and 0 `D`: a shadowed loop
  variable dropped every plain `D`, so the deleted-or-moved rules never fired on a deletion.
- Path-level classes (new test, validator file, wire or contract path, deleted or moved) are a
  status set plus globs. Content-level classes (a new config key) need a detector; the gate does
  not: the floor test already does the schema diff itself, so the registry's `new-config-key`
  class is path-level and its `detector` field only sharpens judgment items [read in code:
  `fleet_reader_guard.py`, `_leaves`].
- **Glob dialect mismatch** [measured, `results/dialects.md`]: bh's selectors and the probe
  manifest use `fnmatch` (`*` crosses `/`); the policy ADRs write git-style `**/`. Over the 5,573
  tracked files at `37ae810a7`, `tests/**/*.py` (INV-1, INV-5, INV-8) matches 1,131 files as a git
  glob but 195 under `fnmatch`, which misses every top-level `tests/test_*.py`;
  `src/beadhive/*.py` (INV-2) matches 457 as a git glob and 716 under `fnmatch`. A registry must
  fix one dialect; a loader that fed ADR globs to bh's matcher would silently scope INV-1 out of
  most tests.

### E5 Cost of a repo-policy key on the factory

All through `just stateful-probe <set>` at 4 workers unless noted; wall includes the
`root-composition-validate` prerequisite (2.1 s) [measured, `results/timings.md`].

| Set | Modules | Tests | Wall |
|---|---|---|---|
| A: today's probe policy groups (`repo-policy`, `private-path-policy`, `data-read-guard`) | 11 | 184 | 41 s, 43.9 s |
| B: A + config schema, partition and the 3 config evidence tests | 16 | 216 | 64.8 s, 68.8 s |
| **C: proposed key** = A + `tests/test_config_partition.py` + `tests/unit/modules/config/test_schema_artifacts.py` | 13 | 202 | **44.0 s, 43.9 s** (4 workers); 60.6 s (2 workers) |
| `just generated-evidence-check` (the configured precheck) | | 13 checks | 61.9 s |

- B's extra 20 s is one fixture: `test_dependency_ledger.py` setup, 51 s. Those three config
  evidence tests already run in the precheck, which "blocks the boundary" when red
  (`docs/ATTEST-KEYS.md`, evidence precheck) [read in docs], so INV-3 is already enforced at
  check and C leaves them out.
- C's long pole is `test_process_harness_policy.py` (16.3 s), then `test_py311_dataclass_defaults`
  (10.5 s) and `test_bd_invocation_seam` (8.0 s) [measured].
- **Fixed cost per run: about 10 s.** Set C is 44 s wall but 34 s inside pytest (A: 41 to 44 s
  against 33 to 34 s): the fence, `root-composition-validate` (2.1 s), collection and worker
  start [measured]. Today one probe run pays it once for both halves.
- For scale: the full `stateful` key's median is 477 s in the doc's sample output
  (`docs/CONFIGURATION.md`, `work.gate.stateful_probe`) [read in docs].
- **The bead's "about 70 s"** is a different quantity. It is the documented whole-probe replays
  (`docs/CONFIGURATION.md`, probe section): 68 s for `bh-5ctrpz`'s tree (10 modules, 3 of them
  changed) and 70 s for `bh-jur4jg`'s container (22 modules). Both include the change's own test
  modules; sets A and C are the fixed policy part alone [read in docs; measured].
- **Cost of the split.** Moving the policy groups into a key changes the tests run by about 0 to
  3 s (A versus C). But a change that has its own test modules then runs two commands, the key
  and the narrowed probe, so check pays the fixed cost twice: about 10 s more, unless the two
  keys run side by side (the gate does so under engine `local`, not under the serial `slots`
  engine; validation-routing ADR) [inferred from the measurements; engines read in docs]. At
  submit both verdicts are reused on the same tree (the probe's already is), so submit adds
  nothing.
- **What the key buys** for that cost: a tree-keyed verdict that carries across transitions that
  miss its selectors (the probe's verdict is keyed by tree and selection, so it is reused only at
  the same tree), a `merge`-phase run (the probe does not run at merge), and a loud fallback on a
  stale tree instead of a silent skip (E8) [read in code and docs].

### E6 Ratchet inventory: what the enforcing guard has never seen

- `tests/contracts/`: 7 modules, 17 tests with unmarked checkout reads under
  `BH_DATA_READ_GUARD=enforce` (117 passed, 17 errors, 38 s) [measured]. Owned by `bh-13ds2k`
  (open, under `bh-pshboe`) [read in beads].
- The whole root-composition registry (2,780 tests), which no lane runs under the guard: in
  `report` mode, 287 unmarked tests in 35 modules, 1 module with out-of-glob reads, 4 modules with
  undeclared import-time reads; 380 s at 4 workers [measured]. The biggest:
  `test_backfill_history_cli.py` (36), `test_work_reads.py` (31), `test_worktree.py` (31).
- `tests/test_plugin_process_host.py` reads `docs/schemas/wire/v2.46.0/plugin-conformance-v1.json`
  at import with no module marker, so it errors at collection under the guard [measured]. It must
  be marked before INT-draft-3 can move it into the key.
- `tests/data_read_anchor_allowlist.toml`: 49 pending modules; its owner `bh-52i1pm` is closed
  [read in code and the INV ADR].
- Ratchet candidates from E2: `tests/test_bd_cli_boundary.py` (one 35.4 s test at 4 workers under
  load [measured], which would become the key's long pole), the import invariant of
  `bh-6l46wa.6`, the help-digest pin of `bh-lzr6j6.3`, the wire-release pin of `bh-eetg8k.4`.

### E7 The ADR Policies format is loadable, with three gaps

`registry_proto.py rules` parses all 19 entries of the two ADRs (INV-1 to INV-8, CFG-1 to
CFG-11) and merges the bound ones with the two layers [measured, `results/rules.md`]. Gaps a
strict loader reports:

- **Free-text test names.** INV-3 names `test_structural_metrics.py` and `test_module_evidence.py`
  "in that directory"; the loader cannot resolve them. The format should require one full path
  per test.
- **"repo-policy test" conflates two enforcements.** INV-1's primary check is a runtime hook
  (`tests/harness/data_read_guard.py`), enforced by running the change's own modules under it,
  and INV-5's is a script in `architecture-structural-check`. Neither is a test module a key can
  list. The registry needs placements the ADR field lacks: `repo-policy`, `probe`, `precheck`,
  and an existing key (`architecture-contracts`).
- **Glob dialect** (E4).

### E8 Trust, routing and config-floor implications

- **Local placement changes no trust.** `work.validation_trust.gh-actions.accept_keys` is
  `[docs, stateful, integration, root-composition, packages, bd-cli, hq-storage, demos, rust]`,
  the `gh-actions` backend accepts only `[stateful, integration, root-composition, rust]`, and
  `fence_exempt_keys` is `[docs, rust]` [read in config]. A new `repo-policy` key is in none, so
  the router places it on `factory-local` and no remote verdict for it is ever accepted.
- **Remote placement, if ever wanted.** The operator adds the key to the backend's `accepts.keys`
  and to `accept_keys` (a fleet publish: CFG-7, CFG-9). It must not be fence-exempt, since the
  fence and the enforcing guard are part of what it proves. The runner is key-generic: it runs
  `just attest-<key>` (`scripts/validate_runner.py:573`, `remote_validation.py:321`), so no
  `VALIDATOR_TOOLING_PATHS` entry changes and the validator digest is unchanged [read in code]. A
  GitHub round trip costs more than the 44 s key [inferred], so remote buys nothing here.
- **A new catalog key needs no reader floor**, because it is a value of an existing list
  (`managed_repos[].work.attest.keys[]`) and of a subset, not a new schema key [read in code:
  `fleet_reader_guard.py`; CFG-1 and CFG-2 of the config ADR: floors cover new schema keys and
  widened enum, const or null values only]. It does need rollout order: the live drift check is
  the candidate tree's
  `scripts/check_attest_catalog.py --live-catalog -`, and a tree whose `KEY_RECIPES` lacks the
  key is drift, which falls back to the phase's legacy command, `just check-native` (whose
  `fast_keys` include `stateful`) [read in config and docs; the stale-tree outcome is inferred].
  A stale tree is therefore slow
  (a full stateful run), never silently green. The probe's failure mode on a stale tree is the
  opposite (E1, `bh-0c2k1i.5`).
- **A registry config key would need a floor.** If the registry gets keys (a manifest path, an
  org-layer reference), each is CFG-1 (a `KEY_MIN_READER` entry), CFG-7 (set only after every
  reader upgrades) and CFG-8 (refresh in-flight trees first). The probe's own
  `work.gate.stateful_probe` keys needed exactly this (`bh-qxzifj.4`).
- **Tree-keyed verdicts need a tree-only rule source.** A key's verdict is keyed by the tree and
  its command, and is reused and carried on that basis (`docs/CONFIGURATION.md`, probe section).
  If an org layer read live from HQ could change the key's test set, the same tree could get
  different verdicts and carry would be unsound; the remote runner also has no bh config
  (generated-artifacts ADR, section 2.3: "a CI runner with no bh config") [read in docs].
  Deterministic org rules must be vendored into the tree and pinned by digest.
- **The candidate can edit its own registry.** Like deleting a test today, a change can drop a
  rule or a key test and pass. A tree-only check can require a reason on every `Withdrawn`
  entry, but cannot see an entry deleted outright; that needs the base, so it is a
  review-attestation item (for `bh-qiehr2`) [inferred].

### E9 Path to ADR map

[measured, `results/path-adr-map.md` and `.json`] Over 70 ADRs (68 `docs/design/*adr*.md` on
`main` plus the two policy drafts), 67 cite at least one tracked path; 3 cite none
(`active-frame-release-rotation-adr.md`, `loop-ownership-and-execution-memory-adr.md`,
`origin-provenance-report-role-adr.md`). Of 3,113 code files (src, tests, scripts, packages,
crates, `.github`; oracle corpus excluded, at `37ae810a7`), 233 (7.5 %) are cited by full path
and 492 (15.8 %) by full path or by a directory at least three segments deep. These count only
citations that spell a path, so about 16 % is a lower bound. A lenient matcher that also accepts
a bare file name naming exactly one code file raises the by-name count from 233 to 355 (11.4 %),
and to 421 (13.5 %) when it also accepts dotted module names. The dotted count over-counts:
config keys such as `work.gate.push.accept_attested_green` resolve to `src/beadhive/work.py`.
Examples: `src/beadhive/modules/work/` is cited by full path only by `retire-pants-adr.md`.
`src/beadhive/selective_validation.py` is never cited by full path, but three ADRs cite it as
`selective_validation.py:NNN` or `selective_validation.run` (`attest-keys-single-gate-model-adr.md`,
`remote-verdict-trust-adr.md`, `validation-routing-adr.md`). The validator paths are cited only
partly, by `remote-verdict-trust-adr.md`.

| Code area | Governing ADRs (cited) |
|---|---|
| `src/beadhive/modules/config/`, `src/beadhive/fleet_reader_guard.py`, `src/beadhive/config_work_settings.py`, `tests/stateful_probe.toml` | `config-change-policies-adr.md` (container), `configuration-ownership-and-composition-adr.md`, `generated-artifacts-commit-policy-adr.md` |
| `tests/harness/data_read_guard.py`, `tests/test_private_path_policy.py`, `scripts/check_generated_evidence.py`, `scripts/check_native_impact_map.py` | `repo-invariants-policies-adr.md` (container) |
| `src/beadhive/schemas/`, `crates/beadhive/`, `tests/harness/test_durations.json` | `generated-artifacts-commit-policy-adr.md`, `rust-front-end-python-payload-adr.md`, `host-runtime-release-pointer-adr.md` |
| `.github/workflows/validate*.yml`, `scripts/isolation.py`, `scripts/isolation-profiles.toml`, `scripts/validate_runner.py`, `scripts/validate_shard_plugin.py` | `remote-verdict-trust-adr.md`, `validation-routing-adr.md`, `validation-broker-adr.md` |
| `scripts/check_attest_catalog.py`, `scripts/main-push-gate.sh`, `justfile` | `attest-keys-single-gate-model-adr.md`, `attested-green-adr.md` |
| `packages/beadhive-hq-storage*/` | `hq-storage-port-adr.md` |
| `packages/_template`, `scripts/check_package_imports.py`, `scripts/check_import_boundaries.py` | `package-class-library-vs-plugin-adr.md`, `tracker-adapter-port-adr.md`, `external-intake-module-adr.md` |
| `.github/workflows/release.yml`, `promote-stable.yml`, `flake.nix` | `release-channels-adr.md`, `release-channel-branches-adr.md`, `frame-release-range-adr.md` |
| `lefthook.yml` | `git-hooks-entrypoint-adr.md`, `hooks-as-functionality-adr.md` |

Citation finds the ADRs that name a path; it does not prove they are the only governing ones,
and it misses an ADR that names a module only in prose [inferred]. So the map is a seed index,
not the registry's source of truth: each registry rule names its ADR explicitly.

## Verdict — **GO**

**GO on both questions, with one correction to the premise and one to the expected gain.** A
two-layer schema expresses every change type (draft and six worked rules below), loads the two
real policy ADRs, and plans a change from the impact resolver's existing diff, deletions and exact
moves included [measured, prototype]. A `repo-policy` key of 13 whole-repo invariant modules
costs 44 s at 4 workers on the factory [measured] and would have failed `bh-qxzifj.4` at check.

The correction to the premise: 3 of the 4 finish failures, and 10 of 29 since 2026-12-01, are
change-dependent guard failures. No fixed key catches those; the stateful probe's "changed test
modules" half does. So the enforcement is two-part: the **repo-policy key** for whole-repo
invariants (tree-keyed, in the fast profile) plus the **probe, kept and narrowed** to
change-dependent tests. Together they catch 14 of the 29 at check or submit; 2 more are already
caught by `root-composition-validate`, and 1 more after a ratchet (E2).

The correction to the gain: **today's probe already selects the same 13 of the 15 replayed beads,
and all 4 of the 2026-12-21 failures** (E1, E2). The key adds no new catches on this inventory.
Its value is structural:

- a tree-keyed verdict, reused and carried like any attest key;
- a run at `merge`, where the probe does not run;
- a loud fallback on a stale tree, where the probe skips silently (`bh-0c2k1i.5`);
- a fixed set that no missing manifest can skip.

The price is about 10 s more at check when the narrowed probe also runs and the two do not run
side by side (E5).

## Recommendation

### R1 Registry schema (draft)

Full drafts: [`registry.org.md`](artifacts/bh-si8qhh/registry.org.md) and
[`registry.repo.md`](artifacts/bh-si8qhh/registry.repo.md). Fields:

| Element | Field | Meaning |
|---|---|---|
| layer | `schema`, `layer` (`org` or `repo`), `org` / `hive` | One TOML document per layer. |
| repo layer | `extends = {org, file, digest}` | The org layer this repo layer pins. A digest mismatch is an error, so a deterministic verdict depends only on the tree. |
| repo layer | `[sources].adrs` | ADR files whose `## Policies` entries are loaded; an entry's id is a rule id. |
| repo layer | `[keys.repo-policy]` `cmd`, `selectors`, `tests`, `workers`, `budget_seconds` | The deterministic key: a fixed test set, selected by the union of the deterministic rules' scopes. |
| repo layer | `[probe]` `key`, `cmd`, `tests`, `exclude` | The change-dependent half: the change's own test modules under the enforcing guard (today's `tests/stateful_probe.toml` minus its `[[policy]]` groups). |
| `[[class]]` | `id`, `status` (`A`, `M`, `D`, `T`, and derived `R`), `paths` (git-glob), optional `detector` | A change type. Org classes are generic; a repo layer may widen an org class's paths, never narrow them. |
| `[[rule]]` | `id`, `source` (`adr` or `registry`), `on` (class ids), `enforce`, `tests`, `phase`, `deliver` | Where and how a rule is enforced. With `source = "adr"`, level, statement, scope and evidence come from the ADR entry. |
| `[[rule]]` (registry source) | `level`, `statement`, `evidence`, `note` | For a rule whose ADR is not written yet (the `*-draft-*` ids). |
| `enforce` | `repo-policy`, `probe`, `precheck`, `attest`, `reminder` | Tiers: reminder < attest < the three deterministic placements. A repo layer may raise a rule's tier or level, never lower it; the loader refuses a loosening and keeps the org value. |

Merge rules [measured: prototype enforces them]: rules merge by id, tighten-only; a rule's class
must be bound by some layer (else a loader finding, never a silent no-op); every `repo-policy`
rule's tests must be in the key's `tests` (else a ratchet finding). Globs are git-glob, and the
loader translates them for bh's `fnmatch` matchers (E4).

Worked rules (one per change type; all in the drafts, replayed in E1, E2 and E4):

| Change type | Class (`status`; paths) | Rule | Enforcement | Phase |
|---|---|---|---|---|
| New config key | `new-config-key` (`A`, `M`; `src/beadhive/modules/config/contracts.py`, `src/beadhive/schemas/contracts/*/artifacts/config-v1.schema.json`) | CFG-1 (floor), CFG-5 (fleet or host) | repo-policy: `tests/test_fleet_reader_guard.py`, `tests/test_config_partition.py` | check |
| | | CFG-3 (floor number), CFG-7 (set after readers upgrade) | attest | review |
| | | CFG-8 (refresh in-flight trees) | reminder, to the dispatcher and merger | claim |
| New or modified test | `new-test` (`A`), `modified-test` (`M`; `tests/test_*.py`, `tests/**/test_*.py`) | INV-1 (declare checkout reads) | probe | check |
| Validator or trust file | `validator-or-trust-file` (`A`, `M`, `D`, `R`; every `VALIDATOR_TOOLING_PATHS` entry, package `__init__` files included, since each is in the digest; and `.github/workflows/*.yml`. A real loader derives the list from `validator_paths()`) | TRU-draft-1 (path set covers the import closure) | repo-policy: `tests/test_validator_digest.py` (ratchet: add to the key) | check |
| | | TRU-draft-2 (release-ordering plan and digest handoff) | attest | review |
| Deleted or moved file | `deleted-or-moved` (`D`, `R`; `**`; the org class, used unchanged by the repo layer) | INT-draft-1 (scan unlanded branches, record each transition; precedent A1.8) | attest | review |
| | | INT-draft-2 (every path an in-tree manifest names exists) | precheck (a new check) | check |
| Wire or contract change | `wire-or-contract` (`A`, `M`, `D`, `R`; `docs/schemas/wire/**`, `src/beadhive/schemas/contracts/**`, `src/beadhive/kernel/plugins/versions.py`) | INT-draft-3 (`PLUGIN_WIRE_RELEASE` moves with a wire release) | repo-policy: `tests/test_plugin_process_host.py::test_the_host_speaks_the_latest_published_wire_release` (after its import-time read is marked, E6) | check |
| Product source literal | `product-source` (`A`, `M`; `src/beadhive/*.py`) | INV-2 (no undocumented hidden roots) | repo-policy: `tests/test_private_path_policy.py` | check |

The org layer carries only judgment and reminders that hold in every hive (INV-7 no git stash,
INV-8 planted secrets, CFG-7, CFG-8, REV-draft-1 independent ADR review, INT-draft-1), plus
generic classes (`adr`, `deleted-or-moved`, `any-change`). It lives at HQ for briefs and the
attestation gate; anything deterministic in it is vendored into the repo layer by digest (E8).

### R2 The repo-policy key

- **Content:** set C (13 modules, E5), generated from the registry's `repo-policy` rules, not
  hand-listed. Leave out what the precheck already blocks on (the 3 config evidence tests).
- **Recipe:** `attest-repo-policy` runs `repo-policy-native`: the stateful lane's marker
  expression, fence and `BH_DATA_READ_GUARD=enforce`, at 4 workers, without `--stateful-only`, so
  root-composition modules can join it after they are marked. `stateful-native` `--ignore`s the
  key's modules (the way it ignores root-composition modules), so each test has one owner.
- **Catalog:** `KEY_RECIPES["repo-policy"]`, a `DEFAULT_RESERVATIONS` entry (like
  `stateful-probe`: 2 to 4 CPU, 2 GB), a docs row, and the fleet catalog entry with the registry's
  selectors.
- **Profile placement:** add `repo-policy` to the `fast` and `inner` subsets and to the explicit
  `check` list. It then runs at check, submit, review (reused), merge, and every later phase
  through `inner` and `all`. Measured cost 44 s, of which about 10 s is per-run overhead that the
  narrowed probe pays again, so run the two side by side (E5); a submit of the same tree reuses
  the green check.
- **Routing:** local only. Do not add it to `accepts.keys`, `accept_keys` or `fence_exempt_keys`.
- **Rollout order:** land the recipe, `KEY_RECIPES`, reservation and registry file; refresh
  in-flight containers through assign or claim; then the operator publishes the catalog entry and
  the subset change. A tree not yet refreshed falls back to the legacy command (slow, loud).

### R3 The stateful probe: kept, narrowed

Keep it for the change-dependent half (INV-1). Its selection depends on the base, so it cannot be
a tree-keyed key. Once the key lands, remove the `[[policy]]` groups from
`tests/stateful_probe.toml` (they move into the key). Land `bh-i3nqe5` (the silent-pass holes)
first: the `bh-0c2k1i.5` miss shows that a silently skipped probe defeats the whole design.
Consider adding `merge` to its default phases, so that a container merge combining two leaves
also runs their test modules.

### R4 The ratchet rule

1. Every red at a phase later than submit (merge, finish, merge-main, postland, release,
   push-main, or a GHA merge-result probe) gets its fix bead labelled `ratchet:repo-policy`, and
   the fix classifies the failing test as one of:
   whole-repo invariant (add its module to the key through a registry rule, in the same fix);
   change-dependent guard failure (the probe must have selected it, otherwise the miss is a probe
   bug to file, as `bh-v8umvw` was); pinned value or generated evidence (add it to the precheck,
   or to the key within budget); timing or behaviour (not ratcheted; INV-5 sweep or a normal fix).
2. **Budget:** the key stays at or below 90 s wall at 4 workers on the factory (about twice
   today's 44 s). A ratchet that would exceed it first makes the slowest member cheaper or splits
   it (`test_bd_cli_boundary.py`'s single 35 s test is the first such case), or records an
   operator decision.
3. **One-way:** a test leaves the key only by a `Withdrawn` rule with a reason, which the review
   attestation gate shows to the reviewer.
4. Mechanize later: a red finish files the fix leaf with the label and a checklist; the
   attestation gate (`bh-qiehr2`) asks "ratchet classified?" on beads that carry it.

### R5 Proposed implementation molecule (for `bh-6x6h2x`)

1. Registry loader, repo layer only: parse `## Policies`, the TOML layer, git-glob matching,
   class detection on `GitTreeDiff` plus exact-move pairing (one `D` and one `A` of a blob that
   is neither null nor empty and appears once on each side; the `selftest` cases become unit
   tests); a fixed manifest path, so no config key and no reader floor.
2. The `repo-policy` key: recipe, `KEY_RECIPES`, reservation, `stateful-native` ignore list,
   docs; then the operator's catalog and subset publish (R2 rollout order).
3. Probe narrowing (R3), after `bh-i3nqe5`.
4. Ratchet debt, one bead each: mark `tests/test_plugin_process_host.py` (import-time read); the
   7 `tests/contracts` modules (`bh-13ds2k`, already filed); a plan for putting the guard on the
   root-composition lane (287 tests in 35 modules, E6).
5. ADR format amendment (to the INV ADR, `bh-5og32i`): one full path per test, a `probe` or
   `guard` placement distinct from a test module, and git-glob as the stated dialect (E7).
6. Org layer at HQ (judgment and reminders only), with a config key and a floor (CFG-1, CFG-7,
   CFG-8), after the attestation gate decision.

Layer 1 (items 1 to 3) does not depend on the Actual AI verdict.
