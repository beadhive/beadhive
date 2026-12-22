# ADR: Generated artifacts: commit policy and conflict-free refresh

**Status:** accepted (operator direction 2026-12-22, recorded on epic `bh-vlifoe`; decision
bead `bh-vzvy5c`).
**Evidence:**
[`bh-y6kiac` inventory spike](../spikes/bh-y6kiac-generated-artifact-inventory.md) and
[`bh-pragwl` mechanism spike](../spikes/bh-pragwl-conflict-free-generated-refresh.md).
**Supersedes:** `bh-8vmg94` (the seed refactor request; superseded by the implementation
molecule once the operator approves its plan).
**Amendment 1:** proposed 2026-12-22 (`bh-i56225`, epic `bh-vlre2x`), answering the independent
review recorded on `bh-vzvy5c`. See [section 8](#8-amendment-1-independent-review-accepted).
Once accepted, section 8 wins wherever it differs from sections 1 to 7.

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
`bh-jur4jg.3` and `bh-rcpr76`. (Amendment 1, A1.1, corrects these counts and leads with
the conflict corpus instead: 12 generated-only conflicts of 30 conflicting merges.)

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
(Amendment 1, A1.2, scopes "10 of 10" to the generated-only replays and states what was not
cleared; A1.3 to A1.6 replace the entry shape and the behaviour list below.)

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
does not touch `merge_command`, so finish-exact (trust ADR S1B/S5) holds. (Amendment 1, A1.11,
adds a trailer and a tree audit to refresh bubbles; A1.6 states the fence.) Regenerated bytes are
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
| Regeneration raises a ratchet silently | Ledger resolver deferred (A1.10). When it ships: its maxima can exceed either side (`ours + theirs - base`), so its entry runs the default tightening pass after `--merge` and checks with `--check` |
| A stale clean-merged derived file | Check every configured entry, not only conflicted paths |
| Generator runs untrusted branch code | Same trust as validation only under the same fence and environment: per-hive operator commands, `uv run --frozen`, the tree's own imports, the gate fence (A1.6) |
| `.bh/generated/` missing on a fresh clone | Generators create the directory; `.gitignore` carries the entry |
| Unknown external consumer of a dropped file | Rows 8 and 9 have only in-repo readers; gateway projection deferred pending owner answer |

## 6. Rollout order

Superseded by Amendment 1, A1.14 (the deletion splits into two steps, A1.8).

1. Drop the metrics file (largest win, mechanical, independent).
2. Drop the transport and module inventories (independent of 1; shares `.gitignore` and the
   directory, so land after or with it).
3. Regenerate tier with the ledger `--merge` resolver, default off.
4. Operator enables the two config entries after the tier lands and is installed.
5. Follow-ups: gateway projection (after owner answer), `tests/harness/test_durations.json` as a
   union or regenerate candidate, `v2.0.0/` freeze (only if still needed).

## 7. Proposed follow-on work (outline only, not filed)

The molecule is now filed as epic `bh-vlre2x`. Amendment 1, A1.14, maps the work onto its beads
and completes the file lists.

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

## 8. Amendment 1: independent review (Accepted)

**Status:** Proposed for operator acceptance (bead `bh-i56225`, epic `bh-vlre2x`). It answers
the independent review of 2026-12-21 (verdict ACCEPT WITH CHANGES, recorded on `bh-vzvy5c`).
The operator decisions and the per-artifact classification (section 2) are unchanged. Every
open item is decided here, except the ledger `--merge` resolver, which is deferred with its
evidence bar (A1.10). Each claim below was checked against the code and the history at `main`
`7f0058cc2`, not taken from the review; where the check differs from the review, it says so.

Accepted: 2026-12-22 (operator).

### A1.0 Findings and where each is addressed

| # | Finding (review severity) | Checked against the code | Addressed in |
|---|---|---|---|
| 1 | Entry underspecified: resolver vs generator, stale clean-merged file, clean-merge and fast-forward semantics (must-fix) | Confirmed. `refresh_container` runs plain `git merge` (`worktree.py:1408-1421`); a fast-forward ignores `--no-commit`; "NEVER blocks dispatch" is the docstring contract (`worktree.py:1319-1328`) | A1.3, A1.4 |
| 2 | Fail closed not specified: unrewritten paths, untracked output after abort, timeouts, exits, environment (must-fix) | Confirmed. `is_clean` is `git status --porcelain` (`worktree_git.py:330-333`), so untracked output fails it; `merge --abort` keeps unstaged edits to paths the merge did not touch | A1.5, A1.6 |
| 3 | Config-key rollout (must-fix) | Confirmed (`contracts.py:115-118`, `401-407`; `fleet_reader_guard.py:49`; `config_work_settings.py:527-539`). Added: a list of mappings is floored as `regenerate[]`, so two floor entries are needed | A1.7 |
| 4 | Deleting the three files causes modify/delete conflicts in flight (must-fix) | Confirmed, and wider: three containers and three open leaves (scan in A1.8) | A1.8 |
| 5 | Numbers overstated (should-fix) | Reproduced: 184 commits touch a guarded artifact (review 183, which counts only `inventory.json` of the contract directory; A1.1), 65 / 47 / 44 exactly | A1.1 |
| 6 | "10 of 10" misleading (should-fix) | Confirmed. One count differs: the inventory row is 8 of the 12 corpus conflicts (9 with the R1 replay, which is not in the corpus) | A1.2, A1.10 |
| 7 | Ledger-rule wording false (should-fix) | Confirmed (`ledger_merge_driver.py:52-62`: `ov + tv - bv` is a value neither side wrote) | A1.10, section 5 row |
| 8 | Build the module inventory in process; non-beadhive hives (should-fix) | Confirmed (`work_lifecycle.py:390-396` passes the main clone; `open_overlap.py:115-141`) | A1.9 |
| 9 | Section 7 file lists incomplete (should-fix) | Confirmed, and more were missing: `scripts/validate_final_refactor_parity.py:171`, `docs/HQ.md:1155`, `docs/ATTEST-KEYS.md:207-213`, `tests/test_validate_seed.py:543` | A1.14, A1.15 |
| 10 | Audit trailer and finish trade-offs (should-fix) | Confirmed (`work_logic.py:492-535` checks subject and parents only) | A1.11, A1.12 |
| 11 | `build.rs` reads `vendor/` first; `vendor/wire` conflicted; 12 commits, not 20 (nit) | Confirmed (`build.rs:31-34`, `77-84`; `ff3788f1f`; 12 commits since 2026-12-01) | A1.13 |

No finding is rejected.

### A1.1 Corrected numbers

The cost case leads with the conflict corpus, which is what a reconcile leaf actually costs:

- **12 generated-only conflicts of 30 conflicting merges.** Re-running every merge since
  2026-12-01 (671 at `75f1c5f10^1`) with `git merge-tree`: 30 conflict; 12 conflict only on
  generated files, 6 on generated and hand-written files, 12 on hand-written files only.
- The 12 generated-only: 8 on the contract `inventory.json` (7 of them with the metrics file
  too), 3 on the ledger alone, 1 on `tests/harness/test_durations.json` alone. No conflict is on
  the metrics file alone, so dropping it clears none of the 12 by itself; it shrinks 7 of them to
  the inventory row.
- Every `inventory.json` conflict in the corpus (11, generated-only and mixed) is one hunk: the
  `sha256` row of `artifacts/config-v1.schema.json` (re-checked here for all 11).
- Commit counts since 2026-12-01: 184 of about 1580 commits reachable from `75f1c5f10^1` touch a
  guarded artifact itself. The cutoff is author date on or after 2026-12-01 Pacific (1581
  commits); the total moves by up to a few dozen with the date field and time zone chosen. The
  path set is the artifacts of the `bh-y6kiac` outcome table (rows 1-3, 5 and 7-13), with the
  whole `src/beadhive/schemas/contracts/v2.0.0/` directory (the inventory and the config schema
  artifact it hashes) and the whole `docs/schemas/wire/` tree.
  Counting only `inventory.json` from the contract directory gives the review's 183. The 201 in
  section 1 also counted guarded inputs (the three config evidence tests and `impact_paths.py`).
  The "88 reconcile-type" figure comes from a subject regex that also matches routine
  regenerations and feature commits; it is an upper bound and is not used further.
- Per file, full history, merges excluded: ledger 65, contract `inventory.json` 47, metrics 44
  (section 1's 83 / 46 / 42 counted merge commits). The section 2.1 table counts include merges
  the same way.

### A1.2 What the replays show

Scoped honestly, the "10 of 10" in section 3.1 is 10 of the 10 generated-only conflicts that were
replayed:

- **Cleared by the regenerate run, contract `--check` current:** R1 (the `bh-00n4zk.5` fix leaf,
  not in the corpus) and the 8 corpus inventory/metrics merges.
- **Full `check_generated_evidence.py` green:** 4 of those 8. Three more fail only the
  host-catalog checks (`attest catalog snapshot`, `native impact map`), which the recorded human
  trees fail the same way. `477a1bf93` also needed the ledger generator: a schema-3 ledger left
  stale by a clean textual merge.
- **R2 (ledger, schema 3 against 4):** cleared by "take upstream, then tighten", not by
  `--merge`, which bails on any schema other than 4.
- **Not cleared:** R3 and R4 (mixed, by design). Not replayed: the two older ledger-only
  conflicts (`21ac0d97a` schema 3, `affb64b8a` schema 2) and the `test_durations.json` one
  (`7657f1d9c`).

The realistic target is therefore the inventory hash row: 8 of the 12 corpus conflicts. The
ledger has only synthetic schema-4 evidence (A1.10), and `test_durations.json` stays a section 6
follow-up.

### A1.3 The regenerate entry

The key holds a list of entries. Each entry is one of two kinds:

- **`generator`** rewrites whole files from the merged tree (the contract release). It runs with
  no arguments from the tier, so it can also regenerate a file that merged cleanly but is stale.
- **`resolver`** merges one file from its three versions (the ledger rule). It runs once per
  conflicted path that its globs match. It reads index stages `:1:` / `:2:` / `:3:`, so it
  never runs on a clean merge and cannot regenerate a stale file.

```yaml
hives:
  beadhive:                     # per-hive only (A1.7)
    work:
      conflict:
        regenerate:
          - name: contract-release          # unique, [a-z0-9-]+; named in warnings and trailers
            kind: generator                 # generator | resolver
            paths: ["src/beadhive/schemas/contracts/v2.0.0/**"]   # fnmatch, repo-relative
            run: ["./scripts/isolate", "--profile", "gate", "--", "uv", "run", "--frozen",
                  "python", "scripts/generate_contract_release.py", "--write"]
            check: ["./scripts/isolate", "--profile", "gate", "--", "uv", "run", "--frozen",
                    "python", "scripts/generate_contract_release.py", "--check"]
            timeout: 300                    # seconds per command, 1-1800, default 300
            pythonpath: ["src"]             # tree-relative, prepended to PYTHONPATH (A1.6)
```

Field rules (a pydantic `RegenerateEntry` section, `extra="forbid"` like every other section):

- `run` and `check` are argv lists, never shell strings. Both are required: an entry with no
  check cannot fail closed.
- A `resolver`'s `run` may use the placeholders `{base}`, `{ours}`, `{theirs}` and `{path}`. The
  tier writes the three stages to temporary files and substitutes them. The resolver writes its
  result to `{ours}` (the git merge-driver convention) and exits 0. A path with a missing stage
  (add/add, modify/delete) is not resolver-eligible.
- `paths` must be non-empty. A glob that is `*` or `**`, absolute, or contains `..` is refused
  when the config is loaded.
- A conflicted path that matches more than one entry is not eligible, so the merge aborts as
  today. Overlapping globs are allowed in config; only a path that actually conflicts in two
  entries is refused.

Only the `contract-release` entry is configured at rollout. The ledger gets no entry while its
resolver is deferred (A1.10).

### A1.4 Refresh semantics

With no entries configured (the default `[]`), a fast-forward and a clean merge are byte-for-byte
today's: plain `git merge`, no `--no-commit`, no checks. **The one exception is the retired-path
rule (A1.8).** It has no config key, so it runs even with an empty entry list. That is what lets
step B (A1.14 item 6) land before the operator sets any entry (item 7). With no entries, a
conflicting refresh whose every unmerged path is a retired path in the modify/delete shape
(upstream deleting) is resolved by deleting those paths. No command runs. The A1.5 rules are
checked, then the rule 3 staging step removes each path with `git rm -- <path>`, and the bubble
is committed with `Bh-Retired` trailers. A failed rule takes the A1.5 cleanup. A conflict with
any other unmerged path aborts exactly as today. With entries configured, retired paths and
entry-eligible paths combine in one bubble:

| Situation | Today | With the tier | `ContainerRefresh` status | Dispatch |
|---|---|---|---|---|
| Container already contains upstream | nothing | nothing | `up-to-date` | proceeds |
| Container strictly behind (fast-forward) | fast-forward | fast-forward; the tier does not run (the result is upstream's own green tree) | `refreshed` | proceeds, fresh |
| Clean merge, every entry's check green | merge commit | `git merge --no-ff --no-commit`, checks, commit; same tree, no trailer | `refreshed` | proceeds, fresh |
| Clean merge, a generator's check red, its run makes it green | merge commit with a stale file; a later gate goes red | regenerated paths are staged into the bubble, with trailers (A1.11) | `refreshed`, `regenerated` set | proceeds, fresh |
| Clean merge, still red after the run, or a run fails, times out, or writes outside its globs; or a resolver's check is red | merge commit | the tier is abandoned (A1.5 cleanup), then today's plain `git merge` runs and commits; loud warning naming the stale entry | `refreshed`, `stale` set | proceeds, fresh base with the stale file, as today |
| Conflict, every unmerged path eligible, all rewritten, all checks green | abort, warn | bubble with resolved and regenerated paths, with trailers | `refreshed`, `regenerated` set | proceeds, fresh |
| Conflict on any ineligible path (hand-written, rename, modify/delete outside A1.8, multi-entry, missing stage) | abort, warn | abort, warn; the tier never starts | `conflict` | proceeds from the stale base, as today |
| Conflict eligible, but any A1.5 rule fails | abort, warn | abort plus cleanup; the warning names the entry and the rule | `conflict` | proceeds from the stale base, as today |
| Cleanup could not restore a clean seat | not reachable | `conflict`, detail lists the dirty paths, loud | `conflict` | proceeds from the stale base; the next refresh reports `dirty` |

The "refresh never blocks dispatch" contract (`worktree.py:1319-1328`) holds in every row: each
outcome maps to an existing status, an exception inside the tier is caught and becomes the
abort-and-cleanup row, and `ensure_container` proceeds in all of them. The clean-but-stale row
never turns today's successful refresh into a stale base: the worst case is today's merge
commit. The explicit `bh work refresh` verb follows the same rows. It still refuses on
`conflict`, now printing the tier's reason. On `stale` it exits 0 and prints the warning.

Order inside one refresh: classify every unmerged path as retired, entry-eligible or ineligible
(one ineligible path aborts here, before any command runs) → resolvers (once per conflicted
path) → generators in configured order (each one with a conflicted path in its globs, or whose
check is red) → every entry's check → A1.5 rules 1, 2 and 4 → the rule 3 staging step (`git rm`
of each retired path, `git add` of the rest) → commit. Retired paths are chosen at the first
step but nothing touches them until staging. Each generator runs at most once per refresh;
nothing is retried.

`record_absorbed_refresh` (the no-content bubble for a container that already holds upstream) is
unchanged.

### A1.5 Fail-closed rules

Rules 1, 2 and 4 must hold before anything is staged; rule 3 is the staging step itself, and
its post-check must hold before the commit. Any failure aborts the conflict case and abandons
the tier in the clean case.

1. **Every conflicted path is rewritten and marker-free.** Its working-tree bytes differ from the
   conflicted bytes git wrote, and no line is one of git's markers: seven `<` or seven `>`
   followed by a space, or a lone `=======` inside a marked block. This is what catches a glob
   that covers a hand-written file: the generator leaves it untouched, so the markers stay.
   A retired path (A1.8) is not checked here: git leaves the container's modified copy in place
   with no markers, and its resolution is removal. Rule 1 is met for it by the `git rm` in rule
   3, which the rule 3 post-check verifies.
2. **Nothing outside the globs changed.** The changed set is the union of `git diff
   --name-only` (working tree against the merge's own index, so paths the merge staged do not
   appear) and `git ls-files --others --exclude-standard` (untracked, not ignored). It may hold
   only conflicted paths and paths inside the globs of the entries that ran. `git status
   --porcelain` is not used: it compares against `HEAD` and so lists every path the merge
   staged. Ignored files (`.bh/generated/`, `__pycache__/`) are not listed and do not count.
3. **Stage explicit paths only.** `git rm -- <path>` for each retired path, then `git add --
   <path>...` with the rest of the exact list from rule 2; never a glob, `-A` or `.`. Afterwards
   `git diff --name-only --diff-filter=U` must be empty, and no retired path may remain in the
   index or the working tree.
4. **Every command succeeded.** Every `run` exits 0 within its `timeout`, and every `check`
   exits 0 within its own. A missing executable counts as a non-zero exit. On timeout the tier
   kills the command's process group (it starts each command in a new session): SIGTERM, then
   SIGKILL after 10 s.

**Abort and cleanup.** The tier records the seat's `HEAD` before merging (the seat was proven
clean by `is_clean`, as today). It then runs `git merge --abort`, `git reset --hard <recorded
HEAD>` and `git clean -fd` (no `-x`, so ignored files stay). The reset is needed because `merge
--abort` keeps unstaged edits to paths the merge itself did not touch. The `git clean` is safe
because the seat had no untracked, non-ignored files before the merge. Finally `is_clean` is
asserted. If it fails, the outcome is the last row of the A1.4 table, never a silent pass.

### A1.6 Execution environment

- **Working directory:** the seat worktree, which holds the merged tree.
- **Environment:** bh's own environment, minus `PYTHONPATH`, `PYTHONHOME`, `VIRTUAL_ENV`,
  `UV_PROJECT_ENVIRONMENT`, `GIT_DIR`, `GIT_WORK_TREE` and `GIT_INDEX_FILE`. The tier then sets
  `NO_COLOR=1` and `OTEL_SDK_DISABLED=true`, the two names every validation child gets
  (`validation_key_runner.py:195-206`). It also sets `UV_FROZEN=1`, which is new: no validation
  child sets it today. Last, it sets `PYTHONPATH` to the entry's `pythonpath` entries resolved
  under the seat. A command therefore cannot relock `uv.lock` (`--frozen` in the argv as well as
  `UV_FROZEN`; a `uv.lock` write would also break rule 2). It imports the tree's own
  `beadhive`: the seat's `.venv` holds editable installs of the seat's own `src/` trees, and
  `pythonpath: ["src"]` puts the tree first even when that `.venv` is stale.
- **Fence:** the beadhive entries wrap their commands in `./scripts/isolate --profile gate --`.
  That is the fence of the test lanes (`scripts/isolation-profiles.toml` `[profiles.gate]`:
  environment allow-list, which passes `PYTHONPATH` and `UV_*`; loopback-only network;
  read-only `.git` and `.beads`). The same `--check` commands run unfenced today inside
  `architecture-structural-check` (`justfile:395-418`), so the tier is at least as strict as the
  gate path that already runs them. The tier does not add a fence itself, because a hive without
  a fence script has none to add. The per-hive operator config chooses it, as `validate_cmd`
  does.
- **Trust:** the commands come from per-hive operator config, never from the tree. They run the
  merged tree's scripts, which are reviewed container content plus landed upstream: the same code
  the next gate on that container runs.
- **No validation slot, no verdict:** a check here records nothing in the validation ledger. The
  refreshed container is validated by its next gate like any other refresh.

### A1.7 Config key and rollout

- **Model.** `RegenerateEntry(_Section)` and `ConflictConfig.regenerate: list[RegenerateEntry]`,
  default `[]`, in `modules/config/contracts.py`. `ConflictConfig` forbids unknown keys
  (`contracts.py:115-118`, `401-407`), so a reader without the field rejects the whole document.
- **Per hive only.** The resolver `config.regenerate_entries(cfg, entry)` reads only
  `entry["work"]["conflict"]["regenerate"]`. A global `work.conflict.regenerate` is ignored, and
  `bh config validate` warns that it is per-hive only. The precedent is `work.validation_bypass`,
  which never inherits from the global section (`config_work_settings.py:117-126`). This differs
  from `union_globs`, where per-hive wins over global (`config_work_settings.py:527-539`).
  Generator commands are specific to one tree, so a global entry would run beadhive's scripts in
  every hive.
- **Reader floor.** Add two `KEY_MIN_READER` entries, `"work.conflict.regenerate"` and
  `"work.conflict.regenerate[]"`, both at the first release that ships `bh-fyfgpg`. Two are
  needed because `_leaves` walks a list of mappings as `regenerate[]`, and `minimum_for` matches
  dotted prefixes (`fleet_reader_guard.py:162-169`, `343-356`). A leaf such as
  `work.conflict.regenerate[].run` never matches the bare key, and an empty list is checked as
  the bare key. `_schema_key` strips `hives.<id>.`, so the per-hive write is guarded too.
  `test_every_widened_value_and_new_key_has_a_floor` fails until the floor is recorded.
- **When to set it.** The operator sets `hives.beadhive.work.conflict.regenerate` only after
  that release is installed and running on every reader: each host that dispatches or refreshes
  for the hive, and every fleet frame whose attested release the guard reads. The `bh config
  set` preflight refuses below the floor. Never publish this key with
  `BH_FLEET_READER_GUARD=warn` or `off`.

### A1.8 Deletion transition for in-flight branches

Scan used (any unlanded `wt/` branch whose diff from its merge base with `main` touches the three
files), cross-checked against bead status on 2026-12-22. Branches of closed beads are left out
because they will not land:

| Branch | Bead status | Touches |
|---|---|---|
| `wt/bead/epic/bh-7oo93` | in progress | module inventory |
| `wt/bead/epic/bh-cgfj0` | in progress | module inventory |
| `wt/bead/epic/bh-ym56t` | in progress | module inventory |
| `wt/bead/issue/bh-xx29pj` | in progress | metrics |
| `wt/bead/issue/bh-eq116` | open | metrics |
| `wt/bead/issue/bh-xkg4u.4` | open | metrics, transport inventory |

Neither tier can resolve a delete, and a `git rm` on main would conflict with every row above.
Decision: **two steps, and a narrow retired-path rule.**

- **Step A (`bh-cdppxv`).** Stop writing, reading and guarding the three committed files:
  generators default to `.bh/generated/`, guards and tests move to fresh builds, and the module
  inventory is built in process (A1.9). The files stay in the tree, unchanged and unread. Nothing
  regenerates the committed copies any more, so no new branch modifies them. Modifications
  already in flight merge cleanly, because main no longer touches the files.
- **Retired-path rule (`bh-eceyr0`, with the tier).** `RETIRED_GENERATED_PATHS` is a code
  constant holding exactly the three paths. In a refresh, an unmerged path in that set whose
  shape is modify/delete with upstream deleting (stages `:1:` and `:2:` present, `:3:` absent) is
  resolved by deleting it. Every other unmerged path must still be tier-eligible. The rule needs
  no config key (so it has no reader floor), runs even when the entry list is empty (A1.4), and
  records a `Bh-Retired` trailer (A1.11). Any other shape on these paths aborts as today.
- **Step B (a new chore under `bh-vlre2x`).** `git rm` the three files. It lands only after the
  release carrying step A and the retired-path rule is installed on every host that dispatches
  for this hive. The scan above must be re-run first. From then on, a container refresh deletes
  the files with no human.
- **Leaves.** Leaf merges (`bh work merge`) do not get the rule, so `merge_command` and
  finish-exact stay untouched. A leaf that still carries a modification conflicts at merge and is
  bounced. Its developer drops the path with `git rm` on resume: no reconcile leaf and no plan
  repair. Today that is the three leaves above, plus any pre-step-A child of the three containers.
- **Sunset.** A follow-up chore removes the rule once the scan finds no unlanded branch that
  touches the paths.

### A1.9 Module inventory in process, and other hives

- `open_overlap` builds the inventory in process: `module_inventory.build_inventory(main, git
  ls-files)` over the hive's main clone (`work_lifecycle.py:390-396` passes that clone). Reading
  `.bh/generated/` there would always miss, because nothing generates into the main clone.
- The build took 2.5 s on this tree (5,568 tracked files), so the result is cached at
  `<main>/.bh/generated/module-inventory-v1.json` together with the main clone's `HEAD^{tree}`. A
  missing, unreadable or mismatched cache is rebuilt, and a failed cache write is ignored. Any
  error gives today's "overlap check skipped" line. It never fails a claim, and it only runs
  under an `open` write policy (`open_overlap.py:216-221`).
- **Non-beadhive hives.** `build_inventory` models the beadhive layout (`src/beadhive/` layers,
  `packages/*`, `crates/*`). A tree that tracks nothing under `src/beadhive/` gets no build and
  prints `overlap check skipped: no module inventory for this hive (no src/beadhive layout); the
  claim proceeds`. Today such a hive also skips, because the file is absent, so only the message
  changes. No other hive clone on this host tracks `docs/design/module-inventory-v1.json`.
- `render_module_inventory.py --check` keeps the invariant that matters, with no byte comparison:
  the build succeeds (every tracked `.py` / `.rs` under `src/`, `packages/` and `crates/` maps to
  exactly one module) and validates against the committed schema. Its `justfile` callers (204,
  223, 247, 408) keep calling it.

### A1.10 Ledger `--merge` resolver: deferred

Evidence searched:

- All 7 ledger conflicts in the 30-merge corpus have schema 2 or 3 on at least one side:
  `cef218cdf` and `fb221b19b` (base 3, ours 3, theirs 4), `71907e8ce` and `21ac0d97a`
  (schema 3), and `affb64b8a`, `ff3788f1f` and `a9b9d52cf` (schema 2).
- Schema 4 reached `main` at `793282552` (2026-12-21 06:50 UTC). All 55 merge commits reachable
  from any ref since then were re-merged: 8 conflict, 2 of them on the ledger (`cef218cdf` and
  `fb221b19b`), both schema 3 against 4.
- **No real schema-4 against schema-4 ledger conflict exists.** The only evidence is the
  synthetic S1.

**Bar to ship.** A real merge whose `git merge-tree` re-run conflicts on the ledger with
`schema_version` 4 at base, ours and theirs. Replaying `config_dependency_ledger.py --merge` and
then the default tightening run must reproduce the reviewed resolution byte for byte, or give a
strictly tighter ledger. `--check` and `test_dependency_ledger.py` must pass. Until then the hive
config has no ledger entry, and ledger conflicts stay human, as today.

**Wording fix, for when it ships.** The rule does not "take values only from reviewed sides".
Importer lists are the union of both sides. Patch-point maxima are `max(ours, theirs, ours +
theirs - base)`, which can be a value neither side wrote: the sum of two reviewed raises. So the
entry is `kind: resolver`, its `run` is `--merge {base} {ours} {theirs}` followed by the default
tightening pass, and its `check` is `--check`.

### A1.11 Refresh-bubble trailer and tree audit

A refresh bubble that carries content gets a git trailer block. The subject is unchanged, so
`_REFRESH_BUBBLE` (`work_logic.py:50`) still matches:

```text
chore(merge): refresh wt/bead/epic/<epic> from main

Bh-Regenerated: contract-release src/beadhive/schemas/contracts/v2.0.0/inventory.json
Bh-Retired: docs/design/module-inventory-v1.json
```

There is one `Bh-Regenerated: <entry> <path>` line per path the tier wrote and one `Bh-Retired:
<path>` line per retired deletion, sorted. A bubble the tier did not change carries no trailer.

`_refresh_identity_errors` (run by `guard_container_refresh` at assign, claim, refresh and
finish) gains two checks, and both refuse:

1. **Trailers.** Each `Bh-Regenerated` path matches the named entry's globs in the hive's current
   config. Each `Bh-Retired` path is in `RETIRED_GENERATED_PATHS` and is absent from the bubble's
   tree.
2. **Tree.** `git merge-tree --write-tree <parent1> <parent2>` is computed. For every path no
   trailer names, the bubble's tree matches that result (blob and mode). Every path the re-merge
   reports as conflicted must be named. A bubble with no trailer must equal the re-merge
   exactly.

Evidence that check 2 can refuse without breaking in-flight work: 186 `chore(merge): refresh
wt/bead/epic/…` bubbles are reachable from any ref.

- 166 equal the clean re-merge.
- 19 are conflicts resolved by hand on the container spine: 16 by dispatcher seats, for example
  `3ca49c8f3` (2026-11-25), `2bca5de7d` (2026-12-01) and `23cccdad3` (2026-12-20), and 3 by
  developer seats: `0994749ab` (`dev/rz379`, 2026-10-16), `02487807e` (`dev/dev1`, 2026-12-16)
  and `d84f40896` (`dev/or9z8t4`, 2026-12-18). All 19 are on containers that have landed, so no
  guard sees them.
- One, `9928c8050` (2026-09-25), merges cleanly but also edits `justfile`,
  `tests/test_workspace_native_gate.py` and `docs/design/bead-backend-abstraction.md` (three
  files differ from the re-merge). That is the hand-edited bubble this audit exists to catch.
- Every refresh bubble on the 8 unlanded containers that carry one passes.

The hand-resolved bubbles are not only history: three of the 19 are from the last week. Today's
guard checks only the subject and the parents, so a hand resolution committed with the canonical
subject passes, even though `docs/WORK.md` already says to resolve in a reviewed child. Once
`bh-eceyr0` lands, check 2 refuses every such bubble: a conflicted path must be named by a
trailer, and a trailer can name only a path inside an entry's globs or a retired path. **A
reviewed reconcile child is then the only way to resolve a hand-written conflict.** From that
release on, no seat resolves a refresh conflict by hand: the audit refuses the bubble whichever
seat wrote it, dispatcher or developer. Before the release
is installed, `bh-eceyr0` re-runs this scan over unlanded containers; a container that holds a
hand-resolved bubble by then is finished before the install, or its guard refuses it.

The audit therefore refuses rather than warns. Removing or renaming an entry while an unlanded
container holds a bubble that names it makes that container's guard refuse, naming the bubble.
So the operator removes entries only when no container needs them. Cost is one `merge-tree` per
refresh bubble on the spine. `bh-eceyr0` measures it and caches the verdict per bubble sha under
`.bh/` if a guard spends more than 1 s on it.

### A1.12 Finish when main moves

Finish never runs the tier and never writes content. The land (`merge_no_ff`, or the tree
finish-exact builds through `merge_command`) is unchanged, so trust ADR S1B/S5 holds.

| After the container's last refresh, main moved and… | Finish does | Next step |
|---|---|---|
| the land merges clean and its gate is green | lands | none |
| the land conflicts (generated, retired or hand-written) | `bounce_conflict`, nothing landed (`work_merge.py:752-765`) | `bh work refresh <epic>`: the tier and the retired-path rule clear generated-only conflicts, then re-run finish; a hand-written conflict needs a reviewed reconcile child, as today |
| the land is clean but a derived file is stale, so the gate on the merge result is red | nothing landed | `bh work refresh <epic>` (the clean-but-stale row regenerates), then re-run finish |

Practice: the dispatcher runs `bh work refresh <epic>` right before `bh work finish` (a no-op
when it is up to date). Rejected: refreshing inside finish. That would add unreviewed content to
the container inside the merge slot and change the tree finish-exact validates.

### A1.13 Section 2.2 correction: the `vendor/wire` mirror

`crates/beadhive/build.rs` reads `vendor/<rel>` first and falls back to the repo copy
(`build.rs:31-34`, `77-84`). Dropping the mirror from the tree therefore needs no build change,
but `cargo package` must then generate it. The mirror had 12 commits since 2026-12-01, not 20,
and it did conflict once, inside the mixed `ff3788f1f`. It stays deferred with crates.io
publication.

### A1.14 Revised rollout and file lists

Order:

1. This amendment is accepted (`bh-i56225`).
2. **`bh-cdppxv`, step A.** The three files leave every reader and guard, and generators write
   `.bh/generated/`. The files stay in the tree (A1.8).
3. **`bh-fyfgpg`.** The key, its floor and the regenerated config schema and `inventory.json`.
4. **`bh-eceyr0`.** The tier, the retired-path rule, the trailer and the tree audit. It depends
   on 3.
5. A release carrying 2 to 4, installed on every reader.
6. **Step B chore.** `git rm` of the three files (A1.8).
7. The operator sets the `contract-release` entry (A1.7).
8. Deferred: the ledger resolver (A1.10), the retired-rule sunset, and the section 6 item 5
   follow-ups.

Files for **`bh-cdppxv`** (step A; nothing is deleted):

- Shared: add `/.bh/generated/` to `.gitignore`. Regenerate `tests/harness/collection_index.json`
  and `tests/harness/test_durations.json`.
- Metrics:
  - `scripts/config_module_metrics.py`: `DEFAULT_OUTPUT` moves to `.bh/generated/`, the parent
    directory is created, and `--check` is dropped.
  - `scripts/check_generated_evidence.py`: `METRICS` (31), the before-revision check (155), the
    `config structural metrics` check (205-210).
  - `scripts/validate_final_refactor_parity.py:169-172` (`architectureConfigMetrics`), and
    `tests/test_modularization_closeout.py` if it pins that row.
  - `tests/unit/modules/config/test_structural_metrics.py`: drop
    `test_checked_structural_metrics_are_current` and the JSON path in its `reads_repo` marker.
  - `tests/unit/modules/config/test_module_evidence.py`: use `build_metrics()`; its `reads_repo`
    marker adds `git:*`, `src/beadhive/modules/config/**` and `scripts/config_module_metrics.py`
    (`build_metrics` runs `git ls-tree` / `git show`).
  - `tests/test_check_generated_evidence.py:51,140`, `tests/test_cycle_cut_merge.py:176`.
  - `docs/design/config-module-evidence.json:7`; `docs/ATTEST-KEYS.md:555-556`.
- Transport inventory:
  - `scripts/render_transport_inventory.py`: `TARGET` moves to `.bh/generated/` and `--check` is
    dropped.
  - `justfile:82` (`transport-artifact-check`), `justfile:407` (the structural pool) and
    `justfile:431` (`wire-publish`), together with `tests/test_native_validation_graph.py`, which
    keeps the pool lists in lockstep.
  - `scripts/check_generated_evidence.py:247-252`.
  - `tests/test_transport_inventory.py:27,47`: a fresh render, validated against the committed
    schema.
  - `docs/schemas/wire/README.md:41`.
- Module inventory:
  - `scripts/render_module_inventory.py`: `TARGET` moves to `.bh/generated/`, and `--check`
    becomes the totality-and-schema check.
  - `justfile:382-384` (recipe comment and body); `justfile:204,223,247,408` keep `--check`.
  - `scripts/check_generated_evidence.py:253-258`, renamed to a totality check.
  - `src/beadhive/open_overlap.py:6,50,115-141` (in-process build and cache).
  - `tests/test_module_inventory.py:27,45,59,70,79,92,345,370,379`; `tests/test_open_overlap.py`.
  - `tests/test_cycle_cut_merge.py:41,144,195,208-211` (drop the file from the expected changed
    set; rename the check in `wanted`).
  - `tests/test_validate_seed.py:543-544` changes only if the recipe line changes.
  - Docs: `docs/CONFIGURATION.md:2097`, `docs/HQ.md:1155`, `docs/MULTI-WRITER.md:79` and
    `docs/ATTEST-KEYS.md:207,210,213`.

Files for **`bh-fyfgpg`**:

- `src/beadhive/modules/config/contracts.py` (`RegenerateEntry`, `ConflictConfig.regenerate`).
- `src/beadhive/config_work_settings.py` (`regenerate_entries`, per-hive only; `__all__` near
  799) and `src/beadhive/config_consumer_ports.py:105`.
- The global-value warning in `bh config validate`.
- `src/beadhive/fleet_reader_guard.py` (two `KEY_MIN_READER` entries).
- Regenerate `src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json` and
  `inventory.json`.
- `docs/CONFIGURATION.md` and `src/beadhive/templates/config.example.yaml`.
- Tests: config model and resolver (global ignored, per-hive read, glob refusals);
  `tests/test_fleet_reader_guard.py` (both floor spellings).

Files for **`bh-eceyr0`**:

- `src/beadhive/worktree.py`: `refresh_container`; `ContainerRefresh` gains `regenerated`,
  `stale` and `retired`; `RETIRED_GENERATED_PATHS`.
- `packages/beadhive-worktrees/src/beadhive_worktrees/application/merge_tiers.py`: eligibility,
  the runner, the environment and the A1.5 rules.
- `src/beadhive/work_logic.py`: `_refresh_identity_errors`, trailer and tree audit.
- `src/beadhive/work.py`: messages from the `refresh` verb.
- `docs/WORK.md`: "Regenerate tier" beside "Union tier" (1461), and the refresh-conflict
  paragraph (1240-1250): a hand-resolved refresh bubble is now refused by the audit (A1.11).
- Tests in `tests/test_work_container_refresh_int.py` and the audit tests (A1.15).

### A1.15 Tests the tier must have

Each row is one test in `bh-eceyr0`, on a tiny repo with a fake generator, a fake resolver and a
fake check:

| Case | Expected |
|---|---|
| No entries configured | fast-forward, clean merge commit and a non-retired conflict abort identical to today |
| No entries configured, retired path in modify/delete with upstream deleting | deleted; bubble with `Bh-Retired` trailer; no command runs; seat clean. With another unmerged path as well: abort as today |
| Fast-forward | fast-forwarded; no command runs |
| Clean merge, checks green | merge commit, no trailer, tree equals `merge-tree` |
| Clean merge, stale generated file | regenerated in the bubble; trailer names it |
| Clean merge, generator still red or times out | today's plain merge commit; `stale` names the entry; warning |
| Generated-only conflict | resolved bubble with trailer; seat clean |
| Mixed conflict | abort; no command runs; seat clean |
| Glob covers a hand-written file that conflicts | abort (markers remain, rule 1); seat clean |
| Generator writes outside its globs (tracked or untracked) | abort (rule 2); seat clean, untracked output removed |
| `run` exits non-zero; `check` exits non-zero; timeout kills the process group | abort; seat clean |
| Resolver entry on a conflict with no base stage | not eligible; abort |
| Path matching two entries | not eligible; abort |
| Entries configured, retired path in modify/delete with upstream deleting | deleted at the staging step in the same bubble as any regenerated paths; `Bh-Retired` trailer; any other shape aborts |
| Audit: bubble edits a path no trailer names | guard refuses, naming the bubble |
| Audit: trailer path outside the entry's globs, or entry removed | guard refuses |
| Global `work.conflict.regenerate` set | ignored; validate warns |
| `bh work refresh` on each status | refuses on `conflict`; exits 0 with a warning on `stale` |
