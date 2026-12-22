# Spike bh-si8qhh: glob dialects

Raw output, kept verbatim.

```text
# source docs/design/repo-invariants-policies-adr.md sha256:2725ec7b2b84 from <worktrees>/bh-5og32i/docs/design/repo-invariants-policies-adr.md
# source docs/design/config-change-policies-adr.md sha256:67a0b8ef1e5a from <worktrees>/bh-5og32i/docs/design/config-change-policies-adr.md
glob | rules | files (git-glob) | files (fnmatch) | at 37ae810a7
** | INV-7 | 5573 | 5573
docs/CONFIGURATION.md | CFG-7,CFG-8,CFG-9 | 1 | 1
docs/design/*.json | INV-4 | 9 | 9
docs/design/attest-catalog-snapshot-v1.json | INV-3 | 1 | 1
docs/design/config-consumer-migration-ledger.json | INV-3 | 1 | 1
docs/design/config-module-evidence.json | INV-3 | 1 | 1
docs/design/frame-release-upgrade-runbook.md | CFG-7 | 1 | 1
docs/design/module-inventory-v1.json | INV-3 | 1 | 1
docs/design/transport-projection-inventory-v1.json | INV-3 | 1 | 1
docs/runbooks/** | CFG-10,CFG-8,CFG-9 | 14 | 14
scripts/** | INV-8 | 118 | 118
scripts/check_generated_evidence.py | INV-3 | 1 | 1
scripts/generate_*.py | INV-4 | 5 | 5
scripts/generate_config_schema.py | CFG-4 | 1 | 1
scripts/generate_contract_release.py | CFG-4 | 1 | 1
scripts/generate_contract_release_evidence.py | CFG-4 | 1 | 1
scripts/render_*.py | INV-4 | 6 | 6
src/beadhive/**/*.py | INV-6 | 716 | 259  <- differs
src/beadhive/*.py | INV-2 | 457 | 716  <- differs
src/beadhive/config_consumer_ports.py | CFG-6 | 1 | 1
src/beadhive/config_validate.py | CFG-10,CFG-6 | 1 | 1
src/beadhive/config_work_settings.py | CFG-1,CFG-6 | 1 | 1
src/beadhive/fleet_reader_guard.py | CFG-1,CFG-2,CFG-3,CFG-7 | 1 | 1
src/beadhive/modules/config/application/partition.py | CFG-11,CFG-5 | 1 | 1
src/beadhive/modules/config/contracts.py | CFG-1,CFG-11,CFG-2,CFG-4,CFG-5,CFG-6 | 1 | 1
src/beadhive/schemas/contracts/** | CFG-4 | 102 | 102
tests/**/*.py | INV-1,INV-5,INV-8 | 1131 | 195  <- differs
tests/harness/data_read_guard.py | INV-1 | 1 | 1
tests/test_private_path_policy.py | INV-2 | 1 | 1
```
