# Spike `bh-y6kiac` — who reads each generated artifact, and does it need to be committed?

**Bead:** `bh-y6kiac` · **Seat:** dev/inv · **Type:** research-only (no product code)
**Feeds decision on:** `bh-vzvy5c` (which artifacts go, which become build-time, how the rest merge); epic `bh-vlifoe`. Companion: `bh-pragwl` (conflict-free refresh for whatever stays committed).

> Operator decision (bead comment, 2026-12-22), applied as the starting rule and not re-opened:
> an artifact with no runtime or release reader that needs a pinned, reviewed copy stops being
> committed and becomes a gitignored local output. `config-module-structural-metrics.json` is
> the first such file. Only artifacts a reader needs pinned (for example the published contract
> `inventory.json` and its schema hashes) stay committed.

## Question

For each artifact `scripts/check_generated_evidence.py` guards (13 checks), plus
`src/beadhive/schemas/contracts/v2.0.0/inventory.json` and
`docs/design/config-module-structural-metrics.json` where they are not in that list: who reads
it (runtime code, a test, a release step, docs, or nobody), and why must it be in the tree?
Not asked: how to merge what stays.

## Method

- Listed the 13 `CHECKS` in `scripts/check_generated_evidence.py` (lines 205-290) and resolved
  each to its artifact path and generator.
- Readers: `git grep` of each path/name across `src/ crates/ scripts/ tests/ .github/ justfile docs/`,
  then read the hit to classify it as runtime, test, build/release step, or prose. Generator and
  input claims come from reading the generator.
- Counts: `git log main --since=2026-12-01 -- <path>` for commits; reconcile commits are those
  whose subject matches `absorb main|reconcile|regenerate` (case-insensitive, `--grep -E`) among
  them. The epic text says 78 such subjects repo-wide; this pattern finds 114 of 1592 commits
  repo-wide (it also counts `regenerate` subjects), 88 of them on guarded artifacts.
- Churn source: read the file's content and the commit subjects to see what edits move it.
- No test suite or generator was run. Only read-only git and grep.

## Evidence

1. The 13 checks guard 10 artifact files or families (the contract `inventory.json` is outside the list). Two checks are not artifacts:
   `config evidence assertions` runs three pytest files, and `root composition registry`
   validates the hand-written `PACKAGE_TESTS` table in `src/beadhive/adapters/impact_paths.py`.
   `native impact map` has no artifact of its own: it reads the attest catalog snapshot.
   (`check_generated_evidence.py:204-290`.)
2. Since 2026-12-01, 201 of 1592 main commits touch a guarded artifact and 88 of those are
   reconcile-type. The cost is concentrated: ledger (83), contract `inventory.json` (46),
   structural metrics (42). Together they account for most reconcile commits.
3. `config-module-structural-metrics.json` (1 KB) is `build_metrics()` output: line, function and
   cyclomatic counts over `src/beadhive/modules/config/**` now, against a constant
   `BASE_REVISION` (`scripts/config_module_metrics.py:15,17`). Any edit to config code moves the
   `after` and `delta` blocks, so every config change rewrites the same lines of it.
   Readers: `test_structural_metrics.py` (compares the file to a fresh build, asserts the
   revision and definition), `test_module_evidence.py:20-36` (checks `before.revision` equals the
   evidence baseline, `after.cyclomatic_max <= before`, and `mean = sum/functions`),
   `check_generated_evidence.py` (`module_evidence_errors`, the `--check` entry),
   `test_cycle_cut_merge.py:176` (writes a stub into a fixture repo),
   `config-module-evidence.json:7` (a path pointer, prose reasons quote its numbers). No runtime
   or release step reads it. Every invariant the tests assert holds for any fresh
   `build_metrics()` and does not depend on a committed copy.
4. `config-consumer-migration-ledger.json` (19 KB) holds a one-time baseline plus five sorted
   `ceilings` lists (94 production importers, 91 patch points, 207 test importers, ...). The
   generator tightens the ceilings and never raises them; a new importer is a reviewed
   `--admit`. Readers: `test_dependency_ledger.py`, `check_generated_evidence.py`,
   `hq-config-deprecation-readiness.md` (reports a readiness verdict), parity scripts. The
   committed list is the reviewed ratchet: the live count is compared with it. Any change that
   removes an importer rewrites the same lines (83 commits, 43 reconcile).
5. `config-module-evidence.json` (15 KB) is hand-edited prose and pinned constants (baseline
   revision, `full_gate.passed == 7344`, reasons). The "regenerate" subjects are about the
   ledger and metrics beside it. It no longer commits live counts (bh-q1xyzo). Readers:
   `test_module_evidence.py`, `check_generated_evidence.py`, `scripts/capability_closeout.py:96`.
   6 commits, 2 reconcile. Not a generated artifact in the churning sense; prior spike
   `bh-ahxer` already voted KEEP.
6. `attest-catalog-snapshot-v1.json` (7 KB) freezes the live host `work.attest` catalog because
   `check_native_impact_map.py` and `--check` must read only tracked files on a CI runner that
   has no bh config (`generate_attest_catalog_snapshot.py:3-14`). The generator is the only code
   that reads live config. Readers: `check_native_impact_map.py`, `check_attest_catalog`,
   `tests/test_native_impact_map.py`. 2 commits, 1 reconcile. The copy exists to be tracked.
7. `operation-catalog-v1.json` lives in immutable wire releases `docs/schemas/wire/v<N>/` (latest
   `v2.46.0`, 650 KB) chosen by `docs/schemas/wire/index.json`. Readers: `crates/beadhive/build.rs:
   160-190` (validates and compiles the latest catalog at build time), `check_wire_schema_compat.py`,
   `publish_wire_release.py`, `contract_release.py`. The check only asserts the latest release
   carries the live catalog. Releases are published history, not rewritten
   (`render_operation_catalog.py:1-6`). 16 commits on `docs/schemas/wire` (mostly new release
   dirs), 3 reconcile. A mirror under `crates/beadhive/vendor/wire` (20 commits, 6 reconcile
   with the wire dirs) is kept equal by `sync-crate-vendor.py --check`, outside this list.
8. `transport-projection-inventory-v1.json` (317 KB) is rendered from code
   (`render_transport_inventory.py`, target at line 13). The only reader is
   `tests/test_transport_inventory.py` and the schema file beside it; `contract_release.py`
   renders the inventory in memory and never reads the file. 7 commits, 4 reconcile.
9. `module-inventory-v1.json` (41 KB) is `build_inventory(root, git ls-files)`
   (`render_module_inventory.py:11-28`), so it is derived entirely from tracked files. Readers:
   `src/beadhive/open_overlap.py:50,115` at runtime (claim-time overlap warning; it degrades to
   "overlap check skipped" when the file is missing, line 139), `test_module_inventory.py`,
   `just` recipe line 382, `docs/HQ.md`. Any file add or move can change ownership, so it moves
   with unrelated changes. 10 commits, 4 reconcile.
10. `beadhive-host-openapi-v1.json` (150 KB): `daemon_openapi.generate_openapi_document()`.
    Runtime reader: `operator_api.py:81` serves the packaged copy at `/openapi.json`. Also tests.
    1 commit, 0 reconcile since 12-01.
11. `beadhive-gateway-projection-v1.json` + `.schema.json` (173 KB): `gateway_contract`. The only
    readers found are `tests/test_gateway_contract.py` and the `--check` in `justfile`
    (84, 93, 410); no runtime reader and no in-repo consumer. 0 commits since 12-01.
    An external Gateway consumer is not visible from this repo.
12. `typer-tree.json` (171 KB): rendered from the Typer CLI by `render_typer_tree.py`.
    Readers: Rust `overlay_drift.rs` and `tree_diff.rs` (cargo tests cannot import Typer, so they
    read the fixture), and `tests/test_cli_help_content.py`. 3 commits, 2 reconcile.
13. `src/beadhive/schemas/contracts/v2.0.0/inventory.json` (13 KB, 46 commits, 29 reconcile)
    lists every artifact in the v2.0.0 contract bundle with a sha256 and is the entry point of
    the packaged official contract (`docs/CONTRACT-SCHEMA-RELEASE.md`; `contract_release.
    load_artifact` verifies digests against it, `RELEASE_VERSION == "2.0.0"`). Generator:
    `just` recipe line 432 (`generate_contract_release.py --write`). It churns because the
    config schema artifact is hashed in it: 18 of the 46 commits are config-key regenerations.
    The frozen compatibility baseline `contracts/baselines/v2.0.0/` is the immutable pinned
    copy; it has had 0 commits since 12-01, which confirms `v2.0.0/` is the moving working
    release.
14. `root composition registry` guards `PACKAGE_TESTS` (22 commits since 12-01, 1 reconcile). It
    is hand-written source consumed by a selection engine, not generated output.

## Verdict — **GO**

The operator rule resolves cleanly. Classifying with the "no pinned reader means local output"
bias: 3 artifacts stop being committed now (structural metrics; transport inventory;
module inventory), 1 more is a likely follow-on (gateway projection), 7 stay committed because
a named reader needs a pinned copy, and 2 rows are not generated artifacts. The 3 to drop
carry 59 of the 201 guarded-artifact commits, and `structural metrics` alone is 28 reconcile
commits. The committed set that remains is dominated by two churners (ledger, contract
`inventory.json`) that need the mechanism spike, not deletion.

### Outcome table

Commits and reconcile counts are since 2026-12-01 on `main`. `-` means not applicable.

| # | Path | Generator | Readers | Commits | Reconcile | Churn source | Classification | Reason |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `docs/design/config-consumer-migration-ledger.json` | `scripts/config_dependency_ledger.py` | `test_dependency_ledger.py`; `check_generated_evidence.py`; readiness doc; parity scripts | 83 | 43 | ceiling lists change whenever a change adds or removes a config importer or patch point | keep committed | The test compares live counts with the committed, reviewed ceiling (ratchet that only tightens). A local copy would not pin anything. Needs the conflict-free refresh (`bh-pragwl`), for example one ceiling entry per line or a merge driver. |
| 2 | `docs/design/config-module-structural-metrics.json` | `scripts/config_module_metrics.py` | `test_structural_metrics.py`; `test_module_evidence.py`; `check_generated_evidence.py`; `test_cycle_cut_merge.py` fixture | 42 | 28 | line and function counts of `src/beadhive/modules/config/**`; any edit there rewrites it | gitignored local output (operator decision) | Nothing needs a reviewed copy: every test invariant holds for a fresh `build_metrics()`. See the path proposal below. |
| 3 | `docs/design/config-module-evidence.json` | hand-edited (prose + pinned constants) | `test_module_evidence.py`; `check_generated_evidence.py`; `capability_closeout.py:96` | 6 | 2 | edited by hand when a config change records evidence; no live counts since bh-q1xyzo | keep committed (not generated) | Records a reviewed claim (full gate `7344`, baseline revision, honesty flags) that tests pin. Low churn. |
| 4 | tests: `test_dependency_ledger.py`, `test_structural_metrics.py`, `test_module_evidence.py` (check `config evidence assertions`) | - | the check runs them | - | - | no artifact | not an artifact | Reads artifacts 1-3; shrinks when #2 is removed (see tests list). |
| 5 | `docs/design/attest-catalog-snapshot-v1.json` | `scripts/generate_attest_catalog_snapshot.py --write` (the only reader of live bh config) | `check_native_impact_map.py`; `check_attest_catalog`; `test_native_impact_map.py` (CI, no bh config) | 2 | 1 | only when the host `work.attest` catalog changes | keep committed | The CI runner has no host config; the checker is defined to read only tracked files (`generate_attest_catalog_snapshot.py:3-14`). The committed copy is the only way those checks see the catalog. |
| 6 | (check `native impact map`) reads #5 | `scripts/check_native_impact_map.py` is a checker | reads #5 plus hive config selectors | - | - | no artifact | not an artifact | Covered by #5. |
| 7 | `docs/schemas/wire/v2.46.0/operation-catalog-v1.json` (latest per `index.json`) plus `.schema.json` | `just wire-publish` (`publish_wire_release.py`) | `crates/beadhive/build.rs:160-190` (build time); `check_wire_schema_compat.py`; `contract_release.py` | 16 (all wire dirs) | 3 | a new immutable release dir per catalog change; `index.json` latest pointer | keep committed | A published release is pinned history and the Rust build compiles the latest in. Immutable dirs do not conflict textually; only `index.json` (7 commits, 3 reconcile) is a shared line. The `vendor/wire` mirror (20 commits) is a generated copy for `cargo package` and can move to package time. |
| 8 | `docs/design/transport-projection-inventory-v1.json` | `scripts/render_transport_inventory.py` | `tests/test_transport_inventory.py` only (schema file beside it) | 7 | 4 | any change to a CLI, MCP, or HTTP projection | gitignored local output (generate in test tmp or `/.bh/generated`) | No runtime or release step reads the file; `contract_release.py` renders it in memory. Largest low-value churn: 317 KB. |
| 9 | `docs/design/module-inventory-v1.json` | `scripts/render_module_inventory.py` (`git ls-files`) | `src/beadhive/open_overlap.py:115` (runtime); `test_module_inventory.py`; `docs/HQ.md`; `justfile:382` | 10 | 4 | any file added, moved, or removed under `src/ packages/ crates/` | generate on demand | Fully derived from tracked files. The runtime reader falls back to "overlap check skipped" (`open_overlap.py:139`); build it in memory or to `/.bh/generated` instead. |
| 10 | `src/beadhive/schemas/beadhive-host-openapi-v1.json` | `python -m beadhive.daemon_openapi --write` | `operator_api.py:81` serves it at `/openapi.json`; `test_daemon_openapi.py`, `test_operator_api.py` | 1 | 0 | changes to daemon routes | keep committed | The wheel ships the file and the daemon serves it. Churn is negligible; no action. |
| 11 | `src/beadhive/schemas/beadhive-gateway-projection-v1.json` and `.schema.json` | `python -m beadhive.gateway_contract --write` | `tests/test_gateway_contract.py`; `justfile` `--check` | 0 | 0 | none since 12-01 | generate on demand (low priority) | No in-repo runtime reader. Zero churn, so removing it saves nothing now; ask the Gateway owner whether an external consumer reads the packaged copy before changing. |
| 12 | `crates/beadhive/tests/fixtures/typer-tree.json` | `scripts/render_typer_tree.py` | Rust `overlay_drift.rs`, `tree_diff.rs`; `tests/test_cli_help_content.py` | 3 | 2 | CLI command or help-text changes | keep committed | Cargo tests cannot import Typer, so the Rust side needs a pinned copy. Candidate for the mechanism spike (3 commits only). |
| 13 | `src/beadhive/schemas/contracts/v2.0.0/inventory.json` | `scripts/generate_contract_release.py --write` (`just` line 432) | packaged contract consumers via `contract_release.load_artifact`; `contract_release.py` verification; `test_contract_release.py`; fleet and remote-validation tests | 46 (59 for the whole `v2.0.0/` dir) | 29 | sha256 of the config schema artifact (18 of 46 commits are config-key regenerations) and other hashed artifacts | keep committed | The published contract bundle must carry its inventory and digests; consumers copy the directory as a release unit. Needs conflict-free refresh (`bh-pragwl`) because its hashes move with every config key. |
| 14 | `src/beadhive/adapters/impact_paths.py` `PACKAGE_TESTS` (check `root composition registry`) | none (hand-written) | `scripts/root_composition_tests.py` | 22 | 1 | hand edits when a root test imports a workspace package | not generated | A consistency check on source, not generated output. |

Totals: 3 stop being committed and 1 more is optional (rows 2, 8, 9; row 11 optional); 7 stay
(rows 1, 3, 5, 7, 10, 12, 13); rows 4, 6, 14 are not generated artifacts.

### Keep-committed rows: the named reader

- Row 1 ledger: `tests/unit/modules/config/test_dependency_ledger.py` and the generator's
  `--check` read the committed ceiling as the reviewed baseline.
- Row 3 evidence: `tests/unit/modules/config/test_module_evidence.py` pins the claims.
- Row 5 snapshot: `scripts/check_native_impact_map.py` and `check_attest_catalog` on CI.
- Row 7 operation catalog: `crates/beadhive/build.rs` (build time) and `check_wire_schema_compat.py`.
- Row 10 host OpenAPI: `src/beadhive/operator_api.py:81` serves the packaged file.
- Row 12 Typer tree: Rust `crates/beadhive/tests/overlay_drift.rs` and `tree_diff.rs`.
- Row 13 contract `inventory.json`: `contract_release.load_artifact` consumers of the packaged
  v2.0.0 bundle, plus `tests/test_contract_release.py`.

### Metrics file: gitignored path and what must change

**Proposed path:** `.bh/generated/config-module-structural-metrics.json`, with a new
`/.bh/generated/` line in `.gitignore` itself (today `.bh/` is ignored only through
`.git/info/exclude`, so a fresh clone or GHA checkout would not ignore it). Reasons: `.bh/` is
already the local-run-record home the operator named as precedent, it needs no new top-level
directory, and rows 8 and 9 can write to the same directory. The alternative is a new
top-level `/.generated/` (like `/.bench/`) if `.bh/` is better kept for run records only.

Tests and guards to change when the file stops being committed:

| File | Change |
| --- | --- |
| `.gitignore` | add `/.bh/generated/` with a comment naming the metrics generator |
| `scripts/config_module_metrics.py:17` | `DEFAULT_OUTPUT` -> the ignored path; create the parent directory on write; keep `--output` |
| `scripts/check_generated_evidence.py` | delete the `METRICS` constant, the `config structural metrics` check, and `METRICS` from `_module_evidence`; change `module_evidence_errors(evidence, ledger, metrics)` to drop the `before.revision` check (or build metrics in process); update the module docstring |
| `tests/unit/modules/config/test_structural_metrics.py` | drop `test_checked_structural_metrics_are_current` and the `reads_repo` entry for the JSON; keep the second test (it already calls `build_metrics()`) |
| `tests/unit/modules/config/test_module_evidence.py` | read metrics through `build_metrics()` in memory instead of the file; the three invariants still hold for fresh output |
| `tests/test_check_generated_evidence.py` | remove the `before.revision must equal` expectation (line 51) and the metrics half of `_documents`, `test_structural_metrics.py` in the fan-out assertion (line 140) |
| `tests/test_cycle_cut_merge.py:176` | stop writing the stub metrics file into the fixture repo |
| `docs/design/config-module-evidence.json:7` | drop the `structural_metrics` path pointer; reasons text that quotes metrics stays as history |
| `docs/ATTEST-KEYS.md:555` | remove "structural metrics" from the guarded list |
| `tests/harness/collection_index.json`, `test_durations.json` | regenerate for the changed tests |

The file `docs/design/config-module-structural-metrics.json` is deleted in the same change.

## Recommendation

Proceed with GO: the decision bead `bh-vzvy5c` should plan an implementation molecule with
these parts, ordered by value per conflict removed.

1. **Drop the metrics file** as above (28 reconcile commits removed; the biggest single win).
   One leaf, mechanical.
2. **Drop the transport inventory and module inventory** as committed files (8 reconcile commits
   between them). Transport inventory is test-only: build it in the test. For the module
   inventory, change `open_overlap.py` to build it in process with `build_inventory`, or read
   the ignored output, and keep `test_module_inventory.py` on a freshly built document.
   `docs/design/module-inventory-v1.schema.json` and the transport schema stay committed.
3. **Hand the two big keepers to `bh-pragwl`:** the ledger (ceiling lists) and contract
   `inventory.json` (config schema hashes); between them they are 72 reconcile commits. They
   cannot be deleted: one is a reviewed ratchet, the other a published contract. The question
   there is a merge driver or a regeneration step, not removal. A related option to test:
   whether the `v2.0.0` working directory should freeze at release time and regenerate only
   when cutting a release, since `baselines/v2.0.0/` already carries the pinned copy and has
   not changed since 12-01.
4. **Leave alone** attest snapshot, evidence document, host OpenAPI, operation catalog releases
   and the Typer tree: low churn, each has a named pinned-copy reader.
5. **Optional:** gateway projection (0 commits) once the Gateway owner confirms no consumer
   reads the packaged file; and the `crates/beadhive/vendor/wire` mirror at `cargo package`
   time (crates.io publish is deferred, so no urgency).
6. Reviewers should note the re-check list: `scripts/check_generated_evidence.py` ships with a
   shorter `CHECKS` after parts 1-2, and its docstring and `docs/ATTEST-KEYS.md` describe the
   old list.
