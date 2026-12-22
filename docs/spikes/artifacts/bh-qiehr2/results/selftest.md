# Spike bh-qiehr2: prototype selftests

Generated 2026-12-22T12:24Z by `make_results.py`. Both use planted data only: synthetic changes and
gates, and two throwaway ed25519 keys generated in a temporary directory (`planted-operator`,
`planted-agent`).

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/attest_proto.py selftest
ok   registry loads with no findings
ok   judgment items are the 11 ADR items and the 3 drafts
ok   machine items are the 14 deterministic rules
ok   a config contracts edit carries CFG-6, CFG-11, TRU-6, INT-4 and INV-6
ok   it does not carry CFG-3 (scope is the floor file)
ok   a move carries INT-6 for its old path
ok   a delete carries INT-6
ok   a new ADR carries REV-draft-1 and REV-draft-2
ok   a decision bead carries REV-draft-1 with no path
ok   a ratchet label carries RAT-draft-1
ok   a plain test edit carries no judgment item
ok   a plain test edit carries INV-1's machine item
ok   the clock detector sees every module-qualified clock read and sleep
ok   it ignores names that only contain a clock word
ok   the digest moves when an answerer kind or the waiver principal changes
ok   rev/adr is not independent of dev/adr
ok   handles are case-normalized
ok   rev/adr-r is independent of dev/adr (a string rule)
ok   a commit author counts as an author
ok   a complete record passes
ok   no record refuses when items apply
ok   another schema refuses
ok   items that are not a mapping refuse
ok   an answer that is not a mapping refuses
ok   an empty rev/ handle refuses
ok   a stale tree refuses
ok   a moved registry refuses
ok   another bead's record refuses
ok   a missing item refuses
ok   an unknown item refuses
ok   met without evidence refuses
ok   a placeholder reason refuses
ok   departing from a MUST refuses
ok   an answer by a developer seat refuses
ok   rev/alpha answering dev/alpha's bead refuses
ok   a machine item answered by a seat refuses
ok   a machine item with another tree's verdict refuses
ok   an unknown verdict refuses
ok   an operator-signed waiver passes
ok   a waiver signed by an agent key refuses
ok   a waiver with an edited reason refuses
ok   a waiver moved to another item refuses
ok   a waiver replayed on another tree refuses
ok   a waiver with no signature refuses
ok   a machine item cannot be waived, even with an operator signature
ok   an operator-signed waiver with an empty reason refuses
ok   a waiver signed in another namespace refuses
47 of 47 cases pass
```

```text
$ uv run python docs/spikes/artifacts/bh-qiehr2/self_review_inventory.py selftest
ok   kickoff gates are skipped
ok   rev/adr approving dev/adr collides today
ok   a relayed bounce names its reviewer
ok   the named reviewer collision is seen
ok   rev/qx and dev/qx1 do not collide
5 of 5 cases pass
```
