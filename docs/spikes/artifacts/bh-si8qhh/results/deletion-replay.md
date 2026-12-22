# Spike bh-si8qhh: deletion replay and move pairing

Raw output, kept verbatim. `classify a0beed435^ a0beed435` replays a change that deletes 12 files
(two of them exact moves); `selftest` runs the move-pairing cases on synthetic diffs. The
previous revision of `registry_proto.py` reported this change as 2 `R` and 0 `D`.

```text
$ registry_proto.py --adr-root <worktrees>/bh-5og32i classify a0beed435^ a0beed435
# source docs/design/repo-invariants-policies-adr.md sha256:2725ec7b2b84 from <worktrees>/bh-5og32i/docs/design/repo-invariants-policies-adr.md
# source docs/design/config-change-policies-adr.md sha256:67a0b8ef1e5a from <worktrees>/bh-5og32i/docs/design/config-change-policies-adr.md
change a0beed435^..a0beed435
raw --no-renames statuses: A 11, D 12, M 19
after move pairing: A 9, D 10, M 19, R 2
  R crates/bd-api-v0-client/src/generated.rs -> crates/beadhive/src/bd_api_v0/generated.rs
  R crates/bd-api-v0-client/tests/support/mod.rs -> crates/beadhive/tests/bd_api_v0_support/mod.rs
  D crates/bd-api-v0-client/Cargo.toml
  D crates/bd-api-v0-client/src/discovery.rs
  D crates/bd-api-v0-client/src/lib.rs
  D crates/bd-api-v0-client/src/route.rs
  D crates/bd-api-v0-client/src/session.rs
  D crates/bd-api-v0-client/tests/client.rs
  D crates/bd-api-v0-client/tests/defaulted_inputs.rs
  D crates/bd-api-v0-client/tests/discovery.rs
  D crates/bd-api-v0-client/tests/real_service.rs
  D crates/bd-api-v0-client/tests/session.rs
classes hit: any-change (40), deleted-or-moved (12), modified-test (3), product-source (1)
fired attest (review): INT-draft-1
fired precheck (check): INT-draft-2
fired probe (check): INV-1
fired reminder (claim): INV-7, INV-8
fired repo-policy (check): INV-2
repo-policy key selected: True
probe test modules: 3

$ registry_proto.py selftest
ok   one move and one plain delete (the 2 R / 0 D regression): [('R', 'c', 'a'), ('D', 'b', '')]
ok   empty files never pair: [('A', 'b', ''), ('D', 'a', '')]
ok   a blob deleted twice is ambiguous: [('A', 'c', ''), ('D', 'a', ''), ('D', 'b', '')]
ok   a blob added twice is ambiguous: [('A', 'b', ''), ('A', 'c', ''), ('D', 'a', '')]
ok   modify and type change pass through: [('M', 'a', ''), ('T', 'b', '')]
5 of 5 cases pass
```
