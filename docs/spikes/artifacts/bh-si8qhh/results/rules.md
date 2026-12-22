# Spike bh-si8qhh: merged rules and loader findings

Raw output, kept verbatim.

```text
# source docs/design/repo-invariants-policies-adr.md sha256:2725ec7b2b84 from <worktrees>/bh-5og32i/docs/design/repo-invariants-policies-adr.md
# source docs/design/config-change-policies-adr.md sha256:67a0b8ef1e5a from <worktrees>/bh-5og32i/docs/design/config-change-policies-adr.md
id | layer | level | enforce | phase | on | tests | evidence
CFG-1 | repo | MUST | repo-policy | check | new-config-key | tests/test_fleet_reader_guard.py | `bh-qxzifj.4`
CFG-3 | repo | MUST | attest | review | new-config-key | - | `bh-qxzifj.4`
CFG-5 | repo | MUST | repo-policy | check | new-config-key | tests/test_config_partition.py | `none`
CFG-7 | org | MUST | attest | review | new-config-key | - | `bh-3n5p1h`
CFG-8 | org | MUST | reminder | claim | new-config-key | - | `none`
INT-draft-1 | org | MUST | attest | review | deleted-or-moved | - | bh-i56225
INT-draft-2 | repo | MUST | precheck | check | deleted-or-moved | - | bh-v8umvw
INT-draft-3 | repo | MUST | repo-policy | check | wire-or-contract | tests/test_plugin_process_host.py::test_the_host_speaks_the_latest_published_wire_release | bh-eetg8k.4
INV-1 | repo | MUST | probe | check | new-test,modified-test | - | `bh-00n4zk.4`
INV-2 | repo | MUST | repo-policy | check | product-source | tests/test_private_path_policy.py | `5ef87c0da`
INV-7 | org | MUST | reminder | claim | any-change | - | `bh-vx6qni.4`
INV-8 | org | MUST | reminder | claim | any-change | - | `none`
REV-draft-1 | org | MUST | attest | review | adr | - | bh-5og32i
TRU-draft-1 | repo | MUST | repo-policy | check | validator-or-trust-file | tests/test_validator_digest.py | bh-envkyx
TRU-draft-2 | repo | MUST | attest | review | validator-or-trust-file | - | none

# loader findings
- INV-3: test 'test_structural_metrics.py' has no directory (free text resolves it)
- INV-3: test 'test_module_evidence.py' has no directory (free text resolves it)
- INV-5: primary check 'scripts/check_test_wall_clock.py' is not a selectable test module
- TRU-draft-1: tests/test_validator_digest.py is not in the repo-policy key's tests (ratchet: add it, or record why not)
- INT-draft-3: tests/test_plugin_process_host.py::test_the_host_speaks_the_latest_published_wire_release is not in the repo-policy key's tests (ratchet: add it, or record why not)
```
