# Spike bh-si8qhh: measurements

Raw output, kept verbatim.

```text
# Spike bh-si8qhh measurements, factory host, 2026-12-22 (UTC 10:13-10:33). 32 cores, 47 GB RAM, no swap.
# Tree: main 37ae810a7 (bead worktree). Load average during runs 5-16. Wall = date +%s%N around the command.

## Set A: today's probe policy groups (11 modules), just stateful-probe, 4 workers
run 1: wall ~41 s (10:15:58-10:16:39); ============================= 184 passed in 33.04s =============================
run 2: wall 43.9 s; ============================= 184 passed in 33.91s =============================

## Set B: A + config tests incl. the 3 config evidence tests (16 modules), 4 workers
run 1: wall 64.8 s; ============================= 216 passed in 55.37s =============================
run 2: wall 68.8 s; ============================= 216 passed in 58.74s =============================
long pole: 51.08s setup    tests/unit/modules/config/test_dependency_ledger.py::test_checkout_stays_within_the_checked_config_dependency_ceilings

## Set C (proposed repo-policy key): A + test_config_partition + test_schema_artifacts (13 modules)
4 workers run 1: wall 44.0 s; ============================= 202 passed in 34.15s =============================
4 workers run 2: wall 43.9 s; ============================= 202 passed in 34.47s =============================
2 workers:       wall 60.6 s; ============================= 202 passed in 50.64s =============================
root-composition-validate prerequisite alone: 2.1 s
slowest (4 workers, run 2):
16.33s call     tests/test_process_harness_policy.py::test_tests_select_processes_only_through_the_reviewed_policy
10.50s call     tests/test_py311_dataclass_defaults.py::test_no_mappingproxy_dataclass_field_default
8.01s call     tests/test_bd_invocation_seam.py::test_source_has_no_unjustified_raw_bd_invocations
5.32s call     tests/test_epoch_fence_claim_currentness.py::test_immutable_evidence_is_narrowly_excluded_and_untouched
5.11s call     tests/test_epoch_fence_claim_currentness.py::test_live_epoch_fence_claims_name_the_managed_non_atomic_boundary
4.86s call     tests/test_private_path_policy.py::test_no_undocumented_repo_hidden_roots_outside_bh

## generated-evidence-check (the configured precheck): wall 61.9 s, 13 checks OK

## tests/contracts under BH_DATA_READ_GUARD=enforce, 4 workers (no fence): wall 38.0 s
    tests/contracts/test_sample_plugin_authoring.py: 4 unmarked, 0 out of glob; e.g. tests/harness/sample-plugin-v1.json
    tests/contracts/test_worktree_capability_compatibility.py: 4 unmarked, 0 out of glob; e.g. packages/beadhive-worktrees/src/beadhive_worktrees, packages/beadhive-worktrees/src/beadhive_worktrees/policy, packages/beadhive-worktrees/src/beadhive_worktrees/__pycache__
    tests/contracts/test_agent_launch_compatibility.py: 3 unmarked, 0 out of glob; e.g. src/beadhive/herdr_plugin.py, src/beadhive/integrations/herdr/cli.py, src/beadhive/integrations/herdr/application_contracts.py
    tests/contracts/test_plugin_discovery_contract.py: 2 unmarked, 0 out of glob; e.g. docs/schemas/wire/v1.5.0/conformance.json
    tests/contracts/test_tracker_github_manifest_drift.py: 2 unmarked, 0 out of glob; e.g. packages/beadhive-tracker-github/src/beadhive_tracker_github/plugin.json
    tests/contracts/test_beadlog_xtdb_manifest_drift.py: 1 unmarked, 0 out of glob; e.g. packages/beadhive-beadlog-xtdb/src/beadhive_beadlog_xtdb/plugin.json
    tests/contracts/test_hive_lifecycle_compatibility.py: 1 unmarked, 0 out of glob; e.g. src/beadhive/onboard.py, src/beadhive/retire.py, src/beadhive/plugins.py
117 passed, 17 errors in 31.10s

## root-composition registry (2780 tests) under BH_DATA_READ_GUARD=report, fence, 4 workers: wall 380 s
data-read guard (report): 2780 tests checked
  unmarked checkout readers: 287 tests in 35 modules (by reader: {'product': 28, 'product:git': 51, 'product:python': 31, 'scripts': 7, 'test': 211, 'test:git': 1, 'test:just': 7, 'test:script': 4}; spawn only: 42)
  out-of-glob reads: 2 tests in 1 modules
  import-time checkout reads: 5 test modules (4 undeclared), 0 other modules
  warnings: 438 tests read the host undeclared, 104 marked tests read nothing
    tests/test_backfill_history_cli.py: 36 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml, git:rev-parse
    tests/test_work_reads.py: 31 unmarked, 0 out of glob; e.g. git:rev-parse, git:bh/forward.json, git:worktree
    tests/test_worktree.py: 31 unmarked, 0 out of glob; e.g. **, src/beadhive/templates/config.example.yaml
    tests/test_backfill_continuous.py: 23 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml
    tests/test_plugin_wire_schemas.py: 20 unmarked, 0 out of glob; e.g. docs/schemas/wire/v2.39.0/plugin-manifest-v1.schema.json, src/beadhive/kernel/plugins/manifests, src/beadhive/kernel/plugins/manifests/beadlog-xtdb.json
    tests/test_backfill_decide_cli.py: 15 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml, git:rev-parse
    tests/test_backfill_decide_select_cli.py: 13 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml
    tests/test_plugin_conformance.py: 13 unmarked, 0 out of glob; e.g. docs/schemas/wire/v2.46.0/port-worktree-manager-v1.schema.json, docs/schemas/wire/v2.46.0, docs/schemas/wire/v2.46.0/factory-hive-info-v1.schema.json
    tests/test_backfill_coverage_cli.py: 12 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml
    tests/test_backfill_timeline_cli.py: 12 unmarked, 0 out of glob; e.g. tests/fixture_config.yaml, git:rev-parse
================= 2771 passed, 9 skipped in 372.34s (0:06:12) ==================
rc=0 wall_s=380

## test_plugin_process_host.py under enforce (candidate repo-policy test)
data-read guard: tests/test_plugin_process_host.py read docs/schemas/wire/v2.46.0/plugin-conformance-v1.json (tests/test_plugin_process_host.py:86) at import without a module pytestmark = pytest.mark.reads_repo(paths=[...]); declare the paths or stop reading the checkout
ERROR tests/test_plugin_process_host.py - data-read guard: tests/test_plugin_...
```
