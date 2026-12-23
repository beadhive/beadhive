# Spike bh-si8qhh: incident replay

Raw output, kept verbatim.

```text
# source docs/design/repo-invariants-policies-adr.md sha256:2725ec7b2b84 from <worktrees>/bh-5og32i/docs/design/repo-invariants-policies-adr.md
# source docs/design/config-change-policies-adr.md sha256:67a0b8ef1e5a from <worktrees>/bh-5og32i/docs/design/config-change-policies-adr.md
bead | commits | failing module | today's probe | proposed: key | proposed: probe | rules fired (enforce: ids)
bh-jur4jg.4 | bd1b8be4b,f550b9826 | tests/test_doctor_run_store_index.py | yes | no | yes | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-jur4jg.4 | bd1b8be4b,f550b9826 | tests/unit/modules/work/test_run_store_index.py | yes | no | yes | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-00n4zk.4 | f9d43339a | tests/test_validate_leg_seed.py | yes | no | yes | attest: CFG-3,CFG-7,TRU-draft-2; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,TRU-draft-1
bh-ecvn5w.5 | 6b52049c3 | tests/test_release_lane.py | yes | no | yes | probe: INV-1; reminder: INV-7,INV-8; repo-policy: INV-2
bh-qxzifj.4 | 991d43078 | tests/test_fleet_reader_guard.py | yes | yes | no | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-0c2k1i.5 | 6a5284b8f,4bce2f647 | tests/test_attest_rust_key.py | yes | no | yes | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-0c2k1i.5 | 6a5284b8f,4bce2f647 | tests/test_rust_check_subset.py | yes | no | yes | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-rcpr76.5 | 0b0e2c2fd | tests/test_private_path_policy.py | yes | yes | no | probe: INV-1; reminder: INV-7,INV-8; repo-policy: INV-2
bh-zs258m.3 | 206a89099 | tests/test_private_path_policy.py | yes | yes | no | probe: INV-1; reminder: INV-7,INV-8; repo-policy: INV-2
bh-4xir9s.3 | a5b8c1a95 | tests/test_private_path_policy.py | yes | yes | no | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INV-2
bh-4xir9s.3 | a5b8c1a95 | tests/test_config_partition.py | no | yes | no | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INV-2
bh-4xir9s.3 | a5b8c1a95 | tests/test_fleet_reader_guard.py | yes | yes | no | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INV-2
bh-923n9y.3 | 47fcf95b6 | tests/test_validation_router.py | yes | no | yes | attest: TRU-draft-2; probe: INV-1; reminder: INV-7,INV-8; repo-policy: TRU-draft-1
bh-or9z8t.5 | 443458fe9 | tests/test_channel_toolchain_policy.py | yes | no | yes | attest: TRU-draft-2; probe: INV-1; reminder: INV-7,INV-8; repo-policy: INV-2,TRU-draft-1
bh-3rag90.6 | 04ec66b5b | tests/test_release_smoke_offline.py | yes | no | yes | probe: INV-1; reminder: INV-7,INV-8
bh-7qo3ir.3 | 97d99df5b,978f2efcf | tests/test_validate_legs.py | yes | no | yes | attest: TRU-draft-2; probe: INV-1; reminder: INV-7,INV-8; repo-policy: TRU-draft-1
bh-7qo3ir.3 | 97d99df5b,978f2efcf | tests/test_validate_dispatch_workflow.py | yes | no | yes | attest: TRU-draft-2; probe: INV-1; reminder: INV-7,INV-8; repo-policy: TRU-draft-1
bh-55z75u.3 | d4991f832 | tests/test_validation_uv_reclaim.py | yes | no | yes | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-eetg8k.4 | 6fd4de987 | tests/test_plugin_process_host.py | no | no | no | attest: CFG-3,CFG-7; probe: INV-1; reminder: CFG-8,INV-7,INV-8; repo-policy: CFG-1,CFG-5,INT-draft-3,INV-2
bh-glo8e3.6 | 76ec6cb38 | tests/test_bd_cli_boundary.py | no | no | no | probe: INV-1; reminder: INV-7,INV-8; repo-policy: INV-2

# beads replayed: 15; rows (failing modules): 20
# beads with a failing module selected by today's probe: 13 of 15
# beads with a failing module selected by proposed key: 4 of 15
# beads with a failing module selected by proposed probe: 9 of 15
# beads with a failing module selected by proposed key or probe: 13 of 15
```
