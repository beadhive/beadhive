# Spike bh-qiehr2: the 2026-12-21 cases through the item computation

Generated 2026-12-22T12:24Z by `make_results.py`. Each case is the bead's own `chore(merge): bead
<id>` bubble diffed against its first parent.

## With the registry's detectors (the proposal)

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py cases
# registry sha256:0fa32c3eb7f393e9367860c0af781717deaaa321b66c96bb7ffb2220cdb30f54; 28 items; findings: none
# bh-k4g7z0: config schema delta: new $defs.GateConfig.stateful_probe, new $defs.GateStatefulProbeConfig.enabled, new $defs.GateStatefulProbeConfig.manifest, new $defs.GateStatefulProbeConfig.phases
## missing reader floor: bh-k4g7z0 (merge 261009d46, 19 paths)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json, src/beadhive/schemas/contracts/v2.0.0/inventory.json (+1)
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- TRU-6 [MUST, plan-reviewer]: docs/design/config-module-structural-metrics.json, src/beadhive/modules/config/contracts.py, src/beadhive/modules/work/application/stateful_probe.py (+2)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-5:verdict, TRU-1:verdict

# bh-7yqvzp: config schema delta: new $defs.ReleaseConfig.lane, new $defs.ReleaseConfig.lane_max_hold_seconds
## unmarked repo read: bh-7yqvzp (merge 161b07203, 21 paths)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/application/partition.py, src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json, src/beadhive/schemas/contracts/v2.0.0/inventory.json (+1)
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- TRU-6 [MUST, plan-reviewer]: docs/design/config-module-structural-metrics.json, src/beadhive/modules/config/contracts.py, src/beadhive/modules/work/application/release_lane.py (+3)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-5:verdict, TRU-1:verdict

## validator release ordering: bh-atzrge (merge 58dffe5f7, 12 paths)
- REV-draft-1 [MUST, independent-reviewer]: docs/design/remote-verdict-trust-adr.md
- REV-draft-2 [MUST, reviewer]: docs/design/remote-verdict-trust-adr.md
- TRU-3 [MUST, reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+3)
- TRU-4 [MUST, reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+4)
- TRU-6 [MUST, plan-reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+3)
- machine: INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-5:verdict, TRU-1:verdict, TRU-2:verdict

## validator file, the leg-seed CLI: bh-envkyx (merge d6f6f5f9e, 25 paths)
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- TRU-3 [MUST, reviewer]: .github/workflows/validate-dispatch.yml, scripts/validate_runner.py, src/beadhive/bootstrap/remote_validation.py (+1)
- TRU-4 [MUST, reviewer]: .github/workflows/validate-dispatch.yml, scripts/validate_leg_seed.py, scripts/validate_runner.py (+2)
- TRU-6 [MUST, plan-reviewer]: .github/workflows/validate-dispatch.yml, .github/workflows/validate-seed.yml, docs/design/config-module-structural-metrics.json (+7)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-5:verdict, TRU-1:verdict, TRU-2:verdict

## ADR overstated numbers: bh-vzvy5c (merge 7db45c30a, 1 paths)
- REV-draft-1 [MUST, independent-reviewer]: docs/design/generated-artifacts-commit-policy-adr.md, title:Decision:
- REV-draft-2 [MUST, reviewer]: docs/design/generated-artifacts-commit-policy-adr.md
- TRU-6 [MUST, plan-reviewer]: docs/design/generated-artifacts-commit-policy-adr.md
- machine: INT-2:verdict, INT-3:verdict
```

## ADR scope only (no detectors)

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py cases --scope-only
# registry sha256:0fa32c3eb7f393e9367860c0af781717deaaa321b66c96bb7ffb2220cdb30f54; 28 items; findings: none
## missing reader floor: bh-k4g7z0 (merge 261009d46, 19 paths)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json, src/beadhive/schemas/contracts/v2.0.0/inventory.json (+1)
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- INV-6 [SHOULD, reviewer]: src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py, src/beadhive/modules/work/application/stateful_probe.py (+2)
- TRU-3 [MUST, reviewer]: src/beadhive/modules/work/application/stateful_probe.py
- TRU-6 [MUST, plan-reviewer]: docs/design/config-module-structural-metrics.json, src/beadhive/modules/config/contracts.py, src/beadhive/modules/work/application/stateful_probe.py (+2)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-5:verdict, TRU-1:verdict

## unmarked repo read: bh-7yqvzp (merge 161b07203, 21 paths)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/application/partition.py, src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/artifacts/config-v1.schema.json, src/beadhive/schemas/contracts/v2.0.0/inventory.json (+1)
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- INV-6 [SHOULD, reviewer]: src/beadhive/bootstrap/validation_routing.py, src/beadhive/config_edit.py, src/beadhive/config_release.py (+7)
- TRU-3 [MUST, reviewer]: src/beadhive/modules/work/application/release_lane.py, src/beadhive/modules/work/application/validation_router.py
- TRU-6 [MUST, plan-reviewer]: docs/design/config-module-structural-metrics.json, src/beadhive/modules/config/contracts.py, src/beadhive/modules/work/application/release_lane.py (+3)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-5:verdict, TRU-1:verdict

## validator release ordering: bh-atzrge (merge 58dffe5f7, 12 paths)
- INV-6 [SHOULD, reviewer]: src/beadhive/modules/work/domain/validator_digest.py
- REV-draft-1 [MUST, independent-reviewer]: docs/design/remote-verdict-trust-adr.md
- REV-draft-2 [MUST, reviewer]: docs/design/remote-verdict-trust-adr.md
- TRU-3 [MUST, reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+4)
- TRU-4 [MUST, reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+4)
- TRU-6 [MUST, plan-reviewer]: .github/actions/validate-setup/action.yml, .github/actions/validate-setup/git_prebuilt.py, .github/workflows/validate-dispatch.yml (+3)
- machine: INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-5:verdict, TRU-1:verdict, TRU-2:verdict

## validator file, the leg-seed CLI: bh-envkyx (merge d6f6f5f9e, 25 paths)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: src/beadhive/modules/config/contracts.py
- INV-4 [MUST, reviewer]: docs/design/config-module-structural-metrics.json
- INV-6 [SHOULD, reviewer]: src/beadhive/bootstrap/remote_validation.py, src/beadhive/bootstrap/validation_routing.py, src/beadhive/modules/config/contracts.py (+5)
- TRU-3 [MUST, reviewer]: .github/workflows/validate-dispatch.yml, .github/workflows/validate-seed.yml, scripts/validate_leg_seed.py (+7)
- TRU-4 [MUST, reviewer]: .github/workflows/validate-dispatch.yml, scripts/validate_leg_seed.py, scripts/validate_runner.py (+2)
- TRU-6 [MUST, plan-reviewer]: .github/workflows/validate-dispatch.yml, .github/workflows/validate-seed.yml, docs/design/config-module-structural-metrics.json (+7)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-5:verdict, TRU-1:verdict, TRU-2:verdict

## ADR overstated numbers: bh-vzvy5c (merge 7db45c30a, 1 paths)
- REV-draft-1 [MUST, independent-reviewer]: docs/design/generated-artifacts-commit-policy-adr.md, title:Decision:
- REV-draft-2 [MUST, reviewer]: docs/design/generated-artifacts-commit-policy-adr.md
- TRU-6 [MUST, plan-reviewer]: docs/design/generated-artifacts-commit-policy-adr.md
- machine: INT-2:verdict, INT-3:verdict
```

## The ADR's plan, by the paths it names

Every tracked path named in backticks in the ADR at the reviewed commit, taken as a modify, through
the ADR scope only (the content detectors are off: a plan has no diff to run them on); the second
run declares the three files the ADR stops committing as deletions.

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py plan-paths 7db45c30a docs/design/generated-artifacts-commit-policy-adr.md
# registry sha256:0fa32c3eb7f393e9367860c0af781717deaaa321b66c96bb7ffb2220cdb30f54; 28 items; findings: none
# docs/design/generated-artifacts-commit-policy-adr.md@7db45c30a: 32 tracked paths named in backticks; 0 declared deleted, the rest taken as M; ADR scope only (no detectors)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/config_consumer_ports.py, src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: docs/design/config-consumer-migration-ledger.json, src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/inventory.json
- INV-4 [MUST, reviewer]: docs/design/attest-catalog-snapshot-v1.json, docs/design/config-consumer-migration-ledger.json, docs/design/config-module-evidence.json (+3)
- INV-6 [SHOULD, reviewer]: src/beadhive/config_consumer_ports.py, src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py (+2)
- TRU-6 [MUST, plan-reviewer]: docs/design/attest-catalog-snapshot-v1.json, docs/design/config-consumer-migration-ledger.json, docs/design/config-module-evidence.json (+7)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-3:verdict, INV-5:verdict
```

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py plan-paths 7db45c30a docs/design/generated-artifacts-commit-policy-adr.md --delete <each retired file>
# registry sha256:0fa32c3eb7f393e9367860c0af781717deaaa321b66c96bb7ffb2220cdb30f54; 28 items; findings: none
# docs/design/generated-artifacts-commit-policy-adr.md@7db45c30a: 32 tracked paths named in backticks; 3 declared deleted, the rest taken as M; ADR scope only (no detectors)
- CFG-11 [MUST, reviewer]: src/beadhive/modules/config/contracts.py
- CFG-6 [MUST, reviewer]: src/beadhive/config_consumer_ports.py, src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py
- CFG-7 [MUST, reviewer]: docs/CONFIGURATION.md
- INT-4 [SHOULD, plan-reviewer]: docs/design/config-consumer-migration-ledger.json, src/beadhive/modules/config/contracts.py, src/beadhive/schemas/contracts/v2.0.0/inventory.json
- INT-6 [MUST, reviewer]: docs/design/config-module-structural-metrics.json, docs/design/module-inventory-v1.json, docs/design/transport-projection-inventory-v1.json
- INV-4 [MUST, reviewer]: docs/design/attest-catalog-snapshot-v1.json, docs/design/config-consumer-migration-ledger.json, docs/design/config-module-evidence.json
- INV-6 [SHOULD, reviewer]: src/beadhive/config_consumer_ports.py, src/beadhive/config_work_settings.py, src/beadhive/modules/config/contracts.py (+2)
- TRU-6 [MUST, plan-reviewer]: docs/design/attest-catalog-snapshot-v1.json, docs/design/config-consumer-migration-ledger.json, docs/design/config-module-evidence.json (+7)
- machine: CFG-1:verdict, CFG-2:verdict, CFG-4:verdict, CFG-5:verdict, INT-2:verdict, INT-3:verdict, INT-7:verdict, INV-1:verdict, INV-2:verdict, INV-3:verdict, INV-5:verdict
```
