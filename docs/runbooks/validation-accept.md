# Moving a key to `accept`

`accept` lets a verified remote attestation satisfy a gate for a listed key at a listed column,
so the key does not run locally there. It is opt-in per key and per column. Overview and
definitions: [VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md).

**Not covered.** Accepting an attestation at a `finish` onto `main` (stage 1b) is an
**Accepted** (2026-12-14) amendment to the trust ADR, not a column this runbook covers:
[Amendment S1B](../design/remote-verdict-trust-adr.md#amendment-s1b-accepted-2026-12-14--stage-1b-an-exact-tree-finish-onto-main).
`finish-exact` is the only main-bound column `accept_at` may list, and only with `submit`; its
shadow, bar and rollback are in [finish-exact](finish-exact.md). Every other column runs locally.

## Preconditions

Check each; do not proceed on a guess.

1. GH1 is recorded, and `shadow` has run on the hive for this key
   ([validation-shadow](validation-shadow.md)).
2. **The fence limit.** The `fence` check passes only when every shard of the key carries a
   fenced proof (overview, limit 7), or the key is `not-applicable` and listed in
   `fence_exempt_keys`, and the proof's mechanism is in `fence_mechanisms`. The proof comes from
   the candidate tree's isolation port, so it is relayed and forgeable (a residual, not a
   guarantee). A key moves to `accept` only once a pair for it is not `unverified` at
   `fence`. If the report still shows `unverified (first failed check: fence N)` for the key,
   stop here.
3. The report for the key shows `contradicted_green 0` and no unexplained `disagree` or
   `unverified`. How many `agree` pairs is enough is your call: the code states counts, not a
   bar. State your number before you look (for example 20 for a cheap key, more for one that
   stands behind other keys) and write it on the bead.
4. The admission identity-lock follow-up (routing ADR item 8, "identity lock without a host
   slot for remote gate placements") has landed. The trust ADR names it as required before any
   `accept`; it is outside the molecule that shipped this report, so confirm its state with the
   operator rather than assuming it.
5. `validator_digests` is not empty (an empty list refuses `accept` mode) and holds the digest of
   the workflow now on `main`.
6. The hive lands locally and is not `loose`: `work.landing` is not `pr` and `work.validation`
   is not `loose`. In such a hive the entry is inert; `bh doctor` says so in `notes`.

## Steps

1. One key, one column, smallest first. In `accept`, `accept_at` and `accept_keys` are what
   counts: an empty list counts nothing.

   ```sh
   bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '["docs"]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_at '["submit"]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.mode accept
   ```

2. Check the config:

   ```sh
   bh config validate
   bh doctor --json | jq '.validation_routing | {problems, notes}'
   ```

   `problems` must be empty. A note that says the entry is inert in a hive means it will not
   count there.

3. Submit a bead whose gate runs `docs`. The routed gate sends `docs` to `gh-actions` as a gate
   request and waits for it. If the run is signed, every check holds and the digest is
   allow-listed, the key is accepted and runs **no local `docs`**; its record is under
   `<git-private>/validation/attested/`. Any other outcome (red, unknown, unsigned, a failed
   check) means `docs` runs locally on a `local` entry: a remote result never blocks a gate.

4. Watch the first several submits. The report's `contradicted_green` and `unverified` counts
   keep growing for any pair a shadow still sends (an `accept` report that is not accepted is
   recorded like a shadow). Any contradicted green is a reason to go back:
   [validation-rollback](validation-rollback.md).

5. Add keys and `merge` one at a time, by restating the whole lists:

   ```sh
   bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '["docs","unit"]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_at '["submit","merge"]' --json
   ```

An accepted record is re-verified at every use against the pins, trusted root and allow-lists
configured **now**. Removing a pin or a digest later stops it counting at its next use.
