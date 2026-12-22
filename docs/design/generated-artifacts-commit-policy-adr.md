# ADR: Generated artifacts: commit policy and conflict-free refresh

**Status:** accepted (operator direction 2026-12-22, recorded on epic `bh-vlifoe`; decision
bead `bh-vzvy5c`).
**Evidence:**
[`bh-y6kiac` inventory spike](../spikes/bh-y6kiac-generated-artifact-inventory.md) and
[`bh-pragwl` mechanism spike](../spikes/bh-pragwl-conflict-free-generated-refresh.md).
**Supersedes:** `bh-8vmg94` (the seed refactor request; superseded by the implementation
molecule once the operator approves its plan).

## Operator decisions (2026-12-22)

1. `docs/design/config-module-structural-metrics.json` stops being committed. Its generator
   keeps working and writes to a gitignored path. Nobody maintains it in the tree.
2. The same test applies to every other guarded artifact: no runtime or release reader that
   needs a committed, reviewed copy means a gitignored local output.
3. Only artifacts a reader needs pinned stay committed, and those need a conflict-free refresh.

## 1. Context

Generated files committed to the tree conflict whenever main moves under an open container.
Each conflict has cost a reconcile fix leaf, a plan repair, an operator approval, a developer, a
reviewer and another merge-result probe: 30-60 minutes per landing. Since 2026-12-01, 201 of
1592 main commits touch a file that `scripts/check_generated_evidence.py` guards, and 88 of
those are reconcile-type (`bh-y6kiac`, Evidence 2). The cost is concentrated in three files: the
config dependency ledger (83 commits), the contract `inventory.json` (46) and the structural
metrics (42). The seed bead was `bh-8vmg94`; recent victims were `bh-00n4zk.3`, `bh-00n4zk.5`,
`bh-jur4jg.3` and `bh-rcpr76`.

The two spikes asked separate questions: which artifacts need to exist in the tree at all
(`bh-y6kiac`), and how the ones that stay can merge with no human (`bh-pragwl`).

## 2. Decision per artifact

Counts are commits since 2026-12-01 (total, of which reconcile), from `bh-y6kiac`.

### 2.1 Stop committing

| Artifact | Commits | Decision | Why |
| --- | --- | --- | --- |
| `docs/design/config-module-structural-metrics.json` | 42 (28) | gitignored local output at `.bh/generated/config-module-structural-metrics.json` | No runtime or release reader. Every test invariant holds for a fresh `build_metrics()`. Biggest single win. |
| `docs/design/transport-projection-inventory-v1.json` | 7 (4) | generate in the test (tmp) or into `.bh/generated/` | Only `tests/test_transport_inventory.py` reads it; `contract_release.py` renders the inventory in memory. 317 KB of churn. |
| `docs/design/module-inventory-v1.json` | 10 (4) | build in process (or read `.bh/generated/`) | Fully derived from `git ls-files`. The one runtime reader, `open_overlap.py`, already degrades to "overlap check skipped" when the file is missing. |

The two schema files beside the inventories
(`module-inventory-v1.schema.json`, the transport schema) stay committed.

Path: `.bh/generated/`, with a new `/.bh/generated/` line in `.gitignore` itself. Today `.bh/`
is ignored only through `.git/info/exclude`, so a fresh clone or a GHA checkout would not ignore
it. `.bh/` is already the local-record home the operator named as precedent, it needs no new
top-level directory, and all three artifacts can share it. The alternative, a top-level
`/.generated/` in the style of `/.bench/`, is rejected unless `.bh/` is later reserved for run
records only. The generators create the parent directory on write and keep `--output`.

### 2.2 Optional follow-up

`src/beadhive/schemas/beadhive-gateway-projection-v1.json` and `.schema.json` have no in-repo
runtime reader (tests and the `justfile` `--check` only) and zero commits since 2026-12-01, so
removing them saves nothing now. Ask the Gateway owner whether an external consumer reads the
packaged copy. Decide only on that answer. Likewise the `crates/beadhive/vendor/wire` mirror can
move to `cargo package` time, but crates.io publication is deferred, so there is no urgency.

### 2.3 Keep committed (named reader)

| Artifact | Named reader | Conflict handling |
| --- | --- | --- |
| `docs/design/config-consumer-migration-ledger.json` | `test_dependency_ledger.py` and the generator `--check` compare live counts with the reviewed ceiling | regenerate tier plus the schema-4 3-way rule (section 3) |
| `src/beadhive/schemas/contracts/v2.0.0/inventory.json` (and the config schema artifact it hashes) | `contract_release.load_artifact` consumers of the packaged bundle; `test_contract_release.py` | regenerate tier (section 3) |
| `docs/design/config-module-evidence.json` | `test_module_evidence.py` pins its reviewed claims | none needed (hand-edited, low churn) |
| `docs/design/attest-catalog-snapshot-v1.json` | `check_native_impact_map.py`, `check_attest_catalog` on a CI runner with no bh config | none needed (2 commits) |
| `docs/schemas/wire/v<N>/operation-catalog-v1.json` | `crates/beadhive/build.rs`, `check_wire_schema_compat.py` | immutable release dirs do not conflict; only `index.json` shares a line |
| `src/beadhive/schemas/beadhive-host-openapi-v1.json` | `operator_api.py` serves the packaged file at `/openapi.json` | none needed (1 commit) |
| `crates/beadhive/tests/fixtures/typer-tree.json` | Rust `overlay_drift.rs`, `tree_diff.rs`, which cannot import Typer | a regenerate entry is possible (3 commits); not required |

`PACKAGE_TESTS` (check `root composition registry`) and the `config evidence assertions` test
run are not generated artifacts and are unaffected, apart from the test edits below.

## 3. Merge mechanism for what stays

### 3.1 Chosen: opt-in regenerate tier in `worktree.refresh_container` (option b)

Replaying every recorded conflict (R1-R4) and 8 more generated-only merges from the corpus,
the regenerate approach cleared 10 of 10 with no human. R1 and R2 were byte-identical to the
reviewed human resolution, and the tree was the whole content of the `bh-00n4zk.5` fix leaf
(`bh-pragwl`, Evidence 2, 7, 11). In 4 of the 8 corpus merges the recorded human merge was
itself stale and needed a second "regenerate" commit; the generator needs one run.

Behaviour (`bh-pragwl`, Recommendation 1):

- Run the refresh merge with `--no-commit`. On a conflict, proceed only if every unmerged path
  matches a configured regenerate entry; otherwise abort exactly as today (mixed conflicts stay
  human).
- Run the file-local resolvers first (the ledger rule, reading index stages `:1:`, `:2:`,
  `:3:`), then the whole-tree generators in configured order on the merged worktree.
- `git add` the paths. Refuse if any path outside the configured globs changed or any unmerged
  path remains.
- Run each entry's check command for every configured entry, not only the conflicted ones: a
  clean textual merge can leave a derived file stale (Evidence 11). Red after regeneration means
  `git merge --abort` and today's warning (fail closed).
- Commit with the unchanged subject `chore(merge): refresh <branch> from <upstream>` and name
  the regenerated paths in the body.

The tier is modelled on the existing union tier (`work.conflict.union_globs`) and is opt-in:
config key `work.conflict.regenerate`, a list of `{paths, run, check}` entries, default `[]`.
The commands come from operator config, like validate commands, so a branch cannot inject one.

Operator hive config (not code) gets two entries:

- `src/beadhive/schemas/contracts/v2.0.0/**`: run `uv run python
  scripts/generate_contract_release.py --write`, check with `--check`.
- the ledger: run its `--merge` resolver, check with its `--check`.

### 3.2 Rejected: merge driver for `inventory.json`

A git merge driver receives three copies of one path. The `inventory.json` conflict is always
one row, the `sha256` of `artifacts/config-v1.schema.json`, which is derived from other paths.
The prototype wrote ours' hash under `git merge` and main's hash under `git merge-tree`; the
correct value was neither. Git reported the path clean and `--check` then failed with
`generated bytes drifted`. A silent wrong answer is worse than a conflict (`bh-pragwl`,
Evidence 3). Drivers also need per-host git config that fresh clones, the Mac and GHA lack, and
`git merge-tree` reads `.gitattributes` from the invoking checkout. No persistent
`.gitattributes` driver is introduced.

A driver is valid for the schema-4 ledger, a file-local format. Its rule (union importer lists;
patch-point maxima `max(ours, theirs, ours + theirs - base)`; plain 3-way for the rest; bail on
any other schema) is adopted, but as `scripts/config_dependency_ledger.py --merge BASE OURS
THEIRS` invoked by the regenerate tier, so no host config is needed. On R2 the plain "take
upstream and tighten" alternative worked only because the container admitted nothing new; the
3-way rule avoids dropping a reviewed raise.

### 3.3 Deferred: freeze `v2.0.0/` between releases

Holding `v2.0.0/` at the release baseline removes the inventory conflict, but
`validate_release` requires the committed directory to equal the live projection
(`contract_release.py:1232-1268`), so freezing changes what the packaged contract means between
releases, the gate, the release recipe and several tests (`bh-pragwl`, Evidence 9 and
Recommendation 6). It is a contract-semantics decision, not a merge mechanism, and is deferred.
Revisit only if the regenerate tier leaves inventory churn that still costs operator time.

### 3.4 Trust and validator-digest impact: none

No file in `VALIDATOR_TOOLING_PATHS` changes (`worktree.py`, `worktree_merge.py`,
`work_logic.py`, config modules, `config_dependency_ledger.py`, `contract_release.py` and
`.gitattributes` are not in it), so the validator digest and the `validator_digests` allow-list
stay as they are. GHA and remote runs never merge and validate the refreshed commit with the
same keys as any commit. The refresh-bubble audit checks subject and parents only, and the tier
does not touch `merge_command`, so finish-exact (trust ADR S1B/S5) holds. Regenerated bytes are
not hand-reviewed, like today's mechanical refresh merge and union tier; the tier runs the
generator `--check` before commit, and later gates repeat it (`generated-evidence-check`,
`architecture-structural-check`, `wire-schema-compat`).

## 4. Consequences

- Positive: removes the three largest low-value churners (metrics 28 reconcile commits;
  transport and module inventories 8) and most of the ledger and contract-inventory reconcile
  leaves, with no operator interruption. `check_generated_evidence.py` gets a shorter `CHECKS`.
- Local-only artifacts exist only after a generator run. Agents must generate before reading;
  tests must build in tmp or in memory, never depend on a leftover file.
- Dropping the metrics file loses its reviewed diff in PRs. The invariants stay tested against a
  fresh build.
- Mixed conflicts (source plus generated; R3, R4) still need a human. Merge-result probes still
  show the conflict until the container is refreshed; refresh first, then probe.

## 5. Risks

| Risk | Mitigation |
| --- | --- |
| Regenerated bytes land with no human review | Fail closed on any red check; later gates repeat the check; molecule review sees the net diff |
| Regeneration raises a ratchet silently | Ledger 3-way rule takes values only from reviewed sides; tighten-only default run |
| A stale clean-merged derived file | Check every configured entry, not only conflicted paths |
| Generator runs untrusted branch code | Same trust as validation already running the tree's scripts; command is operator config |
| `.bh/generated/` missing on a fresh clone | Generators create the directory; `.gitignore` carries the entry |
| Unknown external consumer of a dropped file | Rows 8 and 9 have only in-repo readers; gateway projection deferred pending owner answer |

## 6. Rollout order

1. Drop the metrics file (largest win, mechanical, independent).
2. Drop the transport and module inventories (independent of 1; shares `.gitignore` and the
   directory, so land after or with it).
3. Regenerate tier with the ledger `--merge` resolver, default off.
4. Operator enables the two config entries after the tier lands and is installed.
5. Follow-ups: gateway projection (after owner answer), `tests/harness/test_durations.json` as a
   union or regenerate candidate, `v2.0.0/` freeze (only if still needed).

## 7. Proposed follow-on work (outline only, not filed)

No beads are filed by this ADR. The operator approves the plan before any are created (the
replan step is separate). Proposed molecule under epic `bh-vlifoe`:

1. **Metrics file out of the tree.** `.gitignore` entry; `scripts/config_module_metrics.py`
   `DEFAULT_OUTPUT` to the ignored path with parent creation; delete the committed file; in
   `scripts/check_generated_evidence.py` remove `METRICS`, the structural-metrics check and the
   `before.revision` check; `tests/unit/modules/config/test_structural_metrics.py` drop the
   committed-currency test; `test_module_evidence.py` use `build_metrics()`;
   `tests/test_check_generated_evidence.py`, `tests/test_cycle_cut_merge.py:176`;
   `docs/design/config-module-evidence.json:7`; `docs/ATTEST-KEYS.md:555`; regenerate
   `tests/harness/collection_index.json` and `test_durations.json`.
2. **Inventories out of the tree.** Transport inventory built in its test; module inventory
   built in process in `src/beadhive/open_overlap.py` (or read from `.bh/generated/`);
   `test_module_inventory.py` on a fresh build; `justfile` recipes (lines near 382) and
   `docs/HQ.md`; delete the two committed files and any `--check` guards.
3. **Regenerate tier.** `src/beadhive/worktree.py` (`refresh_container`, `ContainerRefresh`
   gains `regenerated`); `packages/beadhive-worktrees/src/beadhive_worktrees/application/
   merge_tiers.py` (eligibility and resolver runner); `src/beadhive/config_work_settings.py`,
   `src/beadhive/config_consumer_ports.py:105`, `src/beadhive/modules/config/contracts.py`
   (`work.conflict.regenerate`, default `[]`); then regenerate the `v2.0.0/` config schema
   artifact and `inventory.json`; update `docs/CONFIGURATION.md`, `docs/WORK.md` ("Regenerate
   tier" beside "Union tier") and `src/beadhive/templates/config.example.yaml`. Tests in
   `tests/test_work_container_refresh_int.py`: generated-only, mixed, red check, out-of-glob.
4. **Ledger `--merge`.** `scripts/config_dependency_ledger.py --merge BASE OURS THEIRS`
   (schema 4 only), adapted from `artifacts/bh-pragwl/ledger_merge_driver.py`, with unit tests
   beside `test_dependency_ledger.py`.
5. **Operator config and rollout.** Two `work.conflict.regenerate` entries (operator-owned).
6. **Close-out.** Close `bh-8vmg94` as superseded when the molecule is approved and filed.
7. **Deferred or optional.** Gateway projection; `vendor/wire` mirror; `test_durations.json`;
   `v2.0.0/` freeze; reuse of the tier for leaf-onto-container merges (must apply identically to
   `scratch_merge_no_ff` and the land).
