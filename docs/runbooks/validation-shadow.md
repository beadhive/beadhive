# Enabling `shadow`

`shadow` verifies every remote run against all the trust checks and records the result. It never
counts: the local run still happens at every boundary, so a shadow cannot change what a gate
decides. It is where stage 1 starts, and the report it feeds is how you decide on
[`accept`](validation-accept.md). Overview, definitions and limits:
[VALIDATION-ROUTING.md](../VALIDATION-ROUTING.md).

**Entry criterion.** Do not set `shadow` before GH1 is recorded on bh-6l46wa
([gh1-validate-dispatch](gh1-validate-dispatch.md)). The schema cannot check this; you do.

**Read the limits first.** Two of them decide what you will see: only an entry named `gh-actions`
passes the identity check (limit 1), and a shadow pair stays `unverified` at the `fence` check
unless every shard of the key carries a fenced proof, or the key is `not-applicable` and listed in
`fence_exempt_keys` (limit 7). Shadow still proves the signature,
pins, validator digest and binding.

## Steps

1. Readers on 0.49.0 or newer (`bh config set --scope fleet` refuses otherwise):

   ```sh
   bh --version
   ```

2. Trusted root installed, and the pins set, exactly as GH1 step 5 (`PIN`, `RID`, `ID` as there):

   ```sh
   test -f "${BH_HOME:-$HOME/.beadhive}/validation/trusted-roots/$PIN.jsonl" && echo installed
   ```

3. The validator digest allow-listed ([runbook](validator-digest-allow-list.md)).

4. The routing table. The entry **must be named `gh-actions`** and `main-with-input`, because
   only that shape can ever count and only that shape signs. Per hive first (`bh` is its prefix),
   with the old lane off (see the [migration](validation-routing-migration.md); both enabled is
   refused):

   ```sh
   bh config set hives.bh.work.validation_remote.enabled false
   bh config set hives.bh.work.validation_routing.backends '[
     {"name":"gh-actions","type":"gh-actions","repository":"beadhive/beadhive",
      "dispatch":"main-with-input","accepts":{"keys":["docs"]}},
     {"name":"factory-local","type":"local"}]' --json
   bh config set hives.bh.work.validation_routing.enabled true
   ```

   Start with one cheap key (`docs`). `accepts.keys` names must exist in the hive's attest
   catalog, and `bh config validate` says if one does not.

5. The trust entry, in the **global** (fleet) layer only. The client asks the workflow to sign
   only when this entry's mode is `shadow` or `accept`:

   ```sh
   bh config set --scope fleet work.validation_trust.gh-actions.mode shadow
   bh config set --scope fleet work.validation_trust.gh-actions.accept_keys '["docs"]' --json
   bh config set --scope fleet work.validation_trust.gh-actions.accept_at '["submit"]' --json
   ```

   `accept_at` and `accept_keys` do nothing in `shadow` (nothing counts), and the agreement report
   ignores the three policy checks they feed. Leave both empty if you prefer; the report is the
   same.

6. Check what the router and the seam will see:

   ```sh
   bh config validate
   bh doctor --json | jq '.validation_routing | {problems, notes, scopes}'
   ```

   `problems` must be empty. Read every `notes` line: an inert note means a trust entry that is
   never consulted in that hive (for example a trust name no routing entry carries).

7. Run gates. Only a key the gate still has to run is routed, so a key whose verdict is reused or
   carried is neither sent nor shadowed. Submit a bead whose gate runs `docs`. The gate runs `docs`
   locally (a `shadow` entry never counts) and sends one advisory shadow to `gh-actions`; it
   prints `advisory shadow of docs sent to gh-actions` and does not wait.

   A shadow is not sent to a `main-with-input` entry while a gate request for the same bead is
   in flight there, and one for a tree already in flight on that entry is not sent twice
   (limit 3). It prints `advisory shadow on gh-actions not sent: ...` and says why.

8. Let a later routed gate ingest it. The next gate that runs keys in that hive reads each
   finished shadow, stores its shard records, and writes its trust report. The gate prints
   `shadow results of docs from gh-actions (run N) ingested: x advisory record(s), y trust
   report(s)`. Nothing ingests on its own (limit 8).

9. Read the report:

   ```sh
   bh doctor --json | jq '.validation_routing.shadow'
   ```

   Per key: `agree`, `disagree`, `contradicted_green`, `unverified` (with the first failed check)
   and `pending`. The definitions, including why `contradicted_green` is the one that matters,
   are in the [overview](../VALIDATION-ROUTING.md#the-shadow-agreement-report). A pair is
   `pending` until an executed local run exists for that tree and command; a carried or reused
   verdict never fills it.

## Stop

`mode: off` returns to today's behaviour; see [validation-rollback](validation-rollback.md).
